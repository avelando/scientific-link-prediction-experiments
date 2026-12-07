"""Concept indexes for the local probability sample (OpenAlex ``sample``+``seed``).

Used as a sensitivity corpus; reads the characterization sample read-only.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

from slpe.cli.preliminary_experiments import draw
from slpe.concepts.history import ConceptHistory
from slpe.config import load_config
from slpe.linkpred.planning import concepts_options
from slpe.manifest import RunManifest, stable_sha256


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path,
                        default=Path("results/field-study-2013-2022-v2/api-samples.sqlite"))
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--output", type=Path,
                        default=Path("results/preliminary_fapesp_v1/amostra_aleatoria/indices"))
    args = parser.parse_args(argv)
    cfg = load_config(args.config, env={})
    options = concepts_options(cfg.raw.get("concepts"), {})
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for field in (31, 26, 28):
            folder = args.output / str(field)
            folder.mkdir(parents=True, exist_ok=True)
            if (folder / "manifest.json").exists():
                continue
            digest, counts = hashlib.sha256(), {}
            for year in range(2013, 2023):
                records = list(draw(db, field, year, None, cfg.seed))
                counts[year] = len(records)
                for record in records:
                    digest.update(stable_sha256(record["publication"]).encode())
            source = digest.hexdigest()
            signature = ConceptHistory.identity(source, **options)
            with closing(ConceptHistory(folder / f"{signature}.sqlite", source, **options)) as history:
                for year in range(2013, 2023):
                    history.update(draw(db, field, year, None, cfg.seed), batch_size=50)
                    print(field, year, counts[year], flush=True)
            manifest = RunManifest("fapesp_sample_index", config={"field": field, "concepts": options,
                                                                  "database": args.database.name})
            manifest.identifiers["bibliography"] = source
            manifest.stats["documents_by_year"] = counts
            manifest.write(folder / "manifest.json")


if __name__ == "__main__":
    main()
