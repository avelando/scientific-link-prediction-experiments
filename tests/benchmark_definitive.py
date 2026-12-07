"""Exercise the definitive store offline with a deterministic synthetic payload."""

import argparse
import json
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from slpe.collection.acquire import Acquisition
from slpe.collection.definitive_output import verify_store
from slpe.collection.definitive_store import DefinitiveBibliography


def benchmark(path, total):
    if path.exists():
        raise ValueError("Use a fresh SQLite file")
    plan = Acquisition((31,), 2021, 2021, "exhaustive", ("article",), definitive_metadata=True)
    proof = SimpleNamespace(
        acquisition_identity="synthetic-benchmark", extensions=(), approval={"synthetic": True}
    )
    metadata = {
        "publication_year": 2021,
        "publication_date": "2021-03-01",
        "type": "article",
        "language": "en",
        "primary_topic": {"field": {"id": "https://openalex.org/fields/31"}},
        "topics": [],
        "abstract_inverted_index": {f"word{n}": [n] for n in range(48)},
        "referenced_works": [f"https://openalex.org/W{n}" for n in range(3_000_000, 3_000_008)],
        "referenced_works_count": 8,
        "cited_by_count": 12,
        "locations": [
            {"is_oa": True, "pdf_url": "https://example.org/fixture.pdf", "license": "cc-by"}
        ],
        "locations_count": 1,
    }
    start = time.perf_counter()
    with closing(DefinitiveBibliography(path, plan)) as store:
        store.bind(proof)
        cursor = "*"
        pages = 0
        for offset in range(0, total, 100):
            limit = min(total, offset + 100)
            rows = [
                {
                    **metadata,
                    "id": f"https://openalex.org/W{n + 1}",
                    "title": f"Synthetic paper {n + 1}",
                }
                for n in range(offset, limit)
            ]
            pages += 1
            next_cursor = str(pages) if limit < total else None
            payload = {"results": rows, "meta": {"count": total, "next_cursor": next_cursor}}
            store.commit_page(plan, 31, 2021, cursor, None, payload)
            cursor = next_cursor
        seconds = time.perf_counter() - start
        report = store.progress(plan)
        check_start = time.perf_counter()
        verified = verify_store(store)
        validation_seconds = time.perf_counter() - check_start
    return {
        "synthetic_records": total,
        "pages": pages,
        "stored": report["valid"],
        "reconciliation": report["strata"][0]["reconciliation"],
        "seconds_to_ingest": round(seconds, 2),
        "records_per_second": round(total / seconds, 1),
        "sqlite_bytes": path.stat().st_size,
        "seconds_to_verify": round(validation_seconds, 2),
        "verification": verified,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--records", type=int, default=150_000)
    args = parser.parse_args()
    if args.records <= 0:
        parser.error("--records must be positive")
    print(json.dumps(benchmark(args.database, args.records)))
