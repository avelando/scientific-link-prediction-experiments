"""Resource budgets and prevalence-based planning for candidate draws."""

from __future__ import annotations

import math
import shutil
from statistics import NormalDist

STRATA_MAX = {"distance": 8, "community": 3, "distance_community": 24}
DESIGNS = {"auto", "uniform", "exhaustive", "retrospective", *STRATA_MAX}


def concepts_options(raw, legacy):
    declared = dict(raw or {})
    defaults = {"extractor": "yake", "max_concepts_per_doc": 15, "ngram": 3,
                "lang": "en", "dedup_limit": 0.9, "normalization": "v1", "min_chars": 3}
    if declared.keys() - defaults.keys():
        raise ValueError(f"Unknown concepts settings: {sorted(declared.keys() - defaults.keys())}")
    for old, new in (("top_k", "max_concepts_per_doc"), ("ngram", "ngram")):
        if old in legacy:
            value = legacy.pop(old)
            if new in declared and declared[new] != value:
                raise ValueError(f"Conflicting concepts.{new} and link_prediction.{old}")
            declared[new] = value
    options = defaults | declared
    if options["extractor"] != "yake" or options["normalization"] != "v1":
        raise ValueError("This release supports YAKE with normalization v1")
    for key, minimum in (("max_concepts_per_doc", 1), ("ngram", 1), ("min_chars", 3)):
        if type(options[key]) is not int or options[key] < minimum:
            raise ValueError(f"concepts.{key} must be an integer >= {minimum}")
    if not isinstance(options["lang"], str) or len(options["lang"]) != 2 or not (
        options["lang"].isascii() and options["lang"].isalpha() and options["lang"].islower()
    ):
        raise ValueError("concepts.lang needs a two-letter lower-case language code")
    if not 0 <= options["dedup_limit"] <= 1:
        raise ValueError("concepts.dedup_limit must be between 0 and 1")
    options["top_k"] = options.pop("max_concepts_per_doc")
    return options


def sampling_options(value, defaults, *, training=False, operational=False):
    value = dict(value or {})
    if value.keys() - defaults.keys():
        raise ValueError("Unknown sampling options: " + ", ".join(sorted(value.keys() - defaults.keys())))
    opt = defaults | value
    allowed = DESIGNS - ({"auto", "exhaustive"} if training else set())
    if operational:
        allowed = allowed - {"retrospective"}
    if opt["design"] not in allowed:
        raise ValueError("Invalid design for this sampling purpose")
    for key in ("size", "max_size", "min_positives"):
        if opt[key] is not None and (type(opt[key]) is not int or opt[key] <= 0):
            raise ValueError(f"Sampling {key} must be a positive integer or null")
    p = opt["prevalence"]
    if p is not None and not 0 < p <= 1:
        raise ValueError("Sampling prevalence must be > 0 and <= 1")
    error = opt["prevalence_error"]
    if error is not None and not 0 < error < 1:
        raise ValueError("prevalence_error must be between 0 and 1")
    if not 0 < opt["confidence"] < 1:
        raise ValueError("confidence must be between 0 and 1")
    if training and opt["weighting"] not in {"balanced", "ipw", "none"}:
        raise ValueError("Unknown supervised weighting")
    return opt


def determine_sample(universe, options, capacity, *, past_prevalence=None, design=None):
    design = design or options["design"]
    strata = STRATA_MAX.get(design, 1)
    prevalence = options["prevalence"]
    source = "declared" if prevalence is not None else None
    if prevalence is None and past_prevalence is not None:
        prevalence, source = past_prevalence, "observed_earlier_cuts"
    desired = options["size"]
    warnings = []
    if design == "exhaustive":
        return {"size": universe, "requested": universe, "strata_upper_bound": 1,
                "prevalence_assumption": prevalence, "prevalence_source": source,
                "expected_positives": universe * prevalence if prevalence is not None else None,
                "warnings": warnings}
    if desired is None:
        desired = 1
        if prevalence is None or prevalence == 0:
            warnings.append("No positive prevalence estimate for sizing; using explicit resource ceiling")
            desired = max(1, min(universe, options["max_size"] or capacity) // strata)
        else:
            if options["min_positives"]:
                desired = max(desired, math.ceil(options["min_positives"] / prevalence / strata))
            if error := options["prevalence_error"]:
                z = NormalDist().inv_cdf((1 + options["confidence"]) / 2)
                simple = z * z * prevalence * (1 - prevalence) / (error * error)
                finite = simple / (1 + (simple - 1) / universe) if universe > 1 else universe
                desired = max(desired, math.ceil(finite / strata))
                if strata > 1 or design == "retrospective":
                    warnings.append("SRS prevalence precision approximation only; allocation is not optimal")
    ceiling = min(universe, capacity, options["max_size"] or universe)
    maximum_per_stratum = universe if ceiling >= universe else ceiling // strata
    if desired > maximum_per_stratum:
        warnings.append("Candidate draw reduced by the declared resource or sample ceiling")
    actual = min(desired, maximum_per_stratum)
    expected = min(universe, actual * strata) * prevalence if prevalence is not None else None
    if strata > 1:
        warnings.append("Expected positives is an upper-bound planning projection across strata")
    if design == "retrospective":
        expected = None
        warnings.append("Budget additionally includes the retained census of positive outcomes")
    return {"size": actual, "requested": desired, "strata_upper_bound": strata,
            "prevalence_assumption": prevalence, "prevalence_source": source,
            "expected_positives": expected, "warnings": warnings}


def resources(dimensions, options, score_passes, directory, purpose="evaluation"):
    n, v = dimensions["universe"], dimensions["known_concepts"]
    passes = max(1, score_passes)
    free = shutil.disk_usage(directory).free
    disk = max(0, free - options["minimum_free_disk_mb"] * 2**20) // 2
    bytes_per = 512 * passes
    base = (1024 * v + 640 * dimensions["recent_edges"] +
            16 * dimensions["historical_blocked_edges"] + options["batch_size"] * bytes_per)
    if "node2vec" in options["methods"]:
        base += v * (4096 + 512 * len(options["seeds"]))
    memory = options["maximum_memory_mb"] * 2**20
    per_candidate = 1024 if purpose == "training" else 768
    size_by_ram = max(0, (memory - base) // per_candidate)
    capacity = min(n, options["work_budget"] // passes, disk // bytes_per, size_by_ram)
    exhaustive = n * passes <= options["work_budget"] and n * bytes_per <= disk and base <= memory
    return {**dimensions, "estimated_base_memory_bytes": base,
            "estimated_exhaustive_disk_bytes": n * bytes_per,
            "estimated_exhaustive_score_operations": n * passes, "score_passes": passes,
            "disk_free_bytes": free, "estimated_disk_budget_bytes": disk,
            "estimated_memory_budget_bytes": memory, "sample_capacity": capacity,
            "exhaustive_feasible": exhaustive, "base_memory_feasible": base <= memory,
            "stratified_scan_feasible": n <= options["work_budget"]}


def sample_capacity(estimate, options, design):
    limit = estimate["sample_capacity"]
    if design in STRATA_MAX:
        remaining_work = options["work_budget"] - estimate["universe"]
        limit = min(limit, max(0, remaining_work // estimate["score_passes"]))
    return limit


def select_design(requested, resource, purpose):
    design = ("exhaustive" if resource["exhaustive_feasible"] else "uniform") if (
        requested == "auto"
    ) else requested
    if not resource["base_memory_feasible"]:
        raise ValueError(f"{purpose}: estimated graph/index memory exceeds configured budget")
    if design == "exhaustive" and not resource["exhaustive_feasible"]:
        raise ValueError(f"{purpose}: estimated census exceeds resources; use a probability draw")
    if design in STRATA_MAX and not resource["stratified_scan_feasible"]:
        raise ValueError(f"{purpose}: stratification scans the universe; use a uniform draw or increase work_budget")
    return design
