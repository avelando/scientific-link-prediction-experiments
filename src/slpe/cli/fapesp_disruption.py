"""Feasibility pilot: disruption of publications that materialize emergent links.

Uses free-tier OpenAlex list requests with the persistent cache of the project
client. Re-running resumes: cached responses are not requested again. A retrieval
that is incomplete or impossible leaves the value empty, never zero.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import hashlib
import json
import sqlite3
import statistics
from contextlib import closing
from pathlib import Path

from slpe.config import load_config
from slpe.disruption.index import count_citers, disruption
from slpe.manifest import RunManifest
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexDailyBudgetError, OpenAlexError

CUT, YEAR, HORIZONS, SEED = 2017, 2018, (3, 5), 20260101
MAX_OR_VALUES, PER_PAGE, MAX_CITER_PAGES = 100, 100, 30
INDICES = ("di1", "di5", "di1_nor", "di5_nor")


def short_id(value):
    return str(value).rsplit("/", 1)[-1]


def order(*parts):
    return hashlib.sha256("/".join(map(str, (SEED, *parts))).encode()).hexdigest()


def sample_connections(source, field, n):
    path = source / "linkpred" / str(field) / str(CUT) / "conexoes_emergentes.csv.gz"
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    chosen = sorted(rows, key=lambda r: order(field, r["a"], r["b"]))[:n]
    return chosen, len(rows)


def references_of(db, work):
    row = db.execute("SELECT metadata FROM works WHERE id=?", (work,)).fetchone()
    if row is None:
        return None
    record = json.loads(row[0])
    refs = record.get("references")
    declared = record["publication"].get("referenced_works_count")
    if refs is None:
        return None
    ids = sorted({short_id(r["cited_id"]) for r in refs})
    if not ids and declared:
        return None
    return ids


def citing_works(client, focal, last_year):
    """All citing works of any field and type, or None when the list is incomplete."""
    citers, cursor, expected = {}, "*", None
    for _ in range(MAX_CITER_PAGES):
        page = client.get("works", {
            "filter": f"cites:{focal},publication_year:{YEAR}-{last_year}",
            "select": "id,publication_year,referenced_works", "per_page": PER_PAGE, "cursor": cursor,
        })
        expected = page["meta"]["count"] if expected is None else expected
        for work in page["results"]:
            citers[short_id(work["id"])] = (
                work["publication_year"], [short_id(r) for r in work.get("referenced_works") or []])
        cursor = page["meta"].get("next_cursor")
        if not cursor or not page["results"]:
            return citers if len(citers) == expected else None
    return None


def count_reference_citers(client, references, last_year):
    """Distinct works citing any reference; only exact when one OR filter suffices."""
    if len(references) > MAX_OR_VALUES:
        return None
    page = client.get("works", {
        "filter": f"cites:{'|'.join(references)},publication_year:{YEAR}-{last_year}",
        "select": "id", "per_page": 1,
    })
    return page["meta"]["count"]


def measure(client, focal, references):
    record = {"work": focal, "n_references": None if references is None else len(references)}
    if references is None:
        return record | {"status": "references_unknown"}
    if not references:
        return record | {"status": "no_references"}
    citers = citing_works(client, focal, YEAR + max(HORIZONS))
    if citers is None:
        return record | {"status": "incomplete_citers"}
    # A citer whose reference list lacks the focal paper cannot be classified.
    if any(focal not in refs for _, refs in citers.values()):
        return record | {"status": "inconsistent_citer_references"}
    record["status"] = "measured"
    for horizon in HORIZONS:
        window = {w: refs for w, (year, refs) in citers.items() if year <= YEAR + horizon}
        counts = count_citers(focal, references, window)
        total = count_reference_citers(client, references, YEAR + horizon)
        n_k = None
        if total is not None:
            # The union includes the focal paper itself and the citers shared with it.
            n_k = total - 1 - counts["n_j1"]
            if n_k < 0:
                n_k = None
        values = disruption(counts, n_k)
        for key, value in {**counts, "n_k": n_k, **values}.items():
            record[f"{key}_h{horizon}"] = value
        if n_k is None:
            record["status"] = ("n_k_not_countable_over_100_references"
                                if len(references) > MAX_OR_VALUES else "n_k_inconsistent")
    return record


def write_table(path, rows, columns=None):
    columns = columns or list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("results/preliminary_fapesp_v1"))
    parser.add_argument("--database", type=Path,
                        default=Path("results/preliminary_bibliography/works-100k-v2.sqlite"),
                        help="Bibliography that supplied the publications (reference lists)")
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--connections-per-field", type=int, default=50)
    parser.add_argument("--run-usd", default="0.30")
    parser.add_argument("--request-limit", type=int, default=6000)
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    if not cfg.openalex.api_key:
        parser.error("OPENALEX_API_KEY is required for cursor pagination")
    openalex = dataclasses.replace(cfg.openalex, mailto=None, budget_policy={
        "free_only": True, "run_usd": args.run_usd, "request_limit": args.request_limit})
    output = args.source / "disrupcao"
    output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest("fapesp_disruption", config={
        "cut": CUT, "emergence_year": YEAR, "horizons_years": list(HORIZONS),
        "primary_horizon": cfg.temporal.disruption_horizon_years, "seed": SEED,
        "connections_per_field": args.connections_per_field, "run_usd_cap": args.run_usd,
        "window": "publication_year from emergence year through emergence year + horizon",
        "aggregation": "median over materializing publications",
    })
    publications, connections, stopped = {}, [], None
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db, \
            OpenAlexClient.from_config(openalex) as client:
        for field in (31, 26, 28):
            chosen, population = sample_connections(args.source, field, args.connections_per_field)
            manifest.stats.setdefault("emergent_population", {})[str(field)] = population
            for connection in chosen:
                works = connection["documents"].split(";")
                for work in works:
                    if work in publications:
                        continue
                    if stopped:
                        publications[work] = {"work": work, "field": field, "status": "not_requested"}
                        continue
                    try:
                        publications[work] = {"field": field} | measure(
                            client, work, references_of(db, work))
                    except (BudgetStop, OpenAlexDailyBudgetError) as exc:
                        stopped = str(exc)
                        publications[work] = {"work": work, "field": field, "status": "not_requested"}
                    except OpenAlexError as exc:
                        publications[work] = {"work": work, "field": field, "status": "request_failed"}
                        manifest.errors.append(f"{work}: {exc}")
                    if len(publications) % 20 == 0:
                        print(len(publications), "publications", client.stats.n_requests, "requests",
                              flush=True)
                connections.append({"field": field, "a": connection["a"], "b": connection["b"],
                                    "documents": works})
        manifest.stats["api"] = client.stats.as_dict()

    labels = []
    for item in connections:
        row = {"field": item["field"], "a": item["a"], "b": item["b"],
               "n_publications": len(item["documents"]), "publications": ";".join(item["documents"])}
        for horizon in HORIZONS:
            for index in INDICES:
                values = [publications[w].get(f"{index}_h{horizon}") for w in item["documents"]]
                observed = [v for v in values if v is not None]
                # A connection label requires every materializing publication.
                row[f"{index}_h{horizon}"] = (
                    statistics.median(observed) if len(observed) == len(values) else None)
                row[f"n_measured_{index}_h{horizon}"] = len(observed)
        labels.append(row)
    write_table(output / "publicacoes_focais.csv", list(publications.values()))
    write_table(output / "rotulos_conexoes.csv", labels)

    coverage = []
    for field in (31, 26, 28):
        pubs = [p for p in publications.values() if p["field"] == field]
        links = [r for r in labels if r["field"] == field]
        for horizon in HORIZONS:
            for index in INDICES:
                values = [p[f"{index}_h{horizon}"] for p in pubs
                          if p.get(f"{index}_h{horizon}") is not None]
                coverage.append({
                    "field": field, "horizon": horizon, "index": index,
                    "publications_sampled": len(pubs), "publications_measured": len(values),
                    "connections_sampled": len(links),
                    "connections_with_label": sum(r[f"{index}_h{horizon}"] is not None for r in links),
                    "median": statistics.median(values) if values else None,
                    "share_positive": sum(v > 0 for v in values) / len(values) if values else None,
                    "share_zero": sum(v == 0 for v in values) / len(values) if values else None,
                })
    write_table(output / "cobertura.csv", coverage)
    statuses = {}
    for p in publications.values():
        statuses[p["status"]] = statuses.get(p["status"], 0) + 1
    manifest.stats.update(publication_status=statuses, stopped=stopped)
    manifest.status = "interrupted" if stopped else "completed"
    manifest.hash_artifacts({p.name: p for p in output.glob("*.csv")})
    manifest.write(output / "manifest.json")
    print(statuses, "stopped:", stopped, manifest.stats["api"])


if __name__ == "__main__":
    main()
