"""Explore document availability using frozen field/year samples and existing source policies."""
import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from tqdm import tqdm

from slpe.cli.preliminary_experiments import priority
from slpe.collection.acquire import corpus_lock
from slpe.pdf.document_outputs import summary
from slpe.pdf.document_pipeline import operate
from slpe.pdf.document_scope import load_document_config
from slpe.pdf.document_store import Documents
from slpe.pdf.document_transfer import make_client

FIELD_NAMES = {31: "Physics", 26: "Math", 28: "Neuro"}


class SampleSource:
    """All rows and proofs refer to the same SQLite read transaction."""

    def __init__(self, db, limit, seed):
        self.db = db
        self.proofs = {}
        self.denominators = {}
        db.execute("CREATE TEMP TABLE chosen(id TEXT PRIMARY KEY,field INTEGER,year INTEGER)")
        db.execute("CREATE INDEX temp.chosen_scope ON chosen(field,year,id)")
        for field in (31, 26, 28):
            for year in range(2013, 2023):
                db.create_function("priority", 1, lambda wid: priority(seed, field, year, wid))
                db.execute(
                    "INSERT INTO chosen SELECT id,field,year FROM works WHERE field=? AND year=? "
                    "ORDER BY priority(id),id LIMIT ?",
                    (field, year, limit or -1),
                )
                digest = hashlib.sha256()
                n = 0
                for wid, semantic, meta in db.execute(
                    "SELECT w.id,w.semantic,w.metadata FROM chosen c JOIN works w "
                    "ON w.id=c.id WHERE c.field=? AND c.year=? ORDER BY c.id",
                    (field, year),
                ):
                    digest.update(json.dumps([wid, semantic, meta]).encode())
                    n += 1
                self.denominators[f"{field}/{year}"] = n
                self.proofs[field, year] = digest.hexdigest()

    def rows(self, field, year, after="", size=100):
        for wid, semantic, meta in self.db.execute(
            "SELECT w.id,w.semantic,w.metadata FROM chosen c JOIN works w "
            "ON w.id=c.id WHERE c.field=? AND c.year=? AND c.id>? "
            "ORDER BY c.id LIMIT ?",
            (field, year, after, size),
        ):
            yield wid, semantic, json.loads(meta)

    def current(self, field, year, proof):
        return self.proofs.get((field, year)) == proof

    def stratum_proofs(self):
        return self.proofs


class DownloadProgress:
    """Live tqdm progress bar for document downloads."""

    def __init__(self, store, pairs):
        self.store = store
        self.pairs = pairs
        total = store.db.execute(
            "SELECT count(*) FROM documents WHERE active=1"
        ).fetchone()[0]
        permitted = store.db.execute(
            "SELECT count(*) FROM documents WHERE active=1 AND category='authorized_location'"
        ).fetchone()[0]
        self.bar = tqdm(
            total=permitted or total,
            desc="Downloading PDFs",
            unit=" docs",
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}] {postfix}",
            dynamic_ncols=True,
            file=sys.stderr,
        )
        self._last_complete = 0
        self._update()

    def _update(self):
        complete = self.store.db.execute(
            "SELECT count(*) FROM documents WHERE active=1 AND state='complete'"
        ).fetchone()[0]
        exhausted = self.store.db.execute(
            "SELECT count(*) FROM documents WHERE active=1 AND state='alternatives_exhausted'"
        ).fetchone()[0]
        done = complete + exhausted
        delta = done - self._last_complete
        if delta > 0:
            self.bar.update(delta)
            self._last_complete = done
        pdfs = self.store.db.execute(
            "SELECT count(*) FROM representations WHERE format='pdf'"
        ).fetchone()[0]
        self.bar.set_postfix_str(f"PDFs={pdfs} done={complete} skip={exhausted}")

    def emit(self, snapshot):
        self._update()
        current = snapshot.get("current", {})
        field = current.get("field", "")
        year = current.get("year", "")
        fname = FIELD_NAMES.get(field, str(field))
        self.bar.set_description(f"Downloading PDFs [{fname}/{year}]")

    def close(self):
        self._update()
        self.bar.close()
        complete = self.store.db.execute(
            "SELECT count(*) FROM documents WHERE active=1 AND state='complete'"
        ).fetchone()[0]
        pdfs = self.store.db.execute(
            "SELECT count(*) FROM representations WHERE format='pdf'"
        ).fetchone()[0]
        print(
            f"Download summary: {complete} complete, {pdfs} PDFs stored",
            file=sys.stderr,
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inventory", "run", "status"])
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("results/preliminary_bibliography/works-100k-v2.sqlite"),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/document_acquisition_pdf_only.yaml"),
    )
    parser.add_argument(
        "--output", type=Path, default=Path("results/preliminary_documents")
    )
    parser.add_argument("--scale", choices=["pilot", "all"], default="all")
    parser.add_argument("--per-year", type=int, default=100)
    args = parser.parse_args(argv)
    if args.scale == "pilot" and not 1 <= args.per_year <= 100:
        parser.error("Pilot size must be 1-100 per year")
    limit = args.per_year if args.scale == "pilot" else None
    out = args.output.resolve() / f"{args.scale}-{limit or 'all'}"
    out.mkdir(parents=True, exist_ok=True)
    config = load_document_config(args.config)
    config.paths.update(
        database=out / "documents.sqlite",
        pdf_root=out / "originals",
        text_root=out / "text",
        temporary=out / "tmp",
        output=out,
    )
    with corpus_lock(config.paths["database"]), closing(
        sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("BEGIN")
        source = SampleSource(db, limit, 20260101)
        with closing(Documents(config)) as store:
            identity = {
                "scope": "exploratory",
                "database": str(args.database.resolve()),
                "seed": 20260101,
                "per_year": limit,
                "layout": {k: str(v) for k, v in config.layout().items()},
            }
            store.bind_identity(identity)
            store.sync_strata(source.proofs)
            if args.command == "inventory":
                store.enqueue(source, source.proofs)
            elif args.command == "run":
                progress = DownloadProgress(store, set(source.proofs))
                try:
                    with make_client(config.options["user_agent"]) as client:
                        operate(
                            store,
                            source,
                            set(source.proofs),
                            client,
                            emit=progress.emit,
                        )
                finally:
                    progress.close()
            report = summary(store, set(source.proofs)) | {
                "draw_by_field_year": source.denominators
            }
            (out / "status.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(out / "status.json")


if __name__ == "__main__":
    main()
