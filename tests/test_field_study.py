from __future__ import annotations

import csv
import json
import math
import re
from contextlib import closing, nullcontext
from datetime import date

import pytest
from test_definitive import page, plan, work

from slpe.characterization.aggregates import StudyConfig, aggregate_rows, diversity
from slpe.characterization.publications import (
    bibliography_draw,
    dominant,
    external_weight,
    field_assignment,
    frame_sample_size,
    oa_indicators,
)
from slpe.characterization.study import (
    Query,
    QueryJournal,
    freeze_taxonomy,
    validate_taxonomy,
    years_before,
)
from slpe.cli import field_study
from slpe.collection.acquire import Bibliography
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexError, RequestStats

DOMAIN = {"id": "https://openalex.org/domains/1", "display_name": "Sciences"}
F1 = {"id": "https://openalex.org/fields/17", "display_name": "Computing", "domain": DOMAIN}
F2 = {"id": "https://openalex.org/fields/31", "display_name": "Physics", "domain": DOMAIN}
S1 = {"id": "https://openalex.org/subfields/1701", "display_name": "Networks",
      "domain": DOMAIN, "field": F1}
S2 = {"id": "https://openalex.org/subfields/3101", "display_name": "Matter",
      "domain": DOMAIN, "field": F2}
T1 = {"id": "https://openalex.org/T1", "display_name": "Complex networks",
      "domain": DOMAIN, "field": F1, "subfield": S1}
T2 = {"id": "https://openalex.org/T2", "display_name": "Quantum models",
      "domain": DOMAIN, "field": F2, "subfield": S2}
ROWS = {"domains": [DOMAIN], "fields": [F1, F2], "subfields": [S1, S2], "topics": [T1, T2]}


def frozen():
    result, issues = validate_taxonomy(ROWS)
    assert not issues
    return {"tables": result}


class Remote:
    def __init__(self, fail_after=None, source=None):
        self.calls = []
        self.fail_after = fail_after
        self.source = source or ROWS
        self.stats = RequestStats()

    def get(self, endpoint, params):
        self.calls.append((endpoint, params))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise BudgetStop("Daily quota")
        if endpoint != "works":
            return {"meta": {"count": len(self.source[endpoint]), "next_cursor": None},
                    "results": self.source[endpoint]}
        filters = params["filter"]
        years = (int(re.search("publication_year:(\\d+)", filters)[1]),) if (
            "publication_year:" in filters
        ) else range(int(re.search("from_publication_date:(\\d+)", filters)[1]),
                     1 + int(re.search("to_publication_date:(\\d+)", filters)[1]))
        field = re.search(r"primary_topic.field.id:(\d+)", filters)
        field = field[1] if field else None
        by = params["group_by"].split(":")[0]
        if by == "primary_topic.field.id":
            values = [("17", 4), ("31", 4), ("unknown", 1)]
        elif by == "primary_topic.subfield.id":
            values = [("1701" if field == "17" else "3101", 4)]
        elif by == "type":
            values = [("article", 4)]
        elif by == "open_access.oa_status":
            values = [("gold", 2), ("closed", 2)]
        else:
            conditional = any(f in filters for f in (
                "has_references", "cited_by_count", "is_oa", "has_abstract", "language:",
                "source.type",
            ))
            values = [(str(year), 2 if conditional else 4) for year in years]
        return {"meta": {"count": sum(n for _, n in values), "next_cursor": None},
                "group_by": [{"key": k, "count": n} for k, n in values]}


def test_taxonomy_relationship_validation_and_duplicates():
    bad = {**T2, "field": F1}
    result, issues = validate_taxonomy(ROWS | {"topics": [T1, bad]})
    assert not result["topics"]["T2"]["valid"]
    assert any(x["issue"] == "inconsistent_subfield_ancestry" for x in issues)
    with pytest.raises(ValueError, match="duplicate"):
        validate_taxonomy(ROWS | {"topics": [T1, T1]})
    result, issues = validate_taxonomy(ROWS | {"subfields": [S1, {**S2, "domain": None}]})
    assert not result["subfields"]["3101"]["valid"] and not result["topics"]["T2"]["valid"]


def test_taxonomy_freeze_changes_and_hash(tmp_path):
    with closing(QueryJournal(tmp_path / "a.sqlite", "a")) as db:
        history = tmp_path / "old.json"
        first = freeze_taxonomy(db, history, Remote())
        refused = Remote(fail_after=0)
        assert freeze_taxonomy(db, history, refused) == first
        assert not refused.calls
    with closing(QueryJournal(tmp_path / "b.sqlite", "b")) as db:
        current = tmp_path / "new.json"
        api = Remote(source=ROWS | {"topics": [T1, {**T2, "display_name": "Quantum science"}]})
        changed = freeze_taxonomy(db, current, api, previous=history)
        assert changed["version"] != first["version"]
        assert changed["changes"][0]["id"] == "T2"
        assert changed["fields_observed"] == 2
        current.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="hash"):
            freeze_taxonomy(db, current)


def test_resume_cursor_page_and_reject_repeated_group(tmp_path):
    class Paged:
        def get(self, endpoint, params):
            if params["cursor"] == "*":
                return {"meta": {"count": 2, "next_cursor": "next"},
                        "group_by": [{"key": "first", "count": 1}]}
            raise BudgetStop("No quota")

    path = tmp_path / "capture.sqlite"
    job = Query("job", "works", {"group_by": "type"})
    with closing(QueryJournal(path, "a")) as db:
        with pytest.raises(BudgetStop):
            db.fetch(Paged(), job)
        assert db.status()[0]["pages"] == 1
        assert db.results("job") is None
    assert path.exists()
    with pytest.raises(ValueError, match="Configuration differs"):
        QueryJournal(path, "other")
    with closing(QueryJournal(path, "a")) as db:
        class Tail:
            def __init__(self, key):
                self.key = key

            def get(self, endpoint, params):
                assert params["cursor"] == "next"
                return {"meta": {"count": 2, "next_cursor": None},
                        "group_by": [{"key": self.key, "count": 1}]}

        with pytest.raises(OpenAlexError, match="Duplicate"):
            db.fetch(Tail("first"), job)
        assert db.status()[0]["pages"] == 1
        db.fetch(Tail("second"), job)
        assert [row["key"] for row in db.results("job")] == ["first", "second"]


def test_missing_and_truncated_aggregates_never_become_zero(tmp_path):
    study = StudyConfig(2017, 2018, ("article",))
    taxonomy = frozen()
    with closing(QueryJournal(tmp_path / "q.sqlite", "x")) as db:
        class Incomplete:
            def get(self, endpoint, params):
                return {"meta": {"count": 3, "next_cursor": None},
                        "group_by": [{"key": "2017", "count": 2}]}

        db.fetch(Incomplete(), Query("field/17/annual/all_works", "works",
                                    {"group_by": "publication_year"}))
        stats, _, general, issues = aggregate_rows(
            db, {"17": taxonomy["tables"]["fields"]["17"]}, taxonomy, study, date(2024, 1, 1)
        )
        assert stats[0]["all_works"] is None and stats[1]["references"] is None
        assert general[0]["unclassified"] is None
        assert any(x["issue"] == "source_count_disagrees" for x in issues)


def test_weighted_uniform_disagreement_and_fallback():
    a = {"primary_topic": T1, "topics": [T1 | {"score": .1}, T2 | {"score": .9},
                                        T2 | {"score": .8}, {"id": "T99", "score": .2}]}
    f, _, weights, errors = field_assignment(a, frozen())
    assert f == "17" and dominant(weights["uniform"]) == "(tie)"
    assert dominant(weights["weighted"]) == "31"
    assert weights["weighted"] == {"17": .1, "31": .9}
    assert external_weight(f, weights["weighted"]) == .9
    assert external_weight("99", weights["weighted"]) is None
    assert errors["duplicate_topic"] == errors["unmapped_topic"] == 1
    _, _, weights, errors = field_assignment(
        {"topics": [T1 | {"score": float("nan")}, T2 | {"score": 0}]}, frozen()
    )
    assert sum(weights["weighted"].values()) == 1
    assert errors["unknown_primary"] == errors["weighted_uniform_fallback"] == 1
    assert errors["invalid_score"] == 1


def test_shannon_effective_count_and_sample_design():
    single = diversity([1], 26)
    equal = diversity([.5, .5], 26)
    extreme = diversity([.99, .01], 26)
    assert single["entropy_associated"] == 0 and single["effective"] == 1
    assert equal["effective"] == pytest.approx(2)
    assert equal["entropy_possible"] == pytest.approx(math.log(2) / math.log(26))
    assert extreme["effective"] < equal["effective"]
    assert frame_sample_size(1, .05, .95) == 1
    assert frame_sample_size(1_000_000, .05, .95) == 384
    assert frame_sample_size(100, .05, .95) < 100
    assert years_before(date(2024, 2, 29), 3) == date(2021, 2, 28)


def test_open_access_truncation_permission_and_host_distinction():
    best = {"is_oa": True, "pdf_url": "https://repository.example/paper.pdf",
            "license": "cc-by", "version": "acceptedVersion", "source": {"display_name": "Archive"}}
    fallback = {"is_oa": True, "pdf_url": "https://publisher.example/paper.pdf"}
    flags, labels = oa_indicators({"best_oa_location": best, "primary_location": fallback,
                                  "locations": [best, fallback], "locations_count": 3,
                                  "has_content": {"pdf": True, "grobid_xml": True}})
    assert flags["potential_free_pdf"] and flags["locations_truncated"]
    assert flags["alternative_free_pdf"] and flags["multiple_oa_locations"]
    assert flags["open_license_on_observed_pdf"] and flags["license_unknown_on_observed_pdf"]
    assert flags["automated_acquisition_permitted"] is flags["verified_full_text"] is None
    assert labels["pdf_host"] == "Archive"
    content = {"pdf_url": "https://content.openalex.org/works/W1.pdf", "is_oa": True}
    flags, _ = oa_indicators({"best_oa_location": content, "locations": [content],
                             "locations_count": 1, "has_content": {"pdf": True}})
    assert not flags["potential_free_pdf"] and flags["hosted_openalex_pdf"]
    assert oa_indicators({})[0]["potential_free_pdf"] is None


def test_compatible_frame_requires_reconciliation(tmp_path):
    study = StudyConfig(2018, 2018, ("article",), margin=.2)
    with closing(Bibliography(tmp_path / "local.sqlite", plan())) as frame:
        with pytest.raises(ValueError, match="Missing reconciled"):
            bibliography_draw(frame, {"17": {}}, study, 32)
        frame.commit_page(plan(), 17, 2018, "*", None, page([work(i) for i in range(1, 51)]))
        draw = bibliography_draw(frame, {"17": {}}, study, 32)
        assert draw == bibliography_draw(frame, {"17": {}}, study, 32)
        assert .2 < draw[0]["inclusion_probability"] < 1


def test_complete_offline_workflow_and_charts(tmp_path, monkeypatch):
    cfg = tmp_path / "study.yaml"
    cfg.write_text("""
field_study:
  year_min: 2017
  year_max: 2018
  as_of: '2024-01-01'
  horizons: [3, 5]
  formats: [csv, parquet]
temporal:
  full_history_start: 2017
  history_window_years: 1
  emergence_horizon_years: 1
  cuts:
    - {name: c1, history_start: 2017, cut: 2017, emergence_year: 2018}
""", encoding="utf-8")
    root = tmp_path / "study"
    flags = ["--config", str(cfg), "--run", str(root)]
    monkeypatch.chdir(tmp_path)
    client = Remote()
    monkeypatch.setattr(field_study.OpenAlexClient, "from_config", lambda cfg: nullcontext(client))
    assert field_study.main(["taxonomy", *flags]) == 0
    assert len(client.calls) == 4
    generated = tmp_path / "acquisition.yaml"
    assert field_study.main(["plan", *flags, "--write-acquisition-config", str(generated)]) == 0
    assert "include_characterization_metadata: true" in generated.read_text()
    client.fail_after = len(client.calls) + 2
    assert field_study.main(["acquire", *flags]) == 2
    prior = client.calls.copy()
    client.fail_after = None
    assert field_study.main(["resume", *flags]) == 0
    assert not any(call in prior[:-1] for call in client.calls[len(prior):][:1])
    n_calls = len(client.calls)

    path = tmp_path / "b.sqlite"
    spec = plan(fields=(17, 31), year_min=2017, year_max=2018, include_characterization_metadata=True)
    with closing(Bibliography(path, spec)) as store:
        for field, year in spec.strata():
            topic = T1 if field == 17 else T2
            other = T2 if field == 17 else T1
            docs = [
                work(field * 100000 + year * 10 + i, year) | {
                    "primary_topic": topic, "topics": [topic | {"score": .6}, other | {"score": .4}],
                    "cited_by_count": i, "referenced_works": ["https://openalex.org/W100"],
                    "best_oa_location": {"is_oa": True, "pdf_url": "https://host.test/paper.pdf",
                                         "license": "cc-by", "version": "publishedVersion"},
                    "locations": [], "locations_count": 0,
                }
                for i in range(4)
            ]
            store.commit_page(spec, field, year, "*", None, page(docs))
    assert field_study.main(["process", *flags, "--bibliography", str(path)]) == 0
    assert field_study.main(["figures", *flags]) == 0
    assert field_study.main(["verify", *flags]) == 0
    assert len(client.calls) == n_calls
    assert len(list((root / "figures").glob("*.pdf"))) >= 12
    assert (root / "tables" / "field_summary.parquet").is_file()
    with (root / "tables" / "field_summary.csv").open(encoding="utf-8") as stream:
        first = next(csv.DictReader(stream))
    assert first["all_works"] == "8" and first["primary_share"] == "0.5"
    assert first["local_semantic_validated_fraction"] == "1.0"
    assert first["local_cited_current_fraction"] == "0.75"
    assert first["local_references_fraction"] == "1.0"
    with (root / "tables" / "association_matrix.csv").open(encoding="utf-8") as stream:
        matrix = list(csv.DictReader(stream))
    assert len(matrix) == 8
    assert all(float(row["jaccard"]) == 1 for row in matrix)
    with (root / "tables" / "field_disruption_eligibility.csv").open(encoding="utf-8") as stream:
        first_di = next(csv.DictReader(stream))
    assert first_di["direct_citations_in_horizon"] == ""
    assert first_di["effectively_measurable"] == ""
    manifest = json.loads((root / "results.manifest.json").read_text())
    assert manifest["stats"]["individual_drawn"] == 16
    with (root / "tables" / "field_summary.csv").open("a", encoding="utf-8") as stream:
        stream.write("changed")
    with pytest.raises(SystemExit):
        field_study.main(["verify", *flags])



def test_aliases_share_only_complete_identical_queries(tmp_path):
    with closing(QueryJournal(tmp_path / "q.sqlite", "study")) as db:
        client = Remote()
        q = Query("a", "works", {"group_by": "type", "filter": "publication_year:2018"})
        same = Query("b", q.endpoint, q.params)
        other = Query("c", q.endpoint, {"group_by": "type", "filter": "publication_year:2017"})
        for job in [q, same, other]:
            db.fetch(client, job)
        assert len(client.calls) == 2
        assert db.results("b") == db.results("a")
        assert db.status()[1]["shared_response_from"] == "a"
        assert db.status()[2]["shared_response_from"] is None
