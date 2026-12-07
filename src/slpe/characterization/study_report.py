"""Generate field comparison tables and scientific figures from frozen results."""

from __future__ import annotations

import csv
from collections import Counter, defaultdict

from slpe.characterization.aggregates import diversity, ratio, safe_total
from slpe.characterization.inference import design_summary
from slpe.characterization.study import UNKNOWN, years_before


def write_table(out, name, records, formats):
    rows = list(records)
    if not rows:
        return {}
    columns = list(dict.fromkeys(k for row in rows for k in row))
    paths = {}
    for fmt in formats:
        target = out / f"{name}.{fmt}"
        temporary = target.with_suffix(".tmp")
        if fmt == "csv":
            with temporary.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
        else:
            import pyarrow as pa
            import pyarrow.parquet as pq

            data = {key: [row.get(key) for row in rows] for key in columns}
            for key, values in data.items():
                present = [v for v in values if v is not None]
                if present and any(isinstance(v, str) for v in present):
                    data[key] = [str(v) if v is not None else None for v in values]
            pq.write_table(pa.table(data), temporary)
        temporary.replace(target)
        paths[target.name] = target
    return paths


def document_rollup(rows, metrics, confidence):
    result = {}
    for metric in metrics:
        stats = design_summary([item for item in rows if item["metric"] == metric], confidence)
        result.update({
            f"{metric}_yes_ht": stats["estimate_total"],
            f"{metric}_valid_ht": stats["estimate_valid"],
            **{f"{metric}_{key}": stats.get(key) for key in (
                "fraction", "uncertainty", "total_variance", "fraction_variance",
                "ci_total_low", "ci_total_high", "ci_fraction_low", "ci_fraction_high",
                "descriptive_fraction", "observed_valid",
            )},
        })
    return result


def summaries(yearly, temporal, distributions, individual, fields, taxonomy, options, as_of):
    by_field = defaultdict(list)
    for row in yearly:
        by_field[str(row["field"])].append(row)
    frames = defaultdict(set)
    remote = any(row.get("source") == "openalex_api_sample_descriptive"
                 for row in individual.get("sample_design", []))
    for row in individual.get("sample_design", []):
        frames[row["field"]].add(row["year"])
    local = defaultdict(list)
    for row in individual.get("document_indicators", []):
        local[row["field"]].append(row)
    numeric = defaultdict(list)
    for row in individual.get("numeric_indicators", []):
        numeric[row["field"]].append(row)
    topics = defaultdict(set)
    for row in individual.get("document_categories", []):
        if row["family"] == "associated_topic":
            topics[row["field"]].add(row["category"])
    thematic = defaultdict(Counter)
    thematic_year = defaultdict(Counter)
    for row in distributions:
        if row["family"] == "primary_subfield":
            field, year, category = row["field"], row["year"], row["category"]
            thematic[field][category] += row["count"]
            thematic_year[field, year][category] += row["count"]
    derived = []
    for (field, year), counts in sorted(thematic_year.items()):
        known = [n for cat, n in counts.items() if cat != UNKNOWN]
        possible = sum(node["field_id"] == field and node["valid"]
                       for node in taxonomy["tables"]["subfields"].values())
        derived.append({"field": field, "year": year, "known_count": sum(known),
                        "all_count": sum(counts.values()), "registered_subfields": possible,
                        "source": "api_aggregate", **diversity(known, possible)})
    summary = []
    chosen_metrics = ("title", "semantic_validated", "potential_free_pdf",
                      "alternative_free_pdf", "open_license_on_observed_pdf",
                      "cited_current", "references", *[f"potential_disruption_{h}"
                                                      for h in options.horizons])
    for field, node in fields.items():
        records = by_field[field]
        scalar = {key: safe_total(row.get(key) for row in records) for key in (
            "all_works", "type_scope", "bibliographic_proxy", "abstract", "english",
            "semantic_proxy", "references", "cited", "open_access", "journal_article",
            "conference_type", "conference_source", "article_type", "article_or_conference_type",
            "oa_semantic_proxy", "oa_references", "primary_partition_total",
            *[f"{m}_{h}" for h in options.horizons for m in ("mature", "potential_disruption")],
        )}
        ratios = {f"{key}_fraction": (
            ratio(scalar[key], scalar["bibliographic_proxy"]) if (
                scalar[key] is not None and scalar["bibliographic_proxy"] is not None
                and scalar[key] <= scalar["bibliographic_proxy"]
            ) else None
        ) for key in ("abstract", "semantic_proxy", "references", "cited", "open_access")}
        for name in ("oa_semantic_proxy", "oa_references"):
            ratios[f"{name}_fraction"] = ratio(scalar[name], scalar["open_access"]) if (
                scalar[name] is not None and scalar["open_access"] is not None
                and scalar[name] <= scalar["open_access"]
            ) else None
        start, end = records[0]["all_works"], records[-1]["all_works"]
        predictor = [r["semantic_proxy"] for r in temporal
                     if r["field"] == field and r["window"] == "predictor"]
        possible = {level: sum(x["valid"] and x["field_id"] == field
                              for x in taxonomy["tables"][level].values())
                    for level in ("subfields", "topics")}
        present = thematic[field]
        coverage = sum(fid == field for fid, _ in thematic_year)
        required = len(records) if options.thematic_by_year else 1
        di = diversity([count for key, count in present.items() if key != UNKNOWN]
                       if coverage == required else [], possible["subfields"])
        represented = (sum(key != UNKNOWN and count > 0 for key, count in present.items())
                       if coverage == required else None)
        diversity_statistics = {
            key: design_summary([r for r in numeric[field] if r["metric"] == f"weighted.{key}"],
                                options.confidence, measures=True)
            for key in ("effective", "entropy", "external_weight", "concentration")
        }
        summary.append({"field": field, "name": node["name"], "domain": node["domain_id"],
                        "primary_scope": "selected_frozen_fields", **scalar, **ratios,
                        "primary_share": ratio(safe_total(r["primary_population_count"] for r in records),
                                               scalar["primary_partition_total"])
                                         if all(r["primary_share"] is not None for r in records) else None,
                        "growth_absolute_period": end - start if start is not None and end is not None else None,
                        "cagr": (end / start) ** (1 / (len(records) - 1)) - 1
                                if start and end is not None and len(records) > 1 else None,
                        "minimum_predictor_semantic_proxy": min(predictor) if (
                            predictor and None not in predictor
                        ) else None,
                        "inconsistent_annual_metrics": ",".join(sorted({
                            key.removesuffix("_state") for r in records for key, value in r.items()
                            if key.endswith("_state") and value.startswith("inconsistent")
                        })),
                        "registered_subfields": possible["subfields"], "represented_subfields": represented,
                        "subfield_groups_available": coverage, "subfield_groups_requested": required,
                        "registered_topics": possible["topics"],
                        "observed_associated_topics": len(topics[field]) if local[field] else None,
                        "subfield_entropy": di["entropy"], "subfield_effective": di["effective"],
                        **{f"weighted_{k}_{suffix}": stats.get(stat_key)
                           for k, stats in diversity_statistics.items()
                           for suffix, stat_key in (("field_mean", "fraction"),
                               ("descriptive_mean", "descriptive_fraction"), ("ci_low", "ci_fraction_low"),
                               ("ci_high", "ci_fraction_high"), ("variance", "fraction_variance"),
                               ("uncertainty", "uncertainty"))},
                        "individual_source": ("openalex_api_sample_descriptive" if remote and frames[field] else
                                              "local_frame_ht" if local[field] else
                                              "local_empty_frame" if frames[field] else "unavailable"),
                        "individual_uncertainty": "unknown_inclusion_probabilities" if remote else (
                            "stratified_taylor_fpc_when_defined" if local[field] else None),
                        "taxonomy_valid": node["valid"], **{f"local_{k}": v for k, v in
                            document_rollup(local[field], chosen_metrics, options.confidence).items()}})
    for row in temporal:
        frame = [item for item in local[row["field"]] if row["start"] <= item["year"] <= row["end"]]
        expected_years = set(range(row["start"], row["end"] + 1))
        local_years = {item["year"] for item in frame}
        row["local_years_with_observations"] = len(local_years)
        row["local_frame_years"] = len(expected_years & frames[row["field"]])
        observation_only = row["window"].startswith("citation_observation_")
        subset = frame if expected_years <= frames[row["field"]] and not observation_only else []
        rolled = document_rollup(subset, chosen_metrics, options.confidence)
        row.update({f"local_{k}": v for k, v in rolled.items()})
        row["semantic_validated_estimate"] = rolled["semantic_validated_yes_ht"]
        row["semantic_validated_estimate_ci_low"] = rolled["semantic_validated_ci_total_low"]
        row["semantic_validated_estimate_ci_high"] = rolled["semantic_validated_ci_total_high"]
        row["semantic_validated_descriptive_fraction"] = rolled["semantic_validated_descriptive_fraction"]
        row["source"] = ("api_aggregate_and_remote_descriptive" if subset and remote else
                         "api_aggregate_and_separate_local_frame" if subset else "api_aggregate")
        div = [r for r in numeric[row["field"]] if r["metric"] == "weighted.effective"
               and row["start"] <= r["year"] <= row["end"]]
        stats = design_summary(div if subset else [], options.confidence, measures=True)
        row["local_weighted_effective_fields_mean"] = stats["fraction"]
        row["weighted_effective_fields_descriptive_mean"] = stats.get("descriptive_fraction")
    disruption = []
    for row in yearly:
        for h in options.horizons:
            disruption.append({"field": row["field"], "year": row["year"], "horizon_years": h,
                "reference_date": as_of.isoformat(), "last_mature_publication_date": years_before(as_of, h).isoformat(),
                "denominator": row.get("bibliographic_proxy"), "references": row.get("references"),
                "mature": row.get(f"mature_{h}"),
                "potentially_disruption_eligible": row.get(f"potential_disruption_{h}"),
                "direct_citations_in_horizon": None, "effectively_measurable": None,
                "source": "api_aggregate"})
    return summary, derived, disruption


def make_figures(table_root, output, verified_paths):
    """Figures are produced only for families with available structured inputs."""
    import numpy as np
    import pandas as pd
    from matplotlib import colormaps
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    output.mkdir(exist_ok=True, parents=True)
    artifacts = {}

    def read(name):
        path = table_root / f"{name}.csv"
        if f"tables/{path.name}" in verified_paths:
            data = pd.read_csv(path)
        elif f"tables/{name}.parquet" in verified_paths:
            data = pd.read_parquet(table_root / f"{name}.parquet")
        else:
            return pd.DataFrame()
        for key in ("field", "assigned_field", "field_a", "field_b"):
            if key in data:
                data[key] = data[key].astype(str)
        return data

    summary = read("field_summary")
    if summary.empty:
        return artifacts
    fields = summary.sort_values(["name", "field"])["field"].tolist()
    names = dict(zip(summary["field"], summary["name"], strict=True))
    registered = read("taxonomy_fields")
    if not registered.empty:
        names.update(zip(registered["id"].astype(str), registered["name"], strict=True))

    def figure(width=9, height=None):
        fig = Figure(figsize=(width, height or max(4, len(fields) * .30)), layout="constrained")
        FigureCanvasAgg(fig)
        return fig, fig.subplots()

    def save(name, fig):
        for fmt in ("pdf", "png"):
            path = output / f"{name}.{fmt}"
            fig.savefig(path, dpi=300)
            artifacts[f"figures/{path.name}"] = path
        fig.clear()

    def heatmap(name, frame, columns, title, units, *, bounded=False, index=None, inconsistent=None):
        ordered = frame.reindex(index=index or fields, columns=columns).apply(pd.to_numeric, errors="coerce")
        invalid = (inconsistent.reindex(index=ordered.index, columns=columns).fillna(False)
                   if inconsistent is not None else None)
        has_invalid = invalid is not None and invalid.to_numpy(dtype=bool).any()
        if not ordered.notna().any().any() and not has_invalid:
            return
        fig, ax = figure(max(8, len(columns) * .47 + 3))
        image = ax.imshow(np.ma.masked_invalid(ordered.to_numpy(dtype=float)), aspect="auto",
                          cmap=colormaps["cividis"].with_extremes(bad="#dadada"), vmin=0 if bounded else None, vmax=1 if bounded else None)
        ax.set(yticks=range(len(ordered)), yticklabels=[names.get(k, k) for k in ordered.index],
               xticks=range(len(columns)), xticklabels=columns,
               title=f"{title}\nGrey: missing/unavailable" + (" · ×: inconsistent" if has_invalid else ""))
        if has_invalid:
            for i, j in np.argwhere(invalid.to_numpy(dtype=bool)):
                ax.text(j, i, "×", color="#963622", ha="center", va="center",
                        fontweight="bold", fontsize=11)
        ax.tick_params(axis="x", labelrotation=35, labelsize=8)
        ax.tick_params(axis="y", labelsize=8)
        fig.colorbar(image, ax=ax, label=units, shrink=.86)
        save(name, fig)

    counts = summary.dropna(subset=["all_works"]).sort_values("all_works")
    if not counts.empty:
        fig, ax = figure()
        ax.barh(counts["name"], counts["all_works"], color="#24537a")
        if counts["all_works"].min() > 0 and counts["all_works"].max() / counts["all_works"].min() > 100:
            ax.set_xscale("log")
        ax.set(xlabel="Works in the primary-field partition (all types)",
               title="Scientific production by OpenAlex field")
        save("01_volume", fig)

    annual = read("field_year_statistics")
    if not annual.empty:
        heatmap("02_years", annual.pivot(index="field", columns="year", values="all_works"),
                sorted(annual["year"].unique()), "Annual scientific production", "Works")
    wide = summary.set_index("field")
    for filename, columns, title in [
        ("03_semantic", {"abstract_fraction": "Abstract proxy", "semantic_proxy_fraction": "Semantic proxy",
                         "local_semantic_validated_fraction": "Validated local"}, "Semantic coverage"),
        ("03_semantic_descriptive", {"local_semantic_validated_descriptive_fraction": "Observed sample"},
         "Validated text in remote samples (descriptive)"),
        ("05_pdf_descriptive", {"local_potential_free_pdf_descriptive_fraction": "Observed sample"},
         "Potential external PDFs in remote samples (descriptive)"),
        ("04_bibliometric", {"references_fraction": "References", "cited_fraction": "Cited (current)"},
         "Bibliometric coverage"),
        ("05_oa", {"open_access_fraction": "Open access", "local_potential_free_pdf_fraction": "Potential external PDF"},
         "Open access and potential PDF availability"),
        ("12_summary", {"semantic_proxy_fraction": "Semantic proxy", "references_fraction": "References",
                        "open_access_fraction": "Open access",
                        "local_potential_free_pdf_fraction": "Potential external PDF",
                        "local_semantic_validated_fraction": "Validated local"},
         "Dimensions of field feasibility"),
    ]:
        table = wide.reindex(columns=list(columns)).rename(columns=columns)
        markers = pd.DataFrame(index=wide.index)
        for key, label in columns.items():
            metric = key.removesuffix("_fraction")
            markers[label] = wide["inconsistent_annual_metrics"].astype("string").fillna("").map(
                lambda value, key=metric: key in str(value).split(",")
            )
        heatmap(filename, table, list(columns.values()), title, "Fraction of applicable population",
                bounded=True, inconsistent=markers)
    local_indicators = read("document_indicators")
    if not local_indicators.empty:
        use = local_indicators[(local_indicators["metric"] == "potential_free_pdf")
                               & local_indicators["ci_low"].notna()
                               & (local_indicators["ci_method"] == "stratified_taylor_fpc")]
        if not use.empty:
            fig, ax = figure(9, 5)
            for f, rows in use.groupby("field"):
                errors = np.array([rows["fraction"] - rows["ci_low"],
                                   rows["ci_high"] - rows["fraction"]]).clip(0)
                ax.errorbar(rows["year"], rows["fraction"], yerr=errors,
                            linestyle="none", marker="o", markersize=2, alpha=.5)
            ax.set(xlabel="Publication year", ylabel="Fraction with potential external PDF",
                   ylim=(0, 1), title="Field–year estimates with finite-population intervals")
            save("05_pdf_uncertainty", fig)
    categories = read("document_categories")
    if not categories.empty:
        for family, name in (("pdf_license", "06_licenses"), ("pdf_version", "06_versions")):
            rows = categories[categories["family"] == family]
            if rows.empty:
                continue
            table = rows.pivot_table(index="field", columns="category",
                                     values="estimate_ht" if rows["estimate_ht"].notna().any() else "count",
                                     aggfunc="sum")
            table = table.div(table.sum(axis=1), axis=0)
            heatmap(name, table, list(table), family.replace("_", " ").capitalize(),
                    "Fraction of works with observed potential PDF", bounded=True)
    assignment = read("assignment_summary")
    if not assignment.empty:
        table = assignment.pivot(index="field", columns="method", values="share")
        assigned_fields = sorted(set(fields) | set(table.index), key=lambda f: names.get(f, f))
        heatmap("07_assignment", table, list(table), "Alternative field assignments",
                "Weighted share of classified frame", bounded=True, index=assigned_fields)
    hist = read("numeric_histograms")
    if not hist.empty:
        for metric, name in (("weighted.entropy", "08_entropy"), ("weighted.effective", "08_effective")):
            counts = hist[hist["metric"] == metric].groupby("value")["count"].sum()
            if len(counts):
                fig, ax = figure(height=4)
                values = counts.index.to_numpy()
                lo, hi = min(values), max(values)
                if lo == hi:
                    lo, hi = lo - .01, hi + .01
                ax.hist(values, weights=counts.values, bins=np.linspace(lo, hi, 32),
                        color="#24537a")
                ax.set(xlabel=metric.replace(".", " ").replace("_", " "),
                       ylabel="Drawn publications (unweighted)", title="Sample distribution")
                save(name, fig)
    assoc = read("association_matrix")
    if not assoc.empty:
        matrix = assoc[assoc["method"] == "weighted"].pivot(index="field_a", columns="field_b", values="jaccard")
        axis = sorted(set(fields) | set(matrix.columns), key=lambda f: names.get(f, f))
        matrix = matrix.reindex(columns=axis).rename(columns=names)
        heatmap("09_association", matrix, [names.get(f, f) for f in axis],
                "Coassignment of OpenAlex fields", "Jaccard overlap", bounded=True, index=axis)
    temporal = read("field_temporal_coverage")
    if not temporal.empty:
        selected = temporal.loc[temporal["window"] == "predictor", ["field", "cut", "semantic_proxy", "semantic_proxy_state"]]
        table = selected.pivot(index="field", columns="cut", values="semantic_proxy")
        marks = selected.assign(inconsistent=selected["semantic_proxy_state"].str.startswith("inconsistent")
                                ).pivot(index="field", columns="cut", values="inconsistent")
        heatmap("10_predictor", table, list(table), "Predictor-window semantic proxy", "Works",
                inconsistent=marks)
        named = temporal[~temporal["window"].str.startswith("citation_observation_")].copy()
        named["window_and_cut"] = named["cut"].astype(str) + " · " + named["window"].str.replace("_", " ")
        estimands = [
            ("semantic_validated_estimate", "10_validated", "Validated semantic coverage in local frame",
             "Estimated works", False),
            ("semantic_validated_descriptive_fraction", "10_validated_descriptive",
             "Validated semantic coverage in remote sample", "Observed fraction", True),
        ]
        for column, figure_name, label, unit, bounded in estimands:
            converted = named.pivot(index="field", columns="window_and_cut", values=column)
            heatmap(figure_name, converted, list(converted), label, unit, bounded=bounded)
    disruption = read("field_disruption_eligibility")
    if not disruption.empty:
        options = disruption.groupby(["field", "horizon_years"])[
            ["potentially_disruption_eligible", "denominator"]
        ].agg(lambda v: v.sum() if v.notna().all() else np.nan).reset_index()
        options["share"] = options["potentially_disruption_eligible"] / options["denominator"].replace(0, np.nan)
        table = options.pivot(index="field", columns="horizon_years", values="share")
        heatmap("11_disruption", table, list(table), "Mature publications with indexed references",
                "Fraction of scoped bibliographic records", bounded=True)
    return artifacts
