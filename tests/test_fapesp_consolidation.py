import json

import pandas as pd
import pytest
from test_fapesp_v2 import GRAPH, FakeCitations

from slpe.citations.store import CitationStore
from slpe.cli import fapesp_v2_bibliometrics as bibliometrics
from slpe.cli import fapesp_v2_disruption as disruption
from slpe.cli import fapesp_v2_figures as figures
from slpe.cli import fapesp_v2_linkpred as linkpred
from slpe.cli.fapesp_v2_artifacts import destination
from slpe.manifest import RunManifest
from slpe.openalex.budget import BudgetStop
from slpe.verify_runs import run_problems


@pytest.fixture
def store(tmp_path):
    with CitationStore(tmp_path / "citacoes.sqlite") as opened:
        yield opened


def add(store, references, **options):
    store.add_work("W", "2018-01-01", references, origin="api", **options)


def versions(store):
    return store.db.execute("SELECT removed,added FROM reference_versions").fetchall()


def test_complete_list_replaces_stale_relations_and_keeps_the_difference(store):
    add(store, ["A", "B"], data_version="2026-01-01")
    add(store, ["B", "C"], data_version="2026-02-01")
    assert store.references("W") == {"B", "C"}
    assert [(json.loads(r), json.loads(a)) for r, a in versions(store)] == [(["A"], ["C"])]


def test_partial_unknown_or_older_lists_never_delete(store):
    add(store, ["A", "B"], data_version="2026-02-01")
    add(store, None)
    add(store, [])                                   # empty without a declared count
    add(store, ["C"], declared=2)                    # shorter than declared: partial
    assert store.references("W") == {"A", "B", "C"}
    add(store, ["Z"], data_version="2026-01-01")     # older than the stored version
    assert store.references("W") == {"A", "B", "C"}
    add(store, [], declared=0, data_version="2026-03-01")
    assert store.references("W") == set()


def test_replacement_is_atomic(store):
    add(store, ["A"])
    store.db.commit()
    store.db.execute("CREATE TRIGGER stop BEFORE INSERT ON citations "
                     "BEGIN SELECT RAISE(ABORT,'stop'); END")
    with pytest.raises(Exception, match="stop"):
        add(store, ["B"])
    assert store.references("W") == {"A"} and versions(store) == []


REFERENCES = [f"R{i:03d}" for i in range(150)]


def large_graph(citers=250):
    graph = {r: ("2000-01-01", []) for r in REFERENCES}
    graph["F"] = ("2018-06-15", REFERENCES)
    graph |= {f"C{i}": ("2019-01-01", ["R000", "R149"]) for i in range(citers)}
    return graph


def large(store, client, **options):
    return disruption.measure(store, client, "F", "2018-06-15", REFERENCES, len(REFERENCES), **options)


def test_large_bibliography_advances_a_few_pages_per_run(store):
    client = FakeCitations(large_graph())            # three pages per batch of references
    first = large(store, client)
    pending = first["n_r_estimated_pages"]
    assert disruption.outcome(first) == "partial_budget" and first["di1_h3"] is None
    remaining = [pending]
    for _ in range(20):
        record = large(store, client, list_large=True, allowance={"pages": 2})
        if record["status"] == "measured":
            break
        remaining.append(record["n_r_estimated_pages"])
    assert record["status"] == "measured" and record["n_r_h3"] == 250
    assert remaining == [6, 4, 2]
    # a finished union costs nothing, even with no allowance left
    again = large(store, client, list_large=True, allowance={"pages": 0})
    assert again["status"] == "measured"


def test_read_only_store_requests_and_writes_nothing(tmp_path):
    path = tmp_path / "s.sqlite"
    with CitationStore(path) as writable:
        measured = disruption.measure(writable, FakeCitations(GRAPH), "F", "2018-06-15",
                                      ["R1", "R2"], 2)
    before = path.read_bytes()
    with CitationStore(path, read_only=True) as stored:
        again = disruption.measure(stored, disruption.Offline(), "F", "2018-06-15", ["R1", "R2"], 2,
                                   known_resolved=2)
        assert again["n_r_h3"] == measured["n_r_h3"] and again["di1_h5"] == measured["di1_h5"]
        need = disruption.missing_requests(stored, "F", "2018-06-15", ["R1", "R2"], 2, 3, resolved=2)
        assert not any(need.values())
        with pytest.raises(BudgetStop):
            stored.citers(disruption.Offline(), ["R9"], "2018-01-01", "2019-01-01")
    assert path.read_bytes() == before


def test_reference_identifiers_are_looked_up_once(store):
    client = FakeCitations(GRAPH)
    assert disruption.resolve_references(store, client, ["R1", "MISSING"]) == 1
    calls = len(client.calls)
    assert disruption.resolve_references(store, client, ["R1", "MISSING", "R2"]) == 2
    assert len(client.calls) == calls + 1
    assert "MISSING" not in client.calls[-1][1]["filter"]


@pytest.mark.parametrize("quality,status,expected", [
    ("complete", "measured", "retrieval_complete"),
    ("not_measurable", "pending_budget", "partial_budget"),
    ("not_measurable", "no_references", "not_measurable_coverage"),
    ("not_measurable", "request_failed", "retrieval_failed"),
    ("complete", "n_r_inconsistent", "inconsistent_source_data"),
])
def test_outcomes_separate_budget_from_coverage(quality, status, expected):
    assert disruption.outcome({"quality": quality, "status": status}) == expected


def test_stratified_audit_skips_what_was_audited():
    records = [{"work": w, "field": f, "quality": "complete", "references_ids": n,
                "n_r_h3": 1, "n_r_h5": 2}
               for w, f, n in (("a", 31, 5), ("b", 31, 8), ("c", 31, 150), ("d", 26, 40))]
    chosen = disruption.audit_candidates(records, {("c", 3)}, per_stratum=1)
    keys = [key for key, _ in chosen]
    assert len(keys) == len(set(keys)) == 5
    assert (31, 3, "101+") not in keys and (31, 5, "101+") in keys


def test_new_runs_never_write_over_the_first_pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(disruption, "require_definitive", lambda *_: None)
    with pytest.raises(SystemExit):
        disruption.main(["run", "--offline", "--root", str(tmp_path),
                         "--output", str(tmp_path / "disrupcao")])
    folder = tmp_path / "saida"
    folder.mkdir()
    (folder / "manifest.json").write_text('{"run_id": "abc"}', encoding="utf-8")
    (folder / "x.csv").write_text("a\n1\n", encoding="utf-8")
    assert (disruption.preserve(folder) / "x.csv").read_text(encoding="utf-8") == "a\n1\n"


def finished_run(folder, status="completed", identifiers=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metricas.csv").write_text("x\n1\n", encoding="utf-8")
    manifest = RunManifest("t", config={"cut": 2017})
    manifest.status = status
    manifest.identifiers.update(identifiers or {"input": "a"})
    manifest.hash_artifacts({"metricas.csv": folder / "metricas.csv"})
    return manifest.write(folder / "manifest.json")


def test_a_manifest_alone_does_not_make_a_run_reusable(tmp_path):
    path = finished_run(tmp_path / "ok")
    assert run_problems(path, identifiers={"input": "a"}, config={"cut": 2017}) == []
    assert run_problems(path, identifiers={"input": "b"}) == ["identifiers.input differs"]
    assert run_problems(path, require=("rede.csv",)) == ["artifact rede.csv is not recorded"]
    (tmp_path / "ok" / "metricas.csv").write_text("x\n2\n", encoding="utf-8")
    assert run_problems(path) == ["artifact metricas.csv is missing or changed"]
    assert run_problems(finished_run(tmp_path / "half", "interrupted")) == ["status is 'interrupted'"]


def test_ratios_have_distinct_names():
    raw = pd.DataFrame({
        "field": 31, "cut": 2017, "method": ["adamic_adar", "popularity", "preferential_attachment"],
        "average_precision": [0.4, 0.2, 0.1], "lift_over_prevalence": [40.0, 20.0, 10.0],
        "lift_over_random_expectation": [39.0, 19.5, 9.75]})
    table = figures.add_ratios(raw, ["field", "cut"])
    assert not any(c.startswith("lift_") for c in table.columns)
    first = table.iloc[0]
    assert (first.ap_over_prevalence, first.ap_over_expected_random, first.ap_over_popularity) == (40, 39, 2)


def test_different_universes_are_not_directly_comparable():
    def net(universe):
        return pd.DataFrame([{"field": f, "cut": c, "universe": universe, "positives": 3,
                              "prevalence": 3 / universe}
                             for f in figures.FIELDS for c in figures.CUTS])

    assert not figures.comparability({"a": net(10), "b": net(20)}).directly_comparable.any()
    assert figures.comparability({"a": net(10), "b": net(10)}).directly_comparable.all()


def test_paired_sets_and_all_four_coverage():
    names = bibliometrics.columns(3) + bibliometrics.columns(5)
    pubs = pd.DataFrame([{"field": 31, "quality": "complete", **{n: 0.0 for n in names}},
                         {"field": 31, "quality": "complete", **{n: 1.0 for n in names},
                          "di5_nor_h3": float("nan")}])
    sets = dict(bibliometrics.common_sets(pubs, 3))
    assert [len(sets[k]) for k in ("disponivel", "comum", "comum_3_e_5")] == [2, 1, 1]
    links = pubs.assign(**{f"{n}_all_publications": pubs[n] for n in names})
    cover = bibliometrics.coverage(pubs.assign(linked_line_share=1.0), {"principal": links})
    row = cover[(cover.field == "todas") & (cover.horizon == 3)].set_index("variant")
    assert row.publications_measurable["DI1"] == 2
    assert row.publications_measurable["todas as quatro"] == 1
    summary = bibliometrics.describe(pubs.di1_h3)
    assert (summary["n"], summary["share_zero"], summary["share_extreme"]) == (2, 0.5, 0.5)
    assert bibliometrics.spearman(pubs.di1_h3, pubs.di5_h3) == (2, None)


def test_verification_covers_every_configuration(tmp_path):
    for configuration in figures.ALL:
        expected = linkpred.destination(
            tmp_path, {"corrigida": "main", "original": "original"}.get(configuration, "ablation"),
            configuration)[1]
        assert linkpred.linkpred_root(tmp_path, configuration) == expected


def test_package_never_takes_databases(tmp_path):
    for name in ("citacoes.sqlite", "indice.abc.tmp", "x.sqlite-wal"):
        assert destination(tmp_path / name, 10) == "local"
