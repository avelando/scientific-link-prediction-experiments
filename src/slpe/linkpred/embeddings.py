"""node2vec structural embeddings for link prediction.

Embeddings are trained ONLY on the feature network available at the cut (never the
future graph). Pairs are scored by cosine similarity of their concept embeddings, a
symmetric measure. Concepts without an embedding (absent from the feature network,
or isolated so no walks pass through them) get score 0.0 and are counted so the
coverage of valid scores is reported. Multiple seeds give a dispersion estimate.

``node2vec``/``gensim`` are optional; ``node2vec_available()`` guards usage.
"""

from __future__ import annotations

import networkx as nx
import numpy as np


def node2vec_available() -> bool:
    try:
        import gensim  # noqa: F401
        return True
    except ImportError:
        return False


def _biased_walk(g: nx.Graph, start, walk_length: int, p: float, q: float, rng) -> list[str]:
    """One node2vec 2nd-order biased random walk (weighted, with return/in-out params)."""
    walk = [start]
    while len(walk) < walk_length:
        cur = walk[-1]
        nbrs = list(g.neighbors(cur))
        if not nbrs:
            break
        if len(walk) == 1:
            walk.append(_weighted_choice(g, cur, nbrs, rng))
            continue
        prev = walk[-2]
        weights = []
        for nb in nbrs:
            w = g[cur][nb].get("weight", 1.0)
            if nb == prev:
                weights.append(w / p)                    # return
            elif g.has_edge(nb, prev):
                weights.append(w)                         # stay (distance 1)
            else:
                weights.append(w / q)                     # explore (distance 2)
        walk.append(_choice(nbrs, weights, rng))
    return walk


def _weighted_choice(g, cur, nbrs, rng):
    weights = [g[cur][nb].get("weight", 1.0) for nb in nbrs]
    return _choice(nbrs, weights, rng)


def _choice(items, weights, rng):
    total = sum(weights)
    r = rng.random() * total
    acc = 0.0
    for it, w in zip(items, weights, strict=False):
        acc += w
        if r <= acc:
            return it
    return items[-1]


def node2vec_embeddings(
    g: nx.Graph,
    *,
    dimensions: int = 32,
    walk_length: int = 20,
    num_walks: int = 10,
    p: float = 1.0,
    q: float = 1.0,
    window: int = 5,
    seed: int = 0,
    workers: int = 1,
) -> dict[str, np.ndarray]:
    """node2vec: biased random walks + skip-gram (gensim). Empty graph -> {}.

    Implemented directly on gensim (the standalone ``node2vec`` wheel fails to build
    on Windows). Walks are weighted and use the return/in-out parameters p, q.
    """
    import random as _random

    if g.number_of_nodes() == 0 or g.number_of_edges() == 0:
        return {}
    from gensim.models import Word2Vec

    rng = _random.Random(seed)
    nodes = list(g.nodes())
    walks: list[list[str]] = []
    for _ in range(num_walks):
        rng.shuffle(nodes)
        for n in nodes:
            walks.append(_biased_walk(g, n, walk_length, p, q, rng))

    model = Word2Vec(
        sentences=walks, vector_size=dimensions, window=window, min_count=0, sg=1,
        workers=workers, seed=seed, epochs=5,
    )
    return {node: np.asarray(model.wv[node], dtype=float) for node in model.wv.index_to_key}


def _cosine(u: np.ndarray, v: np.ndarray) -> float:
    nu, nv = np.linalg.norm(u), np.linalg.norm(v)
    if nu == 0 or nv == 0:
        return 0.0
    return float(np.dot(u, v) / (nu * nv))


def score_node2vec(emb: dict[str, np.ndarray], pairs) -> tuple[list[float], float]:
    """Cosine-similarity scores for pairs; returns (scores, coverage_fraction).

    coverage = fraction of pairs where BOTH concepts have an embedding. Pairs with a
    missing embedding score 0.0 (explicit, not dropped).
    """
    scores: list[float] = []
    covered = 0
    for a, b in pairs:
        ua, ub = emb.get(a), emb.get(b)
        if ua is not None and ub is not None:
            scores.append(_cosine(ua, ub))
            covered += 1
        else:
            scores.append(0.0)
    coverage = covered / len(pairs) if pairs else 0.0
    return scores, coverage
