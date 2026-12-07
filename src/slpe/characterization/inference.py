"""Finite-frame stratified design inference from stratum sufficient statistics."""

from __future__ import annotations

import math
from statistics import NormalDist


def design_summary(rows, confidence, *, measures=False):
    """Taylor ratio and HT total, conditional on valid responses for the ratio.

    Binary y is 1 for yes, 0 otherwise. For a recorded measure, missing items
    contribute zero to both y and the validity indicator. Census cells contribute
    zero sampling variance. The interval uses a normal approximation.
    """
    result = {"estimate_total": None, "estimate_valid": None, "fraction": None,
              "total_variance": None, "fraction_variance": None,
              "ci_total_low": None, "ci_total_high": None,
              "ci_fraction_low": None, "ci_fraction_high": None,
              "uncertainty": "unavailable"}
    if not rows:
        return result
    if any(r.get("source") == "openalex_api_sample_descriptive"
           or (r["drawn"] > 0 and r.get("inclusion_probability") is None) for r in rows):
        n_valid = sum(r["valid"] for r in rows)
        numerator = (sum((r["mean"] or 0) * r["valid"] for r in rows)
                     if measures else sum(r["yes"] for r in rows))
        return {**result, "descriptive_fraction": numerator / n_valid if n_valid else None,
                "observed_valid": n_valid, "uncertainty": "unknown_inclusion_probabilities"}
    statistics = []
    for row in rows:
        population, n, valid = row["frame_size"], row["drawn"], row["valid"]
        if n == 0:
            if population != 0:
                return {**result, "uncertainty": "missing_positive_population_stratum"}
            continue
        if not 0 <= valid <= n <= population:
            raise ValueError("Invalid sample denominators")
        if not math.isclose(row["inclusion_probability"], n / population):
            raise ValueError("Inclusion probability does not match simple random sampling")
        if measures:
            mean = row["mean"] or 0
            sy = mean * valid
            sy2 = (valid - 1) * (row["sd"] or 0)**2 + valid * mean**2 if valid else 0
        else:
            sy = sy2 = row["yes"]
            if not 0 <= sy <= valid:
                raise ValueError("Invalid number of positive observations")
        statistics.append((population, n, valid, sy, sy2))
    total = sum(N * sy / n for N, n, d, sy, sy2 in statistics)
    denominator = sum(N * d / n for N, n, d, sy, sy2 in statistics)
    if not denominator:
        if statistics:
            return {**result, "estimate_valid": 0, "uncertainty": "no_valid_observations"}
        return {**result, "estimate_total": 0, "estimate_valid": 0, "uncertainty": "empty_frame"}
    proportion = total / denominator
    result.update(estimate_total=total, estimate_valid=denominator, fraction=proportion)
    if any(n == 1 < N for N, n, *_ in statistics):
        return {**result, "uncertainty": "insufficient_within_stratum_replication"}
    total_variance = residual_variance = 0.0
    census = True
    for N, n, d, sy, sy2 in statistics:
        if N == n:
            continue
        census = False
        multiplier = N * (N - n) / (n * (n - 1))
        total_variance += multiplier * max(0.0, sy2 - sy * sy / n)
        residual_sum = sy - proportion * d
        residual_ss = sy2 - 2 * proportion * sy + proportion**2 * d
        residual_variance += multiplier * max(0.0, residual_ss - residual_sum**2 / n)
    ratio_variance = residual_variance / denominator**2
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    result.update(total_variance=total_variance, fraction_variance=ratio_variance,
                  uncertainty="census" if census else "stratified_taylor_fpc")
    if not census and not total_variance and not ratio_variance:
        result["uncertainty"] = "zero_observed_variance_ci_unavailable"
        return result
    if census or total_variance > 0:
        half = z * math.sqrt(total_variance)
        result.update(ci_total_low=max(0, total - half),
                      ci_total_high=min(sum(x[0] for x in statistics), total + half)
                      if not measures else total + half)
    if census or ratio_variance > 0:
        half = z * math.sqrt(ratio_variance)
        result.update(ci_fraction_low=max(0, proportion - half),
                      ci_fraction_high=min(1, proportion + half) if not measures else proportion + half)
    return result
