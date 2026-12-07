import csv
import gzip
import json
from contextlib import closing, nullcontext
from dataclasses import replace
from types import SimpleNamespace

import networkx as nx
import pytest

from slpe.cli import collect, run_linkpred
from slpe.cli.consolidate import consolidate
from slpe.collection.acquire import (
    Acquisition,
    AcquisitionBudget,
    Bibliography,
    Budget,
    BudgetStop,
)
from slpe.concepts.history import ConceptHistory
from slpe.config import TemporalConfig
from slpe.eval.metrics import evaluate_method
from slpe.eval.ranking_store import summarize
from slpe.manifest import RunManifest, stable_sha256
from slpe.networks.novelty import NoveltyLedger
from slpe.pairs.candidates import CandidateUniverse


def work(n, year=2018, *, doi=None, title="usable", abstract=True):
    return {
        "id": f"https://openalex.org/W{n}", "doi": doi, "title": title,
        "publication_year": year, "publication_date": f"{year}-01-01", "language": "en",
        "type": "article", "primary_topic": {"field": {"id": "https://openalex.org/fields/17"}},
        "abstract_inverted_index": {"word": list(range(25))} if abstract else None,
        "locations": [{"pdf_url": "https://example.org/file.pdf", "license": "cc-by",
                       "version": "publishedVersion"}],
        "has_content": {"pdf": True},
    }


def plan(**changes):
    return replace(Acquisition((17,), 2018, 2018, "exhaustive", ("article",)), **changes)


def page(rows, cursor=None, count=None):
    return {"meta": {"count": len(rows) if count is None else count, "next_cursor": cursor},
            "results": rows}


class Pages:
    def __init__(self, data):
        self.data = data
        self.cursors = []

    def get(self, endpoint, params):
        assert endpoint == "works" and params["per_page"] <= 100
        cursor = params["cursor"]
        self.cursors.append(cursor)
        response = self.data[cursor]
        if isinstance(response, BaseException):
            raise response
        return response


def test_target_replaces_invalid_and_duplicate_and_preserves_access(tmp_path):
    spec = plan(mode="target", target=3)
    database = tmp_path / "b.sqlite"
    with closing(Bibliography(database, spec)) as store:
        pages = Pages({
            "*": page([work(1, doi="https://doi.org/10.1234/A"), work(2, title=" ")], "b", 7),
            "b": page([work(1), work(3, doi="DOI:10.1234/a"), work(4, abstract=False)], "c", 7),
            "c": page([work(5), work(6)], count=7),
        })
        store.collect(spec, pages)
        progress = store.progress()
        assert progress["valid"] == 3
        assert progress["semantic_eligible"] == 2
        assert progress["reasons"] == {
            "after_target": 1, "duplicate_doi": 1, "duplicate_id": 1, "invalid_title": 1,
        }
        assert collect.completion(spec, progress) == "completed"
        assert next(store.iter_publications(17))["locations"][0]["license"] == "cc-by"
        assert store.db.execute("SELECT * FROM aliases").fetchone()["canonical"] == "W1"
        store.collect(spec, Pages({}))
        assert store.progress() == progress


def test_exhaustive_interruption_and_page_rollback(tmp_path, monkeypatch):
    database = tmp_path / "b.sqlite"
    spec = plan()
    with closing(Bibliography(database, spec)) as store:
        pages = Pages({"*": page([work(1)], "b", 3), "b": KeyboardInterrupt()})
        with pytest.raises(KeyboardInterrupt):
            store.collect(spec, pages)
        assert store.progress()["valid"] == 1
    with closing(Bibliography(database, spec)) as store:
        original = store.accept

        def fail_second(*args):
            if args[1]["id"].endswith("W3"):
                raise OSError("fault after first successful write in the page")
            return original(*args)

        with monkeypatch.context() as patch:
            patch.setattr(store, "accept", fail_second)
            with pytest.raises(OSError):
                store.collect(spec, Pages({"b": page([work(2), work(3)], count=3)}))
        assert store.progress()["valid"] == 1
        with pytest.raises(Exception, match="cursor repeated"):
            store.collect(spec, Pages({"b": page([work(2)], "b", 3)}))
        assert store.progress()["valid"] == 1
        pages = Pages({"b": page([work(2), work(3)], count=3)})
        store.collect(spec, pages)
        assert pages.cursors == ["b"]
        assert collect.completion(spec, store.progress()) == "completed"
        assert store.progress()["valid"] == 3
    with pytest.raises(ValueError, match="options differ"):
        Bibliography(database, plan(languages=("de",)))
    with pytest.raises(ValueError, match="Use extend"):
        Bibliography(database, plan(year_min=2017))
    with closing(Bibliography(database, plan(year_min=2017), extend=True)) as store:
        assert store.progress()["valid"] == 3
        assert store.progress()["strata"][0]["status"] == "pending"


@pytest.mark.parametrize("target", ["target_per_field", "target_per_year", "target_per_field_year"])
def test_target_reports_exhaustion(tmp_path, target):
    spec = plan(mode="target", **{target: 2})
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store:
        store.collect(spec, Pages({"*": page([work(1)])}))
        assert collect.completion(spec, store.progress()) == "exhausted"


def test_budget_fails_closed_and_preserves_request_limit(tmp_path):
    rate = {"daily_budget_usd": 1, "daily_used_usd": 0, "daily_remaining_usd": 1,
            "prepaid_balance_usd": 0, "endpoint_costs_usd": {"list": "0.0001"}}
    spec = plan()
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store:
        client = SimpleNamespace(get=lambda endpoint: {"rate_limit": rate})
        gate = AcquisitionBudget(client, store, Budget(run_usd="0.0001"), "run")
        gate("works")
        with pytest.raises(BudgetStop, match="execution budget"):
            gate("works")
        limited = AcquisitionBudget(client, store, Budget(request_limit=1), "limited")
        limited("rate-limit")
        with pytest.raises(BudgetStop, match="request limit"):
            limited("works")
        rate.pop("endpoint_costs_usd")
        with pytest.raises(BudgetStop, match="verifiable"):
            gate("works")
        rate["endpoint_costs_usd"] = {"list": "0.0001"}
        rate["prepaid_balance_usd"] = 1
        with pytest.raises(BudgetStop, match="verified free"):
            gate("works")
        assert store.progress()["requests_reserved"] == 2


def test_candidate_designs_share_eligibility_and_outcome_free_selection():
    ledger = NoveltyLedger()
    ledger.add_document(["a", "b"])
    for concept in ["c", "d", "e", "f", "outside"]:
        ledger.add_document([concept])
    graph = nx.Graph([("a", "b"), ("b", "c")])
    graph.add_node("d")
    positive = {frozenset(("a", "d")), frozenset(("e", "outside"))}
    universe = CandidateUniverse(ledger, graph, set("abcdef"))
    census = {(p.a, p.b): p for p in universe.enumerate(positive)}
    assert len(census) == universe.size == 14
    assert ("a", "b") not in census and sum(p.label for p in census.values()) == 1
    assert census["a", "d"].isolated_endpoints == 1
    assert census["a", "d"].same_component is False
    assert census["d", "e"].active_endpoints == 1
    assert census["e", "f"].same_community is None
    assert all(a < b for a, b in census)
    for design in ("uniform", "distance", "community", "distance_community", "retrospective"):
        first = universe.sample(positive, 2, seed=7, design=design)
        assert first == universe.sample(positive, 2, seed=7, design=design)
        assert len(first) == len({(p.a, p.b) for p in first})
        assert all((p.a, p.b) in census and 0 < p.inclusion_prob <= 1 for p in first)
        if design != "retrospective":
            other = universe.sample(set(), 2, seed=7, design=design)
            assert [(p.a, p.b, p.inclusion_prob) for p in first] == [
                (p.a, p.b, p.inclusion_prob) for p in other
            ]
        else:
            assert [p.inclusion_prob for p in first if p.label] == [1]
            assert all(p.inclusion_prob == 2 / 13 for p in first if not p.label)
    assert all(p.inclusion_prob == 2 / 14 for p in universe.sample(positive, 2))


def test_rankings_match_existing_tie_metrics_and_report_ipw():
    ranks = summarize([(2, 1, 1, 4, 1), (2, 1, 1, 2, 1)], [1, 3])
    reference = evaluate_method([1, 0, 1, 0], [1, 1, 0, 0], ks=(1, 3))
    for key in ("precision_at_1", "recall_at_1", "precision_at_3", "recall_at_3"):
        assert ranks[key] == pytest.approx(reference[key], abs=1e-5)
    assert ranks["average_precision"] == reference["auprc"] == 0.5
    assert ranks["ipw_prevalence"] == pytest.approx(2 / 6)
    assert ranks["coverage"] == 0.5


def test_training_horizons():
    temporal = TemporalConfig(2, 2, 3, ())
    assert not run_linkpred.training_ready(2018, 2019, temporal)
    assert run_linkpred.training_ready(2018, 2020, temporal)
    assert not run_linkpred.training_ready(2018, 2022, temporal, include_disruption=True)
    assert run_linkpred.training_ready(2018, 2023, temporal, include_disruption=True)


def test_concept_cache_expands_without_reextracting_documents(tmp_path, monkeypatch):
    calls = []

    def extract(title, abstract, **args):
        calls.append(title)
        return title.split()

    monkeypatch.setattr("slpe.concepts.extract.extract_document_concepts", extract)
    records = [
        {"publication": {"work_id": "W1", "publication_year": 2016,
                         "title": "alpha beta", "abstract": ""}},
        {"publication": {"work_id": "W2", "publication_year": 2018,
                         "title": "alpha gamma", "abstract": ""}},
    ]
    path = tmp_path / "concepts.sqlite"
    with closing(ConceptHistory(path, "source", top_k=12, ngram=3)) as history:
        history.update(records[1:], batch_size=1)
        history.update(records, batch_size=1)
        assert calls == ["alpha gamma", "alpha beta"]
        assert history.ledger(2016, 2017).has_cooccurred("alpha", "beta")
        assert not history.ledger(2017, 2018).has_cooccurred("alpha", "beta")
        assert history.positives(2016, 2017, 2018, {"alpha", "beta"}) == set()
    with pytest.raises(ValueError, match="Incompatible"):
        ConceptHistory(path, "source", top_k=13, ngram=3)


def test_offline_linkpred_and_consolidation(tmp_path, monkeypatch):
    run = tmp_path / "b.sqlite"
    spec = plan(year_min=2015, year_max=2018)
    with closing(Bibliography(run, spec)) as store:
        data = {
            2015: [work(1, 2015, title="alpha beta")],
            2016: [work(2, 2016, title="alpha"), work(3, 2016, title="gamma")],
            2017: [work(4, 2017, title="alpha gamma"),
                   work(5, 2017, title="alpha beta future")],
            2018: [work(6, 2018, title="beta gamma future")],
        }
        for year, docs in data.items():
            store.commit_page(spec, 17, year, "*", None, page(docs))
    monkeypatch.setattr("slpe.concepts.extract.extract_document_concepts",
                        lambda title, abstract, **kwargs: title.split())
    cfg = tmp_path / "test.yaml"
    cfg.write_text("""
temporal:
  full_history_start: 2015
  history_window_years: 1
  emergence_horizon_years: 1
  cuts:
    - {name: a, history_start: 2016, cut: 2016, emergence_year: 2017}
    - {name: b, history_start: 2017, cut: 2017, emergence_year: 2018}
link_prediction:
  design: exhaustive
  batch_size: 1
  min_concept_docs: 1
  methods: [random, common_neighbors, logistic_regression]
  seeds: [2, 3]
""", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert run_linkpred.main(["--config", str(cfg), "--bibliography", str(run), "--field", "17"]) == 0
    out, = (tmp_path / "results" / "linkpred").iterdir()
    with gzip.open(out / "a.candidates.csv.gz", "rt", encoding="utf-8") as stream:
        candidates = list(csv.DictReader(stream))
    assert {(p["a"], p["b"], p["label"]) for p in candidates} == {
        ("alpha", "gamma", "1"), ("beta", "gamma", "0"),
    }
    rows = [json.loads(line) for line in (out / "rankings.jsonl").read_text().splitlines()]
    assert any(r["method"] == "logistic_regression" and r["cut"] == "b" for r in rows)
    assert not any(r["method"] == "logistic_regression" and r["cut"] == "a" for r in rows)
    plots = tmp_path / "plots"
    assert consolidate([out], tmp_path / "comparison.csv", plot_dir=plots) > 0
    assert len(list(plots.glob("*.png"))) == 2
    with (out / "rankings.jsonl").open("a") as stream:
        stream.write("{}\n")
    with pytest.raises(ValueError, match="modified result"):
        consolidate([out], tmp_path / "bad.csv")


def test_manifest_hashes_sanitized_effective_configuration(tmp_path):
    config = {"seed": 30, "api_key": "secret", "nested": {"access_token": "secret2", "k": 5}}
    manifest = RunManifest("test", config=config)
    output = manifest.write(tmp_path / "manifest.json").read_text()
    data = json.loads(output)
    assert "secret" not in output
    assert data["config_sha256"] == stable_sha256({"seed": 30, "nested": {"k": 5}})
    assert data["run_id"] and data["status"] == "completed"



def test_probability_draw_uses_reconciled_population(tmp_path):
    spec = plan()
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store:
        store.collect(spec, Pages({"*": page([work(i) for i in range(1, 31)])}))
        draws = list(store.probability_sample(6, seed=5, by_field_year=True))
        assert draws == list(store.probability_sample(6, seed=5, by_field_year=True))
        assert len({row["work_id"] for row in draws}) == 6
        assert all(row["inclusion_probability"] == 0.2 for row in draws)


def test_retries_recheck_live_budget_and_do_not_cache_rate_response(tmp_path):
    import httpx

    from slpe.config import OpenAlexConfig
    from slpe.openalex.client import OpenAlexClient, OpenAlexError

    responses = iter([503, 200, 403])
    calls = []
    key = "example-secret-test"
    rate = {"daily_budget_usd": 1, "daily_used_usd": 0, "daily_remaining_usd": 1,
            "prepaid_balance_usd": 0, "endpoint_costs_usd": {"list": "0.0001"}}

    def transport(request):
        calls.append(request.url.path)
        assert request.url.params["api_key"] == key
        if request.url.path == "/rate-limit":
            return httpx.Response(200, json={"rate_limit": rate, "api_key": key})
        status = next(responses)
        return httpx.Response(status, json={"api_key": key},
                              headers={"X-RateLimit-Credits-Used": "1"} if status == 200 else {})

    cfg = OpenAlexConfig("https://api.openalex.org", None, key, 100, 2, 0, 0,
                         1, tmp_path, False, 0)
    spec = plan()
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store, httpx.Client(
        transport=httpx.MockTransport(transport)
    ) as http:
        client = OpenAlexClient(config=cfg, _client=http)
        client.before_request = AcquisitionBudget(client, store, Budget(), "test")
        client.get("works")
        assert calls == ["/rate-limit", "/works"] * 2
        assert client.stats.reported_credits_used == 1
        with pytest.raises(OpenAlexError, match="HTTP 403 for works") as error:
            client.get("works")
        assert key not in str(error.value) and store.progress()["requests_reserved"] == 6
        client.config = replace(cfg, cache_enabled=True)
        client.get("rate-limit")
        assert list(tmp_path.glob("*.json")) == []


def test_many_incremental_pages_keep_python_memory_bounded(tmp_path):
    import tracemalloc

    class GeneratedPages:
        def __init__(self, total):
            self.total = total

        def get(self, endpoint, params):
            offset = 0 if params["cursor"] == "*" else int(params["cursor"])
            end = min(offset + 40, self.total)
            return page([work(i + 1) for i in range(offset, end)],
                        str(end) if end < self.total else None, self.total)

    peaks = []
    for n in (120, 2400):
        spec = plan()
        with closing(Bibliography(tmp_path / f"b{n}.sqlite", spec)) as store:
            tracemalloc.start()
            try:
                store.collect(spec, GeneratedPages(n))
                peaks.append(tracemalloc.get_traced_memory()[1])
            finally:
                tracemalloc.stop()
            assert store.progress()["valid"] == n
    assert peaks[1] < peaks[0] * 4 + 100_000



def test_malformed_abstract_remains_bibliographic_when_optional(tmp_path):
    record = work(1)
    record["abstract_inverted_index"] = {"word": 29}
    spec = plan()
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store:
        store.collect(spec, Pages({"*": page([record])}))
        progress = store.progress()
        assert progress["valid"] == 1
        assert progress["semantic_eligible"] == 0
        assert next(store.iter_publications(17))["abstract_index_malformed"] is True



def test_resume_refuses_inconsistent_checkpoint_before_network(tmp_path):
    spec = plan()
    with closing(Bibliography(tmp_path / "b.sqlite", spec)) as store:
        with store.db:
            store.db.execute("UPDATE strata SET accepted=500")
        with pytest.raises(ValueError, match="Inconsistent acquisition checkpoint"):
            store.collect(spec, Pages({}))



def test_collect_cli_records_interruption_and_successful_resume(tmp_path, monkeypatch, capsys):
    from slpe.openalex.client import OpenAlexTemporaryError, RequestStats

    cfg = tmp_path / "config.yaml"
    cfg.write_text("""
acquisition:
  mode: exhaustive
  fields: [17]
  year_min: 2018
  year_max: 2018
""", encoding="utf-8")
    clients = iter([
        Pages({"*": page([work(1)], "next", 2), "next": OpenAlexTemporaryError("test downtime")}),
        Pages({"next": page([work(2)], count=2)}),
    ])

    def client_factory(config):
        client = next(clients)
        client.stats = RequestStats()
        return nullcontext(client)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENALEX_API_KEY", "test-key-which-must-not-be-logged")
    monkeypatch.setattr(collect.OpenAlexClient, "from_config", client_factory)
    flags = ["--config", str(cfg)]
    assert collect.main(["run", *flags]) == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "interrupted"
    assert summary["collection"]["valid"] == 1
    assert collect.main(["status", *flags]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["latest_run"]["status"] == "interrupted"
    assert status["latest_run"]["detail"] == "test downtime"
    assert collect.main(["resume", *flags]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "completed"
    assert summary["collection"]["valid"] == 2
    results = sorted((tmp_path / "results").glob("collection_*.manifest.json"))
    assert len(results) == 2
    assert all("test-key-which-must-not-be-logged" not in p.read_text() for p in results)
