"""Disruption pilot on the publications that materialize emergent connections.

For a focal publication dated ``d`` and a horizon of ``h`` years, citing works are
those dated from ``d`` to ``d + h years`` (any field and type). N_R is the number of
distinct works citing any reference in that window, minus the focal publication when
the service returns it in that union, minus the focal citers that share a reference.
With up to 100 references the union is one aggregated count; above that it is the
union of the identifiers listed batch by batch. Anything not retrieved stays empty.

Relations, counts and listing cursors are kept in a SQLite store, so a new run only
asks for what is missing.

``estimate``  offline: focal publications not yet measured and requests still needed
``run``       needs ``--execute`` (free OpenAlex quota) or ``--offline`` (store only)
``audit``     optional independent recount, stratified by field, horizon and bibliography

Results go to ``disrupcao/<configuration>/``. The files of the first pilot, directly in
``disrupcao/``, are never written again.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import json
import math
import shutil
import sqlite3
import statistics
from contextlib import closing
from datetime import date
from pathlib import Path

from slpe.citations.store import CitationStore, batches, short_id
from slpe.cli.fapesp_v2_corpus import require_definitive
from slpe.cli.fapesp_v2_index import ABLATIONS, CONFIGURATIONS
from slpe.cli.fapesp_v2_linkpred import cut_problems, linkpred_root
from slpe.cli.preliminary_experiments import priority
from slpe.config import load_config
from slpe.disruption.index import count_citers, disruption
from slpe.manifest import RunManifest, file_sha256, stable_sha256
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexDailyBudgetError, OpenAlexError

CUT, EMERGENCE, HORIZONS, SEED = 2017, 2018, (3, 5), 20261207
FIELDS = (31, 26, 28)
INDICES = ("di1", "di5", "di1_nor", "di5_nor")
# Below this share of reference identifiers resolving to records, nothing is measured.
MIN_RESOLVED = 0.9
# Robustness filter on the share of printed reference lines linked to a record.
MIN_LINKED_LINES = 0.9
ROOT = Path("results/preliminary_fapesp_v2")
STOPS = (BudgetStop, OpenAlexDailyBudgetError)
LIST_PRICE_USD = 0.0001  # list and filter requests; single records are free
BIBLIOGRAPHY_BINS = ((1, 10), (11, 30), (31, 60), (61, 100), (101, 10**9))


class NotStored(BudgetStop):
    """The answer is not in the store and nothing may be requested."""


class Offline:
    """Stands for the service when nothing may be requested: cached data still works."""

    def get(self, path, params):
        raise NotStored("no request allowed: offline or budget already exhausted")


def add_years(day, years):
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February
        return day.replace(year=day.year + years, day=28)


def window_filter(start, end):
    return f"from_publication_date:{start.isoformat()},to_publication_date:{end.isoformat()}"


def windows(start):
    """Observation windows. An imprecise "1 January" also gets the latest possible date,
    moving both the beginning and the end of each window."""
    result = {f"h{h}": (start, add_years(start, h)) for h in HORIZONS}
    if (start.month, start.day) == (1, 1):
        late = date(start.year, 12, 31)
        result.update({f"h{h}_late": (late, add_years(late, h)) for h in HORIZONS})
    return result


def resolve_references(store, client, references):
    """How many identifiers correspond to a record; none is looked up twice."""
    unknown = [r for r in references if store.work(r) is None]
    found = len(references) - len(unknown)
    checks = {r: store.reference_check(r) for r in unknown}
    found += sum(value is True for value in checks.values())
    for block in batches([r for r, value in checks.items() if value is None]):
        body = store.answer(client, "works", {"filter": f"openalex_id:{'|'.join(block)}",
                                              "select": "id", "per_page": 100})
        present = set(body["ids"]) & set(block)
        if not store.read_only:
            store.record_reference_checks((r, r in present) for r in block)
        found += len(present)
    return found


def reference_rows(store, client, focal, references):
    """Audit of the printed bibliography, including lines not linked to any record."""
    try:
        rows = store.answer(client, f"works/{focal}/references", {}).get("references")
    except NotStored:
        return {"bibliography_state": "unavailable"}  # audit only; the indices do not use it
    except STOPS:
        raise
    except OpenAlexError:
        rows = None
    if not rows:
        return {"bibliography_state": "unavailable"}
    linked = [short_id(r["work_id"]) for r in rows if r.get("work_id")]
    return {
        "bibliography_state": "listed", "reference_lines": len(rows),
        "reference_lines_linked": len(linked), "reference_lines_unlinked": len(rows) - len(linked),
        "linked_ids_distinct": len(set(linked)),
        "linked_ids_absent_from_referenced_works": len(set(linked) - set(references)),
        "referenced_works_without_line": len(set(references) - set(linked)),
        "linked_line_share": len(linked) / len(rows),
    }


def record_quality(declared, retrieved, resolved):
    if not retrieved:
        return "not_measurable", "references_unknown" if declared else "no_references"
    if declared is None or declared != retrieved:
        return "not_measurable", "declared_references_differ"
    if resolved / retrieved < MIN_RESOLVED:
        return "not_measurable", "references_unresolved"
    return ("complete", "measured") if resolved == retrieved else ("incomplete", "some_references_unresolved")


def n_r_from(total, focal_in_union, n_j1):
    if total is None:
        return None
    value = total - int(focal_in_union) - n_j1
    return value if value >= 0 else None


def pending_union_pages(store, client, references, start, end):
    """Pages still to be listed. Completed listings cost nothing; interrupted ones
    count only what is left. Batches may overlap, so this is not the union size."""
    total = 0
    for block in batches(references):
        state = store.listing_state(block, start.isoformat(), end.isoformat())
        if state and state["state"] == "complete":
            continue
        found = store.count(client, f"cites:{'|'.join(block)},{window_filter(start, end)}")
        done = state["pages"] if state and state["state"] == "pending" else 0
        total += max(1, math.ceil(found / 100) - done)
    return total


def listed_union(store, client, references, start, end, allowance=None):
    """Distinct citers of any reference as ``{id: date}``, or ``None`` if incomplete.

    ``allowance`` is ``{"pages": n}``, shared between calls and reduced by the pages
    fetched; what does not fit stays pending in the store for a later run.
    """
    union, complete = {}, True
    for block in batches(references):
        window = (block, start.isoformat(), end.isoformat())
        before = store.listing_state(*window)
        finished = before is not None and before["state"] == "complete"
        if not finished and allowance is not None and allowance["pages"] <= 0:
            complete = False
            continue
        try:
            found = store.citers(client, *window,
                                 max_pages=None if allowance is None else max(allowance["pages"], 0))
        finally:
            if allowance is not None and not finished:
                after = store.listing_state(*window)
                done = before["pages"] if before and before["state"] == "pending" else 0
                allowance["pages"] -= max(0, (after["pages"] if after else 0) - done)
        if found is None:
            complete = False
            continue
        for work in found:
            day = store.work(work)["publication_date"]
            if not day:
                return None
            union[work] = date.fromisoformat(day)
    return union if complete else None


def aggregated_union(store, client, focal, references, start, end):
    base = f"cites:{'|'.join(sorted(references))},{window_filter(start, end)}"
    return store.count(client, base), store.count(client, f"{base},openalex_id:{focal}") == 1


def measure(store, client, focal, publication_date, references, declared, *, list_large=False,
            allowance=None, known_resolved=None):
    record = {"work": focal, "publication_date": publication_date,
              "references_declared": declared, "references_ids": len(references)}
    try:
        start = date.fromisoformat(publication_date)
    except (TypeError, ValueError):
        return record | {"quality": "not_measurable", "status": "invalid_date"}
    record["date_january_first"] = int((start.month, start.day) == (1, 1))
    record["date_first_of_month"] = int(start.day == 1)
    record.update(reference_rows(store, client, focal, references))
    if known_resolved is not None:
        resolved = known_resolved  # measured before for this same reference list
    else:
        resolved = resolve_references(store, client, references) if references else 0
    record["references_resolved"] = resolved
    record["references_unresolved"] = len(references) - resolved
    record["quality"], record["status"] = record_quality(declared, len(references), resolved)
    if record["quality"] == "not_measurable":
        return record

    spans = windows(start)
    first = min(s for s, _ in spans.values())
    last = max(e for _, e in spans.values())
    listed = store.citers(client, [focal], first.isoformat(), last.isoformat())
    record["citer_list_complete"] = int(listed is not None)
    if listed is None:
        return record | {"quality": "not_measurable", "status": "incomplete_citers"}
    citers = {}
    for work in listed:
        day, refs = store.work(work)["publication_date"], store.references(work)
        if focal not in refs or not day:
            return record | {"quality": "not_measurable", "status": "inconsistent_citer_record"}
        citers[work] = (date.fromisoformat(day), refs)

    large = len(references) > 100
    union = None
    record["n_r_method"] = "listed_union" if large else "aggregated_count"
    if large:
        if list_large:
            union = listed_union(store, client, references, first, last, allowance)
        if union is None:
            record["n_r_estimated_pages"] = pending_union_pages(store, client, references, first, last)
    for name, (begin, end) in spans.items():
        inside = {w: refs for w, (day, refs) in citers.items() if begin <= day <= end}
        counts = count_citers(focal, references, inside)
        total = focal_in = None
        if not large:
            total, focal_in = aggregated_union(store, client, focal, references, begin, end)
        elif union is not None:
            members = {w for w, day in union.items() if begin <= day <= end}
            total, focal_in = len(members), focal in members
        n_r = n_r_from(total, focal_in, counts["n_j1"])
        values = {**counts, "union_count": total,
                  "focal_in_union": None if focal_in is None else int(focal_in), "n_r": n_r,
                  **disruption(counts, n_r),
                  "citers_dated_january_first": sum(
                      begin <= d <= end and (d.month, d.day) == (1, 1) for d, _ in citers.values())}
        record.update({f"{key}_{name}": value for key, value in values.items()})
    if large and union is None:
        record["status"] = "n_r_pending_large_bibliography"
    elif any(record[f"n_r_h{h}"] is None for h in HORIZONS):
        record["status"] = "n_r_inconsistent"
    return record


def aggregate(values):
    """Connection label from one value (or ``None``) per materializing publication."""
    observed = [v for v in values if v is not None]
    return {
        "median": statistics.median(observed) if observed else None,
        "all_required": statistics.median(observed) if observed and len(observed) == len(values) else None,
        "n_valid": len(observed),
        "share_valid": len(observed) / len(values) if values else None,
        "range": max(observed) - min(observed) if len(observed) > 1 else None,
    }


def outcome(record):
    """Why a publication is, or is not, measured: retrieval and data coverage apart."""
    status = record.get("status")
    if status in ("pending_budget", "n_r_pending_large_bibliography"):
        return "partial_budget"
    if status in ("request_failed", "incomplete_citers"):
        return "retrieval_failed"
    if status in ("inconsistent_citer_record", "n_r_inconsistent"):
        return "inconsistent_source_data"
    if record.get("quality") == "not_measurable":
        return "not_measurable_coverage"
    return "retrieval_complete"


def accepted_primary(record):
    return record.get("quality") == "complete"


def accepted_with_incomplete(record):
    return record.get("quality") in ("complete", "incomplete")


def accepted_linked_bibliography(record):
    share = record.get("linked_line_share")
    return accepted_primary(record) and share is not None and share >= MIN_LINKED_LINES


def connection_rows(connections, publications, accept=accepted_primary):
    rows = []
    for item in connections:
        row = {"field": item["field"], "a": item["a"], "b": item["b"],
               "n_publications": len(item["documents"]), "publications": ";".join(item["documents"])}
        for horizon in HORIZONS:
            for index in INDICES:
                name = f"{index}_h{horizon}"
                summary = aggregate([publications[w].get(name) if accept(publications[w]) else None
                                     for w in item["documents"]])
                row[name] = summary["median"]
                row[f"{name}_all_publications"] = summary["all_required"]
                row[f"n_valid_{name}"] = summary["n_valid"]
                row[f"share_valid_{name}"] = summary["share_valid"]
                row[f"range_{name}"] = summary["range"]
        rows.append(row)
    return rows


def audit_n_r(store, client, record, references, horizon=3, allowance=None):
    """Recount N_R from the citers of every reference listed one by one."""
    focal = record["work"]
    start = date.fromisoformat(record["publication_date"])
    window = start.isoformat(), add_years(start, horizon).isoformat()

    def listed(target):
        before = store.listing_state([target], *window)
        finished = before is not None and before["state"] == "complete"
        if not finished and allowance is not None and allowance["pages"] <= 0:
            return None
        try:
            return store.citers(client, [target], *window,
                                max_pages=None if allowance is None else allowance["pages"])
        finally:
            if allowance is not None and not finished:
                after = store.listing_state([target], *window)
                done = before["pages"] if before and before["state"] == "pending" else 0
                allowance["pages"] -= max(0, (after["pages"] if after else 0) - done)

    union = set()
    for reference in references:
        found = listed(reference)
        if found is None:
            return None
        union |= found
    focal_citers = listed(focal)
    if focal_citers is None:
        return None
    independent = len(union - focal_citers - {focal})
    pipeline = int(record[f"n_r_h{horizon}"])
    return {"work": focal, "field": record["field"], "horizon": horizon,
            "references": len(references), "union_listed": len(union),
            "focal_in_union_listed": int(focal in union),
            "focal_in_union_pipeline": int(record[f"focal_in_union_h{horizon}"]),
            "n_r_pipeline": pipeline, "n_r_independent": independent,
            "difference": pipeline - independent, "agrees": int(independent == pipeline)}


def bibliography_bin(size):
    for low, high in BIBLIOGRAPHY_BINS:
        if low <= size <= high:
            return f"{low}+" if high > 10**6 else f"{low}-{high}"
    return None


def audit_candidates(records, audited, per_stratum, seed=SEED):
    """Measured publications not yet audited, a few per field x horizon x bibliography."""
    strata = {}
    for record in records:
        for horizon in HORIZONS:
            if (record.get("quality") != "complete" or record.get(f"n_r_h{horizon}") in (None, "")
                    or (record["work"], horizon) in audited):
                continue
            key = (int(record["field"]), horizon, bibliography_bin(int(record["references_ids"])))
            strata.setdefault(key, []).append(record)
    chosen = []
    for key, pool in sorted(strata.items()):
        pool = sorted(pool, key=lambda r: priority(seed, "audit", key[1], r["work"]))
        chosen += [(key, record) for record in pool[:per_stratum]]
    return chosen


def sample_connections(root, field, n, configuration="corrigida"):
    """The same seeded rule for every configuration; the populations differ."""
    path = (linkpred_root(root, configuration) / "linkpred" / str(field) / str(CUT)
            / "conexoes_emergentes.csv.gz")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    chosen = sorted(rows, key=lambda r: priority(SEED, field, r["a"], r["b"]))[:n]
    return chosen, len(rows)


def local_record(db, work):
    row = db.execute("SELECT metadata FROM works WHERE id=?", (work,)).fetchone()
    if row is None:
        return None, [], None
    record = json.loads(row[0])
    pub = record["publication"]
    references = sorted({short_id(r["cited_id"]) for r in record.get("references") or []})
    return pub.get("publication_date"), references, pub.get("referenced_works_count")


def known_resolution(pilot, work, references):
    """Resolution already counted by the first pilot for the same reference list."""
    row = pilot.get(work)
    if not row or not row.get("references_resolved") or int(row["references_ids"]) != len(references):
        return None
    return int(float(row["references_resolved"]))


def selection(root, configuration, per_field):
    """Connections, their focal publications and local records, from verified cuts."""
    connections, local, population = [], {}, {}
    database = root / "corpus" / "corpus.sqlite"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for field in FIELDS:
            problems = cut_problems(root, configuration, field, CUT)
            if problems:
                raise SystemExit(f"Cut {configuration}/{field}/{CUT}: {'; '.join(problems)}")
            chosen, population[str(field)] = sample_connections(root, field, per_field, configuration)
            for connection in chosen:
                works = connection["documents"].split(";")
                connections.append({"field": field, "a": connection["a"], "b": connection["b"],
                                    "documents": works})
                for work in works:
                    if work not in local:
                        local[work] = (field, *local_record(db, work))
        cited = {work: json.loads(db.execute("SELECT metadata FROM works WHERE id=?",
                                             (work,)).fetchone()[0]).get("cited_by_count")
                 for work in local}
    return connections, local, population, cited


def missing_requests(store, work, day, references, declared, cited_by_count, resolved=None):
    """Requests the store cannot answer. Listing pages are estimated from the current
    citation count (an upper bound for the window); large unions may stay unknown."""
    def uncached(path, params):
        return store.db.execute("SELECT 1 FROM answers WHERE key=?",
                                (stable_sha256([path, params]),)).fetchone() is None

    def count_params(filters):
        return {"filter": filters, "select": "id", "per_page": 1}

    need = {"requests": 0, "large_union_pages_known": 0, "large_union_unknown": 0}
    need["requests"] += uncached(f"works/{work}/references", {})
    if resolved is None:
        unknown = [r for r in references
                   if store.work(r) is None and store.reference_check(r) is None]
        need["requests"] += sum(uncached("works", {"filter": f"openalex_id:{'|'.join(b)}",
                                                  "select": "id", "per_page": 100})
                                for b in batches(unknown))
    if not day or not references or declared != len(references):
        return need
    spans = windows(date.fromisoformat(day))
    first, last = min(s for s, _ in spans.values()), max(e for _, e in spans.values())
    state = store.listing_state([work], first.isoformat(), last.isoformat())
    if not state or state["state"] != "complete":
        need["requests"] += max(1, math.ceil((cited_by_count or 0) / 100))
    if len(references) <= 100:
        for begin, end in spans.values():
            base = f"cites:{'|'.join(sorted(references))},{window_filter(begin, end)}"
            need["requests"] += uncached("works", count_params(base))
            need["requests"] += uncached("works", count_params(f"{base},openalex_id:{work}"))
        return need
    for block in batches(references):
        listing = store.listing_state(block, first.isoformat(), last.isoformat())
        if listing and listing["state"] == "complete":
            continue
        filters = f"cites:{'|'.join(block)},{window_filter(first, last)}"
        row = store.db.execute("SELECT body FROM answers WHERE key=?",
                               (stable_sha256(["works", count_params(filters)]),)).fetchone()
        if row is None:
            need["requests"] += 1
            need["large_union_unknown"] += 1
        else:
            done = listing["pages"] if listing and listing["state"] == "pending" else 0
            need["large_union_pages_known"] += max(1, math.ceil(json.loads(row[0])["count"] / 100) - done)
    return need


def previous_focals(root):
    path = root / "disrupcao" / "publicacoes_focais.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as stream:
        return {r["work"]: r for r in csv.DictReader(stream)}


def estimate(args):
    """Offline estimate; nothing is requested."""
    connections, local, _, cited = selection(args.root, args.configuration, args.connections_per_field)
    pilot = previous_focals(args.root)
    totals = {"requests": 0, "large_union_pages_known": 0, "large_union_unknown": 0}
    with CitationStore(args.root / "disrupcao" / "citacoes.sqlite", read_only=True) as store:
        needing = 0
        for work, (_, day, references, declared) in local.items():
            need = missing_requests(store, work, day, references, declared, cited[work],
                                    known_resolution(pilot, work, references))
            needing += any(need.values())
            totals = {k: totals[k] + need[k] for k in totals}
    new = [w for w in local if w not in pilot]
    requests = totals["requests"] + totals["large_union_pages_known"]
    return {
        "configuration": args.configuration, "connections": len(connections),
        "focal_publications": len(local), "already_in_corrected_pilot": len(local) - len(new),
        "new_focal_publications": len(new), "publications_needing_requests": needing,
        "new_with_over_100_references": sum(len(local[w][2]) > 100 for w in new),
        **totals, "estimated_list_requests": requests,
        "estimated_usd": round(requests * LIST_PRICE_USD, 4),
        "large_unions_with_unknown_size": totals["large_union_unknown"],
        "note": "Estimate from the local store; pages of unions not yet counted are not included.",
    }


def preserve(output):
    """Keep the files of an earlier run of this folder before writing new ones."""
    manifest = output / "manifest.json"
    if not manifest.exists():
        return None
    run_id = json.loads(manifest.read_text(encoding="utf-8")).get("run_id", "sem-id")
    folder = output / "anteriores" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    for path in output.iterdir():
        if path.is_file():
            shutil.copy2(path, folder / path.name)
    return folder


def write_table(path, rows):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def run_pilot(args, client, store, openalex_client=None):
    output = args.output
    preserve(output)
    output.mkdir(parents=True, exist_ok=True)
    database = args.root / "corpus" / "corpus.sqlite"
    manifest = RunManifest("fapesp_v2_disruption", config={
        "configuration": args.configuration, "offline": args.offline,
        "cut": CUT, "emergence_year": EMERGENCE, "horizons_years": list(HORIZONS), "seed": SEED,
        "connections_per_field": args.connections_per_field, "run_usd_cap": args.run_usd,
        "large_bibliography_pages": args.large_pages,
        "window": "publication date to publication date + horizon, inclusive",
        "aggregation": "median over measurable publications (at least one)",
        "robustness": ["all publications measurable", "incomplete reference records included",
                       f"linked reference lines >= {MIN_LINKED_LINES}"],
        "min_resolved_references": MIN_RESOLVED,
    })
    manifest.identifiers["corpus_sha256"] = file_sha256(database)
    connections, local, population, _ = selection(args.root, args.configuration,
                                                  args.connections_per_field)
    manifest.stats["emergent_population"] = population
    for field in FIELDS:
        folder = linkpred_root(args.root, args.configuration) / "linkpred" / str(field) / str(CUT)
        manifest.identifiers[f"emergent_pairs_{field}_sha256"] = file_sha256(
            folder / "conexoes_emergentes.csv.gz")
    publications, audits, stopped = {}, [], None
    before = openalex_client.budget_snapshot() if openalex_client else {}
    pilot = previous_focals(args.root)

    def attempt(work, **options):
        nonlocal client, stopped
        field, day, references, declared = local[work]
        try:
            return {"field": field} | measure(
                store, client, work, day, references, declared,
                known_resolved=known_resolution(pilot, work, references), **options)
        except STOPS as exc:
            if not args.offline:
                stopped = stopped or str(exc)
            client = Offline()  # later publications still use what is cached
            return None
        except OpenAlexError as exc:
            manifest.errors.append(f"{work}: {exc}")
            return {"field": field, "work": work, "quality": "not_measurable",
                    "status": "request_failed"}

    for number, work in enumerate(local, 1):
        publications[work] = attempt(work) or {"field": local[work][0], "work": work,
                                               "quality": "not_measurable", "status": "pending_budget"}
        if number % 50 == 0:
            print(number, "of", len(local), "publications", flush=True)

    # Large bibliographies, cheapest first. Pages already stored are not paid again.
    allowance = {"pages": 0 if args.offline else args.large_pages}
    pending = sorted((r for r in publications.values()
                      if r["status"] == "n_r_pending_large_bibliography"),
                     key=lambda r: r["n_r_estimated_pages"])
    for record in pending:
        result = attempt(record["work"], list_large=True, allowance=allowance)
        if result:
            publications[record["work"]] = result
        print("large bibliography", record["work"], "pages pending",
              publications[record["work"]].get("n_r_estimated_pages", 0), flush=True)

    # Independent recount on publications whose listings are small enough to enumerate.
    small = [r for r in publications.values()
             if r.get("quality") == "complete" and r.get("n_r_h3") is not None
             and r["references_ids"] <= 30 and r["union_count_h3"] <= 2000]
    for record in sorted(small, key=lambda r: priority(SEED, "audit", 0, r["work"])):
        if len(audits) >= args.audit:
            break
        try:
            result = audit_n_r(store, client, record, local[record["work"]][2])
        except STOPS as exc:
            if not args.offline:
                stopped = stopped or str(exc)
            client = Offline()
            continue
        except OpenAlexError as exc:
            manifest.errors.append(f"audit {record['work']}: {exc}")
            continue
        if result:
            audits.append(result)

    if openalex_client:
        after = {}
        try:
            after = openalex_client.budget_snapshot()
        except OpenAlexError:
            pass
        manifest.stats["cost"] = {
            "requests_including_free_quota_checks": openalex_client.stats.n_requests,
            "reserved_usd_upper_bound": str(openalex_client.budget.reserved),
            "daily_used_usd_before": before.get("daily_used_usd"),
            "daily_used_usd_after": after.get("daily_used_usd"),
            "bytes_downloaded": openalex_client.stats.bytes_downloaded,
        }
    manifest.stats["store"] = {
        table: store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("works", "citations", "listings", "answers")}

    for record in publications.values():
        record["outcome"] = outcome(record)
    write_table(output / "publicacoes_focais.csv", list(publications.values()))
    for name, accept in (("rotulos_conexoes", accepted_primary),
                         ("rotulos_conexoes_com_incompletos", accepted_with_incomplete),
                         ("rotulos_conexoes_bibliografia_vinculada", accepted_linked_bibliography)):
        write_table(output / f"{name}.csv", connection_rows(connections, publications, accept))
    if audits:
        write_table(output / "auditoria_nr.csv", audits)
    statuses, outcomes = {}, {}
    for record in publications.values():
        key = f"{record['quality']}/{record['status']}"
        statuses[key] = statuses.get(key, 0) + 1
        outcomes[record["outcome"]] = outcomes.get(record["outcome"], 0) + 1
    unfinished = outcomes.get("partial_budget", 0) + outcomes.get("retrieval_failed", 0)
    manifest.stats.update(publication_status=statuses, outcomes=outcomes, stopped=stopped,
                          retrieval_complete=not unfinished, connections=len(connections),
                          audit_eligible_publications=len(small), audits=len(audits),
                          audits_agreeing=sum(a["agrees"] for a in audits))
    # Operational state only; "retrieval_complete" says whether anything is still pending.
    manifest.status = "interrupted" if stopped else "completed"
    manifest.hash_artifacts({p.name: p for p in output.glob("*.csv")})
    manifest.write(output / "manifest.json")
    print(statuses, outcomes, "audit", manifest.stats["audits_agreeing"], "/", len(audits),
          "stopped:", stopped, manifest.stats.get("cost"))


def run_audit(args, client, store):
    source = args.output if (args.output / "publicacoes_focais.csv").exists() else (
        args.root / "disrupcao" if args.configuration == "corrigida" else args.output)
    with (source / "publicacoes_focais.csv").open(encoding="utf-8", newline="") as stream:
        records = list(csv.DictReader(stream))
    target = args.output / "auditoria_estratificada.csv"
    rows, audited = [], set()
    for path in (source / "auditoria_nr.csv", target):
        if path.exists():
            with path.open(encoding="utf-8", newline="") as stream:
                found = list(csv.DictReader(stream))
            audited |= {(r["work"], int(r["horizon"])) for r in found}
            if path == target:
                rows = found
    chosen = audit_candidates(records, audited, args.per_stratum)
    database = args.root / "corpus" / "corpus.sqlite"
    allowance = {"pages": args.audit_pages}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        # Smallest bibliographies first, so a limited allowance covers more strata.
        for (field, horizon, size), record in sorted(chosen, key=lambda c: int(c[1]["references_ids"])):
            try:
                result = audit_n_r(store, client, record, local_record(db, record["work"])[1],
                                   horizon, allowance)
            except STOPS as exc:
                print("stopped:", exc)
                break
            if result:
                rows.append(result | {"bibliography_bin": size})
    args.output.mkdir(parents=True, exist_ok=True)
    if rows:
        write_table(target, rows)
    print(len(chosen), "candidate strata;", len(rows), "stratified audits stored")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["estimate", "run", "audit"])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--configuration", choices=CONFIGURATIONS + ABLATIONS, default="corrigida")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--connections-per-field", type=int, default=100)
    parser.add_argument("--audit", type=int, default=24, help="Publications recounted independently")
    parser.add_argument("--large-pages", type=int, default=1200,
                        help="Pages this run may fetch for unions of bibliographies over 100")
    parser.add_argument("--per-stratum", type=int, default=1, help="Stratified audit")
    parser.add_argument("--audit-pages", type=int, default=500, help="Stratified audit")
    parser.add_argument("--run-usd", default="0.50")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Allow free-quota OpenAlex requests")
    mode.add_argument("--offline", action="store_true", help="Use only what is already stored")
    args = parser.parse_args(argv)
    require_definitive(args.root)
    args.output = args.output or args.root / "disrupcao" / args.configuration
    if args.output.resolve() == (args.root / "disrupcao").resolve():
        parser.error("The folder of the first pilot is preserved; choose another --output")
    store_path = args.root / "disrupcao" / "citacoes.sqlite"

    if args.step == "estimate" or (args.step == "run" and not args.offline):
        summary = estimate(args)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        if args.step == "estimate":
            args.output.mkdir(parents=True, exist_ok=True)
            (args.output / "estimativa.json").write_text(
                json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
            return
    if not args.offline and not args.execute:
        print("Nothing was requested. Add --execute to use the free quota, or --offline.")
        return
    action = run_pilot if args.step == "run" else run_audit
    if args.offline:
        with CitationStore(store_path, read_only=True) as store:
            action(args, Offline(), store)
        return
    cfg = load_config(args.config)
    if not cfg.openalex.api_key:
        parser.error("OPENALEX_API_KEY is required for cursor pagination")
    openalex = dataclasses.replace(cfg.openalex, mailto=None, cache_enabled=False, budget_policy={
        "free_only": True, "run_usd": args.run_usd})
    with CitationStore(store_path) as store, OpenAlexClient.from_config(openalex) as client:
        if action is run_pilot:
            run_pilot(args, client, store, client)
        else:
            run_audit(args, client, store)


if __name__ == "__main__":
    main()
