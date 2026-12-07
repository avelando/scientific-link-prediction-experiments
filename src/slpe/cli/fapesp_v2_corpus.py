"""Seeded random acquisition per field and publication year, selection and audit.

``collect`` draws one OpenAlex ``sample`` per field-year cell (resumable, free tier).
``select`` keeps a fixed number of eligible publications per cell, chosen by a seeded
hash, so the choice never depends on date, citations or retrieval order.
``audit`` describes the selected corpus next to the exploratory one it replaces.

OpenAlex documents ``seed`` only as making a sample reproducible; uniformity of the
service's sampler is assumed, not verified, and the index changes over time.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import hashlib
import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from slpe.characterization.api_sample import PER_PAGE, ApiSamples
from slpe.cli.preliminary_experiments import eligible, priority
from slpe.config import load_config
from slpe.manifest import RunManifest, file_sha256, stable_sha256
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexError
from slpe.sqlite_publish import publish_database, temporary_database

FIELDS = (31, 26, 28)
YEARS = tuple(range(2013, 2023))
SEED, TARGET, DRAW, MAX_ROUNDS = 20261207, 3400, 3800, 3
OUTPUT = Path("results/preliminary_fapesp_v2/corpus")
STUDY = SimpleNamespace(types=("article",), require_references=False, min_tokens=20,
                        languages=("en",))


def cell_filter(field, year):
    return ",".join((
        f"primary_topic.field.id:{field}", f"publication_year:{year}",
        f"from_publication_date:{year}-01-01", f"to_publication_date:{year}-12-31",
        "type:article", "language:en", "has_abstract:true",
    ))


def make_cell(field, year, frame, size, round_number):
    planned = min(size, frame)
    return {
        "field": field, "year": year, "state": "ready", "planned": planned,
        "aggregate_population": frame, "pages_estimate": math.ceil(planned / PER_PAGE),
        "seed": int(stable_sha256([SEED, field, year, round_number])[:7], 16),
        "filter": cell_filter(field, year),
    }


def database(output, round_number):
    return output / f"amostra-r{round_number}.sqlite"


def eligible_ids(output, field, year):
    """Eligible ids across rounds; a work or DOI drawn twice counts once."""
    found, dois = {}, set()
    for round_number in range(1, MAX_ROUNDS + 1):
        path = database(output, round_number)
        if not path.exists():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for work_id, doi, metadata in db.execute(
                "SELECT id,doi,metadata FROM works WHERE field=? AND year=? ORDER BY id", (field, year)
            ):
                if work_id in found or (doi and doi in dois):
                    continue
                if eligible(json.loads(metadata), field, year):
                    found[work_id] = round_number
                    if doi:
                        dois.add(doi)
    return found


def collect(args):
    cfg = load_config(args.config)
    openalex = dataclasses.replace(cfg.openalex, mailto=None, cache_enabled=False, budget_policy={
        "free_only": True, "run_usd": args.run_usd})
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest("fapesp_v2_collect", config={
        "fields": args.field, "years": list(YEARS), "target": TARGET, "draw": DRAW, "seed": SEED,
        "filter_example": cell_filter(args.field[0], YEARS[0]), "run_usd_cap": args.run_usd})
    frames_path = args.output / "quadros.json"
    frames = json.loads(frames_path.read_text(encoding="utf-8")) if frames_path.exists() else {}
    stopped = None
    with OpenAlexClient.from_config(openalex) as client:
        try:
            for field in args.field:
                for year in YEARS:
                    key = f"{field}/{year}"
                    if key not in frames:
                        frames[key] = client.count("works", cell_filter(field, year))
                        frames_path.write_text(json.dumps(frames, indent=1), encoding="utf-8")
                    for round_number in range(1, MAX_ROUNDS + 1):
                        have = len(eligible_ids(args.output, field, year))
                        if round_number > 1 and have >= TARGET:
                            break
                        size = DRAW if round_number == 1 else max(PER_PAGE, 2 * (TARGET - have))
                        # A registered cell keeps its definition, so a resume cannot redraw it.
                        store = ApiSamples(database(args.output, round_number))
                        try:
                            row = store.db.execute(
                                "SELECT definition FROM sample_cells WHERE field=? AND year=?",
                                (field, year)).fetchone()
                            cell = (json.loads(row[0]) | {"field": field} if row else
                                    make_cell(field, year, frames[key], size, round_number))
                            store.fetch(client, [cell], STUDY)
                        finally:
                            store.close()
                        print(key, "round", round_number, "eligible",
                              len(eligible_ids(args.output, field, year)), "frame", frames[key],
                              "requests", client.stats.n_requests, flush=True)
        except (BudgetStop, OpenAlexError) as exc:
            stopped = str(exc)
        manifest.stats["api"] = client.stats.as_dict()
    manifest.stats.update(frames=frames, stopped=stopped)
    manifest.status = "interrupted" if stopped else "completed"
    manifest.write(args.output / f"coleta-{manifest.run_id}.manifest.json")
    print("stopped:", stopped, manifest.stats["api"], flush=True)
    return 1 if stopped else 0


def choose(found, field, year, size=TARGET, seed=SEED):
    """Smallest seeded hashes: a uniform subset that is independent of retrieval order."""
    return sorted(found, key=lambda work: priority(seed, field, year, work))[:size]


def select(args):
    frames = json.loads((args.output / "quadros.json").read_text(encoding="utf-8"))
    target = args.output / "corpus.sqlite"
    temporary = temporary_database(target)
    cells, rows = [], []
    with closing(sqlite3.connect(temporary)) as out:
        out.executescript("""
            CREATE TABLE works (id TEXT PRIMARY KEY, field INTEGER, year INTEGER,
                                semantic INTEGER, metadata TEXT);
            CREATE INDEX works_scope ON works(field,year,id);
        """)
        for field in args.field:
            for year in YEARS:
                found = eligible_ids(args.output, field, year)
                chosen = choose(found, field, year)
                received = duplicates = 0
                reasons = Counter()
                for round_number in sorted(set(found.values())):
                    with closing(sqlite3.connect(database(args.output, round_number))) as db:
                        for n, raw in db.execute(
                            "SELECT received,reasons FROM sample_pages WHERE field=? AND year=?",
                            (str(field), year)):
                            received += n
                            reasons.update(json.loads(raw))
                        wanted = [w for w in chosen if found[w] == round_number]
                        for start in range(0, len(wanted), 500):
                            block = wanted[start:start + 500]
                            marks = ",".join("?" * len(block))
                            for work_id, metadata in db.execute(
                                f"SELECT id,metadata FROM works WHERE id IN ({marks})", block):
                                out.execute("INSERT INTO works VALUES (?,?,?,1,?)",
                                            (work_id, field, year, metadata))
                                record = json.loads(metadata)
                                rows.append(describe(record, field, year, found[work_id]))
                duplicates = sum(n for key, n in reasons.items() if key.startswith("duplicate"))
                frame = frames[f"{field}/{year}"]
                eligible_rate = len(found) / received if received else None
                cells.append({
                    "field": field, "year": year, "frame_records": frame, "records_drawn": received,
                    "duplicates_discarded": duplicates, "eligible_drawn": len(found),
                    "eligible_rate": eligible_rate, "selected": len(chosen),
                    "deficit": TARGET - len(chosen), "rounds": len(set(found.values())),
                    # Equal for every eligible record of the cell if the service samples uniformly.
                    "inclusion_probability_estimate": (
                        len(chosen) / (frame * eligible_rate) if eligible_rate else None),
                })
                out.commit()
                print(field, year, len(chosen), flush=True)
    publish_database(temporary, target)
    write_table(args.output / "celulas.csv", cells)
    rows.sort(key=lambda r: (r["field"], r["year"], r["id"]))
    write_table(args.output / "publicacoes.csv", rows)
    manifest = RunManifest("fapesp_v2_select", config={"target": TARGET, "seed": SEED})
    corpus_hash = file_sha256(target)
    status = strata_status(cells, args.field)
    (args.output / "estratos.json").write_text(
        json.dumps({**status, "corpus_sha256": corpus_hash}, indent=1), encoding="utf-8")
    manifest.status = "completed" if status["definitive"] else "incomplete"
    manifest.stats.update(publications=len(rows), **status)
    manifest.identifiers["corpus_sha256"] = corpus_hash
    manifest.hash_artifacts({name: args.output / name for name in ("celulas.csv", "publicacoes.csv")})
    manifest.write(args.output / "selecao.manifest.json")
    return 0


def strata_status(cells, fields):
    """A corpus is definitive only with all 30 field-year strata at the target."""
    expected = {(f, y) for f in FIELDS for y in YEARS}
    found = {(c["field"], c["year"]) for c in cells}
    deficits = [{"field": c["field"], "year": c["year"], "deficit": c["deficit"]}
                for c in cells if c["deficit"] > 0]
    missing = sorted(expected - found)
    return {"definitive": not deficits and not missing and set(fields) == set(FIELDS),
            "strata_expected": len(expected), "strata_found": len(found),
            "missing_strata": missing, "deficits": deficits, "target": TARGET}


def require_definitive(root, raw=None):
    """Refuse to treat an incomplete corpus or extraction as a definitive configuration."""
    path = root / "corpus" / "estratos.json"
    if not path.exists() or not json.loads(path.read_text(encoding="utf-8"))["definitive"]:
        raise SystemExit(f"Corpus is not definitive (see {path}); run select, or complete collection")
    if raw is not None:
        with closing(sqlite3.connect(raw.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            counts = {(f, y): n for f, y, n in
                      db.execute("SELECT field,year,count(*) FROM raw GROUP BY field,year")}
        short = [(f, y) for f in FIELDS for y in YEARS if counts.get((f, y)) != TARGET]
        if short:
            raise SystemExit(f"Concept extraction is incomplete for strata {short}")


def describe(record, field, year, round_number):
    pub = record["publication"]
    location = record.get("primary_location") or {}
    source = location.get("source") or {}
    return {
        "id": pub["work_id"], "field": field, "year": year, "round": round_number,
        "doi": pub.get("doi"), "publication_date": pub.get("publication_date"),
        "source_id": str(source.get("id") or "").rsplit("/", 1)[-1],
        "source_type": source.get("type"),
        "abstract_tokens": pub.get("abstract_tokens"),
        "references_declared": pub.get("referenced_works_count"),
        "references_ids": len(record.get("references") or []),
        "primary_subfield": ((record.get("primary_topic") or {}).get("subfield") or {}).get("display_name"),
    }


def write_table(path, rows):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def date_summary(dates):
    parsed = [date.fromisoformat(d) for d in dates]
    n = len(parsed)
    return {
        "publications": n,
        "share_january_first": sum(d.month == 1 and d.day == 1 for d in parsed) / n,
        "share_first_day_of_month": sum(d.day == 1 for d in parsed) / n,
        "share_january": sum(d.month == 1 for d in parsed) / n,
        "distinct_days": len({(d.month, d.day) for d in parsed}),
    }


def audit_rows(publications, label):
    """``publications`` are dicts shaped like :func:`describe`."""
    groups = {}
    for row in publications:
        groups.setdefault((row["field"], row["year"]), []).append(row)
    summary, months, themes = [], [], []
    for (field, year), rows in sorted(groups.items()):
        n = len(rows)
        sources = Counter(r["source_id"] for r in rows if r["source_id"])
        total = sum(sources.values())
        dois = Counter(r["doi"] for r in rows if r["doi"])
        declared = [r for r in rows if r["references_declared"] is not None]
        summary.append({
            "corpus": label, "field": field, "year": year,
            **date_summary([r["publication_date"] for r in rows]),
            "share_with_source": total / n, "distinct_sources": len(sources),
            "largest_source_share": max(sources.values()) / total if total else None,
            "source_hhi": sum((c / total) ** 2 for c in sources.values()) if total else None,
            "share_with_doi": sum(dois.values()) / n,
            "duplicate_dois": sum(c - 1 for c in dois.values()),
            "share_with_references": sum(r["references_ids"] > 0 for r in rows) / n,
            "share_reference_count_mismatch": (
                sum(r["references_declared"] != r["references_ids"] for r in declared) / len(declared)
                if declared else None),
            "median_references": sorted(r["references_ids"] for r in rows)[n // 2],
            "median_abstract_tokens": sorted(r["abstract_tokens"] for r in rows)[n // 2],
        })
        counted = Counter(date.fromisoformat(r["publication_date"]).month for r in rows)
        months += [{"corpus": label, "field": field, "year": year, "month": m,
                    "publications": counted[m]} for m in range(1, 13)]
        themes += [{"corpus": label, "field": field, "year": year, "subfield": name,
                    "share": count / n}
                   for name, count in sorted(Counter(r["primary_subfield"] for r in rows).items(),
                                             key=lambda kv: (-kv[1], str(kv[0])))]
    return summary, months, themes


def exploratory_publications(path, fields):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for field in fields:
            for year in YEARS:
                for (metadata,) in db.execute(
                    "SELECT metadata FROM works WHERE field=? AND year=? AND semantic=1", (field, year)):
                    record = json.loads(metadata)
                    if eligible(record, field, year):
                        yield describe(record, field, year, 0)


def audit(args):
    with (args.output / "publicacoes.csv").open(encoding="utf-8", newline="") as stream:
        current = list(csv.DictReader(stream))
    for row in current:
        row["field"], row["year"] = int(row["field"]), int(row["year"])
        row["abstract_tokens"] = int(row["abstract_tokens"])
        row["references_ids"] = int(row["references_ids"])
        row["references_declared"] = (int(row["references_declared"])
                                      if row["references_declared"] else None)
    results = [audit_rows(current, "aleatorio_v2")]
    if args.exploratory.exists():
        results.append(audit_rows(list(exploratory_publications(args.exploratory, args.field)),
                                  "exploratorio_v1"))
    folder = args.output.parent / "auditoria"
    folder.mkdir(exist_ok=True)
    for index, name in enumerate(("celulas", "meses", "subareas")):
        write_table(folder / f"corpus_{name}.csv", [row for r in results for row in r[index]])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["collect", "select", "audit"])
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--exploratory", type=Path,
                        default=Path("results/preliminary_bibliography/works-100k-v2.sqlite"))
    parser.add_argument("--field", type=int, action="append")
    parser.add_argument("--run-usd", default="0.30")
    args = parser.parse_args(argv)
    args.field = args.field or list(FIELDS)
    return {"collect": collect, "select": select, "audit": audit}[args.step](args)


if __name__ == "__main__":
    raise SystemExit(main())
