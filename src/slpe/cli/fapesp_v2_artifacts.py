"""Inventory of version 2 files: what goes to Git, what is deposited apart, what stays local.

Nothing is uploaded. ``--package`` writes two zips so the author can archive them:
``deposito.zip`` (files too large for Git) and ``reprodutibilidade.zip`` (code, tests,
configuration, compact results, figures, report, inventory and traceability). Neither
holds databases, abstracts or credentials.
"""

from __future__ import annotations

import argparse
import csv
import json
import zipfile
from pathlib import Path

from slpe.cli.fapesp_v2_figures import ALL, CUTS, FIELDS
from slpe.cli.fapesp_v2_index import index_path
from slpe.cli.fapesp_v2_linkpred import cut_problems
from slpe.concepts import cleanup, extract, normalize_v2
from slpe.manifest import file_sha256
from slpe.verify_runs import run_problems

ROOT = Path("results/preliminary_fapesp_v2")
# Databases hold abstracts, which this project does not redistribute.
LOCAL_SUFFIXES = (".sqlite", ".sqlite-shm", ".sqlite-wal", ".lock", ".tmp", ".zip", ".log")
GIT_LIMIT = 5 * 1024 * 1024


def destination(path, size):
    if path.name.endswith(LOCAL_SUFFIXES):
        return "local"
    if path.name.endswith(".gz") or size > GIT_LIMIT:
        return "deposito"
    return "git"


def inventory(root):
    folder = root / "artefatos"
    rows = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or folder in path.parents:
            continue
        size = path.stat().st_size
        rows.append({"file": path.relative_to(root).as_posix(), "bytes": size,
                     "destination": destination(path, size), "sha256": file_sha256(path)})
    return rows


def traceability(root):
    """Hashes of every input and the verification state of every run used."""
    record = {"inputs": {}, "normalization_code": {}, "indices": {}, "runs": {}}
    for path in [root / "corpus" / "corpus.sqlite", *sorted((root / "conceitos").glob("*.sqlite")),
                 root / "disrupcao" / "citacoes.sqlite"]:
        record["inputs"][path.relative_to(root).as_posix()] = file_sha256(path)
    for module in (extract, normalize_v2, cleanup):
        record["normalization_code"][Path(module.__file__).name] = file_sha256(module.__file__)
    for configuration in ALL:
        for field in FIELDS:
            record["indices"][f"{configuration}/{field}"] = file_sha256(
                index_path(root, configuration, field))
            for cut in CUTS:
                record["runs"][f"linkpred/{configuration}/{field}/{cut}"] = cut_problems(
                    root, configuration, field, cut)
    manifests = {"sensibilidade/subconjuntos": root / "sensibilidade" / "subconjuntos.manifest.json",
                 "sensibilidade/amostra_independente":
                     root / "sensibilidade" / "amostra_independente.manifest.json"}
    manifests |= {p.parent.relative_to(root).as_posix(): p
                  for p in [*root.glob("disrupcao/manifest.json"), *root.glob("disrupcao/*/manifest.json"),
                            *root.glob("consolidado/**/manifest.json")]}
    for name, path in sorted(manifests.items()):
        record["runs"][name] = run_problems(path)
    return record


def reproducibility_files(root):
    """Explicit list: nothing is taken just because it is in the working folder."""
    patterns = ("src/slpe/**/*.py", "tests/*.py", "config/*.yaml", "docs/normalizacao-conceitos-v2.md",
                "pyproject.toml", "requirements*.txt", ".env.example")
    code = sorted({p for pattern in patterns for p in Path(".").glob(pattern) if p.is_file()})
    results = [root / row["file"] for row in inventory(root) if row["destination"] == "git"]
    return [(p, p.as_posix()) for p in code] + [
        (p, f"resultados/{p.relative_to(root).as_posix()}") for p in results]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--package", action="store_true")
    args = parser.parse_args(argv)
    folder = args.root / "artefatos"
    folder.mkdir(exist_ok=True)
    record = traceability(args.root)
    (folder / "rastreabilidade.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    problems = {name: found for name, found in record["runs"].items() if found}
    print("runs verified:", len(record["runs"]) - len(problems), "of", len(record["runs"]), problems)
    rows = inventory(args.root)
    with (folder / "inventario.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    totals = {}
    for row in rows:
        count, size = totals.get(row["destination"], (0, 0))
        totals[row["destination"]] = count + 1, size + row["bytes"]
    for name, (count, size) in sorted(totals.items()):
        print(f"{name}: {count} files, {size / 1e6:.1f} MB")
    if args.package:
        with zipfile.ZipFile(folder / "deposito.zip", "w", zipfile.ZIP_STORED) as archive:
            for row in rows:
                if row["destination"] == "deposito":
                    archive.write(args.root / row["file"], row["file"])
            archive.write(folder / "inventario.csv", "inventario.csv")
        with zipfile.ZipFile(folder / "reprodutibilidade.zip", "w",
                             zipfile.ZIP_DEFLATED) as archive:
            for path, name in reproducibility_files(args.root):
                archive.write(path, name)
            for name in ("inventario.csv", "rastreabilidade.json"):
                archive.write(folder / name, name)


if __name__ == "__main__":
    main()
