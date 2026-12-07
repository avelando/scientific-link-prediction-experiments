"""Audit observed positives against a broader historical frame, without changing the ranking."""
import argparse
import csv
import gzip
import json
import sqlite3
from contextlib import closing
from itertools import combinations
from pathlib import Path

from slpe.cli.preliminary_experiments import draw
from slpe.concepts.extract import extract_document_concepts
from slpe.concepts.history import ConceptHistory


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scale",type=Path)
    parser.add_argument("--database",type=Path,default=Path("results/field-study-2013-2022-v2/api-samples.sqlite"))
    args=parser.parse_args(argv)
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True)) as source:
        source.execute("BEGIN")
        for field in (31,26,28):
            folder=args.scale/str(field)
            manifest=json.loads((folder/"manifest.json").read_text())
            opts=manifest["config"]["concepts"]
            opts={k:v for k,v in opts.items() if k in {"top_k","ngram","lang","dedup_limit","min_chars"}}
            targets={}
            for diag in manifest["stats"]["cuts"]:
                with gzip.open(folder/(diag["cut"]+".candidates.csv.gz"),"rt",encoding="utf-8") as f:
                    targets[diag["predictor"][1]]={(r["a"],r["b"]) for r in csv.DictReader(f) if r["label"]=="1"}
            needed=set.union(*targets.values())
            vocabulary={t for pair in needed for t in pair}
            earliest={}
            annual={}
            with closing(sqlite3.connect(folder/"audit-cache.sqlite")) as cache:
                cache.execute("CREATE TABLE IF NOT EXISTS extracted(sig TEXT PRIMARY KEY,terms TEXT)")
                from slpe.manifest import stable_sha256
                pipeline=ConceptHistory.identity("historical-audit",**opts)
                for year in range(2013,2022):
                    annual[year]=0
                    for record in draw(source,field,year,None,20260101):
                        pub=record["publication"]
                        key=stable_sha256([pipeline,pub["title"],pub["abstract"]])
                        row=cache.execute("SELECT terms FROM extracted WHERE sig=?",(key,)).fetchone()
                        if row:
                            terms=json.loads(row[0])
                        else:
                            terms=extract_document_concepts(pub["title"],pub["abstract"],**opts)
                            cache.execute("INSERT INTO extracted VALUES(?,?)",(key,json.dumps(terms)))
                        for pair in combinations(sorted(set(terms)&vocabulary),2):
                            if pair in needed:
                                earliest.setdefault(pair,(year,pub["work_id"]))
                        annual[year]+=1
                        if annual[year]%100==0:
                            cache.commit()
                    cache.commit()
                    print(field,year,annual[year],flush=True)
            with (folder/"history-audit.csv").open("w",newline="",encoding="utf-8") as f:
                writer=csv.writer(f)
                writer.writerow(["cut","a","b","invalidated","prior_year","prior_work","historical_documents"])
                for cut,pairs in targets.items():
                    for a,b in sorted(pairs):
                        year,wid=earliest.get((a,b),(9999,None))
                        writer.writerow([cut,a,b,int(year<=cut),year if year<=cut else None,
                                         wid if year<=cut else None,sum(n for y,n in annual.items() if y<=cut)])


if __name__=="__main__":
    main()
