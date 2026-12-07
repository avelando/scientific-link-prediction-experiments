"""Symmetric structural features for supervised link prediction.

Each unordered pair is described by order-independent features computed on the
feature network at the cut: the topological scores (CN, Jaccard, Adamic-Adar,
Resource Allocation, Preferential Attachment), degree sum/product, an inverse-
distance feature, and community/connectivity indicators. All are symmetric in
(a, b), as required for undirected semantic links.
"""

from __future__ import annotations

import networkx as nx
import numpy as np

from slpe.linkpred.methods import (
    adamic_adar,
    common_neighbors,
    jaccard,
    preferential_attachment,
    resource_allocation,
)
from slpe.pairs.candidates import DIST_DISCONNECTED, DIST_FAR

FEATURE_NAMES = [
    "common_neighbors", "jaccard", "adamic_adar", "resource_allocation",
    "preferential_attachment", "deg_sum", "deg_prod", "inv_distance",
    "same_community", "community_defined", "active_endpoints", "isolated_endpoints",
    "distance_defined", "distance_censored", "disconnected",
]


def _deg(g: nx.Graph, n: str) -> int:
    return g.degree(n) if n in g else 0


def pair_feature_matrix(g: nx.Graph, pairs) -> np.ndarray:
    """Build the (n_pairs x n_features) matrix. ``pairs`` are CandidatePair objects."""
    rows = []
    for p in pairs:
        a, b = p.a, p.b
        da, db = _deg(g, a), _deg(g, b)
        d = p.distance
        distance_defined = d >= 2 and d != DIST_FAR
        inv_dist = (1.0 / d) if distance_defined else 0.0
        same = 1.0 if p.same_community else 0.0
        disconnected = 1.0 if d == DIST_DISCONNECTED else 0.0
        rows.append([
            common_neighbors(g, a, b),
            jaccard(g, a, b),
            adamic_adar(g, a, b),
            resource_allocation(g, a, b),
            preferential_attachment(g, a, b),
            float(da + db),
            float(da * db),
            inv_dist,
            same,
            float(p.same_community is not None),
            float(int(a in g) + int(b in g)),
            float(sum(1 for n in (a, b) if n in g and g.degree(n) == 0)),
            float(distance_defined),
            float(d == DIST_FAR),
            disconnected,
        ])
    return np.asarray(rows, dtype=float).reshape(-1, len(FEATURE_NAMES))
