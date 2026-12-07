import json
import sqlite3
from pathlib import Path

from slpe.cli.preliminary_experiments import draw, eligible
from slpe.cli.preliminary_documents import SampleSource
from slpe.pdf.document_policy import SourcePolicy, documented_candidates


def record(i):
    return {"publication":{"work_id":f"W{i}", "publication_year":2015,"publication_date":"2015-07-01",
            "type":"article","primary_field_id":31,"title":"Optical absorption","abstract":"word "*21,
            "language":"en"}}


def test_nested_semantic_draw_and_document_frame():
    db=sqlite3.connect(":memory:")
    db.execute("CREATE TABLE works(id TEXT,field INTEGER,year INTEGER,semantic INTEGER,metadata TEXT)")
    for i in range(12):
        db.execute("INSERT INTO works VALUES(?,31,2015,?,?)",(f"W{i}",i>3,json.dumps(record(i))))
    small=list(draw(db,31,2015,3,41))
    assert small==list(draw(db,31,2015,6,41))[:3]
    source=SampleSource(db,100,41)
    assert len(list(source.rows(31,2015)))==12
    assert source.denominators["31/2015"]==12
    assert source.current(31,2015,source.stratum_proofs()[31,2015])
    db.close()


def test_eligibility_rechecks_date_and_damage():
    work=record(1)
    assert eligible(work,31,2015)
    assert not eligible(work,26,2015)
    work["publication"]["publication_date"]="2016-01-01"
    assert not eligible(work,31,2015)
    work["publication"]["publication_date"]="2015-01-01"
    work["publication"]["abstract_truncated"]=True
    assert not eligible(work,31,2015)


def test_europe_pmc_is_identifier_scoped():
    policy=SourcePolicy.load(Path(__file__).resolve().parents[1]/"config/document_sources.yaml")
    rows,_=documented_candidates({"ids":{"pmcid":"PMC123"}},policy,["unknown"],True)
    entry=next(c for c in rows if c.source=="europe_pmc")
    assert policy.route(entry.url, entry.source, entry.mechanism)
    assert not policy.route(entry.url+"?x=1", entry.source, entry.mechanism)
    assert entry.license is None
