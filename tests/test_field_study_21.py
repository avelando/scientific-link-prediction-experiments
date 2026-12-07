"""Regressions for the remote acquisition and finite-frame characterization."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from test_definitive import work
from test_field_study import T1, Remote, frozen

from slpe.characterization.aggregates import (
    StudyConfig,
    aggregate_rows,
    completion_state,
    plan_queries,
    temporal_rows,
)
from slpe.characterization.api_sample import SOURCE, ApiSamples, sample_plan
from slpe.characterization.inference import design_summary
from slpe.characterization.publications import summarize_publications
from slpe.characterization.study import QueryJournal
from slpe.characterization.study_report import summaries
from slpe.cli.field_study import comparison, main, utilization_plan
from slpe.openalex.budget import BudgetStop


def test_dimensioning_uses_each_reconciled_population_and_fails_at_limit():
    study = StudyConfig(2018, 2019, ("article",), individual_design="api_sample")
    fields = {"17": {}}
    yearly = [{"field": "17", "year": 2018, "bibliographic_proxy": 1_000_000}]
    cells = list(sample_plan(yearly, fields, study, 7))
    assert cells[0]["planned"] == 1066
    assert cells[0]["pages_estimate"] == 11 and cells[0]["inclusion_probability"] is None
    assert cells[1]["planned"] is None and cells[1]["upper_if_unknown"] == 1068
    assert cells[0]["seed"] != cells[1]["seed"]
    assert list(sample_plan(yearly, fields, study, 7)) == cells
    tiny = replace(study, margin=.0005)
    blocked = next(sample_plan(yearly, fields, tiny, 7))
    assert blocked["state"] == "over_api_limit" and blocked["planned"] > 10000
    assert blocked["pages_estimate"] is None


def test_api_sample_dedup_resume_and_descriptive_results(tmp_path):
    class Client:
        def __init__(self):
            self.pages = []
            self.pause = True

        def get(self, endpoint, params):
            assert endpoint == "works" and params["sample"] == 101 and "cursor" not in params
            self.pages.append((params["seed"], params["page"]))
            if params["page"] == 2 and self.pause:
                raise BudgetStop("franquia")
            ids = [1, 1, 2] if params["page"] == 1 else [3]
            return {"meta": {"count": 101, "page": params["page"]}, "results": [
                work(n) | {"primary_topic": T1, "topics": [T1 | {"score": .6}]}
                for n in ids
            ]}

    # This declared fixture intentionally has one short page and a repeated ID.
    study = StudyConfig(2018, 2018, ("article",), individual_design="api_sample")
    declared = next(sample_plan([{"field": "17", "year": 2018, "bibliographic_proxy": 101}],
                                {"17": {}}, study, 5)) | {"planned": 101, "pages_estimate": 2}
    client = Client()
    path = tmp_path / "remote.sqlite"
    with closing(ApiSamples(path)) as store:
        with pytest.raises(BudgetStop):
            store.fetch(client, [declared], study)
        assert store.progress()[0]["next_page"] == 2
    client.pause = False
    with closing(ApiSamples(path)) as store:
        store.fetch(client, [declared], study)
        progress = store.progress()[0]
        assert (progress["received"], progress["valid"], progress["duplicates"]) == (4, 3, 1)
        assert progress["deficit"] == 98
        assert client.pages == [(declared["seed"], 1), (declared["seed"], 2), (declared["seed"], 2)]
        draw = store.draw([declared])
        assert draw[0]["source"] == SOURCE and draw[0]["inclusion_probability"] is None
        members = []
        dataset = summarize_publications(store, draw, frozen(), study, date(2024, 1, 1), members.append)
        assert next(iter(dataset["document_indicators"]))["estimate_yes_ht"] is None
        assert all(r["ci_low"] is None for r in dataset["document_indicators"])
        assert all(r["inclusion_probability"] is None for r in members)
        assert "observed_weight_mass" in dataset["assignment_summary"][0]
        assert "estimated_weight_mass" not in dataset["assignment_summary"][0]
        changed = declared | {"aggregate_population": 999}
        assert store.progress([changed])[0]["state"] == "stale_definition"
        with pytest.raises(ValueError, match="frame"):
            store.register([changed])


def test_taylor_stratified_variance_with_fpc_and_undefined():
    rows = [{"frame_size": 100, "drawn": 10, "valid": 10, "yes": 5, "inclusion_probability": .1},
            {"frame_size": 40, "drawn": 40, "valid": 40, "yes": 30, "inclusion_probability": 1}]
    summary = design_summary(rows, .95)
    variance = 100 * 90 / (10 * 9) * 2.5
    assert summary["estimate_total"] == 80 and summary["estimate_valid"] == 140
    assert summary["total_variance"] == pytest.approx(variance)
    assert summary["fraction_variance"] == pytest.approx(variance / 140**2)
    assert summary["ci_total_low"] < 80 < summary["ci_total_high"]
    assert design_summary([rows[1]], .95)["total_variance"] == 0
    missing = rows[0] | {"valid": 0, "yes": 0}
    assert design_summary([missing], .95)["fraction"] is None
    degenerate = rows[0] | {"yes": 0}
    assert design_summary([degenerate], .95)["ci_fraction_high"] is None
    lone = rows[0] | {"drawn": 1, "valid": 1, "yes": 1, "inclusion_probability": .01}
    assert design_summary([lone], .95)["fraction_variance"] is None
    numeric = rows[0] | {"mean": 2, "sd": 1}
    assert design_summary([numeric], .95, measures=True)["total_variance"] == pytest.approx(900)


def test_blocking_drift_masks_accumulations_and_recovery_preserves_history(tmp_path):
    study = StudyConfig(2017, 2018, ("article",))
    taxonomy = frozen()
    fields = {"17": taxonomy["tables"]["fields"]["17"]}
    dates = date(2024, 1, 1)
    jobs = {q.id: q for q in plan_queries(fields, study, dates)}
    semantic = "field/17/annual/semantic_proxy"
    full = "field/17/annual/bibliographic_proxy"
    unaffected = "field/17/2017/document_type"

    class Inconsistent(Remote):
        def get(self, endpoint, params):
            if "has_abstract:true,language:en" in params["filter"] and "is_oa" not in params["filter"]:
                return {"meta": {"count": 6}, "group_by": [{"key": "2017", "count": 5},
                                                            {"key": "2018", "count": 1}]}
            return super().get(endpoint, params)

    with closing(QueryJournal(tmp_path / "q.sqlite", "input")) as db:
        for job in jobs.values():
            db.fetch(Inconsistent(), job)
        yearly, _, _, notes = aggregate_rows(db, fields, taxonomy, study, dates)
        assert yearly[0]["semantic_proxy"] is None and yearly[1]["semantic_proxy"] == 1
        assert completion_state(notes) == "incomplete"
        temporal = SimpleNamespace(full_history_start=2017, emergence_horizon_years=1,
            cuts=[SimpleNamespace(name="test", cut=2017, history_start=2017)])
        windows = temporal_rows(yearly, fields, temporal, study, dates)
        assert windows[0]["semantic_proxy"] is None
        assert windows[0]["semantic_proxy_state"] == "inconsistent_dependency"
        summary, _, _ = summaries(yearly, windows, [], {}, fields, taxonomy, study, dates)
        assert summary[0]["semantic_proxy"] is None and summary[0]["semantic_proxy_fraction"] is None
        assert next(r for r in db.status() if r["id"] == semantic)["reconciliation"] == "unverified"
        db.update_reconciliation(notes)
        assert next(r for r in db.status() if r["id"] == semantic)["reconciliation"] == "inconsistent"
        old = db.results(unaffected)
        assert db.reset_queries({semantic, full}) >= {semantic, full}
        assert db.results(unaffected) == old and db.results(semantic) is None
        snapshot = json.loads(db.db.execute(
            "SELECT snapshot FROM query_history WHERE query_id=?", (semantic,)
        ).fetchone()[0])
        assert snapshot["query"]["complete"] == 1 and snapshot["issues"]
        for job in (semantic, full):
            db.fetch(Remote(), jobs[job])
        new, _, _, notes = aggregate_rows(db, fields, taxonomy, study, dates)
        assert new[0]["semantic_proxy"] == 2
        assert not any(n["issue"] == "cross_query_drift" for n in notes)


def test_temporal_estimates_exclude_citation_calendar_volume_and_remote_inference():
    study = StudyConfig(2017, 2018, ("article",), thematic_by_year=False)
    taxonomy = frozen()
    fields = {"17": taxonomy["tables"]["fields"]["17"]}
    temporal_config = SimpleNamespace(full_history_start=2017, emergence_horizon_years=1,
        cuts=[SimpleNamespace(name="first", cut=2017, history_start=2017)])
    yearly = [{"field": "17", "year": y, "all_works": 100, "bibliographic_proxy": 100,
               "semantic_proxy": 70, "primary_share": None} for y in (2017, 2018)]
    dates = date(2024, 1, 1)
    temporal = temporal_rows(yearly, fields, temporal_config, study, dates)
    local = [{"field": "17", "year": y, "metric": "semantic_validated", "frame_size": 100,
              "drawn": 10, "valid": 10, "yes": 5, "source": "stratified_srswor",
              "inclusion_probability": .1} for y in (2017, 2018)]
    input_data = {"sample_design": local, "document_indicators": local}
    summaries(yearly, temporal, [], input_data, fields, taxonomy, study, dates)
    predictor = next(x for x in temporal if x["window"] == "predictor")
    assert predictor["semantic_proxy"] == 70 and predictor["semantic_validated_estimate"] == 50
    assert predictor["semantic_validated_estimate_ci_low"] < 50
    cites = next(x for x in temporal if x["window"] == "citation_observation_3")
    assert cites["semantic_proxy"] is None and cites["semantic_validated_estimate"] is None
    remote = [{**r, "source": SOURCE, "inclusion_probability": None} for r in local]
    summaries(yearly, temporal, [], {"sample_design": remote, "document_indicators": remote},
              fields, taxonomy, study, dates)
    assert predictor["semantic_validated_estimate"] is None
    assert predictor["semantic_validated_descriptive_fraction"] == .5


def test_population_differences_and_planned_quota(tmp_path):
    study = StudyConfig(2018, 2018, ("article",), individual_design="api_sample")
    taxonomy = frozen()
    fields = {"17": taxonomy["tables"]["fields"]["17"]}
    day = date(2024, 1, 1)
    yearly = [{"field": "17", "year": 2018, "bibliographic_proxy": 100}]
    original = [{"field": "17", "year": 2018, "local_frame": 90,
                 "received": 100, "local_source_count_last": 100}]
    compared = comparison(yearly, original, study)[0]
    assert compared["relative_frame_difference"] == -.1 and compared["removed_locally"] == 10
    assert compared["join_allowed_for_inference"] is False
    with closing(QueryJournal(tmp_path / "q.sqlite", "id")) as db:
        for q in plan_queries(fields, study, day):
            db.fetch(Remote(), q)
        quote = {"endpoint_costs_usd": {"list": ".00015"}, "daily_remaining_usd": ".7",
                 "daily_budget_usd": "1"}
        estimate = utilization_plan(db, fields, study, day, quote, taxonomy, attempts=3)
        assert estimate["individual"]["planned_documents"] == 4
        assert estimate["estimated_metered_usd"] == "0.00015"
        assert estimate["estimated_requests"] == 3
        assert estimate["estimated_retry_request_upper_bound"] == 12


def test_cli_reuse_then_acquire_remote_without_a_local_frame(tmp_path, monkeypatch):
    base = tmp_path / "base.yml"
    yaml = """field_study:
  year_min: 2018
  year_max: 2018
  horizons: [5]
  as_of: '2024-01-01'
"""
    base.write_text(yaml, encoding="utf-8")
    remote = tmp_path / "api.yml"
    remote.write_text(yaml + "  individual_design: api_sample\n", encoding="utf-8")
    source, target = tmp_path / "old", tmp_path / "new"
    monkeypatch.chdir(tmp_path)

    class WithSamples(Remote):
        def get(self, endpoint, params):
            if "sample" not in params:
                return super().get(endpoint, params)
            field = int(params["filter"].split(",")[0].split(":")[1])
            from test_field_study import T2

            return {"meta": {"count": 4, "page": 1}, "results": [
                work(field * 100 + i) | {"primary_topic": T1 if field == 17 else T2}
                for i in range(1, 5)
            ]}

    client = WithSamples()
    monkeypatch.setattr("slpe.cli.field_study.OpenAlexClient.from_config", lambda cfg: nullcontext(client))
    old_flags = ["--config", str(base), "--run", str(source)]
    flags = ["--config", str(remote), "--run", str(target)]
    assert main(["taxonomy", *old_flags]) == 0
    before = len(client.calls)
    assert main(["reuse", *flags, "--from-run", str(source)]) == 0
    assert len(client.calls) == before
    assert main(["counts", *flags]) == 0
    assert main(["acquire", *flags]) == 0
    assert main(["sample", *flags]) == 0
    assert main(["process", *flags]) == 0
    assert main(["status", *flags]) == 0
    assert main(["verify", *flags]) == 0
    manifest = json.loads((target / "results.manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "completed_with_qualifications"
    with (target / "tables" / "field_summary.csv").open(encoding="utf-8") as handle:
        first = next(csv.DictReader(handle))
    assert first["local_semantic_validated_yes_ht"] == ""
    assert first["local_semantic_validated_descriptive_fraction"] == "1.0"
    with closing(sqlite3.connect(source / "queries.sqlite")) as original:
        assert original.execute("SELECT count(*) FROM pages").fetchone()[0] == 4



def test_invalid_provider_page_cannot_advance_remote_checkpoint(tmp_path):
    from slpe.openalex.client import OpenAlexError

    stub = type("Malformed", (), {"get": lambda self, path, params: {
        "meta": {"count": 1, "page": 2}, "results": [work(1)],
    }})()
    study = StudyConfig(2018, 2018, ("article",), individual_design="api_sample")
    cell = next(sample_plan([{"field": "17", "year": 2018, "bibliographic_proxy": 1}],
                            {"17": {}}, study, 7))
    with closing(ApiSamples(tmp_path / "draft.sqlite")) as store:
        with pytest.raises(OpenAlexError, match="Unexpected pagination"):
            store.fetch(stub, [cell], study)
        progress = store.progress()[0]
        assert progress["next_page"] == 1 and progress["pages"] == 0
        assert progress["received"] == progress["valid"] == 0


def test_outside_year_bucket_even_with_zero_is_scientifically_invalid(tmp_path):
    study = StudyConfig(2017, 2018, ("article",))
    tax = frozen()
    fields = {"17": tax["tables"]["fields"]["17"]}
    job = next(q for q in plan_queries(fields, study, date(2024, 1, 1))
               if q.id.endswith("/annual/bibliographic_proxy"))
    stub = type("Outside", (), {"get": lambda self, path, params: {
        "meta": {"count": 2}, "group_by": [{"key": "2017", "count": 2},
                                           {"key": "2019", "count": 0}],
    }})()
    with closing(QueryJournal(tmp_path / "drift.sqlite", "id")) as journal:
        journal.fetch(stub, job)
        years, _, _, notes = aggregate_rows(journal, fields, tax, study, date(2024, 1, 1))
        assert all(row["bibliographic_proxy"] is None for row in years)
        assert any(n["issue"] == "outside_year_bucket" and n["severity"] == "blocking" for n in notes)



def test_inconsistent_upstream_annual_group_blocks_transitive_dependents(tmp_path):
    study = StudyConfig(2018, 2018, ("article",))
    tax = frozen()
    fields = {"17": tax["tables"]["fields"]["17"]}
    day = date(2024, 1, 1)
    queries = list(plan_queries(fields, study, day))

    class UpstreamFailure(Remote):
        def get(self, endpoint, params):
            if params["group_by"] == "publication_year" and "type:" not in params["filter"]:
                return {"meta": {"count": 22}, "group_by": [{"key": "2018", "count": 4}]}
            return super().get(endpoint, params)

    with closing(QueryJournal(tmp_path / "dependency.sqlite", "id")) as journal:
        for job in queries:
            journal.fetch(UpstreamFailure(), job)
        annual, _, _, issues = aggregate_rows(journal, fields, tax, study, day)
        row = annual[0]
        assert row["all_works_state"] == "inconsistent"
        assert row["bibliographic_proxy_state"] == row["semantic_proxy_state"] == "inconsistent_dependency"
        assert row["semantic_proxy"] is None and row["semantic_proxy_fraction"] is None
        assert completion_state(issues) == "incomplete"
