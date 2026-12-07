"""Controlled regression tests of the local domain-selection protocol."""

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from slpe.characterization.aggregates import StudyConfig
from slpe.characterization.api_sample import ApiSamples, sample_plan
from slpe.characterization.selection import label_timing, select_domains
from slpe.characterization.selection_audit import (
    contained,
    sqlite_sample,
    validate_inputs,
    window_audit,
)
from slpe.characterization.selection_protocol import (
    combination_rows,
    dominates,
    evaluate,
    extrapolate_annual,
    frontier,
)
from slpe.cli.domain_selection import freeze, input_config, manifest_outputs, verify
from slpe.manifest import RunManifest, file_sha256, stable_sha256

CONFIG = Path(__file__).resolve().parents[1] / "config" / "domain_selection.yaml"


def test_equal_threshold_missing_and_confirmation_are_distinct():
    rule = {
        "unit": "fraction",
        "denominator": "known documents",
        "source": "aggregate",
        "rationale": "fixture",
    }
    rules = {
        "required": dict(rule, minimum=0.5, **{"class": "mandatory"}),
        "conditional": dict(rule, minimum=0.2, **{"class": "confirmation"}),
        "preferred": dict(rule, minimum=0.8, **{"class": "preference"}),
    }
    fields = pd.DataFrame(
        {
            "required": [0.5, np.nan, 0.4, 0.6],
            "conditional": [0.2, 0.3, 0.6, 0.1],
            "preferred": [0.7, 0.7, 0.7, np.nan],
        }
    )
    criteria, status = evaluate(fields, rules, {"name": "base"})
    assert status.eligibility.tolist() == ["eligible", "pending", "excluded", "pending"]
    assert status.at[2, "exclusion_reasons"] == "required"
    assert status.at[3, "pending_reasons"] == "conditional"
    assert len(criteria) == 12
    _, stricter = evaluate(fields, rules, {"name": "pdf", "preference_gate": ["preferred"]})
    assert stricter.at[0, "eligibility"] == "excluded"


def test_pareto_preserves_incomparability_and_drops_affine_duplicates():
    data = pd.DataFrame(
        {"a": [1.0, 2.0, 3.0, 4.0], "b": [3.0, 2.0, 3.0, np.nan], "repeat": [2.0, 4.0, 6.0, 8.0]}
    )
    result = frontier(data, ["a", "b", "repeat"]).set_index("field")
    assert result.pareto.tolist() == ["dominated", "dominated", "non_dominated", "incomparable"]
    assert result.at[2, "dimensions"] == "a;b"
    assert not dominates(data.iloc[3], data.iloc[0], ["a", "b"])
    assert not dominates({"a": 1}, {"a": 1}, ["a"])


def test_time_aggregation_preserves_absent_and_inconsistent_cells():
    annual = pd.DataFrame(
        [
            [17, 2013, 100.0, "observed"],
            [17, 2014, np.nan, "inconsistent_query"],
            [18, 2013, 100.0, "observed"],
            [18, 2014, np.nan, "missing"],
        ],
        columns=["field", "year", "refs", "refs_state"],
    )
    windows = pd.DataFrame(
        [
            [17, "cut", "predictor", 2013, 2014, np.nan, "inconsistent_year"],
            [18, "cut", "predictor", 2013, 2014, 0.0, "observed"],
        ],
        columns=["field", "cut", "window", "start", "end", "refs", "refs_state"],
    )
    assert window_audit(annual, windows, ["refs"]) == [(18, "cut", "predictor", "refs")]


def test_exhaustive_projection_uses_annual_denominators_and_explicit_retry_cost():
    data = pd.DataFrame(
        {
            "bibliographic_proxy": [99, 101],
            "semantic_remote_share": [0.2, 0.8],
            "pdf_share": [0.1, 0.5],
        }
    )
    plan = extrapolate_annual(data, 1.0, 60, 100, 0.1, 1.0, 2000.0, 2)
    assert plan["semantic_conditional"] == pytest.approx(100.6)
    assert plan["potential_urls_conditional"] == pytest.approx(60.4)
    assert plan["pages"] == 3
    assert plan["requests"] == 6
    assert plan["request_ceiling_with_retries"] == 18
    assert plan["quota_metered_usd"] == pytest.approx(0.3)
    data.loc[1, "semantic_remote_share"] = np.nan
    incomplete = extrapolate_annual(data, 1.0, 60, 100, 0.1, 1.0, 2000.0, 2)
    assert np.isnan(incomplete["semantic_conditional"])
    assert incomplete["raw_records_for_goal"] is None


def test_portfolios_use_robustness_then_complementarity():
    fields = pd.DataFrame({"bibliographic_total": [100, 100, 100, 100]}, index=[1, 2, 3, 4])
    weights = {(1, 2): 0.7, (1, 3): 0.2, (2, 3): 0.3, (1, 4): 0.01, (2, 4): 0.01, (3, 4): 0.01}
    rows = combination_rows(fields, list(fields.index), weights, {1: 4, 2: 4, 3: 4, 4: 3})
    assert rows[rows.recommended].fields.tolist() == ["1;3", "1;2;3", "1;2;3;4"]
    missing = combination_rows(
        fields, list(fields.index), {(1, 2): 0.4}, dict.fromkeys(fields.index, 3)
    )
    assert missing.fields.tolist() == ["1;2"]


def test_sensitivity_never_uses_historical_prediction_metrics():
    config = input_config(CONFIG)
    field = {k: v["minimum"] for k, v in config["criteria"].items()}
    fields = pd.DataFrame(
        [
            {
                **field,
                "thematic_effective": 1.2,
                "thematic_effective_uniform": 1.3,
                "historical_auprc": 0.1,
            },
            {
                **field,
                "thematic_effective": 1.8,
                "thematic_effective_uniform": 1.1,
                "historical_auprc": 0.9,
            },
        ],
        index=[17, 31],
    ).rename_axis("field")
    association = pd.DataFrame(
        {"method": ["weighted"], "field_a": [17], "field_b": [31], "jaccard": [0.1]}
    )
    _, base, a, _, _ = select_domains(fields, config, association)
    _, _, b, _, _ = select_domains(fields.assign(historical_auprc=[0.9, 0.1]), config, association)
    pd.testing.assert_frame_equal(a, b)
    assert base.at[31, "pareto"] == "non_dominated"
    assert base.at[17, "pareto"] == "dominated"
    assert (
        a.query("scenario == 'thematic_uniform' and field == 17").iloc[0].pareto == "non_dominated"
    )
    _, blocked, _, _, combos = select_domains(fields, config, association, blocked=True)
    assert not blocked.recommended_candidate.any() and combos.empty


def test_label_readiness_is_distinct_from_calendar_follow_up():
    timing = label_timing(input_config(CONFIG), date(2026, 11, 28))
    last = timing[timing.cut.eq("2021_to_2022")].set_index("horizon")
    assert last.at[3, "full_follow_up_calendar_elapsed"]
    assert not last.at[5, "full_follow_up_calendar_elapsed"]
    assert not timing["label_ready_strictly_before_next_cutoff"].dropna().any()
    assert not timing["focal_and_reference_citers_available"].any()


def test_lineage_and_tamper_detection(tmp_path):
    root, out = tmp_path / "source", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    (root / "file.txt").write_text("input", encoding="utf-8")
    (out / "table.csv").write_text("result", encoding="utf-8")
    config = {"name": "fixture"}
    manifest = RunManifest(
        "fixture",
        config=config,
        identifiers={"input_hashes": {"file.txt": file_sha256(root / "file.txt")}},
    )
    manifest_outputs(out, manifest)
    assert verify(root, out, config)["config_sha256"] == stable_sha256(config)
    with pytest.raises(ValueError, match="Configuração"):
        verify(root, out, {})
    (root / "file.txt").write_text("different input", encoding="utf-8")
    with pytest.raises(ValueError, match="origem"):
        verify(root, out, config)
    with pytest.raises(ValueError, match="Invalid artifact"):
        contained(root, "../out/table.csv")


def test_freeze_requires_an_explicit_approved_combination(tmp_path):
    decision = {
        "approved": False,
        "characterization": "test",
        "period": [2013, 2022],
        "cuts": ["2017_to_2018"],
        "bibliographic_scope": {"types": ["article"]},
        "semantic_scope": {"languages": ["en"]},
        "portfolios": [{"size": 2, "domains": [{"id": 17}, {"id": 31}]}],
    }
    (tmp_path / "recommended_domains.json").write_text(json.dumps(decision), encoding="utf-8")
    manifest = RunManifest("test", identifiers={"taxonomy": "abc"})
    manifest_outputs(tmp_path, manifest)
    frozen_manifest = manifest.to_dict()
    with pytest.raises(ValueError):
        freeze(tmp_path, frozen_manifest, [17], "approved")
    with pytest.raises(ValueError):
        freeze(tmp_path, frozen_manifest, [17, 31], " ")
    freeze(tmp_path, frozen_manifest, [17, 31], "recorded approval")
    result = json.loads((tmp_path / "approved_domains.json").read_text(encoding="utf-8"))
    assert result["approved"]
    assert result["bibliographic_scope"]["primary_topic_field_ids"] == [17, 31]
    assert not json.loads((tmp_path / "recommended_domains.json").read_text(encoding="utf-8"))[
        "approved"
    ]


def test_missing_input_is_not_substituted_with_a_historical_run(tmp_path):
    with pytest.raises(FileNotFoundError, match="results.manifest.json"):
        validate_inputs(tmp_path, "required_run")


def test_sqlite_audit_respects_losses_and_revalidates_the_frozen_seed(tmp_path):
    path = tmp_path / "api-samples.sqlite"
    spec = {"year_min": 2013, "year_max": 2013, "types": ["article"], "min_tokens": 2}
    rows = [{"field": "17", "year": 2013, "bibliographic_proxy": 2}]
    design = list(sample_plan(rows, ["17"], StudyConfig(**spec), 41))
    publication = {
        "work_id": "W1",
        "primary_field_id": 17,
        "publication_year": 2013,
        "publication_date": "2013-10-01",
        "type": "article",
        "language": "en",
        "title": "Test",
        "abstract": "Valid abstract",
    }
    store = ApiSamples(path)
    store.register(design)
    with store.db:
        store.db.execute(
            "INSERT INTO works VALUES (?, ?, ?, ?, ?, ?)",
            (
                "W1",
                None,
                17,
                2013,
                1,
                json.dumps({"publication": publication, "references": [{"cited_id": "W2"}]}),
            ),
        )
        store.db.execute(
            "INSERT INTO sample_pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("17", 2013, 1, "2026-11-28T12:00:00Z", 2, 2, 1, '{"invalid_title":1}', '["W1","W9"]'),
        )
        store.db.execute("UPDATE sample_cells SET next_page=2,state='completed'")
    store.close()
    progress = pd.DataFrame(
        [
            {
                **design[0],
                "field": 17,
                "state": "completed",
                "next_page": 2,
                "pages": 1,
                "received": 2,
                "valid": 1,
                "duplicates": 0,
                "invalid": 1,
            }
        ]
    )
    before = file_sha256(path)
    counts, reasons, languages, discrepancies = sqlite_sample(
        tmp_path, spec, 41, date(2026, 11, 28), progress
    )
    assert not any(discrepancies.values())
    assert counts.loc[0, "semantic_with_references"] == 1
    assert reasons.loc[0, "reason"] == "eligible"
    assert languages.loc[0, "language"] == "en"
    assert before == file_sha256(path)
    assert (
        sqlite_sample(tmp_path, spec, 42, date(2026, 11, 28), progress)[3]["configured_design"] == 1
    )
