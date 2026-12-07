"""Persistence and figures for the locally audited selection."""

import json
from collections import Counter
from decimal import Decimal

import pandas as pd

from slpe.characterization.selection_audit import read_table
from slpe.characterization.selection_protocol import divide


def table(out, name, data):
    data.to_csv(out / (name + ".csv"), index=False, encoding="utf-8", lineterminator="\n")


def json_write(path, content):
    path.write_text(
        json.dumps(content, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def write_audit(out, root, evidence):
    checks = evidence["checklist"]
    sampled = evidence["sampled"].copy()
    table(out, "characterization_audit", checks)
    table(out, "sample_coverage_by_stratum", sampled)
    table(out, "semantic_rejections", evidence["reasons"])
    languages = evidence["languages"].copy()
    languages["denominator"] = languages.groupby(["field", "year"])["count"].transform("sum")
    languages["share"] = languages["count"] / languages["denominator"]
    languages["source"] = "openalex_api_sample_descriptive"
    table(out, "sample_declared_languages", languages)
    table(out, "planning_revision", evidence["plan_diff"])
    table(out, "aggregate_diagnostics", evidence["coverage"])
    measures = [
        "planned",
        "received",
        "valid",
        "duplicates",
        "invalid",
        "pages",
        "deficit",
        "semantic_eligible",
    ]
    coverage = []
    for label, groups in (
        ("global", [("all", sampled)]),
        ("field", sampled.groupby("field")),
        ("year", sampled.groupby("year")),
    ):
        for group, rows in groups:
            row = {key: int(rows[key].sum()) for key in measures}
            source = "remote_descriptive_page_journal"
            row.update(
                scope=label,
                group=group,
                strata=len(rows),
                completed=int(rows["state"].eq("completed").sum()),
                strata_with_loss=int(rows["deficit"].gt(0).sum()),
                usable=divide(row["valid"], row["planned"]),
                semantic_share=divide(row["semantic_eligible"], row["valid"]),
                source=source,
            )
            for title, value in (
                rows["valid_over_planned"].quantile([0, 0.25, 0.5, 0.75, 1]).items()
            ):
                row[f"stratum_yield_p{int(title * 100)}"] = value
            coverage.append(row)
    table(out, "sample_coverage_summary", pd.DataFrame(coverage))

    scope = evidence["annual"][
        ["field", "year", "all_works", "bibliographic_proxy", "article_type"]
    ]
    for name in (
        "global_classification",
        "field_distributions",
        "field_disruption_eligibility",
        "subfield_diversity",
        "topic_diversity",
        "taxonomy_domains",
    ):
        data = read_table(root, name)
        if name == "field_distributions":
            data = data[data["family"].eq("document_type")]
        table(out, name, data)
    table(out, "volume_by_scope_year", scope)
    years = evidence["annual"]
    records = read_table(root, "document_categories")
    docs = records[records["family"].str.startswith("pdf_") | records["family"].eq("language")]
    categories = docs.groupby(["field", "family", "category"], as_index=False)["count"].sum(
        min_count=1
    )
    categories["denominator"] = categories.groupby(["field", "family"])["count"].transform("sum")
    categories["share"] = categories["count"] / categories["denominator"]
    categories["source"] = "openalex_api_sample_descriptive"
    table(out, "document_metadata_categories", categories)
    for metric in ("reference_count", "citations_current", "abstract_tokens"):
        numeric = read_table(root, "numeric_indicators")
        subset = numeric[numeric["metric"].eq(metric)]
        table(
            out,
            f"sample_{metric}_distribution",
            subset[
                [
                    "field",
                    "year",
                    "valid",
                    "missing",
                    "mean",
                    "p05",
                    "p25",
                    "p50",
                    "p75",
                    "p95",
                    "source",
                ]
            ],
        )
    rejected = Counter()
    for row in sampled["reasons"].dropna():
        rejected.update(json.loads(row))
    recorded_api = [entry["api"] for entry in evidence["acquisition_api"]]
    snapshot = {
        "acquisition": coverage[0],
        "rejection_reasons": dict(rejected),
        "api_accounting_recorded": {
            "requests": sum(row["n_requests"] for row in recorded_api),
            "reported_credits": sum(row["reported_credits_used"] for row in recorded_api),
            "reserved_quota_usd": str(
                sum(Decimal(row["estimated_reserved_usd"]) for row in recorded_api)
            ),
            "scope": "executions recorded in the characterization results manifest",
        },
        "aggregates": {
            "queries": len(evidence["query"]),
            "reconciliation": evidence["query"]["reconciliation"].value_counts().to_dict(),
            "article_scope": int(years["bibliographic_proxy"].sum())
            if years["bibliographic_proxy"].notna().all()
            else None,
            "all_works_scope": int(years["all_works"].sum())
            if years["all_works"].notna().all()
            else None,
        },
        "as_of": evidence["as_of"].isoformat(),
        "eligibility_metadata": {
            "en": evidence["study"]["languages"],
            "min_abstract_tokens": evidence["study"]["min_tokens"],
            "types": evidence["study"]["types"],
        },
    }
    json_write(out / "audit_summary.json", snapshot)
    return snapshot


def recommendation(
    out, root, config, evidence, fields, status, combinations_table, snapshot, blocked
):
    as_of = evidence["as_of"].isoformat()
    plan = pd.read_csv(out / "acquisition_scenarios.csv")
    base = plan[plan["scenario"].eq("intermediario")].set_index("field")
    elected = []
    for row in combinations_table[combinations_table["recommended"]].to_dict("records"):
        ids = [int(f) for f in row["fields"].split(";")]
        ranked = sorted(
            ids,
            key=lambda field: (
                -status.at[field, "frontier_scenarios"],
                -fields.at[field, "weakest_semantic_proxy_share"],
                -fields.at[field, "weakest_reference_share"],
                field,
            ),
        )
        domains = []
        for field in ranked:
            item = fields.loc[field]
            domains.append(
                {
                    "id": field,
                    "name": item["name"],
                    "role": "principal" if field == ranked[0] else "complementar",
                    "non_dominated_scenarios": int(status.at[field, "frontier_scenarios"]),
                    "minimum_semantic_proxy_share": float(item["weakest_semantic_proxy_share"]),
                    "minimum_reference_share": float(item["weakest_reference_share"]),
                    "pdf_url_share_known_descriptive": float(item["pdf_share"]),
                    "weighted_effective_fields_descriptive": float(item["thematic_effective"]),
                }
            )
        subset = base.loc[ids]
        quota = evidence["plan"]["quota"]
        price = float(quota["endpoint_costs_usd"]["list"])
        pages_per_day = round(float(quota["daily_budget_usd"]) / price)
        elected.append(
            {
                "size": len(ids),
                "domains": domains,
                "maximum_weighted_jaccard": row["maximum_weighted_jaccard"],
                "minimum_frontier_scenarios": int(row["minimum_frontier_scenarios"]),
                "bibliographic_volume": int(row["bibliographic_total"]),
                "estimated_pages": int(subset["pages"].sum()),
                "estimated_requests": int(subset["requests"].sum()),
                "quota_metered_usd": round(float(subset["quota_metered_usd"].sum()), 4),
                "quota_days_full_allowance": (int(subset["pages"].sum()) + pages_per_day - 1)
                // pages_per_day,
                "metadata_gb_conditional": round(float(subset["metadata_gb_conditional"].sum()), 2),
            }
        )
    primary = next((x for x in elected if x["size"] == 3), elected[-1] if elected else None)
    decision = {
        "characterization": root.name,
        "as_of": as_of,
        "selection_state": "blocked"
        if blocked
        else "insufficient_comparable_candidates"
        if not elected
        else "recommended_pending_approval",
        "approved": False,
        "proposed": primary,
        "portfolios": elected,
        "criteria_origin": config["criteria_origin"],
        "period": [evidence["study"]["year_min"], evidence["study"]["year_max"]],
        "cuts": config["cuts"],
        "dimensions": config["dimensions"],
        "sensitivity_scenarios": [s["name"] for s in config["scenarios"]],
        "eligibility_counts": status["eligibility"].value_counts().to_dict(),
        "bibliographic_scope": {"primary_topic_field_ids": [], "types": evidence["study"]["types"]},
        "semantic_scope": snapshot["eligibility_metadata"],
        "pending_confirmation": [
            "Aprovação explícita dos domínios pelo usuário e orientador e congelamento antes dos experimentos.",
            "Confirmar rendimento semântico e referências no corpus exaustivo.",
            "Confirmar tarifas, franquia, armazenamento e processamento em cada domínio.",
            "Verificar disponibilidade de citantes e reutilização de textos em etapas posteriores.",
        ],
    }
    json_write(out / "recommended_domains.json", decision)
    return decision


def make_figures(out):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.colors import ListedColormap

    data = (
        pd.read_csv(out / "field_selection_indicators.csv").set_index("field").sort_values("name")
    )
    names = data["name"].tolist()
    columns = {
        "weakest_semantic_proxy_share": "Proxy semântico\nmenor corte",
        "weakest_reference_share": "Referências\nmenor corte",
        "weakest_remote_semantic_share": "Texto validado\nmenor corte • amostra",
        "pdf_share": "URL de PDF\namostra, casos conhecidos",
    }
    figure_dir = out / "figures"
    figure_dir.mkdir(exist_ok=True)

    def save(fig, name):
        for fmt in ("pdf", "png"):
            fig.savefig(figure_dir / f"{name}.{fmt}", bbox_inches="tight", dpi=320)
        plt.close(fig)

    def heat(matrix, ticks, title, file, color="viridis", vmax=1, note=None, bar=True):
        cmap = plt.get_cmap(color).copy() if isinstance(color, str) else color.copy()
        cmap.set_bad("#d9d9d9")
        fig, ax = plt.subplots(figsize=(max(7.6, 0.8 * len(ticks)), 8.6), layout="constrained")
        img = ax.imshow(matrix, aspect="auto", cmap=cmap, vmin=0, vmax=vmax, interpolation="none")
        ax.set(
            xlabel=note,
            title=title,
            yticks=range(len(names)),
            yticklabels=names,
            xticks=range(len(ticks)),
            xticklabels=ticks,
        )
        if len(ticks) > 5:
            ax.tick_params(axis="x", rotation=50, labelsize=8)
        ax.tick_params(axis="y", labelsize=8)
        if bar:
            fig.colorbar(img, ax=ax, shrink=0.73, label="Fração")
        save(fig, file)

    heat(
        data[list(columns)].to_numpy(),
        list(columns.values()),
        "Cobertura por área",
        "01_cobertura",
        note="Cinza indica resultado indisponível.",
    )
    criteria = pd.read_csv(out / "field_eligibility_criteria.csv")
    criteria = criteria[
        criteria["scenario"].eq("base") & criteria["class"].isin(["mandatory", "confirmation"])
    ]
    rules = criteria.pivot(index="field", columns="criterion", values="result").reindex(data.index)
    ticks = {
        "bibliographic_total": "Volume bibliográfico",
        "integrity": "Integridade",
        "projected_semantic": "Cenário semântico",
        "semantic_proxy_total": "Proxy semântico",
        "temporal_coverage": "Janelas",
        "weakest_predictor_semantic": "Volume preditor",
        "weakest_emergence_semantic": "Volume de emergência",
        "weakest_reference_share": "Referências",
        "weakest_semantic_reference_share": "Referências no corpus semântico",
        "operational_feasibility": "Viabilidade operacional",
    }
    heat(
        rules.apply(lambda col: col.map({"meets": 2, "below": 0, "missing": 1})).to_numpy(),
        [ticks.get(k, k) for k in rules.columns],
        "Elegibilidade por critério",
        "02_elegibilidade",
        color=ListedColormap(["#b94c41", "#d5ba73", "#357765"]),
        vmax=2,
        note="Verde atende ao limiar, vermelho fica abaixo, amarelo indica dados ausentes.",
        bar=False,
    )
    temporals = pd.read_csv(out / "field_temporal_selection.csv")
    predictors = (
        temporals[temporals["window"].eq("predictor")]
        .pivot(index="field", columns="cut", values="semantic_remote_share")
        .reindex(data.index)
    )
    heat(
        predictors.to_numpy(),
        [x.replace("_to_", "–") for x in predictors],
        "Texto validado na janela preditora",
        "03_estabilidade_temporal",
        note="Fração descritiva das publicações válidas da amostra.",
    )
    sens = pd.read_csv(out / "selection_sensitivity.csv")
    sens["code"] = np.select(
        [
            sens["recommended_candidate"],
            sens["eligibility"].eq("eligible"),
            sens["eligibility"].eq("pending"),
        ],
        [3, 2, 1],
        default=0,
    )
    scenarios = list(sens["scenario"].unique())
    wide = sens.pivot(index="field", columns="scenario", values="code").reindex(data.index)[
        scenarios
    ]
    heat(
        wide.to_numpy(),
        list(wide.columns),
        "Sensibilidade aos cenários",
        "04_sensibilidade",
        color=ListedColormap(["#964d44", "#d7ba75", "#a6c8b5", "#265d59"]),
        vmax=3,
        note="Verde escuro indica fronteira de Pareto, verde claro elegibilidade, amarelo pendência, vermelho exclusão.",
        bar=False,
    )
    front = pd.read_csv(out / "field_eligibility.csv").set_index("field").reindex(data.index)
    fig, ax = plt.subplots(figsize=(8.2, 5.3), layout="constrained")
    for style, label, color in [
        ("non_dominated", "Fronteira na base", "#17594f"),
        ("dominated", "Elegível dominada", "#639abe"),
        ("", "Excluída ou pendente", "#99897c"),
    ]:
        use = data[front["pareto"].fillna("").eq(style)]
        ax.scatter(
            use["weakest_semantic_proxy_share"],
            use["weakest_reference_share"],
            label=label,
            color=color,
            alpha=0.86,
        )
        if style == "non_dominated":
            for field, r in use.iterrows():
                ax.annotate(
                    str(field),
                    (r["weakest_semantic_proxy_share"], r["weakest_reference_share"]),
                    xytext=(3, 4),
                    textcoords="offset points",
                    fontsize=8,
                )
    ax.set(
        xlabel="Cobertura semântica potencial no menor corte",
        ylabel="Cobertura de referências no menor corte",
        title="Alternativas analisadas na fronteira multicritério",
    )
    ax.legend(loc="best", frameon=False)
    save(fig, "05_pareto")
