"""Offline regressions for production acquisition, planning, and budget policy."""
from __future__ import annotations

import csv
import gzip
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Event

import httpx
import pytest
from test_definitive import Pages, page, plan, work
from test_pdf import _cfg, _downloader

from slpe.cli import collect, run_linkpred
from slpe.collection.acquire import Bibliography, Budget
from slpe.concepts import extract
from slpe.concepts.history import ConceptHistory
from slpe.config import OpenAlexConfig
from slpe.eval.ranking_store import summarize
from slpe.linkpred.planning import concepts_options, determine_sample, resources, select_design
from slpe.networks.semantic import build_semantic_network
from slpe.openalex.budget import BudgetStop, SharedBudget, operation
from slpe.openalex.client import OpenAlexClient


def test_independent_document_targets_and_classification(tmp_path):
    spec = plan(mode="target", target=2, semantic_target_per_year=2)
    with closing(Bibliography(tmp_path / "works.sqlite", spec)) as store:
        store.collect(spec, Pages({
            "*": page([work(1, abstract=False), work(2), work(2)], "next", 5),
            "next": page([work(3), work(4)], count=5),
        }))
        progress = store.progress()
        assert progress["valid"] == 3 and progress["semantic_eligible"] == 2
        assert progress["with_references"] == 0 and progress["potential_pdf"] == 3
        assert progress["full_text_available"] is None
        assert progress["duplicates"] == 1
        assert progress["semantic_ineligibility"] == {"semantic_ineligible_abstract": 1}
        assert {r["purpose"]: r["deficit"] for r in progress["targets"]} == {
            "bibliography": 0, "semantic": 0,
        }
        assert collect.completion(spec, progress) == "completed"


def test_semantic_target_deficit_and_budget_resume(tmp_path):
    spec = plan(mode="target", semantic_target_per_field_year=3)
    path = tmp_path / "works.sqlite"
    with closing(Bibliography(path, spec)) as store:
        with pytest.raises(BudgetStop):
            store.collect(spec, Pages({
                "*": page([work(1), work(2, abstract=False)], "next", 3),
                "next": BudgetStop("daily allowance exhausted"),
            }))
        progress = store.progress()
        assert progress["strata"][0]["reconciliation"] == "interrupted"
        assert progress["targets"][0]["deficit"] == 2
    with closing(Bibliography(path, spec)) as store:
        store.collect(spec, Pages({"next": page([work(3)], count=3)}))
        progress = store.progress()
        assert progress["valid"] == 3 and progress["semantic_eligible"] == 2
        assert progress["targets"][0]["deficit"] == 1
        assert collect.completion(spec, progress) == "exhausted"


def test_recovery_replays_only_inconsistent_stratum_and_resumes(tmp_path):
    spec = plan(year_max=2019)
    path = tmp_path / "works.sqlite"
    with closing(Bibliography(path, spec)) as store:
        store.commit_page(spec, 17, 2018, "*", None, page([work(1)], count=2))
        store.commit_page(spec, 17, 2019, "*", None, page([work(9, 2019)]))
        old = store.progress()
        assert [r["reconciliation"] for r in old["strata"]] == ["inconsistent", "reconciled"]
        selected = store.recover({(17, 2018)}, spec)
        with pytest.raises(BudgetStop):
            store.collect(spec, Pages({"*": page([work(1)], "next", 2),
                                       "next": BudgetStop("quota")}), selected=selected)
    with closing(Bibliography(path, spec)) as store:
        selected = store.recover(set(), spec)
        client = Pages({"next": page([work(2)], count=2)})
        store.collect(spec, client, selected=selected)
        assert client.cursors == ["next"]
        now = store.progress()
        assert now["valid"] == 3 and now["received"] == 4
        assert now["strata"][1] == old["strata"][1]
        assert now["strata"][0]["reasons"] == {"replay_existing": 1}
        assert len(now["strata"][0]["recoveries"]) == 1
        assert collect.completion(spec, now) == "completed"


def test_recovery_retains_ids_missing_from_the_later_provider_view(tmp_path):
    spec = plan()
    with closing(Bibliography(tmp_path / "works.sqlite", spec)) as store:
        store.commit_page(spec, 17, 2018, "*", None, page([work(1)], count=2))
        selected = store.recover(set(), spec)
        store.collect(spec, Pages({"*": page([work(2)], count=1)}), selected=selected)
        frame = store.progress()["strata"][0]
        assert frame["accepted"] == 2 and frame["retained_missing_current_scan"] == 1
        assert frame["reconciliation"] == "inconsistent"


def test_adaptive_sample_and_undefineds():
    base = {"design": "uniform", "size": None, "max_size": None, "min_positives": 50,
            "confidence": .95, "prevalence_error": .001, "prevalence": None}
    adaptive = determine_sample(40_000_000, base, 30_000, past_prevalence=1e-6)
    assert adaptive["requested"] == 50_000_000 and adaptive["size"] == 30_000
    assert math.isclose(adaptive["expected_positives"], .03)
    assert adaptive["warnings"]
    explicit = determine_sample(50, base | {"size": 7}, 40)
    assert explicit["size"] == 7 and explicit["prevalence_source"] is None
    metrics = summarize([(3, 0, 3, 3, 0)], [2])
    assert metrics["metric_status"] == "undefined_no_positives"
    assert metrics["average_precision"] is None and metrics["recall_at_2"] is None
    assert metrics["precision_at_2"] == 0


def test_resource_bounds_report_full_frame(tmp_path, monkeypatch):
    dims = {"universe": 100_000, "known_concepts": 450, "recent_edges": 20,
            "historical_blocked_edges": 40}
    options = {"methods": ["random"], "seeds": [1], "batch_size": 8, "work_budget": 900,
               "minimum_free_disk_mb": 10, "maximum_memory_mb": 10}
    monkeypatch.setattr("slpe.linkpred.planning.shutil.disk_usage", lambda path: type(
        "Disk", (), {"free": 50_000_000}
    )())
    report = resources(dims, options, 2, tmp_path)
    assert report["universe"] == 100_000
    assert select_design("auto", report, "evaluation") == "uniform"
    with pytest.raises(ValueError, match="census"):
        select_design("exhaustive", report, "evaluation")
    with pytest.raises(ValueError, match="scans the universe"):
        select_design("distance", report, "evaluation")
    monkeypatch.setattr("slpe.linkpred.planning.shutil.disk_usage", lambda path: type(
        "Disk", (), {"free": 10}
    )())
    assert not resources(dims, options, 2, tmp_path)["sample_capacity"]


def test_concept_settings_affect_extraction_identity_and_index(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Conflicting"):
        concepts_options({"ngram": 2}, {"ngram": 3})
    migrated = concepts_options(None, {"top_k": 3})
    changed = concepts_options({"max_concepts_per_doc": 2, "ngram": 2}, {})
    seen = []

    def fake_yake(text, *, top_k, ngram, lang, dedup_limit):
        seen.append((top_k, ngram, lang, dedup_limit))
        return ["neural network", "natural language", "artificial intelligence"][:top_k]

    monkeypatch.setattr(extract, "extract_yake", fake_yake)
    a, b = (ConceptHistory.identity("record", **opt) for opt in (migrated, changed))
    assert a != b
    record = {"publication": {"work_id": "W1", "publication_year": 2018,
                              "title": "titles", "abstract": "text"}}
    for signature, options, size in ((a, migrated, 3), (b, changed, 2)):
        with closing(ConceptHistory(tmp_path / signature, "record", **options)) as cache:
            cache.update([record], batch_size=1)
            assert len(next(cache.documents(2018, 2018))) == size
            docs = list(cache.documents(2018, 2018))
            assert dict(cache.network(2018, 2018).edges) == dict(build_semantic_network(docs).edges)
    assert seen == [(3, 3, "en", .9), (2, 2, "en", .9)]


RATE = {"daily_budget_usd": 1, "daily_used_usd": 0, "daily_remaining_usd": 1,
        "prepaid_balance_usd": 0, "endpoint_costs_usd": {"list": "0.0001", "search": "0.001"}}


def safe_client(tmp_path, transport, policy=None):
    if policy is None:
        policy = Budget()
    cfg = OpenAlexConfig("https://api.openalex.org", None, None, 100, 1, 0, 0,
                         1, tmp_path, False, 0)
    return OpenAlexClient(config=cfg, _client=httpx.Client(transport=httpx.MockTransport(transport)),
                          budget=SharedBudget(policy, tmp_path / "usage.sqlite"))


def test_documented_operation_classes_and_closed_routes():
    assert operation("works/W1", {}) == "free"
    assert operation("works/https://doi.org/10.1234/foo", {}) == "free"
    assert operation("fields", {}) == "list"
    assert operation("works", {"group_by": "publication_year"}) == "list"
    assert operation("works", {"filter": "title.search:network"}) == "search"
    assert operation("works", {"sample": 100}) == "list"
    for path, params in (("works/..", {}), ("query", {}), ("works", {"rerank": "true"}),
                         ("works", {"filter": "from_updated_date:2026-01-01"})):
        with pytest.raises(BudgetStop):
            operation(path, params)


@pytest.mark.parametrize("override", [
    {"daily_remaining_usd": 0}, {"prepaid_balance_usd": 1},
    {"endpoint_costs_usd": None}, {"endpoint_costs_usd": {"list": "failure"}},
])
def test_shared_budget_fails_closed_and_allows_singletons(tmp_path, override):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/rate-limit":
            return httpx.Response(200, json={"api_key": "mock-secret", "rate_limit": RATE | override})
        return httpx.Response(200, json={"id": "W1"})

    with safe_client(tmp_path, handler) as client:
        assert client.get_single("works/W1") == {"id": "W1"}
        with pytest.raises(BudgetStop):
            client.count("works")
    assert calls == ["/works/W1", "/rate-limit"]


def test_concurrent_clients_share_the_first_daily_cap_and_reservation(tmp_path):
    active, release = Event(), Event()
    calls = []

    def handler(req):
        if req.url.path == "/rate-limit":
            return httpx.Response(200, json={"rate_limit": RATE})
        calls.append(req.url.path)
        active.set()
        assert release.wait(5)
        return httpx.Response(200, json={"meta": {"count": 1}})

    with (
        safe_client(tmp_path, handler, Budget(daily_usd="0.0001")) as first,
        safe_client(tmp_path, handler) as second,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        a = pool.submit(first.count, "works")
        assert active.wait(5)
        b = pool.submit(second.count, "works")
        release.set()
        assert a.result(timeout=5) == 1
        with pytest.raises(BudgetStop, match="Shared daily"):
            b.result(timeout=5)
    assert calls == ["/works"]


def test_pdf_redirect_never_bypasses_shared_openalex_accounting(tmp_path):
    calls = []

    def handler(req):
        calls.append(req.url.host)
        return httpx.Response(302, headers={"location": "https://content.openalex.org/works/W1.pdf"})

    with _downloader(_cfg(tmp_path), handler) as pdf:
        assert pdf._download_bytes("https://publisher.example/work.pdf")[2] == "openalex_content_route_blocked"
    assert calls == ["publisher.example"]


def test_operational_ranking_has_no_future_labels_and_plan_is_separate(tmp_path, monkeypatch):
    db = tmp_path / "works.sqlite"
    spec = plan(year_min=2017)
    with closing(Bibliography(db, spec)) as store:
        for year, names in ((2017, ["alpha", "gamma", "beta"]),
                            (2018, ["alpha gamma"])):
            store.commit_page(spec, 17, year, "*", None, page([
                work(year * 100 + i, year, title=name) for i, name in enumerate(names)
            ]))
    monkeypatch.setattr(extract, "extract_document_concepts", lambda title, abstract, **kwargs: title.split())
    cfg = tmp_path / "config.yml"
    cfg.write_text("""
temporal:
  full_history_start: 2017
  history_window_years: 1
  emergence_horizon_years: 1
  cuts:
    - {name: early, history_start: 2017, cut: 2017, emergence_year: 2018}
    - {name: late, history_start: 2018, cut: 2018, emergence_year: 2019}
link_prediction:
  methods: [random, logistic_regression]
  min_concept_docs: 1
  evaluation: {design: uniform, size: 1}
  operational: {design: exhaustive}
  training: {design: retrospective, size: 2}
""", encoding="utf-8")
    original = ConceptHistory.positives

    def guarded(history, start, cut, end, eligible, **kwargs):
        assert end <= 2018, "Operational run accessed the future after the prediction cut"
        return original(history, start, cut, end, eligible, **kwargs)

    monkeypatch.setattr(ConceptHistory, "positives", guarded)
    monkeypatch.chdir(tmp_path)
    flags = ["--config", str(cfg), "--bibliography", str(db), "--field", "17",
             "--operational", "late"]
    assert run_linkpred.main([*flags, "--plan"]) == 0
    assert run_linkpred.main(flags) == 0
    out, = [p for p in (tmp_path / "results" / "linkpred").iterdir()
            if (p / "late.operational.jsonl").exists()]
    with gzip.open(out / "late.candidates.csv.gz", "rt", encoding="utf-8") as stream:
        candidates = list(csv.DictReader(stream))
    assert candidates and all("label" not in row for row in candidates)
    snapshot = json.loads((out / "manifest.json").read_text())
    assert snapshot["stats"]["cuts"][0]["training"]["state"] == "trained"
    assert snapshot["stats"]["cuts"][-1]["universe_positives"] is None


def test_technical_ingestion_of_100000_synthetic_publications(tmp_path, capsys):
    class Generated:
        def get(self, endpoint, params):
            offset = 0 if params["cursor"] == "*" else int(params["cursor"])
            end = min(offset + 100, 100_000)
            return page([work(i + 1, abstract=False) for i in range(offset, end)],
                        str(end) if end < 100_000 else None, 100_000)

    spec = plan()
    path = tmp_path / "works.sqlite"
    start = time.perf_counter()
    with closing(Bibliography(path, spec)) as store:
        store.collect(spec, Generated())
        status = store.progress()
        store.validate_checkpoint()
        assert status["valid"] == status["received"] == 100_000
        assert status["strata"][0]["pages"] == 1000
        assert collect.completion(spec, status) == "completed"
    with capsys.disabled():
        print(f"\nSynthetic SQLite ingestion: 100000 rows, 1000 pages, "
              f"{time.perf_counter() - start:.2f} s, {path.stat().st_size} bytes")



def test_factory_configures_guard_and_budget_cli_omits_credentials(tmp_path, monkeypatch, capsys):
    from slpe.openalex import budget as budget_module
    from slpe.openalex import client as client_module

    key = "credential-for-fixture-only"
    calls = []
    original_client = httpx.Client
    original_budget_init = SharedBudget.__init__

    def handler(request):
        calls.append(request.url.path)
        assert request.headers["Authorization"] == f"Bearer {key}"
        assert key not in str(request.url)
        if request.url.path == "/rate-limit":
            return httpx.Response(200, json={"api_key": key, "rate_limit": RATE})
        return httpx.Response(200, json={"group_by": []})

    def fake_httpx(**kwargs):
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    def local_budget(instance, policy, location=None):
        original_budget_init(instance, policy, tmp_path / "budget-test.sqlite")

    monkeypatch.setattr(client_module.httpx, "Client", fake_httpx)
    monkeypatch.setattr(budget_module.SharedBudget, "__init__", local_budget)
    monkeypatch.setenv("OPENALEX_API_KEY", key)
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "config.yml"
    cfg.write_text("openalex: {cache_enabled: false, min_interval_seconds: 0}", encoding="utf-8")
    assert collect.main(["budget", "--config", str(cfg)]) == 0
    text = capsys.readouterr().out
    assert key not in text and json.loads(text)["provider"]["daily_remaining_usd"] == "1"
    from slpe.config import load_config

    with OpenAlexClient.from_config(load_config(cfg).openalex) as client:
        assert client.group_by("works", "publication_year") == []
    assert calls == ["/rate-limit", "/rate-limit", "/works"]


def test_shared_policy_rechecks_a_retry_and_keeps_the_first_reservation(tmp_path):
    calls = []
    usable = [True]

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/rate-limit":
            terms = RATE | {"daily_remaining_usd": int(usable[0])}
            return httpx.Response(200, json={"rate_limit": terms})
        usable[0] = False
        return httpx.Response(503, json={"reason": "transient"})

    with safe_client(tmp_path, handler) as client:
        client.config = replace(client.config, max_retries=2)
        with pytest.raises(BudgetStop, match="daily budget"):
            client.count("works")
        assert client.stats.estimated_reserved_usd == "0.0001"
        assert client.stats.n_retries == 1
    assert calls == ["/rate-limit", "/works", "/rate-limit"]
