"""Disk-backed exact rankings, with tie groups and optional survey weights."""

from __future__ import annotations

import math
import sqlite3
from itertools import groupby


def summarize(groups, ks):
    """Compute step-wise AP and expected top-K hits for descending score groups."""
    candidates = positives = covered = 0
    weight = positive_weight = ap = weighted_ap = 0.0
    hits = [0.0] * len(ks)
    for n, p, c, w, wp in groups:
        for i, k in enumerate(ks):
            slots = min(n, max(0, k - candidates))
            hits[i] += p * (slots / n)
        candidates += n
        positives += p
        covered += c
        weight += w
        positive_weight += wp
        ap += p * positives / candidates
        weighted_ap += wp * positive_weight / weight
    prevalence = positives / candidates if candidates else 0.0
    average_precision = ap / positives if positives else None
    return {
        "n_candidates": candidates, "n_positives": positives,
        "prevalence": prevalence if candidates else None,
        "n_negatives": candidates - positives,
        "metric_status": ("undefined_no_candidates" if not candidates else
                          "undefined_no_positives" if not positives else "defined"), "coverage": covered / candidates if candidates else None,
        "average_precision": average_precision,
        "lift_average_precision": average_precision / prevalence if prevalence else None,
        "estimated_population_size": weight,
        "ipw_prevalence": positive_weight / weight if weight else None,
        "ipw_average_precision": weighted_ap / positive_weight if positive_weight else None,
        "ipw_lift_average_precision": (
            weighted_ap * weight / positive_weight**2 if positive_weight else None
        ),
        **{f"precision_at_{k}": h / min(k, candidates) if candidates else 0.0
           for k, h in zip(ks, hits, strict=True)},
        **{f"recall_at_{k}": h / positives if positives else None
           for k, h in zip(ks, hits, strict=True)},
    }


class RankingStore:
    """Use SQLite external sort so the number of pairs doesn't set Python RAM usage."""

    dimensions = ("activity", "isolated", "distance", "community", "component")

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA temp_store=FILE")
        self.db.execute("""CREATE TABLE scores (
            method TEXT, seed INTEGER, score REAL, label INTEGER, covered INTEGER, weight REAL,
            activity INTEGER, isolated INTEGER, distance TEXT, community TEXT, component TEXT
        )""")
        self.methods = set()

    def close(self):
        self.db.close()

    def add(self, method, seed, pairs, scores, coverage, strata):
        self.methods.add((method, seed))

        def rows():
            for pair, score, covered, groups in zip(
                pairs, scores, coverage, strata, strict=True
            ):
                if not math.isfinite(score):
                    raise ValueError(f"{method} produced a non-finite score")
                yield (method, seed, float(score), pair.label, int(covered),
                       1 / pair.inclusion_prob, *groups)

        with self.db:
            self.db.executemany("INSERT INTO scores VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows())

    def report(self, ks, *, universe_size, sample_size, population_positives, design):
        self.db.execute("CREATE INDEX score_method ON scores(method,seed)")
        for method, seed in sorted(self.methods):
            for dimension in ("overall", *self.dimensions, "applicable"):
                column = {"overall": "'all'", "applicable": "'covered'"}.get(dimension, dimension)
                applicable = "AND covered=1" if dimension == "applicable" else ""
                groups = self.db.execute(
                    f"SELECT {column} AS bucket, count(*),sum(label),sum(covered),"
                    "sum(weight),sum(weight*label) FROM scores WHERE method=? AND seed=? "
                    f"{applicable} GROUP BY bucket,score ORDER BY bucket,score DESC",
                    (method, seed),
                )
                for name, group in groupby(groups, key=lambda row: row[0]):
                    metrics = summarize((row[1:] for row in group), ks)
                    if design == "exhaustive":
                        for key in ("estimated_population_size", "ipw_prevalence",
                                    "ipw_average_precision", "ipw_lift_average_precision"):
                            metrics[key] = None
                    yield {
                        "method": method, "seed": seed, "stratum": dimension, "group": name,
                        "design": design, "rank_scope": (
                            "observed_corpus_population" if design == "exhaustive" else "sample"
                        ),
                        "universe_size": universe_size, "sample_size": sample_size,
                        "universe_positives": population_positives, **metrics,
                    }
