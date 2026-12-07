"""Exact evaluation of local link-prediction scores over the whole candidate universe.

Scores are computed in row blocks with sparse matrix products, so no candidate
sampling is needed. AP and top-K use the same tie-group definitions as
``slpe.eval.ranking_store.summarize``.
"""

from __future__ import annotations

import numpy as np
from scipy import sparse

METHOD_ORDER = ("common_neighbors", "jaccard", "adamic_adar", "resource_allocation",
                "preferential_attachment", "popularity")


def expected_random_ap(universe, positives):
    """Exact expected AP of a uniformly random ranking without ties.

    It exceeds the prevalence by a term of order log(universe)/universe, which matters
    only for very small candidate sets.
    """
    if not positives or universe < 1:
        return None
    if universe == 1:
        return 1.0
    harmonic = (sum(1 / k for k in range(1, universe + 1)) if universe <= 10**6 else
                np.log(universe) + np.euler_gamma + 1 / (2 * universe))
    share = (positives - 1) / (universe - 1)
    return float(share + (1 - share) * harmonic / universe)


class ExactScorer:
    """``adjacency`` is the binary predictor network; ``rows[i]`` is the node of
    eligible concept ``i`` (-1 when the concept is absent from that network)."""

    def __init__(self, adjacency, rows, doc_counts, blocked, positives, *, block_size=200):
        adjacency = sparse.csr_matrix(adjacency, dtype=np.float64)
        rows = np.asarray(rows)
        self.m = len(rows)
        present = rows >= 0
        selector = sparse.csr_matrix(
            (np.ones(present.sum()), (np.flatnonzero(present), rows[present])),
            shape=(self.m, adjacency.shape[0]),
        )
        self.x = (selector @ adjacency).tocsr()
        self.xt = self.x.T.tocsr()
        degree = np.asarray(adjacency.sum(axis=1)).ravel()
        with np.errstate(divide="ignore"):
            self.aa = sparse.diags(np.where(degree > 1, 1 / np.log(np.maximum(degree, 2)), 0))
            self.ra = sparse.diags(np.where(degree > 0, 1 / np.maximum(degree, 1), 0))
        self.degree = np.where(present, degree[np.maximum(rows, 0)], 0)
        self.docs = np.where(present, np.asarray(doc_counts)[np.maximum(rows, 0)], 0).astype(float)
        self.blocked = self._pairs(blocked)
        self.positive = self._pairs(positives)
        self.block_size = block_size

    def _pairs(self, pairs):
        pairs = np.asarray(sorted(pairs), dtype=np.int64).reshape(-1, 2)
        if len(pairs) and not (pairs[:, 0] < pairs[:, 1]).all():
            raise ValueError("Pairs must be given as (i, j) with i < j")
        return sparse.csr_matrix((np.ones(len(pairs), dtype=bool), (pairs[:, 0], pairs[:, 1])),
                                 shape=(self.m, self.m))

    def blocks(self):
        """Yield (i, j, labels, scores) for the candidate pairs of each row block."""
        columns = np.arange(self.m)
        for start in range(0, self.m, self.block_size):
            end = min(start + self.block_size, self.m)
            x = self.x[start:end]
            mask = columns[None, :] > np.arange(start, end)[:, None]
            mask[self.blocked[start:end].nonzero()] = False
            i, j = np.nonzero(mask)
            labels = self.positive[start:end].toarray()[i, j]
            common = (x @ self.xt).toarray()[i, j]
            union = self.degree[start + i] + self.degree[j] - common
            scores = {
                "common_neighbors": common,
                "jaccard": np.divide(common, union, out=np.zeros_like(common), where=union > 0),
                "adamic_adar": np.round((x @ self.aa @ self.xt).toarray()[i, j], 10),
                "resource_allocation": np.round((x @ self.ra @ self.xt).toarray()[i, j], 10),
                "preferential_attachment": self.degree[start + i] * self.degree[j],
                "popularity": self.docs[start + i] * self.docs[j],
            }
            yield start + i, j, labels, scores

    def evaluate(self, ks=(10, 50, 100, 500, 1000), *, negative_draw=0, seed=0, export_top=100):
        top_n = max(*ks, export_top)
        top = {m: (np.empty(0), np.empty(0, int), np.empty(0, int)) for m in METHOD_ORDER}
        pos_i, pos_j = [], []
        pos_scores = {m: [] for m in METHOD_ORDER}
        rng = np.random.default_rng(seed)
        draw = (np.empty(0), np.empty(0, int), np.empty(0, int), np.empty((0, len(METHOD_ORDER))))
        universe = 0
        for i, j, labels, scores in self.blocks():
            universe += len(i)
            pos_i.append(i[labels])
            pos_j.append(j[labels])
            for method, values in scores.items():
                pos_scores[method].append(values[labels])
                if len(values) > top_n:
                    keep = np.argpartition(values, len(values) - top_n)[-top_n:]
                else:
                    keep = np.arange(len(values))
                value, a, b = (np.concatenate((old, new[keep]))
                               for old, new in zip(top[method], (values, i, j)))
                # Descending score; row/column order makes exported ties deterministic.
                order = np.lexsort((b, a, -value))[:top_n]
                top[method] = value[order], a[order], b[order]
            if negative_draw:
                # Smallest random keys form a simple random sample without replacement.
                negative = np.flatnonzero(~labels)
                keys = rng.random(len(negative))
                if len(keys) > negative_draw:
                    chosen = np.argpartition(keys, negative_draw)[:negative_draw]
                    negative, keys = negative[chosen], keys[chosen]
                matrix = np.column_stack([scores[m][negative] for m in METHOD_ORDER])
                merged = [np.concatenate((draw[0], keys)), np.concatenate((draw[1], i[negative])),
                          np.concatenate((draw[2], j[negative])), np.vstack((draw[3], matrix))]
                if len(merged[0]) > negative_draw:
                    chosen = np.argpartition(merged[0], negative_draw)[:negative_draw]
                    merged = [part[chosen] for part in merged]
                draw = tuple(merged)
        pos_i, pos_j = np.concatenate(pos_i), np.concatenate(pos_j)
        pos_scores = {m: np.concatenate(v) for m, v in pos_scores.items()}

        thresholds, at_k = {}, {}
        for method in METHOD_ORDER:
            at_k[method] = {k: top[method][0][min(k, universe) - 1] for k in ks} if universe else {}
            thresholds[method] = np.unique(np.concatenate(
                (pos_scores[method], np.array(list(at_k[method].values())))))
        greater_equal = {m: np.zeros(len(t), np.int64) for m, t in thresholds.items()}
        greater = {m: np.zeros(len(t), np.int64) for m, t in thresholds.items()}
        for _, _, _, scores in self.blocks():
            for method, values in scores.items():
                ordered = np.sort(values)
                t = thresholds[method]
                greater_equal[method] += len(ordered) - np.searchsorted(ordered, t, "left")
                greater[method] += len(ordered) - np.searchsorted(ordered, t, "right")

        total = len(pos_i)
        prevalence = total / universe if universe else None
        metrics, ranks = [], {}
        for method in METHOD_ORDER:
            t, ge, gt = thresholds[method], greater_equal[method], greater[method]
            ordered = np.sort(pos_scores[method])
            pos_ge = total - np.searchsorted(ordered, t, "left")
            pos_gt = total - np.searchsorted(ordered, t, "right")
            ap = float(((pos_ge - pos_gt) * pos_ge / np.maximum(ge, 1)).sum() / total) if total else None
            row = {"method": method, "universe": universe, "positives": total,
                   "prevalence": prevalence, "average_precision": ap,
                   "lift_over_prevalence": ap / prevalence if total else None,
                   "expected_random_ap": expected_random_ap(universe, total),
                   "lift_over_random_expectation": (
                       ap / expected_random_ap(universe, total) if total else None)}
            for k in ks:
                index = np.searchsorted(t, at_k[method][k])
                slots = min(k, universe) - gt[index]
                tied = ge[index] - gt[index]
                hits = pos_gt[index] + (pos_ge[index] - pos_gt[index]) * slots / tied
                row[f"precision_at_{k}"] = float(hits / min(k, universe))
                row[f"recall_at_{k}"] = float(hits / total) if total else None
                row[f"ties_at_{k}"] = int(tied)
            metrics.append(row)
            index = np.searchsorted(t, pos_scores[method])
            ranks[method] = (gt[index] + 1, ge[index])
        return {
            "metrics": metrics, "universe": universe,
            "positives": (pos_i, pos_j), "positive_scores": pos_scores, "positive_ranks": ranks,
            "top": {m: tuple(part[:export_top] for part in v) for m, v in top.items()},
            "negative_sample": draw[1:],
            "negative_inclusion_probability": (
                len(draw[1]) / (universe - total) if universe > total else None),
        }
