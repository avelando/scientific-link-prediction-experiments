"""Disruption pilot with horizons counted from each focal publication date.

For a focal publication dated ``d`` and a horizon of ``h`` years, citing works are
those dated from ``d`` to ``d + h years`` (any field and type). N_R is the number
of distinct works citing any reference in that window, minus the focal publication
when the service actually returns it in that union, minus the focal citers that
share a reference. Anything that cannot be retrieved stays empty, never zero.

Responses are cached, so running again resumes without repeating requests.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import sqlite3
import statistics
from contextlib import closing
from datetime import date
from pathlib import Path

from slpe.cli.preliminary_experiments import priority
from slpe.config import load_config
from slpe.disruption.index import count_citers, disruption
from slpe.manifest import RunManifest
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexDailyBudgetError, OpenAlexError

CUT, EMERGENCE, HORIZONS, SEED = 2017, 2018, (3, 5), 20261207
INDICES = ("di1", "di5", "di1_nor", "di5_nor")
MAX_OR_VALUES, PER_PAGE, MAX_PAGES = 100, 100, 30
# Below this share of reference identifiers resolving to records, nothing is measured.
MIN_RESOLVED = 0.9
ROOT = Path("results/preliminary_fapesp_v2")


def short_id(value):
    return str(value).rsplit("/", 1)[-1]


def add_years(day, years):
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February
        return day.replace(year=day.year + years, day=28)


def window(start, end):
    return f"from_publication_date:{start.isoformat()},to_publication_date:{end.isoformat()}"


def list_all(client, filters, select):
    """Every record of a filter, or ``None`` when the listing cannot be completed."""
    found, cursor, expected = {}, "*", None
    for _ in range(MAX_PAGES):
        page = client.get("works", {"filter": filters, "select": select,
                                    "per_page": PER_PAGE, "cursor": cursor})
        expected = page["meta"]["count"] if expected is None else expected
        for work in page["results"]:
            found[short_id(work["id"])] = work
        cursor = page["meta"].get("next_cursor")
        if not cursor or not page["results"]:
            return found if len(found) == expected else None
    return None


def count(client, filters):
    return client.get("works", {"filter": filters, "select": "id", "per_page": 1})["meta"]["count"]


def resolve_references(client, references):
    """How many reference identifiers still correspond to a record."""
    found = set()
    for start in range(0, len(references), MAX_OR_VALUES):
        block = references[start:start + MAX_OR_VALUES]
        page = client.get("works", {"filter": f"openalex_id:{'|'.join(block)}",
                                    "select": "id", "per_page": PER_PAGE})
        found.update(short_id(work["id"]) for work in page["results"])
    return len(found & set(references))


def record_quality(declared, retrieved, resolved):
    if not retrieved:
        return "not_measurable", "references_unknown" if declared else "no_references"
    if declared is None or declared != retrieved:
        return "not_measurable", "declared_references_differ"
    if resolved / retrieved < MIN_RESOLVED:
        return "not_measurable", "references_unresolved"
    return ("complete", "measured") if resolved == retrieved else ("incomplete", "some_references_unresolved")


def reference_union(client, focal, references, start, end):
    """(size of the union of reference citers, whether the focal paper is in it)."""
    if len(references) > MAX_OR_VALUES:
        return None, None
    base = f"cites:{'|'.join(references)},{window(start, end)}"
    return count(client, base), count(client, f"{base},openalex_id:{focal}") == 1


def n_r_from(total, focal_in_union, n_j1):
    if total is None:
        return None
    value = total - int(focal_in_union) - n_j1
    return value if value >= 0 else None


def window_values(client, focal, references, citers, start, end):
    inside = {work: refs for work, (day, refs) in citers.items() if start <= day <= end}
    counts = count_citers(focal, references, inside)
    total, focal_in_union = reference_union(client, focal, references, start, end)
    n_k = n_r_from(total, focal_in_union, counts["n_j1"])
    return {**counts, "union_count": total,
            "focal_in_union": None if focal_in_union is None else int(focal_in_union),
            "n_r": n_k, **disruption(counts, n_k)}


def measure(client, focal, publication_date, references, declared):
    record = {"work": focal, "publication_date": publication_date,
              "references_declared": declared, "references_ids": len(references)}
    try:
        start = date.fromisoformat(publication_date)
    except (TypeError, ValueError):
        return record | {"quality": "not_measurable", "status": "invalid_date"}
    record["date_january_first"] = int((start.month, start.day) == (1, 1))
    record["date_first_of_month"] = int(start.day == 1)
    resolved = resolve_references(client, references) if references else 0
    record["references_resolved"] = resolved
    record["quality"], record["status"] = record_quality(declared, len(references), resolved)
    if record["quality"] == "not_measurable":
        return record

    # An imprecise "1 January" date may stand for any day of the year, so the
    # latest possible start is also evaluated as a sensitivity window.
    latest = date(start.year, 12, 31) if record["date_january_first"] else start
    last = add_years(latest, max(HORIZONS))
    works = list_all(client, f"cites:{focal},{window(start, last)}",
                     "id,publication_date,referenced_works")
    if works is None:
        return record | {"quality": "not_measurable", "status": "incomplete_citers"}
    citers = {}
    for work_id, work in works.items():
        refs = {short_id(r) for r in work.get("referenced_works") or []}
        if focal not in refs or not work.get("publication_date"):
            return record | {"quality": "not_measurable", "status": "inconsistent_citer_record"}
        citers[work_id] = (date.fromisoformat(work["publication_date"]), refs)
    for horizon in HORIZONS:
        end = add_years(start, horizon)
        values = window_values(client, focal, references, citers, start, end)
        values["citers_dated_january_first"] = sum(
            start <= d <= end and (d.month, d.day) == (1, 1) for d, _ in citers.values())
        record.update({f"{key}_h{horizon}": value for key, value in values.items()})
    if record["date_january_first"]:
        shifted = window_values(client, focal, references, citers, start, add_years(latest, 3))
        record.update({f"{index}_h3_late_date": shifted[index] for index in INDICES})
    if len(references) > MAX_OR_VALUES:
        record["status"] = "n_r_not_countable_over_100_references"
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


def connection_rows(connections, publications, *, include_incomplete=False):
    accepted = {"complete", "incomplete"} if include_incomplete else {"complete"}
    rows = []
    for item in connections:
        row = {"field": item["field"], "a": item["a"], "b": item["b"],
               "n_publications": len(item["documents"]), "publications": ";".join(item["documents"])}
        for horizon in HORIZONS:
            for index in INDICES:
                values = [
                    publications[w].get(f"{index}_h{horizon}")
                    if publications[w].get("quality") in accepted else None
                    for w in item["documents"]]
                summary = aggregate(values)
                name = f"{index}_h{horizon}"
                row[name] = summary["median"]
                row[f"{name}_all_publications"] = summary["all_required"]
                row[f"n_valid_{name}"] = summary["n_valid"]
                row[f"share_valid_{name}"] = summary["share_valid"]
                row[f"range_{name}"] = summary["range"]
        rows.append(row)
    return rows


def audit_n_r(client, record, references, horizon=3):
    """Recount N_R by listing the citers of every reference separately."""
    focal = record["work"]
    start = date.fromisoformat(record["publication_date"])
    span = window(start, add_years(start, horizon))
    union = set()
    for reference in references:
        listed = list_all(client, f"cites:{reference},{span}", "id")
        if listed is None:
            return None
        union.update(listed)
    focal_citers = list_all(client, f"cites:{focal},{span}", "id,referenced_works")
    if focal_citers is None:
        return None
    independent = len(union - set(focal_citers) - {focal})
    return {"work": focal, "field": record["field"], "horizon": horizon,
            "references": len(references), "union_listed": len(union),
            "focal_in_union_listed": int(focal in union),
            "focal_in_union_pipeline": record[f"focal_in_union_h{horizon}"],
            "n_r_pipeline": record[f"n_r_h{horizon}"], "n_r_independent": independent,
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
    import json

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
    parser.add_argument("--database", type=Path, default=ROOT / "corpus" / "corpus.sqlite")
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--connections-per-field", type=int, default=100)
    parser.add_argument("--audit", type=int, default=24, help="Publications recounted independently")
    parser.add_argument("--run-usd", default="0.40")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    if not cfg.openalex.api_key:
        parser.error("OPENALEX_API_KEY is required for cursor pagination")
    openalex = dataclasses.replace(cfg.openalex, mailto=None, budget_policy={
        "free_only": True, "run_usd": args.run_usd})
    output = args.root / "disrupcao"
    output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest("fapesp_v2_disruption", config={
        "cut": CUT, "emergence_year": EMERGENCE, "horizons_years": list(HORIZONS), "seed": SEED,
        "connections_per_field": args.connections_per_field, "run_usd_cap": args.run_usd,
        "window": "publication date to publication date + horizon, inclusive",
        "aggregation": "median over measurable publications (at least one)",
        "robustness": "all publications measurable; incomplete reference records included",
        "min_resolved_references": MIN_RESOLVED,
    })
    publications, connections, references_by_work, audits, stopped = {}, [], {}, [], None
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db, \
            OpenAlexClient.from_config(openalex) as client:
        for field in (31, 26, 28):
            chosen, population = sample_connections(args.root, field, args.connections_per_field)
            manifest.stats.setdefault("emergent_population", {})[str(field)] = population
            for connection in chosen:
                works = connection["documents"].split(";")
                connections.append({"field": field, "a": connection["a"], "b": connection["b"],
                                    "documents": works})
                for work in works:
                    if work in publications:
                        continue
                    day, references, declared = local_record(db, work)
                    references_by_work[work] = references
                    record = {"work": work, "field": field, "quality": "not_measurable",
                              "status": "not_requested"}
                    if not stopped:
                        try:
                            record = {"field": field} | measure(client, work, day, references, declared)
                        except (BudgetStop, OpenAlexDailyBudgetError) as exc:
                            stopped = str(exc)
                        except OpenAlexError as exc:
                            record["status"] = "request_failed"
                            manifest.errors.append(f"{work}: {exc}")
                    publications[work] = record
                    if len(publications) % 25 == 0:
                        print(len(publications), "publications", client.stats.n_requests,
                              "requests", flush=True)
        # Independent recount on publications whose listings are small enough to enumerate.
        small = [r for r in publications.values()
                 if r.get("quality") == "complete" and r.get("n_r_h3") is not None
                 and r["references_ids"] <= 30 and r["union_count_h3"] <= 2000]
        for record in sorted(small, key=lambda r: priority(SEED, "audit", 0, r["work"])):
            if stopped or len(audits) >= args.audit:
                break
            try:
                result = audit_n_r(client, record, references_by_work[record["work"]])
            except (BudgetStop, OpenAlexDailyBudgetError) as exc:
                stopped = str(exc)
                break
            except OpenAlexError as exc:
                manifest.errors.append(f"audit {record['work']}: {exc}")
                continue
            if result:
                audits.append(result)
        manifest.stats["api"] = client.stats.as_dict()
        manifest.stats["audit_eligible_publications"] = len(small)

    write_table(output / "publicacoes_focais.csv", list(publications.values()))
    write_table(output / "rotulos_conexoes.csv", connection_rows(connections, publications))
    write_table(output / "rotulos_conexoes_com_incompletos.csv",
                connection_rows(connections, publications, include_incomplete=True))
    if audits:
        write_table(output / "auditoria_nr.csv", audits)
    statuses = {}
    for record in publications.values():
        key = f"{record['quality']}/{record['status']}"
        statuses[key] = statuses.get(key, 0) + 1
    manifest.stats.update(publication_status=statuses, stopped=stopped,
                          audits=len(audits), audits_agreeing=sum(a["agrees"] for a in audits))
    manifest.status = "interrupted" if stopped else "completed"
    manifest.hash_artifacts({p.name: p for p in output.glob("*.csv")})
    manifest.write(output / "manifest.json")
    print(statuses, "audit", manifest.stats["audits_agreeing"], "/", len(audits),
          "stopped:", stopped, manifest.stats["api"])


if __name__ == "__main__":
    main()
