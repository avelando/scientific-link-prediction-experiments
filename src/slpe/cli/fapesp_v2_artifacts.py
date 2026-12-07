"""Inventory of version 2 files: what goes to Git, what is deposited apart, what stays local.

Nothing is uploaded. ``--package`` copies the deposit set into one zip so it can be
archived by the author (for example in an institutional repository).
"""

from __future__ import annotations

import argparse
import csv
import zipfile
from pathlib import Path

from slpe.manifest import file_sha256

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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--package", action="store_true")
    args = parser.parse_args(argv)
    folder = args.root / "artefatos"
    folder.mkdir(exist_ok=True)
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


if __name__ == "__main__":
    main()
