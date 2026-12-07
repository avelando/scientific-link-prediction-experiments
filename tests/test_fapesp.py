import json
import random
import sqlite3
from itertools import combinations, groupby

import networkx as nx
import numpy as np

from slpe.cli.fapesp_disruption import measure, references_of
from slpe.disruption.index import count_citers, disruption
from slpe.eval.ranking_store import summarize
from slpe.linkpred.exact import ExactScorer
from slpe.linkpred.methods import METHODS
from slpe.networks.novelty import NoveltyLedger
from slpe.pairs.candidates import (
    DIST_ABSENT,
    DIST_DISCONNECTED,
    DIST_FAR,
    CandidateUniverse,
    distance_class,
    sample_candidate_pairs,
)


def test_distance_classes_are_distinct():
    values = [2, 5, 6, DIST_FAR, DIST_DISCONNECTED, DIST_ABSENT]
    assert [distance_class(v, 5) for v in values] == [
        "2", "5", ">5", ">5", "disconnected", "absent"]


def build_universe():
    ledger = NoveltyLedger()
    path = [f"n{i}" for i in range(8)]
    documents = [[a, b] for a, b in zip(path, path[1:])] + [["x", "y"], ["gone"]]
    for terms in documents:
        ledger.add_document(terms) if hasattr(ledger, "add_document") else ledger.add(terms)
    graph = nx.Graph([*zip(path, path[1:]), ("x", "y")])
    return ledger, graph


def test_stratified_fallback_records_probabilities_and_respects_eligibility():
    ledger, graph = build_universe()
    eligible = {f"n{i}" for i in range(8)} | {"x", "gone"}
    positives = {frozenset(("n0", "n2")), frozenset(("n0", "gone"))}
    full = list(CandidateUniverse(ledger, graph, eligible, distance_cutoff=5).enumerate(positives))
    sample = sample_candidate_pairs(ledger, graph, positives, n_negatives=12, seed=3,
                                    eligible_concepts=eligible, distance_cutoff=5)
    assert all({p.a, p.b} <= eligible for p in sample)
    assert sum(p.label for p in sample) == 2
    assert all(p.inclusion_prob == 1 for p in sample if p.label)
    assert sum(1 for p in sample if not p.label) == 12
    # Horvitz-Thompson recovers each negative stratum size exactly.
    expected, estimated = {}, {}
    for pair in full:
        if not pair.label:
            key = f"negative|{distance_class(pair.distance, 5)}|{pair.same_community}"
            expected[key] = expected.get(key, 0) + 1
    for pair in sample:
        if not pair.label:
            estimated[pair.stratum] = estimated.get(pair.stratum, 0) + 1 / pair.inclusion_prob
    assert estimated.keys() == expected.keys()
    assert all(abs(estimated[k] - expected[k]) < 1e-9 for k in expected)
    assert {k.split("|")[1] for k in expected} >= {"2", ">5", "disconnected", "absent"}


def test_exact_scorer_matches_brute_force():
    rng = random.Random(4)
    terms = [f"t{i:02d}" for i in range(30)]
    graph = nx.Graph()
    graph.add_nodes_from(terms[:-3])
    graph.add_edges_from(p for p in combinations(terms[:-3], 2) if rng.random() < 0.15)
    nodes = sorted(graph)
    for n in nodes:
        graph.nodes[n]["doc_count"] = rng.randint(1, 4)
    blocked = {(i, j) for i, j in combinations(range(30), 2) if graph.has_edge(terms[i], terms[j])}
    candidates = [p for p in combinations(range(30), 2) if p not in blocked]
    positives = set(rng.sample(candidates, 25))
    result = ExactScorer(
        nx.to_scipy_sparse_array(graph, nodelist=nodes, weight=None),
        [nodes.index(t) if t in graph else -1 for t in terms],
        [graph.nodes[n]["doc_count"] for n in nodes], blocked, positives, block_size=7,
    ).evaluate((5, 20), negative_draw=40, seed=1)
    assert result["universe"] == len(candidates)
    for row in result["metrics"]:
        scored = sorted(((round(METHODS[row["method"]](graph, terms[i], terms[j]), 10),
                          int((i, j) in positives)) for i, j in candidates), reverse=True)
        groups = [list(g) for _, g in groupby(scored, key=lambda r: r[0])]
        expected = summarize([(len(g), sum(x[1] for x in g), 0, len(g), sum(x[1] for x in g))
                              for g in groups], [5, 20])
        for key in ("average_precision", "precision_at_5", "precision_at_20",
                    "recall_at_5", "recall_at_20"):
            assert np.isclose(row[key], expected[key]), (row["method"], key)
    assert len(result["negative_sample"][0]) == 40


def test_disruption_family_follows_published_definitions():
    refs = [f"r{i}" for i in range(6)]
    citers = {"a": ["f"], "b": ["f"], "c": ["f", "r0"], "d": ["f", *refs[:5]], "f": refs}
    counts = count_citers("f", refs, citers)
    assert counts == {"n_citers": 4, "n_i": 2, "n_j1": 2, "n_j5": 1}
    values = disruption(counts, 6)
    assert values["di1"] == 0
    assert values["di5"] == (2 - 1) / (2 + 1 + 6)
    assert values["di1_nor"] == 0
    assert values["di5_nor"] == 1 / 3


def test_unknown_or_empty_counts_are_not_zero():
    empty = count_citers("f", ["r"], {})
    assert disruption(empty, None) == dict.fromkeys(("di1", "di5", "di1_nor", "di5_nor"))
    assert disruption(empty, 0)["di1"] is None
    assert disruption(empty, 4)["di1"] == 0 and disruption(empty, 4)["di1_nor"] is None


class FakeClient:
    def __init__(self, count, results, union=None):
        self.count, self.results, self.union = count, results, union

    def get(self, path, params):
        if "cursor" not in params:
            return {"meta": {"count": self.union}, "results": []}
        return {"meta": {"count": self.count, "next_cursor": None}, "results": self.results}


def test_incomplete_retrieval_and_large_reference_lists_stay_missing():
    work = {"id": "https://openalex.org/W2", "publication_year": 2019,
            "referenced_works": ["https://openalex.org/W1"]}
    assert measure(FakeClient(2, [work]), "W1", ["W9"])["status"] == "incomplete_citers"
    large = measure(FakeClient(1, [work]), "W1", [f"W{i}" for i in range(100, 205)])
    assert large["status"] == "n_k_not_countable_over_100_references"
    assert large["di1_h3"] is None and large["di1_nor_h3"] == 1
    small = measure(FakeClient(1, [work], union=5), "W1", ["W9"])
    assert small["n_k_h3"] == 4 and small["di1_h3"] == 1 / 5
    assert measure(None, "W1", [])["status"] == "no_references"


def test_reference_lists_are_read_from_bibliography_records():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE works(id TEXT, metadata TEXT)")
    record = {"publication": {"referenced_works_count": 2},
              "references": [{"citing_id": "W1", "cited_id": "W2"}, {"citing_id": "W1", "cited_id": "W3"}]}
    db.execute("INSERT INTO works VALUES ('W1', ?)", (json.dumps(record),))
    db.execute("INSERT INTO works VALUES ('W4', ?)", (json.dumps(record | {"references": []}),))
    assert references_of(db, "W1") == ["W2", "W3"]
    assert references_of(db, "W4") is None and references_of(db, "W9") is None
