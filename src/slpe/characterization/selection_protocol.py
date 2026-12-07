"""Eligibility, matched Pareto comparisons and conditional acquisition scenarios."""

from decimal import Decimal
from itertools import combinations
from math import ceil, isfinite
from statistics import mean

import pandas as pd


def divide(numerator, denominator):
    return numerator / denominator if pd.notna(denominator) and denominator > 0 else float("nan")


def complete_sum(values):
    return values.sum(min_count=len(values)) if len(values) else float("nan")


def evaluate(fields, rules, scenario):
    out = []
    states = {}
    for field, row in fields.iterrows():
        blocking = set()
        pending = set()
        for name, rule in rules.items():
            level = rule["class"]
            value = row[name]
            threshold = scenario.get("overrides", {}).get(name, rule["minimum"])
            preferred = name in scenario.get("preference_gate", [])
            ignored = scenario.get("aggregate_only", False) and rule["source"].startswith("remote")
            if ignored:
                decision = "out_of_scenario"
            elif pd.isna(value):
                decision = "missing"
            elif value >= threshold:
                decision = "meets"
            else:
                decision = "below"
            if decision == "below" and (level == "mandatory" or preferred):
                blocking.add(name)
            if (
                decision == "missing" and (level in {"mandatory", "confirmation"} or preferred)
            ) or (decision == "below" and level == "confirmation"):
                pending.add(name)
            out.append(
                {
                    "field": field,
                    "scenario": scenario["name"],
                    "criterion": name,
                    "class": level,
                    "value": value,
                    "threshold": threshold,
                    "result": decision,
                    "unit": rule["unit"],
                    "source": rule["source"],
                    "denominator": rule["denominator"],
                    "rationale": rule["rationale"],
                    "scenario_filter": preferred,
                }
            )
        states[field] = {
            "eligibility": "excluded" if blocking else "pending" if pending else "eligible",
            "exclusion_reasons": ";".join(sorted(blocking)),
            "pending_reasons": ";".join(sorted(pending)),
        }
    return pd.DataFrame(out), pd.DataFrame.from_dict(states, orient="index").rename_axis("field")


def dominates(left, right, dimensions):
    """Compare complete, method-compatible vectors, with all dimensions maximizing."""
    operands = [(left[d], right[d]) for d in dimensions]
    return (
        bool(operands)
        and all(pd.notna(a) and pd.notna(b) and a >= b for a, b in operands)
        and any(a > b for a, b in operands)
    )


def frontier(fields, dimensions):
    if not dimensions or len(dimensions) != len(set(dimensions)):
        raise ValueError("Pareto dimensions must be distinct and nonempty")
    numeric = fields[dimensions]
    # Positive affine duplicates contribute no extra information.
    kept = []
    for key in dimensions:
        redundant = False
        for previous in kept:
            pairs = numeric[[key, previous]].dropna()
            if len(pairs) >= 3 and len(pairs) == max(
                numeric[key].count(), numeric[previous].count()
            ):
                correlation = pairs[key].corr(pairs[previous]) if pairs[key].nunique() > 1 else None
                redundant |= correlation is not None and abs(1 - correlation) < 1e-12
        if not redundant:
            kept.append(key)
    data = numeric.to_dict("index")
    rows = []
    for field, point in data.items():
        comparable = all(pd.notna(point[k]) for k in kept)
        dominators = [
            other
            for other, values in data.items()
            if other != field and dominates(values, point, kept)
        ]
        rows.append(
            {
                "field": field,
                "pareto": "incomparable"
                if not comparable
                else "dominated"
                if dominators
                else "non_dominated",
                "dominators": ";".join(map(str, dominators)),
                "dimensions": ";".join(kept),
                "unavailable_dimensions": ";".join(k for k in kept if pd.isna(point[k])),
            }
        )
    return pd.DataFrame(
        rows, columns=["field", "pareto", "dominators", "dimensions", "unavailable_dimensions"]
    )


def combination_rows(fields, candidates, association, stable):
    """Enumerate and opt for robust portfolios with empirically low thematic overlap."""
    rows = []
    for size in (2, 3, 4):
        for ids in combinations(sorted(candidates), size):
            links = [association.get((a, b)) for a, b in combinations(ids, 2)]
            if any(link is None or not isfinite(link) for link in links):
                continue
            rows.append(
                {
                    "size": size,
                    "fields": ";".join(map(str, ids)),
                    "minimum_frontier_scenarios": min(stable[i] for i in ids),
                    "maximum_weighted_jaccard": max(links),
                    "mean_weighted_jaccard": mean(links),
                    "bibliographic_total": complete_sum(
                        fields.loc[list(ids), "bibliographic_total"]
                    ),
                    "source": "aggregate_and_remote_descriptive",
                }
            )
    names = [
        "size",
        "fields",
        "minimum_frontier_scenarios",
        "maximum_weighted_jaccard",
        "mean_weighted_jaccard",
        "bibliographic_total",
        "source",
    ]
    table = pd.DataFrame(rows, columns=names)
    if table.empty:
        return table.assign(recommended=pd.Series(dtype=bool))
    table = table.sort_values(
        [
            "size",
            "minimum_frontier_scenarios",
            "maximum_weighted_jaccard",
            "mean_weighted_jaccard",
            "bibliographic_total",
            "fields",
        ],
        ascending=[True, False, True, True, True, True],
    )
    table["recommended"] = ~table.duplicated("size")
    return table


def extrapolate_annual(
    years, factor, goal, page_size, list_price, allowance, bytes_per_work, retries
):
    adjusted = (years["semantic_remote_share"] * factor).clip(upper=1)
    pdf_adjusted = (years["pdf_share"] * factor).clip(upper=1)
    total = complete_sum(years["bibliographic_proxy"])
    semantic = complete_sum(years["bibliographic_proxy"] * adjusted)
    pdf = complete_sum(years["bibliographic_proxy"] * pdf_adjusted)
    rate = divide(semantic, total)
    pages = (
        int(complete_sum(years["bibliographic_proxy"].map(lambda n: ceil(n / page_size))))
        if pd.notna(total)
        else None
    )
    # One budget/status check for each actual list attempt.
    nominal = pages * list_price if pages is not None else None
    # Daily allowance cannot be pooled to fund part of a page.
    pages_per_day = int(Decimal(str(allowance)) // Decimal(str(list_price))) if list_price else None
    return {
        "bibliographic_volume": total,
        "semantic_conditional": semantic,
        "potential_urls_conditional": pdf,
        "semantic_factor": factor,
        "minimum_target": goal,
        "raw_records_for_goal": ceil(goal / rate) if rate > 0 else None,
        "goal_fits_frame": bool(semantic >= goal) if pd.notna(semantic) else None,
        "pages": pages,
        "budget_checks": pages,
        "requests": pages * 2 if pages is not None else None,
        "request_ceiling_with_retries": pages * 2 * (1 + retries) if pages is not None else None,
        "quota_metered_usd": nominal,
        "quota_ceiling_usd": nominal * (1 + retries) if nominal is not None else None,
        "quota_days_full_allowance": ceil(pages / pages_per_day)
        if pages_per_day and pages is not None
        else None,
        "metadata_gb_conditional": total * bytes_per_work / 1e9 if pd.notna(total) else None,
        "source": "aggregate_volume_and_remote_descriptive_scenarios",
    }
