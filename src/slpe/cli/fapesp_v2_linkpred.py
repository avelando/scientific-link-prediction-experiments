"""Exhaustive link prediction for the version 2 corpus and its sensitivity checks.

``main``         full exports for the corrected normalization
``original``     the same for the original normalization
``ablation``     the same for one ablation configuration, in its own folder (optional)
``sensitivity``  random document subsets (several seeds), metrics only
``independent``  metrics on a separately drawn local random sample
"""

from __future__ import annotations

import argparse
import csv
import json
import tempfile
from contextlib import closing
from pathlib import Path

from slpe.cli import fapesp_linkpred as exact_run
from slpe.cli.fapesp_v2_corpus import require_definitive
from slpe.cli.fapesp_v2_index import ABLATIONS, index_path, raw_documents, terms_of, write_index
from slpe.cli.preliminary_experiments import priority
from slpe.linkpred.exact import ExactScorer
from slpe.manifest import RunManifest

ROOT = Path("results/preliminary_fapesp_v2")
FIELDS = (31, 26, 28)
FRACTIONS, SEEDS = (0.25, 0.5), (11, 12, 13)


def keep(seed, field, year, work, fraction):
    """Seeded, order-independent inclusion with probability close to ``fraction``."""
    return int(priority(seed, field, year, work)[:13], 16) < fraction * 16**13


def metrics_for(index, cut):
    import sqlite3

    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        data = exact_run.load_cut(db, cut)
        documents = db.execute("SELECT count(*) FROM documents WHERE year BETWEEN ? AND ?",
                               (data["feature_start"], cut)).fetchone()[0]
        emergence = db.execute("SELECT count(*) FROM documents WHERE year=?", (cut + 1,)).fetchone()[0]
    scorer = ExactScorer(exact_run.adjacency_matrix(data), data["rows"],
                         [data["window_counts"][t] for t in data["nodes"]],
                         data["blocked"], data["positives"])
    result = scorer.evaluate(exact_run.KS, negative_draw=0, export_top=1)
    shared = {"documents_window": documents, "documents_emergence": emergence,
              "nodes": len(data["nodes"]), "edges": len(data["weights"]),
              "eligible_concepts": len(data["eligible"])}
    return [row | shared for row in result["metrics"]]


def append(path, rows):
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0])
        if new:
            writer.writeheader()
        writer.writerows(rows)


def completed(path):
    if not path.exists():
        return set()
    with path.open(encoding="utf-8", newline="") as stream:
        return {(int(r["field"]), int(r["cut"]), r["fraction"], r["seed"]) for r in csv.DictReader(stream)}


def subset_run(raw, field, cuts, fraction, seed, label, path, done):
    pending = [c for c in cuts if (field, c, str(fraction), str(seed)) not in done]
    if not pending:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        index = Path(folder) / "indice.sqlite"
        write_index(index, (
            (work, year, terms_of("corrigida", phrases, acronyms, inside))
            for work, year, phrases, acronyms, inside in raw_documents(raw, field)
            if fraction >= 1 or keep(seed, field, year, work, fraction)))
        for cut in pending:
            rows = metrics_for(index, cut)
            append(path, [{"design": label, "field": field, "cut": cut, "fraction": fraction,
                           "seed": seed, **row} for row in rows])
            print(label, field, cut, fraction, seed, rows[0]["positives"], flush=True)


def destination(root, step, configuration=None):
    """Each configuration writes below its own folder, so none overwrites another."""
    if step == "main":
        return "corrigida", root
    if step == "original":
        return "original", root / "comparacao_original"
    return configuration, root / "ablacao" / configuration


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["main", "original", "ablation", "sensitivity", "independent"])
    parser.add_argument("--configuration", choices=ABLATIONS)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--raw", type=Path, default=ROOT / "conceitos" / "principal-bruto.sqlite")
    parser.add_argument("--independent-raw", type=Path,
                        default=ROOT / "conceitos" / "independente-bruto.sqlite")
    parser.add_argument("--field", type=int, action="append")
    parser.add_argument("--cut", type=int, action="append", choices=exact_run.CUTS)
    args = parser.parse_args(argv)
    fields, cuts = args.field or FIELDS, args.cut or exact_run.CUTS
    require_definitive(args.root, args.raw)

    if args.step in ("main", "original", "ablation"):
        if (args.step == "ablation") != bool(args.configuration):
            parser.error("--configuration is required by, and only by, the ablation step")
        configuration, output = destination(args.root, args.step, args.configuration)
        for field in fields:
            for cut in cuts:
                if (output / "linkpred" / str(field) / str(cut) / "manifest.json").exists():
                    print(field, cut, "already completed", flush=True)
                    continue
                source = index_path(args.root, configuration, field).parent.parent
                exact_run.run(source, output, field, cut)
        return

    folder = args.root / "sensibilidade"
    folder.mkdir(parents=True, exist_ok=True)
    if args.step == "sensitivity":
        path, raw = folder / "subconjuntos.csv", args.raw
        runs = [(fraction, seed, "subset") for fraction in FRACTIONS for seed in SEEDS]
    else:
        path, raw = folder / "amostra_independente.csv", args.independent_raw
        runs = [(1.0, 0, "independent_draw")]
    done = completed(path)
    for fraction, seed, label in runs:
        for field in fields:
            subset_run(raw, field, cuts, fraction, seed, label, path, done)
    manifest = RunManifest(f"fapesp_v2_{args.step}", config={
        "runs": [list(r) for r in runs], "fields": list(fields), "cuts": list(cuts),
        "min_concept_docs": exact_run.MIN_DOCS, "normalization": "corrigida"})
    manifest.status = "completed"
    manifest.hash_artifacts({path.name: path})
    manifest.write(folder / f"{path.stem}.manifest.json")
    print(json.dumps({"done": str(path)}), flush=True)


if __name__ == "__main__":
    main()
