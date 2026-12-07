"""Retrospective link prediction from local OpenAlex sample or bibliography databases."""

import argparse
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from slpe.cli.run_linkpred import evaluate_cut, validated_options
from slpe.concepts.history import ConceptHistory
from slpe.config import load_config
from slpe.linkpred.methods import METHODS
from slpe.manifest import RunManifest, stable_sha256


def priority(seed, field, year, work):
    return hashlib.sha256(f"{seed}/{field}/{year}/{work}".encode()).hexdigest()


def eligible(record, field, year):
    pub = record["publication"]
    try:
        dated = date.fromisoformat(pub.get("publication_date") or "").year == year
    except ValueError:
        dated = False
    return (dated and pub["publication_year"] == year and pub["primary_field_id"] == field
            and pub["type"] == "article" and pub["language"] == "en"
            and bool((pub.get("title") or "").strip())
            and len((pub.get("abstract") or "").split()) >= 20
            and not any(pub.get(k) for k in ("abstract_collisions", "abstract_invalid_positions",
                                             "abstract_truncated"))
            and not record.get("abstract_index_malformed"))


def draw(db, field, year, limit, seed):
    db.create_function("draw_order", 1, lambda wid: priority(seed, field, year, wid))
    rows = db.execute("SELECT metadata FROM works WHERE field=? AND year=? AND semantic=1 "
                      "ORDER BY draw_order(id),id", (field, year))
    count = 0
    for (metadata,) in rows:
        record = json.loads(metadata)
        if eligible(record, field, year):
            yield record
            count += 1
            if count == limit:
                break


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("results/field-study-2013-2022-v2/api-samples.sqlite"))
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--output", type=Path, default=Path("results/preliminary_experiments"))
    parser.add_argument("--scale", choices=["development", "main", "full"], default="development")
    parser.add_argument("--per-year", type=int)
    parser.add_argument("--field", type=int, choices=[31, 26, 28], action="append")
    args = parser.parse_args(argv)
    if args.per_year is not None and args.per_year < 1:
        parser.error("--per-year must be positive")
    limit = args.per_year or {"development": 1000, "main": 10000, "full": None}[args.scale]
    cfg = load_config(args.config, env={})
    cfg.raw["link_prediction"] = dict(cfg.raw.get("link_prediction", {}), methods=[*METHODS, "random"],
                                      ks=[10, 50, 100, 500, 1000], seeds=[41, 42, 43])
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for field in args.field or [31, 26, 28]:
            options = validated_options(cfg, SimpleNamespace(field=field))
            base = args.output / f"{args.scale}-{limit or 'all'}" / str(field)
            base.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            docs = base / "publications.csv"
            with docs.with_suffix(".tmp").open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(["id", "year", "doi", "date", "title"])
                for year in range(2013, 2023):
                    count = 0
                    for record in draw(db, field, year, limit, cfg.seed):
                        pub = record["publication"]
                        writer.writerow([pub["work_id"], year, pub["doi"], pub["publication_date"], pub["title"]])
                        digest.update(stable_sha256(pub).encode())
                        count += 1
                    if not count:
                        raise ValueError(f"Empty semantic stratum {field}/{year}")
            docs.with_suffix(".tmp").replace(docs)
            source = digest.hexdigest()
            manifest = RunManifest("preliminary_experiments", config=options)
            manifest.identifiers["bibliography"] = source
            signature = ConceptHistory.identity(source, **options["concepts"])
            with closing(ConceptHistory(base / f"{signature}.sqlite", source, **options["concepts"])) as history:
                for year in range(2013, 2023):
                    history.update(draw(db, field, year, limit, cfg.seed), batch_size=50)
                    print(field, year, history.counts(year, year), flush=True)
                manifest.stats["cuts"] = []
                observations = []
                for cut in cfg.temporal.cuts:
                    rows, diag = evaluate_cut(cfg, options, cut, history, manifest, [], base, observations)
                    path = base / f"{cut.name}.metrics.csv"
                    if rows:
                        with path.open("w", newline="", encoding="utf-8") as stream:
                            writer = csv.DictWriter(stream, fieldnames=rows[0])
                            writer.writeheader()
                            writer.writerows(rows)
                    manifest.stats["cuts"].append(diag)
                    print(field, cut.name, diag["universe"], diag["universe_positives"], flush=True)
                manifest.write(base / "manifest.json")


if __name__ == "__main__":
    main()
