"""Build a separate deduplicated analytical frame without advancing acquisition cursors."""
import argparse
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import date
from pathlib import Path

from slpe.cli.preliminary_experiments import eligible
from slpe.collection.acquire import corpus_lock


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources",nargs="+",type=Path,help="Highest metadata priority first")
    parser.add_argument("--output",type=Path,default=Path("results/preliminary_bibliography/analysis.sqlite"))
    args=parser.parse_args(argv)
    out=args.output.resolve()
    if out in [p.resolve() for p in args.sources]:
        parser.error("Output must be independent of acquisition databases")
    out.parent.mkdir(parents=True,exist_ok=True)
    staged=out.with_suffix(f".{uuid.uuid4().hex}.partial")
    with corpus_lock(out):
        try:
            with closing(sqlite3.connect(staged)) as dest:
                dest.executescript("""
                    CREATE TABLE works(id TEXT PRIMARY KEY,doi TEXT UNIQUE,field INTEGER,year INTEGER,
                                       semantic INTEGER,metadata TEXT);
                    CREATE INDEX scope ON works(field,year,semantic,id);
                    CREATE TABLE provenance(source TEXT,id TEXT,canonical TEXT,decision TEXT);
                    CREATE TABLE frames(source TEXT PRIMARY KEY,kind TEXT);
                """)
                for path in args.sources:
                    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as src:
                        src.execute("BEGIN")
                        tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if "works" not in tables:
                            raise ValueError(f"Unknown bibliography schema: {path}")
                        dest.execute("INSERT INTO frames VALUES(?,?)",(str(path),"sample" if "sample_cells" in tables
                                                                       else "local_bibliography"))
                        for wid,doi,field,year,data in src.execute("SELECT id,doi,field,year,metadata FROM works "
                                "WHERE field IN (31,26,28) AND year BETWEEN 2013 AND 2022 ORDER BY field,year,id"):
                            record=json.loads(data)
                            pub=record["publication"]
                            canonical=None
                            try:
                                dated=date.fromisoformat(pub.get("publication_date") or "").year
                            except ValueError:
                                dated=None
                            if (dated!=year or pub["publication_year"]!=year or pub["primary_field_id"]!=field
                                    or pub["work_id"]!=wid or pub["type"]!="article"):
                                decision="outside_frame"
                            else:
                                matches=list(dest.execute("SELECT id FROM works WHERE id=? OR doi=?",(wid,doi)))
                                if matches:
                                    decision="duplicate" if len(matches)==1 else "conflicting_identifiers"
                                    canonical=matches[0][0] if len(matches)==1 else None
                                else:
                                    decision="retained"
                                    canonical=wid
                                    dest.execute("INSERT INTO works VALUES(?,?,?,?,?,?)",
                                                 (wid,doi,field,year,int(eligible(record,field,year)),data))
                            dest.execute("INSERT INTO provenance VALUES(?,?,?,?)",(str(path),wid,canonical,decision))
                    dest.commit()
            staged.replace(out)
        finally:
            staged.unlink(missing_ok=True)
    print(out)


if __name__=="__main__":
    main()
