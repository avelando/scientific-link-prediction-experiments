"""Definitive acquisition tests using verified fixtures and a scripted local provider."""

import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from slpe.cli.collect_definitive import main
from slpe.collection.acquire import Acquisition
from slpe.collection.definitive import approval_record, load_contract, quote_terms
from slpe.collection.definitive_output import (
    consolidate,
    export_records,
    verify_artifacts,
    verify_store,
)
from slpe.collection.definitive_store import (
    DefinitiveBibliography,
    guard_disk,
    runtime_estimate,
    status,
)
from slpe.manifest import file_sha256, stable_sha256
from slpe.openalex.budget import Budget, BudgetStop

SOURCE_CONFIG = Path(__file__).resolve().parents[1] / "config" / "domain_selection.yaml"


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def fixture_selection(tmp_path):
    char = tmp_path / "characterization"
    original = tmp_path / "selection"
    output = tmp_path / "output"
    approval = original / "approved_domains.json"
    selection_cfg = yaml.safe_load(SOURCE_CONFIG.read_text(encoding="utf-8"))
    selection_cfg_path = tmp_path / "selection.yaml"
    selection_cfg_path.write_text(yaml.safe_dump(selection_cfg), encoding="utf-8")
    record = {"taxonomy": "tax", "study_run": "char", "remote_sample_sha256": "source"}
    char_file = char / "results.manifest.json"
    write(
        char_file,
        {
            "identifiers": record,
            "run_id": "draw",
            "config": {
                "field_study": {
                    "year_min": 2013,
                    "year_max": 2022,
                    "types": ["article"],
                    "languages": ["en"],
                    "min_tokens": 20,
                    "require_references": False,
                },
                "temporal": {},
            },
        },
    )
    bib = {"types": ["article"], "primary_topic_field_ids": [26, 28, 31]}
    semantic = {"en": ["en"], "min_abstract_tokens": 20, "types": ["article"]}
    portfolio = {
        "size": 3,
        "domains": [
            {"id": 31, "name": "Physics", "role": "principal"},
            {"id": 26, "name": "Mathematics"},
            {"id": 28, "name": "Neuroscience"},
        ],
    }
    read = original / "recommended_domains.json"
    write(
        read,
        {
            "portfolios": [portfolio],
            "period": [2013, 2022],
            "cuts": selection_cfg["cuts"],
            "bibliographic_scope": {"types": ["article"]},
            "semantic_scope": semantic,
        },
    )
    manifest = original / "selection.manifest.json"
    digest = stable_sha256(selection_cfg)
    write(
        manifest,
        {
            "config_sha256": digest,
            "identifiers": {
                "taxonomy": "tax",
                "characterization_run": "char",
                "characterization_run_id": "draw",
                "input_hashes": {char_file.name: file_sha256(char_file)},
            },
            "artifact_hashes": {read.name: file_sha256(read)},
        },
    )
    write(
        approval,
        {
            "approved": True,
            "approval_reference": "Referência real da aprovação",
            "approved_portfolio": portfolio,
            "characterization": "char",
            "taxonomy_version": "tax",
            "period": [2013, 2022],
            "cuts": selection_cfg["cuts"],
            "bibliographic_scope": bib,
            "semantic_scope": semantic,
            "criteria_sha256": digest,
            "selection_manifest_sha256": file_sha256(manifest),
        },
    )
    config = tmp_path / "acquisition.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "definitive": {
                    "selection": str(original),
                    "characterization": str(char),
                    "selection_config": str(selection_cfg_path),
                    "approval_evidence": str(output / "approval-evidence.json"),
                    "output": str(output),
                    "per_page": 100,
                    "semantic_planning_goal_per_field": 100000,
                    "report_interval_seconds": 30,
                    "min_free_gb": 5,
                    "storage_buffer_factor": 1.5,
                    "include_authorships": False,
                }
            }
        ),
        encoding="utf-8",
    )
    return config, approval


def test_freeze_placeholder_is_pending_and_supplement_preserves_original(tmp_path):
    cfg, frozen = fixture_selection(tmp_path)
    before = file_sha256(frozen)
    contract = load_contract(cfg)
    assert not contract.authorized and contract.scope["legacy_reference_is_illustrative"]
    assert contract.plan.fields == (31, 26, 28)
    assert len(contract.plan.strata()) == 30
    assert not list(contract.plan.objectives())
    assert contract.plan.languages == () and contract.plan.semantic_languages == ("en",)
    with pytest.raises(ValueError, match="both real references"):
        approval_record(contract, "de acordo", "Referência real da aprovação")
    approval_record(contract, "Registro do pesquisador em 2026-11-28", "Ata de orientação, item 3")
    assert load_contract(cfg).authorized
    assert file_sha256(frozen) == before
    with pytest.raises(FileExistsError):
        approval_record(contract, "novo registro independente", "nova ata de orientação")


def test_tampered_scope_and_manually_patched_filters_are_rejected(tmp_path):
    cfg, frozen = fixture_selection(tmp_path)
    original = json.loads(frozen.read_text())
    write(frozen, {**original, "period": [2010, 2022]})
    with pytest.raises(ValueError, match="incompatible"):
        load_contract(cfg)
    write(frozen, original)
    config = yaml.safe_load(cfg.read_text())
    config["definitive"]["fields"] = [17]
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(ValueError, match="overrides"):
        load_contract(cfg)


def test_run_stops_at_approval_before_credentials_or_database(tmp_path, monkeypatch):
    cfg, _ = fixture_selection(tmp_path)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    # Use a prepared offline plan to test the run gate without a characterization fixture in SQLite.
    monkeypatch.setattr("slpe.cli.collect_definitive.plan_acquisition", lambda *a: {"strata": []})
    with pytest.raises(SystemExit) as err:
        main(["run", "--config", str(cfg)])
    assert err.value.code == 2
    assert not (tmp_path / "output" / "bibliography.sqlite").exists()


def plan(fields=(31,), year_min=2021, year_max=2021):
    return Acquisition(
        fields,
        year_min,
        year_max,
        "exhaustive",
        ("article",),
        min_abstract_tokens=2,
        definitive_metadata=True,
    )


def raw(num, *, field=31, year=2021, doi=None, title=None, language="en"):
    return {
        "id": f"https://openalex.org/W{num}",
        "doi": doi,
        "title": title or f"Paper {num}",
        "publication_year": year,
        "publication_date": f"{year}-03-01",
        "type": "article",
        "primary_topic": {"field": {"id": f"https://openalex.org/fields/{field}"}},
        "topics": [],
        "referenced_works": ["https://openalex.org/W999"],
        "language": language,
        "abstract_inverted_index": {"alpha": [0], "beta": [1]},
        "cited_by_count": 11,
        "locations": [
            {
                "is_oa": True,
                "pdf_url": "https://example.org/article.pdf",
                "license": "cc-by",
                "version": "publishedVersion",
            }
        ],
        "locations_count": 4,
        "has_content": {"pdf": True},
        "content_urls": {"pdf": "https://content.openalex.org/works/W1.pdf"},
    }


def page(rows, count, cursor=None):
    return {"meta": {"count": count, "next_cursor": cursor}, "results": rows}


def contract_for(path, spec):
    return SimpleNamespace(
        plan=spec,
        approval={"proof": "fixture"},
        extensions=(),
        acquisition_identity="verified-demo",
        database=path,
    )


def test_reuse_is_transactional_distinct_from_live_counts_and_metadata_versions(tmp_path):
    source = tmp_path / "sample.sqlite"
    spec = plan()
    with closing(DefinitiveBibliography(source, spec)) as seed:
        seed.bind(contract_for(source, spec))
        seed.commit_page(spec, 31, 2021, "*", None, page([raw(1), raw(2)], 2))
    before = file_sha256(source)
    path = tmp_path / "corpus.sqlite"
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(contract_for(path, spec))
        assert corpus.import_candidates(source, spec, before)["compatible"] == 2
        assert corpus.import_candidates(source, spec, before)["compatible"] == 2
        assert corpus.progress(spec)["valid"] == 0
        corpus.commit_page(
            spec, 31, 2021, "*", None, page([raw(1), raw(2, title="changed"), raw(3)], 3)
        )
        stats = corpus.progress(spec)
        coverage = stats["strata"][0]["coverage_counts"]
        assert stats["valid"] == 3 and stats["semantic_eligible"] == 3
        assert coverage["sample_reobserved_unchanged"] == 1
        assert coverage["sample_reobserved_modified"] == 1
        assert coverage["new_in_scan"] == 1
        assert coverage["potential_pdf"] == 3 and coverage["locations_truncated"] == 3
        record = next(corpus.iter_publications(31))
        assert record["abstract_inverted_index"] == {"alpha": [0], "beta": [1]}
        assert record["cited_by_count_as_of"] and record["content_urls"]["pdf"]
        assert verify_store(corpus)["page_journal"] == "ok"
    assert file_sha256(source) == before


def test_checkpoint_resume_budget_stop_live_status_and_no_early_target(tmp_path):
    class Provider:
        def __init__(self, replies):
            self.replies = iter(replies)
            self.cursors = []

        def get(self, path, args):
            self.cursors.append(args["cursor"])
            assert "from_publication_date:2021-01-01" in args["filter"]
            item = next(self.replies)
            if isinstance(item, Exception):
                raise item
            return item

    spec = plan()
    path = tmp_path / "corpus.sqlite"
    binding = contract_for(path, spec)
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(binding)
        provider = Provider([page([raw(1)], 2, "next"), BudgetStop("quota exhausted")])
        with pytest.raises(BudgetStop):
            corpus.collect(spec, provider)
        with closing(DefinitiveBibliography(path)) as reader:
            observed = status(
                reader,
                binding,
                {"strata": [{"field": 31, "year": 2021, "historical_population": 2}]},
            )
        assert observed["states"] == {"interrupted": 1} and observed["valid"] == 1
        provider = Provider([page([raw(2, language="pt")], 2)])
        corpus.collect(spec, provider)
        progress = corpus.progress(spec)
        assert provider.cursors == ["next"]
        assert progress["valid"] == 2 and progress["semantic_eligible"] == 1
        assert progress["strata"][0]["reconciliation"] == "reconciled"


def test_population_mid_scan_change_recovery_and_later_version(tmp_path):
    spec = plan()
    path = tmp_path / "corpus.sqlite"
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(contract_for(path, spec))
        corpus.commit_page(spec, 31, 2021, "*", None, page([raw(1)], 2, "b"))
        corpus.commit_page(spec, 31, 2021, "b", None, page([], 3, "c"))
        corpus.commit_page(spec, 31, 2021, "c", None, page([raw(2)], 2))
        row = corpus.progress(spec)["strata"][0]
        assert row["coverage_detail"] == "provider_count_changed_within_scan"
        assert corpus.recover({(31, 2021)}, spec) == {(31, 2021)}
        corpus.commit_page(spec, 31, 2021, "*", None, page([raw(1, title="changed"), raw(2)], 2))
        assert corpus.progress(spec)["strata"][0]["reconciliation"] == "reconciled"
        assert corpus.db.execute("SELECT count(*) FROM definitive_pages").fetchone()[0] == 4
        assert (
            corpus.db.execute("SELECT disposition FROM definitive_observations").fetchone()[0]
            == "later_version"
        )
        assert next(corpus.iter_publications(31))["publication"]["title"] == "Paper 1"
        assert verify_store(corpus)["sqlite_integrity"] == "ok"


def test_doi_collision_and_missing_provider_count_are_inconsistent(tmp_path):
    spec = plan()
    path = tmp_path / "corpus.sqlite"
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(contract_for(path, spec))
        corpus.commit_page(
            spec,
            31,
            2021,
            "*",
            None,
            page(
                [raw(1, doi="10.1234/same"), raw(2, doi="10.1234/same")],
                None,
            ),
        )
        row = corpus.progress(spec)["strata"][0]
        assert row["unique_scan_ids"] == 2 and row["accepted"] == 1
        assert row["reconciliation"] == "inconsistent"
        assert row["coverage_detail"] == "missing_provider_count"
        assert (
            corpus.db.execute("SELECT disposition FROM definitive_observations").fetchone()[0]
            == "doi_conflict"
        )


def test_guard_space_live_quota_and_speed_are_explicit(tmp_path):
    stats = lambda _: SimpleNamespace(free=100)
    with pytest.raises(BudgetStop, match="Insufficient disk"):
        guard_disk(tmp_path / "corpus.sqlite", 200, disk_usage=stats)
    assert guard_disk(tmp_path / "corpus.sqlite", 50, disk_usage=stats)["reserve_available"]
    quote = {
        "endpoint_costs_usd": {"list": "0.0001"},
        "daily_budget_usd": "1",
        "daily_remaining_usd": "0.4",
        "daily_used_usd": "0.6",
        "prepaid_balance_usd": "0",
    }
    assert str(quote_terms(quote, Budget())[0]) == "0.0001"
    with pytest.raises(BudgetStop):
        quote_terms({**quote, "prepaid_balance_usd": "0.1"}, Budget())
    assert runtime_estimate(1, 2, 100)["eta_seconds_active_approximate"] is None
    assert runtime_estimate(10, 2, 100)["eta_seconds_active_approximate"] == 20


def test_streaming_semantic_export_is_scoped_and_hashed(tmp_path):
    spec = plan()
    path = tmp_path / "source.sqlite"
    binding = contract_for(path, spec)
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(binding)
        corpus.commit_page(spec, 31, 2021, "*", None, page([raw(1), raw(2, language="pt")], 2))
        out = tmp_path / "semantic.jsonl"
        info = export_records(
            corpus,
            binding,
            out,
            fields=[31],
            start=2021,
            end=2021,
            semantic=True,
            references=True,
            pdf=True,
        )
        assert info["rows"] == 1 and info["sha256"] == file_sha256(out)
        assert json.loads(out.read_text())["publication"]["work_id"] == "W1"


def test_extension_projections_use_focal_scope_and_manifest_checks_output(tmp_path):
    spec = plan(year_min=2021, year_max=2022)
    path = tmp_path / "source.sqlite"
    binding = contract_for(path, spec)
    binding.scope = {"period": [2021, 2021], "cuts": [], "domains": [{"id": 31, "name": "Physics"}]}
    reference = {
        "strata": [
            {"field": 31, "year": 2021, "historical_population": 1},
            {"field": 31, "year": 2022, "historical_population": None},
        ],
        "domains": [
            {
                "field": 31,
                "historical_population": 1,
                "semantic_planning_goal": 1,
                "projected_from_characterization": [
                    {
                        "scenario": "intermediario",
                        "semantic_conditional": "1",
                        "potential_urls_conditional": "1",
                    }
                ],
            }
        ],
    }
    with closing(DefinitiveBibliography(path, spec)) as corpus:
        corpus.bind(binding)
        for n, year in enumerate((2021, 2022), 1):
            corpus.commit_page(spec, 31, year, "*", None, page([raw(n, year=year)], 1))
        diagnostics = verify_store(corpus)
        snap = status(corpus, binding, reference)
        digest = corpus.corpus_sha256()
        manifest = consolidate(tmp_path, binding, snap, reference, diagnostics, digest)
        assert manifest.status == "completed" and snap["valid"] == 2
        comparison = (tmp_path / "projection_comparison.csv").read_text(encoding="utf-8")
        assert "1,1,2021,2021,complete,0.0,0.0" in comparison
        assert verify_artifacts(tmp_path, binding, digest, snap) == "verified"
        assert (
            verify_artifacts(tmp_path, binding, digest, {**snap, "received": 3}) == "stale_database"
        )
        (tmp_path / "domain_summary.csv").write_text("modified", encoding="utf-8")
        with pytest.raises(ValueError, match="failed verification"):
            verify_artifacts(tmp_path, binding, digest, snap)


def test_extension_requires_exact_linkage_to_frozen_decision(tmp_path):
    cfg, _ = fixture_selection(tmp_path)
    contract = load_contract(cfg)
    digest = contract.acquisition_identity
    proof = {
        "selection_approval_sha256": contract.scope["selection_approval_sha256"],
        "scope_sha256": digest,
        "version": "history-v2",
        "period": [2010, 2022],
        "user_reference": "Registro do pesquisador",
        "advisor_reference": "Ata do orientador, item 3",
    }
    extension = tmp_path / "extension.json"
    write(extension, proof)
    config = yaml.safe_load(cfg.read_text())
    config["definitive"]["extension"] = str(extension)
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    revised = load_contract(cfg)
    assert revised.plan.year_min == 2010 and revised.scope["period"] == [2013, 2022]
    assert revised.acquisition_identity == digest
    write(extension, {**proof, "scope_sha256": "another_scope"})
    with pytest.raises(ValueError, match="exact scope"):
        load_contract(cfg)
