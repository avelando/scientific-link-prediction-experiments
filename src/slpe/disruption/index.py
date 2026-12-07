"""Disruption index family (Wu et al. 2019; Wu and Yan 2019; Bornmann et al. 2020).

DI_l = (N_i - N_j^l) / (N_i + N_j^l + N_k) and DI_l^noR drops N_k (written N_R in
part of the literature). N_i cites the focal paper and none of its references;
N_j^l cites it and at least ``l`` of them; N_k cites a reference but not the focal
paper. DI1 is the original index. ``None`` means unknown or undefined, never zero.
"""

from __future__ import annotations

THRESHOLDS = (1, 5)


def count_citers(focal, references, citers):
    """``citers`` maps citing work id -> iterable of its referenced work ids."""
    references = set(references)
    shared = [len(references & set(refs)) for work, refs in citers.items() if work != focal]
    return {
        "n_citers": len(shared),
        "n_i": sum(1 for s in shared if s == 0),
        **{f"n_j{level}": sum(1 for s in shared if s >= level) for level in THRESHOLDS},
    }


def disruption(counts, n_k):
    result = {}
    for level in THRESHOLDS:
        n_i, n_j = counts["n_i"], counts[f"n_j{level}"]
        full = None if n_k is None else n_i + n_j + n_k
        result[f"di{level}"] = (n_i - n_j) / full if full else None
        result[f"di{level}_nor"] = (n_i - n_j) / (n_i + n_j) if n_i + n_j else None
    return result
