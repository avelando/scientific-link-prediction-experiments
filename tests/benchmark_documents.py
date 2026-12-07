"""Measure offline metadata inventory separately from transfer or extraction."""

import argparse
import json
import time
from contextlib import closing
from pathlib import Path

from test_documents_definitive import Source, fixture_config, record

from slpe.pdf.document_store import Documents


class MetadataFixture(Source):
    def __init__(self, n):
        super().__init__([])
        self.n = n

    def rows(self, field, year, after, size):
        start = int(after[1:]) + 1 if after else 1
        for i in range(start, min(start + size, self.n + 1)):
            work = f"W{i:09d}"
            obj = record(work=work, locations=[])
            yield work, i % 2, obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rows", type=int, default=100000)
    args = parser.parse_args()
    args.directory.mkdir(parents=False, exist_ok=False)
    cfg = fixture_config(args.directory.resolve())
    source = MetadataFixture(args.rows)
    start = time.perf_counter()
    with closing(Documents(cfg)) as store:
        store.bind(source)
        result = store.enqueue(source, source.stratum_proofs())
        seconds = time.perf_counter() - start
        saved = store.db.execute("SELECT count(*) FROM documents").fetchone()[0]
        integrity = store.db.execute("PRAGMA quick_check").fetchone()[0]
        result.update(
            seconds=round(seconds, 2), persisted_publications=saved, sqlite_integrity=integrity
        )
    result["sqlite_bytes"] = cfg.paths["database"].stat().st_size
    print(json.dumps(result))


if __name__ == "__main__":
    main()
