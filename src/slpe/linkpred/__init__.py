"""Link-prediction scoring methods and baselines (project §4.2)."""

from slpe.linkpred.embeddings import (
    node2vec_available,
    node2vec_embeddings,
    score_node2vec,
)
from slpe.linkpred.features import FEATURE_NAMES, pair_feature_matrix
from slpe.linkpred.methods import METHODS, score_all_methods, score_pairs
from slpe.linkpred.supervised import score_logreg, train_logreg

__all__ = [
    "FEATURE_NAMES",
    "METHODS",
    "node2vec_available",
    "node2vec_embeddings",
    "pair_feature_matrix",
    "score_all_methods",
    "score_logreg",
    "score_node2vec",
    "score_pairs",
    "train_logreg",
]
