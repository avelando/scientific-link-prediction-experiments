"""Disruption pilot on the publications that materialize emergent connections.

For a focal publication dated ``d`` and a horizon of ``h`` years, citing works are
those dated from ``d`` to ``d + h years`` (any field and type). N_R is the number of
distinct works citing any reference in that window, minus the focal publication when
the service returns it in that union, minus the focal citers that share a reference.
With up to 100 references the union is one aggregated count; above that it is the
union of the identifiers listed batch by batch. Anything not retrieved stays empty.

Relations, counts and listing cursors are kept in a SQLite store, so a new run only
asks for what is missing.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import json
import math
import sqlite3
import statistics
from contextlib import closing
from datetime import date
from pathlib import Path

from slpe.citations.store import CitationStore, batches, short_id
from slpe.cli.fapesp_v2_corpus import require_definitive
from slpe.cli.preliminary_experiments import priority
from slpe.config import load_config
from slpe.disruption.index import count_citers, disruption
from slpe.manifest import RunManifest, file_sha256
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
    """How many identifiers correspond to a record; locally known ones are not asked again."""
    unknown = [r for r in references if store.work(r) is None]
    found = len(references) - len(unknown)
    for block in batches(unknown):
        body = store.answer(client, "works", {"filter": f"openalex_id:{'|'.join(block)}",
                                              "select": "id", "per_page": 100})
        found += len(set(body["ids"]) & set(block))
    return found


def reference_rows(store, client, focal, references):
    """Audit of the printed bibliography, including lines not linked to any record."""
    try:
        rows = store.answer(client, f"works/{focal}/references", {}).get("references")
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


def union_pages(store, client, references, start, end):
    """Pages needed to list the union batch by batch (upper bound: batches may overlap)."""
    return sum(math.ceil(store.count(client, f"cites:{'|'.join(block)},{window_filter(start, end)}") / 100)
               for block in batches(references))


def listed_union(store, client, references, start, end):
    """Distinct citers of any reference as ``{id: date}``, or ``None`` if incomplete."""
    union = {}
    for block in batches(references):
        found = store.citers(client, block, start.isoformat(), end.isoformat())
        if found is None:
            return None
        for work in found:
            day = store.work(work)["publication_date"]
            if not day:
                return None
            union[work] = date.fromisoformat(day)
    return union


def aggregated_union(store, client, focal, references, start, end):
    base = f"cites:{'|'.join(sorted(references))},{window_filter(start, end)}"
    return store.count(client, base), store.count(client, f"{base},openalex_id:{focal}") == 1


def measure(store, client, focal, publication_date, references, declared, *, list_large=False):
    record = {"work": focal, "publication_date": publication_date,
              "references_declared": declared, "references_ids": len(references)}
    try:
        start = date.fromisoformat(publication_date)
    except (TypeError, ValueError):
        return record | {"quality": "not_measurable", "status": "invalid_date"}
    record["date_january_first"] = int((start.month, start.day) == (1, 1))
    record["date_first_of_month"] = int(start.day == 1)
    record.update(reference_rows(store, client, focal, references))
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
            union = listed_union(store, client, references, first, last)
        else:
            record["n_r_estimated_pages"] = union_pages(store, client, references, first, last)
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


def audit_n_r(store, client, record, references, horizon=3):
    """Recount N_R from the citers of every reference listed one by one."""
    focal = record["work"]
    start = date.fromisoformat(record["publication_date"])
    begin, end = start.isoformat(), add_years(start, horizon).isoformat()
    union = set()
    for reference in references:
        listed = store.citers(client, [reference], begin, end)
        if listed is None:
            return None
        union |= listed
    focal_citers = store.citers(client, [focal], begin, end)
    if focal_citers is None:
        return None
    independent = len(union - focal_citers - {focal})
    return {"work": focal, "field": record["field"], "horizon": horizon,
            "references": len(references), "union_listed": len(union),
            "focal_in_union_listed": int(focal in union),
            "focal_in_union_pipeline": record[f"focal_in_union_h{horizon}"],
            "n_r_pipeline": record[f"n_r_h{horizon}"], "n_r_independent": independent,
            "difference": record[f"n_r_h{horizon}"] - independent,
            "agrees": int(independent == record[f"n_r_h{horizon}"])}


def sample_connections(root, field, n):
    path = root / "linkpred" / str(field) / str(CUT) / "conexoes_emergentes.csv.gz"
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


def write_table(path, rows):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--connections-per-field", type=int, default=100)
    parser.add_argument("--audit", type=int, default=24, help="Publications recounted independently")
    parser.add_argument("--large-pages", type=int, default=1200,
                        help="Pages this run may spend listing unions of bibliographies over 100")
    parser.add_argument("--run-usd", default="0.50")
    args = parser.parse_args(argv)
    require_definitive(args.root)
    cfg = load_config(args.config)
    if not cfg.openalex.api_key:
        parser.error("OPENALEX_API_KEY is required for cursor pagination")
    openalex = dataclasses.replace(cfg.openalex, mailto=None, cache_enabled=False, budget_policy={
        "free_only": True, "run_usd": args.run_usd})
    database = args.root / "corpus" / "corpus.sqlite"
    output = args.root / "disrupcao"
    output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest("fapesp_v2_disruption", config={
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
    publications, connections, local, audits, stopped = {}, [], {}, [], None

    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for field in FIELDS:
            chosen, population = sample_connections(args.root, field, args.connections_per_field)
            manifest.stats.setdefault("emergent_population", {})[str(field)] = population
            for connection in chosen:
                works = connection["documents"].split(";")
                connections.append({"field": field, "a": connection["a"], "b": connection["b"],
                                    "documents": works})
                for work in works:
                    if work not in local:
                        local[work] = (field, *local_record(db, work))

    with CitationStore(output / "citacoes.sqlite") as store, \
            OpenAlexClient.from_config(openalex) as client:
        if store.db.execute("SELECT count(*) FROM works").fetchone()[0] == 0:
            manifest.stats["imported_local_works"] = store.import_corpus(database)
        before = client.budget_snapshot()

        def run(work, **options):
            field, day, references, declared = local[work]
            try:
                return {"field": field} | measure(store, client, work, day, references, declared,
                                                  **options), None
            except STOPS as exc:
                return None, str(exc)
            except OpenAlexError as exc:
                manifest.errors.append(f"{work}: {exc}")
                return {"field": field, "work": work, "quality": "not_measurable",
                        "status": "request_failed"}, None

        for number, work in enumerate(local, 1):
            record = None
            if not stopped:
                record, stopped = run(work)
            publications[work] = record or {"field": local[work][0], "work": work,
                                            "quality": "not_measurable", "status": "pending_budget"}
            if number % 25 == 0:
                print(number, "of", len(local), "publications;", client.stats.n_requests,
                      "requests; reserved US$", client.budget.reserved, flush=True)

        # Large bibliographies: cheapest first, within the page allowance of this run.
        remaining = args.large_pages
        pending = sorted((r for r in publications.values()
                          if r["status"] == "n_r_pending_large_bibliography"),
                         key=lambda r: r["n_r_estimated_pages"])
        for record in pending:
            pages = record["n_r_estimated_pages"]
            if stopped or pages > remaining:
                continue
            result, stopped = run(record["work"], list_large=True)
            if result:
                result["n_r_estimated_pages"] = pages
                publications[record["work"]] = result
                remaining -= pages
            print("large bibliography", record["work"], pages, "pages", flush=True)

        # Independent recount on publications whose listings are small enough to enumerate.
        small = [r for r in publications.values()
                 if r.get("quality") == "complete" and r.get("n_r_h3") is not None
                 and r["references_ids"] <= 30 and r["union_count_h3"] <= 2000]
        for record in sorted(small, key=lambda r: priority(SEED, "audit", 0, r["work"])):
            if stopped or len(audits) >= args.audit:
                break
            try:
                result = audit_n_r(store, client, record, local[record["work"]][2])
            except STOPS as exc:
                stopped = str(exc)
                break
            except OpenAlexError as exc:
                manifest.errors.append(f"audit {record['work']}: {exc}")
                continue
            if result:
                audits.append(result)

        after = None
        try:
            after = client.budget_snapshot()
        except OpenAlexError:
            pass
        manifest.stats["cost"] = {
            "requests_including_free_quota_checks": client.stats.n_requests,
            "reserved_usd_upper_bound": str(client.budget.reserved),
            "daily_used_usd_before": before.get("daily_used_usd"),
            "daily_used_usd_after": after.get("daily_used_usd") if after else None,
            "bytes_downloaded": client.stats.bytes_downloaded,
        }
        manifest.stats["store"] = {
            table: store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("works", "citations", "listings", "answers")}
        manifest.stats["listings_by_state"] = dict(
            store.db.execute("SELECT state,count(*) FROM listings GROUP BY state"))

    write_table(output / "publicacoes_focais.csv", list(publications.values()))
    for name, accept in (("rotulos_conexoes", accepted_primary),
                         ("rotulos_conexoes_com_incompletos", accepted_with_incomplete),
                         ("rotulos_conexoes_bibliografia_vinculada", accepted_linked_bibliography)):
        write_table(output / f"{name}.csv", connection_rows(connections, publications, accept))
    if audits:
        write_table(output / "auditoria_nr.csv", audits)
    statuses = {}
    for record in publications.values():
        key = f"{record['quality']}/{record['status']}"
        statuses[key] = statuses.get(key, 0) + 1
    manifest.stats.update(publication_status=statuses, stopped=stopped, connections=len(connections),
                          audit_eligible_publications=len(small), audits=len(audits),
                          audits_agreeing=sum(a["agrees"] for a in audits))
    manifest.status = "interrupted" if stopped else "completed"
    manifest.hash_artifacts({p.name: p for p in output.glob("*.csv")})
    manifest.write(output / "manifest.json")
    print(statuses, "audit", manifest.stats["audits_agreeing"], "/", len(audits),
          "stopped:", stopped, manifest.stats["cost"])


if __name__ == "__main__":
    main()
