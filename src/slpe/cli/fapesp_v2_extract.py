"""Run YAKE once per publication and keep what both normalizations need.

Stores the raw phrases (original surface form), the acronyms the document itself
defines and the single words that only occur inside a longer extracted phrase.
Resumable: publications already stored are skipped.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from multiprocessing import Pool
from pathlib import Path

from slpe.cli.preliminary_experiments import eligible
from slpe.concepts import extract, normalize_v2

TOP_K, NGRAM = 10, 3


def analyse(item):
    work_id, field, year, title, abstract = item
    text = " . ".join(t for t in (title, abstract) if t)
    phrases = extract.extract_yake(text, top_k=TOP_K, ngram=NGRAM, lang="en", dedup_limit=0.9)
    return (work_id, field, year, json.dumps(phrases, ensure_ascii=False),
            json.dumps(normalize_v2.acronym_definitions(text), ensure_ascii=False),
            json.dumps(normalize_v2.only_inside_longer(text, phrases), ensure_ascii=False))


def publications(source, field, years, done):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for year in years:
            for work_id, metadata in db.execute(
                "SELECT id,metadata FROM works WHERE field=? AND year=? ORDER BY id", (field, year)
            ):
                if work_id in done:
                    continue
                record = json.loads(metadata)
                if eligible(record, field, year):
                    pub = record["publication"]
                    yield work_id, field, year, pub["title"], pub["abstract"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--field", type=int, action="append", required=True)
    parser.add_argument("--years", type=int, nargs=2, default=[2013, 2022])
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.output)) as out:
        out.execute("CREATE TABLE IF NOT EXISTS raw (id TEXT PRIMARY KEY, field INTEGER, "
                    "year INTEGER, phrases TEXT, acronyms TEXT, inside TEXT)")
        done = {row[0] for row in out.execute("SELECT id FROM raw")}
        years = range(args.years[0], args.years[1] + 1)
        with Pool(args.workers) as pool:
            for field in args.field:
                count = 0
                items = publications(args.source, field, years, done)
                for row in pool.imap_unordered(analyse, items, chunksize=20):
                    out.execute("INSERT INTO raw VALUES (?,?,?,?,?,?)", row)
                    count += 1
                    if count % 2000 == 0:
                        out.commit()
                        print(field, count, flush=True)
                out.commit()
                print(field, "done", count, flush=True)


if __name__ == "__main__":
    main()
