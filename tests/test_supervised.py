"""Tests for supervised features, logistic regression, and node2vec scoring."""

import networkx as nx
import numpy as np
import pytest

from slpe.linkpred.embeddings import node2vec_available, score_node2vec
from slpe.linkpred.features import FEATURE_NAMES, pair_feature_matrix
from slpe.linkpred.supervised import score_logreg, train_logreg
from slpe.pairs.candidates import CandidatePair


def _pairs():
    # a,b share neighbours c,d (CN=2); a,e share none (CN=0).
    g = nx.Graph()
    g.add_edges_from([("a", "c"), ("b", "c"), ("a", "d"), ("b", "d"), ("e", "f")])
    cps = [
        CandidatePair("a", "b", 1, 1.0, 2, True),
        CandidatePair("a", "e", 0, 1.0, -1, None),
    ]
    return g, cps


def test_feature_matrix_shape_and_symmetry():
    g, cps = _pairs()
    X = pair_feature_matrix(g, cps)
    assert X.shape == (2, len(FEATURE_NAMES))
    # common_neighbors feature (col 0): a,b -> 2 ; a,e -> 0
    assert X[0, 0] == 2.0 and X[1, 0] == 0.0
    # disconnected indicator (last col): a,e disconnected -> 1
    assert X[1, -1] == 1.0

    # Symmetry: swapping a,b must not change the features.
    swapped = [CandidatePair("b", "a", 1, 1.0, 2, True)]
    Xs = pair_feature_matrix(g, swapped)
    assert np.allclose(X[0], Xs[0])


def test_logreg_trains_and_scores_in_unit_range():
    rng = np.random.default_rng(0)
    # Separable-ish synthetic features.
    X = np.vstack([rng.normal(0, 1, (40, 4)), rng.normal(3, 1, (40, 4))])
    y = np.array([0] * 40 + [1] * 40)
    model = train_logreg(X, y, seed=0)
    probs = score_logreg(model, X)
    assert len(probs) == 80
    assert all(0.0 <= p <= 1.0 for p in probs)
    # Positives should score higher on average than negatives.
    assert np.mean(probs[40:]) > np.mean(probs[:40])


def test_score_node2vec_coverage_counts_missing():
    emb = {"a": np.array([1.0, 0.0]), "b": np.array([0.9, 0.1])}
    scores, coverage = score_node2vec(emb, [("a", "b"), ("a", "zzz")])
    assert len(scores) == 2
    assert scores[1] == 0.0          # missing embedding -> 0
    assert coverage == 0.5           # one of two pairs fully covered


@pytest.mark.skipif(not node2vec_available(), reason="node2vec/gensim not installed")
def test_node2vec_embeddings_real():
    from slpe.linkpred.embeddings import node2vec_embeddings
    g = nx.karate_club_graph()
    g = nx.relabel_nodes(g, {n: str(n) for n in g.nodes()})
    nx.set_edge_attributes(g, 1, "weight")
    emb = node2vec_embeddings(g, dimensions=16, walk_length=10, num_walks=5, seed=0)
    assert len(emb) == g.number_of_nodes()
    assert all(v.shape == (16,) for v in emb.values())
