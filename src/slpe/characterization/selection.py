"""Domain selection from an immutable, previously characterized OpenAlex run."""

from datetime import date
from math import ceil, isclose

import pandas as pd

from slpe.characterization.selection_audit import (
    read_json,
    read_only,
    read_table,
    sqlite_sample,
    window_audit,
)
from slpe.characterization.selection_protocol import (
    combination_rows,
    complete_sum,
    divide,
    evaluate,
    extrapolate_annual,
    frontier,
)

KEY = ["field", "year"]
REMOTE = "openalex_api_sample_descriptive"
ANNUAL_METRICS = (
    "bibliographic_proxy",
    "semantic_proxy",
    "references",
    "open_access",
    "mature_3",
    "mature_5",
    "potential_disruption_3",
    "potential_disruption_5",
)
SELECTED_WINDOWS = ["observed_history", "predictor", "emergence"]


def ratio_of_counts(data, num, den):
    return divide(complete_sum(data[num]), complete_sum(data[den]))


def check_record(name, ok, detail, *, warning=False):
    return {
        "check": name,
        "state": "pass" if ok else "warning" if warning else "blocking",
        "detail": detail,
    }


def acquisition_audit(root, config, results, initial_checks):
    study = results["config"]["field_study"]
    expected_years = range(study["year_min"], study["year_max"] + 1)
    fields = read_table(root, "taxonomy_fields")
    field_ids = fields["id"].astype(int).tolist()
    progress = read_table(root, "api_sample_progress")
    annual = read_table(root, "field_year_statistics")
    windows = read_table(root, "field_temporal_coverage")
    document = read_table(root, "document_indicators")
    query = read_table(root, "query_audit")
    coverage = read_table(root, "indicator_coverage")
    comparison = read_table(root, "population_comparison")
    design = read_table(root, "sample_design")
    expected = {(f, y) for f in field_ids for y in expected_years}
    plan = read_json(root / "planned-usage.json")

    checks = list(initial_checks)
    for name, table in {
        "sample": progress,
        "annual": annual,
        "design": design,
        "comparison": comparison,
    }.items():
        ok = set(table[KEY].itertuples(index=False, name=None)) == expected and len(table) == len(
            expected
        )
        checks.append(
            check_record(f"{name}_keys", ok, f"{len(table)} estratos; {len(expected)} previstos")
        )
    if any(row["state"] == "blocking" for row in checks):
        raise ValueError(
            "Ausência, duplicação ou incompatibilidade de estratos nos arquivos de origem"
        )
    plan_rows = pd.DataFrame(plan["individual"]["strata"])
    plan_rows["field"] = plan_rows["field"].astype(int)
    plan_diff = progress[KEY + ["planned"]].merge(
        plan_rows[KEY + ["planned"]],
        on=KEY,
        how="outer",
        suffixes=("_scientific", "_quote"),
        validate="one_to_one",
    )
    stale_plan = plan_diff[plan_diff["planned_scientific"] != plan_diff["planned_quote"]].copy()
    checks.append(
        check_record(
            "prior_quote_vs_frozen_draw",
            stale_plan.empty,
            f"{len(stale_plan)} divergências; prevalece o diário congelado",
            warning=True,
        )
    )
    frozen = progress.set_index(KEY).sort_index()
    design = design.set_index(KEY).sort_index()
    comparison = comparison.set_index(KEY).sort_index()
    definition_columns = ["filter", "seed", "planned", "valid"]
    progress_columns = ["received", "valid", "planned"]
    stopped_cells = int(progress["state"].ne("completed").sum())
    checks.append(
        check_record(
            "individual_strata_complete",
            not stopped_cells,
            f"{stopped_cells} estratos ainda sem conclusão",
            warning=True,
        )
    )
    checks.append(
        check_record(
            "frozen_design_consistency",
            frozen[definition_columns].eq(design[definition_columns]).all().all()
            and frozen[progress_columns].eq(comparison[progress_columns]).all().all(),
            "Amostra, desenho e comparação de quadros, alinhados por área e ano",
        )
    )
    remote_columns = [
        "inclusion_probability",
        "estimate_yes_ht",
        "estimate_valid_ht",
        "ci_low",
        "ci_high",
    ]
    remote = (
        document["source"].eq(REMOTE).all()
        and document[remote_columns].isna().all().all()
        and comparison["join_allowed_for_inference"].eq(False).all()
    )
    checks.append(
        check_record(
            "remote_inference_excluded",
            remote,
            "Probabilidades, HT e IC ausentes no desenho remoto",
        )
    )
    checks.append(
        check_record(
            "sample_accounting",
            (
                progress["received"]
                == progress["valid"] + progress["duplicates"] + progress["invalid"]
            ).all(),
            "Recebidos = válidos + duplicados + inválidos",
        )
    )
    as_of = date.fromisoformat(results["params"]["as_of"])
    counts, reasons, languages, mismatches = sqlite_sample(
        root, study, results["config"]["seed"], as_of, progress
    )
    checks.extend(
        check_record(f"sqlite/{name}", n == 0, f"{n} divergências")
        for name, n in sorted(mismatches.items())
    )
    semantic = document[document["metric"].eq("semantic_validated")][KEY + ["yes", "valid"]]
    sampled = progress.merge(counts, on=KEY, how="left", validate="one_to_one").merge(
        semantic.rename(columns={"yes": "semantic_eligible", "valid": "semantic_denominator"}),
        on=KEY,
        how="left",
        validate="one_to_one",
    )
    checks.append(
        check_record(
            "database_counts",
            sampled["valid"].eq(sampled["sqlite_valid"]).all()
            and sampled["valid"].eq(sampled["semantic_denominator"]).all()
            and sampled["semantic_eligible"].eq(sampled["semantic_revalidated"]).all(),
            "Quantidade válida e semântica revalidada linha a linha",
        )
    )
    stored_different = int(
        (sampled["stored_semantic_flag"] - sampled["semantic_revalidated"]).abs().sum()
    )
    checks.append(
        check_record(
            "acquisition_flag_vs_document_validation",
            stored_different == 0,
            f"Diferença absoluta somada por estrato: {stored_different}; usa a validação documental",
            warning=True,
        )
    )
    with read_only(root / "queries.sqlite") as db:
        records = pd.read_sql_query("SELECT id,params,complete FROM queries", db)
    expected_queries = records.set_index("id").sort_index()
    audit_queries = query.set_index("id").sort_index()
    checks.append(
        check_record(
            "query_journal",
            expected_queries.index.equals(audit_queries.index)
            and all(expected_queries["complete"] == audit_queries["complete"])
            and expected_queries["params"].map(str).equals(audit_queries["params"].map(str)),
            f"{len(query)} consultas; diário e parâmetros recuperados",
        )
    )
    temporal_failures = window_audit(annual, windows, ANNUAL_METRICS)
    checks.append(
        check_record(
            "annual_to_temporal", not temporal_failures, str(temporal_failures[:12]), warning=True
        )
    )
    expected_cuts = set(config["cuts"])
    core = windows.loc[windows["window"].isin(SELECTED_WINDOWS)]
    checks.append(
        check_record(
            "cut_keys",
            len(core) == len(field_ids) * len(expected_cuts) * 3
            and set(core["cut"]) == expected_cuts
            and not core.duplicated(["field", "cut", "window"]).any(),
            f"{len(core)} janelas de histórico, predição e emergência",
        )
    )
    grouped_warnings = coverage.groupby(["severity", "issue"], dropna=False).size()
    checks.extend(
        {
            "check": f"coverage/{issue}",
            "state": "warning" if severity == "warning" else "localized",
            "detail": f"{count} ocorrências; consulte indicator_coverage.csv",
        }
        for (severity, issue), count in grouped_warnings.items()
    )
    return {
        "annual": annual,
        "windows": windows,
        "sampled": sampled,
        "checklist": pd.DataFrame(checks),
        "query": query,
        "document": document,
        "reasons": reasons,
        "languages": languages,
        "plan_diff": stale_plan,
        "coverage": coverage,
        "invalid_temporal_fields": {row[0] for row in temporal_failures},
        "as_of": as_of,
        "plan": plan,
        "study": study,
        "acquisition_api": results["stats"]["api_executions"],
    }


def domain_evidence(root, evidence, config):
    annual = evidence["annual"]
    sampled = evidence["sampled"]
    windows = evidence["windows"]
    document = evidence["document"]
    summary = read_table(root, "field_summary").set_index("field")
    numeric = read_table(root, "numeric_indicators")
    assignment = read_table(root, "field_assignment")
    transfer = read_table(root, "weight_transfer_matrix")
    shares_summed = transfer.groupby(["method", "primary"])["conditional_share"].sum(min_count=1)
    agreement = read_table(root, "assignment_agreement")
    observed_mass = assignment.groupby(["field", "year", "method"])["observed_contribution"].sum(
        min_count=1
    )
    counts_by_cell = sampled.set_index(KEY)["valid"]
    primary = read_table(root, "assignment_summary")
    annual = annual.merge(
        sampled[
            KEY
            + [
                "semantic_eligible",
                "semantic_denominator",
                "semantic_with_references",
                "valid",
                "planned",
                "state",
            ]
        ],
        on=KEY,
        validate="one_to_one",
    )
    fractions = document.pivot(index=KEY, columns="metric", values="fraction")
    annual = annual.merge(
        fractions[["potential_free_pdf", "semantic_validated"]].rename(
            columns={
                "potential_free_pdf": "pdf_share",
                "semantic_validated": "semantic_remote_share",
            }
        ),
        left_on=KEY,
        right_index=True,
        validate="one_to_one",
    )
    annual["semantic_reference_share_remote"] = (
        annual["semantic_with_references"] / annual["semantic_eligible"]
    )
    required_metrics = ["bibliographic_proxy", "semantic_proxy", "references"]
    annual_source = "api_aggregate_and_openalex_api_sample_descriptive"
    annual["selection_source"] = annual_source
    out = []
    temporal = []
    for field, years in annual.groupby("field"):
        published = summary.loc[field]
        spans = windows[windows["field"] == field]
        cohort = document[document["field"] == field]
        field_numeric = numeric[numeric["field"] == field]
        scope = years.set_index("year")
        has_complete_coverage = True
        for row in spans.to_dict("records"):
            labels = [row["start"], row["end"]]
            period = scope.loc[labels[0] : labels[1]]
            calendar_only = row["window"] not in SELECTED_WINDOWS
            complete = (
                bool(row["window_calendar_complete"])
                and not calendar_only
                and (
                    len(period) == labels[1] - labels[0] + 1
                    and period["state"].eq("completed").all()
                    and period["semantic_denominator"].gt(0).all()
                    and period[required_metrics].notna().all().all()
                )
            )
            if not calendar_only:
                has_complete_coverage &= complete
            temporal.append(
                {
                    "field": field,
                    "cut": row["cut"],
                    "window": row["window"],
                    "start": labels[0],
                    "end": labels[1],
                    "availability": "calendar_only"
                    if calendar_only
                    else "observed"
                    if complete
                    else "incomplete",
                    "calendar_complete": row["window_calendar_complete"],
                    **{key: row[key] for key in ANNUAL_METRICS},
                    **{f"{key}_state": row[f"{key}_state"] for key in ANNUAL_METRICS},
                    "semantic_remote_share": row["semantic_validated_descriptive_fraction"],
                    "semantic_remote_n": row["local_semantic_validated_observed_valid"],
                    "reference_remote_share": row["local_references_descriptive_fraction"],
                    "pdf_remote_share": row["local_potential_free_pdf_descriptive_fraction"],
                    "pdf_remote_n": row["local_potential_free_pdf_observed_valid"],
                    "references_among_semantic_remote": ratio_of_counts(
                        period, "semantic_with_references", "semantic_eligible"
                    )
                    if not calendar_only
                    else None,
                    "semantic_proxy_share": divide(
                        row["semantic_proxy"], row["bibliographic_proxy"]
                    ),
                    "reference_share": divide(row["references"], row["bibliographic_proxy"]),
                    "source": annual_source,
                }
            )
        field_windows = pd.DataFrame(temporal[-len(spans) :])
        predictor = field_windows[field_windows["window"] == "predictor"]
        emergence = field_windows[field_windows["window"] == "emergence"]
        grouped = cohort.groupby("metric")[["yes", "valid", "missing"]].sum(min_count=1)
        densities = (
            field_numeric.assign(mass=field_numeric["mean"] * field_numeric["valid"])
            .groupby("metric")[["mass", "valid"]]
            .sum(min_count=1)
        )
        record = {
            "field": field,
            "name": published["name"],
            "domain": published["domain"],
            "integrity": int(field not in evidence["invalid_temporal_fields"])
            if all(
                years[k].notna().all() and complete_sum(years[k]) == published[k]
                for k in required_metrics
            )
            else float("nan"),
            "temporal_coverage": 1 if has_complete_coverage else float("nan"),
            "bibliographic_total": complete_sum(years["bibliographic_proxy"]),
            "semantic_proxy_total": complete_sum(years["semantic_proxy"]),
            "reference_total": complete_sum(years["references"]),
            "projected_semantic": complete_sum(
                years["bibliographic_proxy"] * years["semantic_remote_share"]
            ),
            "weakest_predictor_semantic": predictor["semantic_proxy"].min(skipna=False),
            "weakest_emergence_semantic": emergence["semantic_proxy"].min(skipna=False),
            "weakest_semantic_proxy_share": predictor["semantic_proxy_share"].min(skipna=False),
            "weakest_reference_share": predictor["reference_share"].min(skipna=False),
            "weakest_semantic_reference_share": predictor["references_among_semantic_remote"].min(
                skipna=False
            ),
            "weakest_remote_semantic_share": predictor["semantic_remote_share"].min(skipna=False),
            "remote_semantic_annual_min": years["semantic_remote_share"].min(skipna=False),
            "remote_semantic_annual_max": years["semantic_remote_share"].max(skipna=False),
            "pdf_share": divide(
                grouped.at["potential_free_pdf", "yes"], grouped.at["potential_free_pdf", "valid"]
            ),
            "thematic_effective": published["weighted_effective_descriptive_mean"],
            "thematic_effective_uniform": divide(
                densities.at["uniform.effective", "mass"],
                densities.at["uniform.effective", "valid"],
            ),
            "thematic_external_weight": published["weighted_external_weight_descriptive_mean"],
            "thematic_entropy": published["weighted_entropy_descriptive_mean"],
            "thematic_concentration": published["weighted_concentration_descriptive_mean"],
            "primary_share_all_works": published["primary_share"],
            "growth_cagr_all_works": published["cagr"],
            "growth_absolute_all_works": published["growth_absolute_period"],
            "sample_valid": complete_sum(years["valid"]),
            "semantic_validated": complete_sum(years["semantic_eligible"]),
            "source_aggregate": "api_aggregate",
            "source_individual": REMOTE,
        }
        for key in (
            "all_works",
            "article_type",
            "article_or_conference_type",
            "conference_type",
            "conference_source",
            "journal_article",
            "abstract",
            "english",
            "cited",
            "open_access",
            "mature_3",
            "mature_5",
            "potential_disruption_3",
            "potential_disruption_5",
        ):
            record[f"aggregate_{key}"] = complete_sum(years[key])
        record["conference_type_increment"] = (
            record["aggregate_article_or_conference_type"] - record["aggregate_article_type"]
        )
        for key, result in grouped.iterrows():
            record[f"sample_{key}_yes"] = result["yes"]
            record[f"sample_{key}_valid"] = result["valid"]
            record[f"sample_{key}_missing"] = result["missing"]
            record[f"sample_{key}_share"] = divide(result["yes"], result["valid"])
        for key, result in densities.iterrows():
            record[f"sample_{key}_mean"] = divide(result["mass"], result["valid"])
        for method in ("uniform", "weighted"):
            subset = agreement[agreement["method"].eq(method) & agreement["primary"].eq(field)]
            denom = subset["observed_count"].sum()
            record[f"{method}_dominant_agreement_remote"] = divide(
                subset.loc[subset["dominant"].eq(field), "observed_count"].sum(), denom
            )
            record[f"{method}_off_diagonal_weight_remote"] = 1 - transfer.loc[
                transfer["method"].eq(method)
                & transfer["primary"].eq(field)
                & transfer["assigned_field"].eq(field),
                "conditional_share",
            ].sum(min_count=1)
        out.append(record)

    checks = [
        check_record(
            "thematic_normalization",
            bool((shares_summed.sub(1).abs() < 1e-8).all())
            and all(
                isclose(total, counts_by_cell.at[(f, y)], abs_tol=1e-6)
                for (f, y, _), total in observed_mass.items()
            ),
            "Soma de pesos por método no estrato e matriz condicional",
        ),
        check_record(
            "thematic_global_observed_mass",
            all(
                isclose(part["observed_weight_mass"].sum(), counts_by_cell.sum(), abs_tol=1e-6)
                for _, part in primary.groupby("method")
            ),
            "Atribuições primária, uniforme e ponderada conservam massa observada",
        ),
    ]
    fields = pd.DataFrame(out).set_index("field")
    fields["article_share_characterized"] = fields["bibliographic_total"] / complete_sum(
        fields["bibliographic_total"]
    )
    # A missing operations cap leaves an explicit approval item. Configured caps are auditable conditions.
    operations = config["acquisition"]
    if operations["max_days"] is not None or operations["max_storage_gb"] is not None:
        quote = evidence["plan"]["quota"]
        proxy = fields["bibliographic_total"]
        cost = float(quote["endpoint_costs_usd"]["list"])
        daily = float(quote["daily_budget_usd"])
        plans = (
            annual.assign(
                pages=(annual["bibliographic_proxy"] / operations["page_size"]).apply(
                    lambda n: ceil(n) if pd.notna(n) else float("nan")
                )
            )
            .groupby("field")["pages"]
            .apply(complete_sum)
        )
        good = proxy.notna()
        if operations["max_days"] is not None:
            good &= plans.le(operations["max_days"] * int(daily // cost))
        if operations["max_storage_gb"] is not None:
            bytes_per_work = (root / "api-samples.sqlite").stat().st_size / sampled["valid"].sum()
            good &= (proxy * bytes_per_work / 1e9).le(operations["max_storage_gb"])
        fields["operational_feasibility"] = good.astype(float).where(proxy.notna())
    else:
        quota = evidence["plan"]["quota"]
        fields["operational_feasibility"] = int(
            float(quota["daily_budget_usd"]) >= float(quota["endpoint_costs_usd"]["list"])
        )
    return fields, annual, pd.DataFrame(temporal), checks


def select_domains(fields, config, association, blocked=False):
    scenario_rows = []
    frontier_rows = []
    gates = []
    for scenario in config["scenarios"]:
        current = fields.copy()
        if scenario.get("thematic") == "uniform":
            current["thematic_effective"] = current["thematic_effective_uniform"]
        rules, eligible = evaluate(current, config["criteria"], scenario)
        dimensions = [col for col in config["dimensions"] if col not in scenario.get("drop", [])]
        eligible = eligible.join(
            frontier(
                current.loc[eligible.index[eligible["eligibility"] == "eligible"]], dimensions
            ).set_index("field")
        )
        eligible["scenario"] = scenario["name"]
        eligible["recommended_candidate"] = eligible["pareto"].eq("non_dominated") & (not blocked)
        scenario_rows.append(eligible.reset_index())
        frontier_rows.append(eligible.loc[eligible["pareto"].notna()].reset_index())
        gates.append(rules)
    sensitivity = pd.concat(scenario_rows, ignore_index=True)
    stability = (
        sensitivity.assign(eligible_scenario=sensitivity["eligibility"].eq("eligible"))
        .groupby("field")[["eligible_scenario", "recommended_candidate"]]
        .sum()
        .rename(
            columns={
                "eligible_scenario": "eligible_scenarios",
                "recommended_candidate": "frontier_scenarios",
            }
        )
    )
    stability["scenarios"] = len(config["scenarios"])
    weights = (
        association[association["method"].eq("weighted")]
        .set_index(["field_a", "field_b"])["jaccard"]
        .to_dict()
    )
    portfolio_columns = {size: f"selected_in_{size}_domain_portfolio" for size in (2, 3, 4)}
    for column in portfolio_columns.values():
        sensitivity[column] = False
    for scenario, rows in sensitivity.groupby("scenario", sort=False):
        winner = combination_rows(
            fields,
            rows.loc[rows["recommended_candidate"], "field"],
            weights,
            stability["frontier_scenarios"].to_dict(),
        )
        for size, column in portfolio_columns.items():
            selected = winner.loc[winner["recommended"] & winner["size"].eq(size), "fields"]
            ids = {int(fid) for fid in selected.iloc[0].split(";")} if not selected.empty else set()
            sensitivity.loc[rows.index, column] = rows["field"].isin(ids)
    stability = stability.join(sensitivity.groupby("field")[list(portfolio_columns.values())].sum())
    base = sensitivity[sensitivity["scenario"].eq("base")].set_index("field")
    portfolios = combination_rows(
        fields,
        base.index[base["recommended_candidate"]],
        weights,
        stability["frontier_scenarios"].to_dict(),
    )
    return (
        pd.concat(gates, ignore_index=True),
        base.drop(columns=list(portfolio_columns.values())).join(stability),
        sensitivity,
        pd.concat(frontier_rows),
        portfolios,
    )


def plans_for_all(root, config, evidence, annual, fields):
    quote = evidence["plan"]
    ops = config["acquisition"]
    published = quote["quota"]
    price = float(published["endpoint_costs_usd"]["list"])
    allowance = float(published["daily_budget_usd"])
    stored = evidence["sampled"]["valid"].sum()
    size = (root / "api-samples.sqlite").stat().st_size
    rows = []
    pdf_rows = []
    for field, years in annual.groupby("field"):
        row = fields.loc[field]
        for scenario, factor in config["projection_factors"].items():
            scenario_result = extrapolate_annual(
                years,
                factor,
                config["goal"],
                ops["page_size"],
                price,
                allowance,
                divide(size, stored),
                ops["retries_per_request"],
            )
            rows.append(
                {
                    "field": field,
                    "name": row["name"],
                    "scenario": scenario,
                    **scenario_result,
                    "year_min": int(years["year"].min()),
                    "year_max": int(years["year"].max()),
                    "sampled_records_available_to_reconcile": row["sample_valid"],
                    "quote_utc": quote["quote_utc"],
                    "usd_per_list_page": price,
                    "daily_allowance_usd": allowance,
                    "actual_disbursement_if_guard_allows_usd": 0,
                    "sample_bytes_per_stored_work": divide(size, stored),
                }
            )
            for hypothetical in config["pdf_yield_sensitivity"]:
                pdf_rows.append(
                    {
                        "field": field,
                        "scenario": scenario,
                        "source": REMOTE,
                        "potential_url_coverage_among_known": row["pdf_share"],
                        "potential_url_n_yes": row["sample_potential_free_pdf_yes"],
                        "potential_url_n_valid": row["sample_potential_free_pdf_valid"],
                        "potential_url_n_unknown": row["sample_potential_free_pdf_missing"],
                        "direct_best_pdf_share": row["sample_best_oa_pdf_share"],
                        "alternative_pdf_share": row["sample_alternative_free_pdf_share"],
                        "open_license_share_among_candidates": row[
                            "sample_open_license_on_observed_pdf_share"
                        ],
                        "unknown_license_share_among_candidates": row[
                            "sample_license_unknown_on_observed_pdf_share"
                        ],
                        "open_access_share": row["sample_open_access_share"],
                        "hosted_openalex_pdf_share": row["sample_hosted_openalex_pdf_share"],
                        "hypothetical_yield": hypothetical,
                        "conditional_pdf_count": scenario_result["potential_urls_conditional"]
                        * hypothetical,
                        "verified_downloads": None,
                    }
                )
    return pd.DataFrame(rows), pd.DataFrame(pdf_rows)


def label_timing(config, as_of):
    cuts = [tuple(map(int, value.split("_to_"))) for value in config["cuts"]]
    return pd.DataFrame(
        [
            {
                "cut": f"{cut}_to_{emergence}",
                "feature_cutoff_year": cut,
                "emergence_year": emergence,
                "horizon": horizon,
                "last_follow_up_year": emergence + horizon,
                "full_follow_up_calendar_elapsed": date(emergence + horizon, 12, 31) <= as_of,
                "next_cutoff_year": next_cutoff,
                "label_ready_strictly_before_next_cutoff": emergence + horizon < next_cutoff
                if next_cutoff
                else None,
                "focal_and_reference_citers_available": False,
                "source": "calendar_only",
            }
            for index, (cut, emergence) in enumerate(cuts)
            for next_cutoff in [cuts[index + 1][0] if index + 1 < len(cuts) else None]
            for horizon in (3, 5)
        ]
    )
