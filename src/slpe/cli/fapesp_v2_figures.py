"""Tables, inspection samples and Portuguese figures of version 2, from exported results only."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sqlite3
from contextlib import closing
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from slpe.cli.fapesp_figures import CUTS, FIELDS, METHODS, save
from slpe.cli.fapesp_v2_corpus import require_definitive
from slpe.cli.fapesp_v2_index import raw_documents
from slpe.cli.preliminary_experiments import priority
from slpe.concepts import normalize_v2
from slpe.manifest import RunManifest

ROOT = Path("results/preliminary_fapesp_v2")
V1 = Path("results/preliminary_fapesp_v1")
NODES, EDGES_PER_NODE, MATCH_METHOD, MATCH_K, SEED = 30, 2, "adamic_adar", 1000, 41
VARIANTS = {"di1": "DI1", "di5": "DI5", "di1_nor": "DI1noR", "di5_nor": "DI5noR"}


def top_k_status(best_rank, worst_rank, k=MATCH_K):
    """Whether a tied ranking surely contains, surely excludes or may contain a pair."""
    if worst_rank <= k:
        return "garantida"
    if best_rank > k:
        return "excluida"
    return "desempate"


def circular_layout(graph):
    """Nodes on a circle, grouped by historical community, so labels cannot overlap."""
    communities = nx.community.louvain_communities(graph, weight="weight", seed=SEED)
    communities = sorted(communities, key=lambda c: (-len(c), min(c)))
    gap = 0.6  # empty slots between communities
    slots = sum(len(c) for c in communities) + gap * len(communities)
    position, layout, group = 0.0, {}, {}
    for index, members in enumerate(communities):
        for node in sorted(members, key=lambda n: (-graph.degree(n, weight="weight"), n)):
            angle = math.pi / 2 - 2 * math.pi * position / slots
            layout[node] = (math.cos(angle), math.sin(angle))
            group[node] = index
            position += 1
        position += gap
    return layout, group


def semantic_network(root, field, folder, cut=2017):
    base = root / "linkpred" / str(field) / str(cut)
    nodes = pd.read_csv(base / "rede_nos.csv.gz", keep_default_na=False)
    chosen = (nodes[nodes.eligible == 1]
              .sort_values(["doc_freq_history", "concept"], ascending=[False, True]).head(NODES))
    names = set(chosen.concept)
    parts = [chunk[chunk.source.isin(names) & chunk.target.isin(names)]
             for chunk in pd.read_csv(base / "rede_arestas.csv.gz", keep_default_na=False,
                                      chunksize=200_000)]
    historical = nx.Graph()
    historical.add_nodes_from(sorted(names))
    historical.add_weighted_edges_from(
        pd.concat(parts)[["source", "target", "weight"]].itertuples(index=False))
    backbone = set()
    for node in historical:
        strongest = sorted(historical[node], key=lambda n: (-historical[node][n]["weight"], n))
        backbone.update(tuple(sorted((node, n))) for n in strongest[:EDGES_PER_NODE])

    emergent = pd.read_csv(base / "conexoes_emergentes.csv.gz", keep_default_na=False)
    emergent = emergent[emergent.a.isin(names) & emergent.b.isin(names)]
    groups = {"garantida": [], "desempate": [], "excluida": []}
    for row in emergent.itertuples():
        status = top_k_status(getattr(row, f"best_rank_{MATCH_METHOD}"),
                              getattr(row, f"worst_rank_{MATCH_METHOD}"))
        groups[status].append((row.a, row.b))

    layout, community = circular_layout(historical)
    largest = max(chosen.doc_freq_history)
    frequency = dict(zip(chosen.concept, chosen.doc_freq_history))
    figure, axes = plt.subplots(1, 2, figsize=(16, 8.6))
    for axis in axes:
        for node, (x, y) in layout.items():
            axis.scatter(x, y, s=25 + 220 * frequency[node] / largest,
                         color=plt.cm.tab10(community[node] % 10), zorder=3)
            angle = math.degrees(math.atan2(y, x))
            flip = x < -1e-9
            axis.text(1.07 * x, 1.07 * y, node, fontsize=8.5, rotation=angle - 180 if flip else angle,
                      rotation_mode="anchor", ha="right" if flip else "left", va="center")
        axis.set_xlim(-2.0, 2.0)
        axis.set_ylim(-1.85, 1.85)
        axis.set_aspect("equal")
        axis.axis("off")

    def lines(axis, pairs, **style):
        for a, b in pairs:
            axis.plot(*zip(layout[a], layout[b]), zorder=1, **style)

    lines(axes[0], sorted(backbone), color="#555555", alpha=0.45, lw=0.9)
    lines(axes[1], sorted(backbone), color="#999999", alpha=0.18, lw=0.8)
    styles = {
        "excluida": dict(color="#D55E00", ls="--", lw=0.9, alpha=0.75),
        "desempate": dict(color="#E69F00", ls=":", lw=2.0),
        "garantida": dict(color="#0072B2", lw=2.2),
    }
    for status, style in styles.items():
        lines(axes[1], groups[status], **style)
    axes[0].set_title(f"(a) Rede histórica, {cut - 4}–{cut}")
    axes[1].set_title(f"(b) Conexões inéditas observadas em {cut + 1}")
    labels = {"garantida": f"no top-{MATCH_K} em qualquer desempate",
              "desempate": "inclusão depende do desempate",
              "excluida": f"fora do top-{MATCH_K} em qualquer desempate"}
    figure.legend(handles=[Line2D([], [], label=f"{labels[s]} (n={len(groups[s])})", **styles[s])
                           for s in ("garantida", "desempate", "excluida")],
                  loc="lower center", ncol=3, frameon=False, title="Adamic-Adar",
                  bbox_to_anchor=(0.5, 0.055))
    figure.suptitle(f"{FIELDS[field]}: os {NODES} conceitos elegíveis mais frequentes")
    figure.text(0.5, 0.012, (
        f"Seleção independente do desempenho: maior frequência documental em {cut - 4}–{cut}. "
        f"Arestas históricas: as {EDGES_PER_NODE} mais pesadas de cada nó. Posições e comunidades "
        "(cores) calculadas só com a rede histórica."), ha="center", fontsize=9)
    figure.tight_layout(rect=(0, 0.11, 1, 0.95))
    save(figure, folder / f"rede_semantica_{field}_{cut}_{cut + 1}")
    pd.DataFrame([(n, *layout[n], frequency[n], community[n]) for n in historical],
                 columns=["concept", "x", "y", "doc_freq", "community"]).to_csv(
                     folder / f"rede_semantica_{field}_nos.csv", index=False)
    pd.DataFrame([(a, b, "historica") for a, b in sorted(backbone)]
                 + [(a, b, status) for status, pairs in groups.items() for a, b in pairs],
                 columns=["a", "b", "papel"]).to_csv(
                     folder / f"rede_semantica_{field}_arestas.csv", index=False)
    return {"field": field, "nodes": len(historical),
            "historical_edges_among_nodes": historical.number_of_edges(),
            "pairs_without_history": sum(not historical.has_edge(a, b)
                                         for a, b in combinations(names, 2)),
            "emergent_observed": len(emergent), **{s: len(p) for s, p in groups.items()}}


def load_results(root):
    metrics, networks, distances = [], [], []
    for field in FIELDS:
        for cut in CUTS:
            base = root / "linkpred" / str(field) / str(cut)
            stats = json.loads((base / "manifest.json").read_text(encoding="utf-8"))["stats"]
            metrics.append(pd.read_csv(base / "metricas.csv"))
            networks.append(stats["network"])
            for key in ("positive_distance_classes", "negative_sample_distance_classes"):
                distances += [{"field": field, "cut": cut, "group": key, "distance_class": k, "pairs": v}
                              for k, v in stats[key].items()]
    metrics = pd.concat(metrics, ignore_index=True)
    for reference in ("popularity", "preferential_attachment"):
        base = metrics[metrics.method == reference].set_index(["field", "cut"]).average_precision
        metrics[f"ap_over_{reference}"] = [
            row.average_precision / base[row.field, row.cut] for row in metrics.itertuples()]
    return metrics, pd.DataFrame(networks), pd.DataFrame(distances)


def cut_axes(axis):
    axis.set_xticks(CUTS, [f"{c}→{c + 1}" for c in CUTS])
    axis.grid(alpha=0.25)


def comparison_figure(metrics, folder):
    rows = (("lift_over_random_expectation", "AP / AP esperada\nde um ranking aleatório", True),
            ("precision_at_100", "Precision@100", False),
            ("recall_at_1000", "Recall@1000", False))
    figure, axes = plt.subplots(3, 3, figsize=(11, 8.6), sharex=True, sharey="row")
    for line, (column, label, log) in enumerate(rows):
        for axis, field in zip(axes[line], FIELDS):
            subset = metrics[metrics.field == field]
            for method, (title, color, marker) in METHODS.items():
                data = subset[subset.method == method].sort_values("cut")
                axis.plot(data.cut, data[column], color=color, marker=marker, ms=4, label=title)
            if log:
                axis.set_yscale("log")
            if line == 0:
                axis.set_title(FIELDS[field])
            cut_axes(axis)
        axes[line][0].set_ylabel(label)
    figure.legend(*axes[0][0].get_legend_handles_labels(), loc="lower center", ncol=6,
                  frameon=False, fontsize=8.5)
    figure.tight_layout(rect=(0, 0.04, 1, 1))
    save(figure, folder / "comparacao_cortes")


def size_figure(root, metrics, folder, tables):
    subsets = pd.read_csv(root / "sensibilidade" / "subconjuntos.csv")
    full = metrics.assign(design="full", fraction=1.0, seed=0)
    parts = [subsets, full]
    independent_path = root / "sensibilidade" / "amostra_independente.csv"
    independent = pd.read_csv(independent_path) if independent_path.exists() else None
    if independent is not None:
        parts.append(independent.assign(fraction=float("nan")))
    table = pd.concat(parts, ignore_index=True)
    keys = ["design", "field", "cut", "fraction", "seed"]
    popularity = table[table.method == "popularity"].set_index(keys, drop=False)
    base = {tuple(map(str, k)): v for k, v in
            zip(popularity[keys].itertuples(index=False, name=None), popularity.average_precision)}
    table["ap_over_popularity"] = [
        ap / base[tuple(map(str, key))]
        for ap, key in zip(table.average_precision, table[keys].itertuples(index=False, name=None))]
    table.to_csv(tables / "sensibilidade_tamanho.csv", index=False)

    figure, axes = plt.subplots(1, 3, figsize=(11, 3.6), sharey=True)
    colors = {2017: "#0072B2", 2019: "#009E73", 2021: "#D55E00"}
    for axis, field in zip(axes, FIELDS):
        data = table[(table.field == field) & (table.method == MATCH_METHOD)]
        for cut, color in colors.items():
            part = data[(data.cut == cut) & (data.design != "independent_draw")]
            mean = part.groupby("fraction").ap_over_popularity.mean()
            axis.plot(mean.index, mean.values, color=color, label=f"{cut}→{cut + 1}")
            axis.scatter(part.fraction, part.ap_over_popularity, color=color, s=12)
            other = data[(data.cut == cut) & (data.design == "independent_draw")]
            if len(other):
                share = other.documents_window.iloc[0] / full[
                    (full.field == field) & (full.cut == cut)].history_documents.iloc[0] \
                    if "history_documents" in full else 0.31
                axis.scatter([share], other.ap_over_popularity, color=color, marker="D",
                             facecolor="none", s=40)
        axis.axhline(1, color="#000000", lw=0.8, ls=":")
        axis.set_title(FIELDS[field])
        axis.set_xticks([0.25, 0.5, 1.0], ["25%", "50%", "100%"])
        axis.set_xlabel("fração dos artigos")
        axis.grid(alpha=0.25)
    axes[0].set_ylabel("AP Adamic-Adar / AP popularidade")
    handles, labels = axes[0].get_legend_handles_labels()
    handles.append(Line2D([], [], marker="D", ls="", mfc="none", color="#555555"))
    figure.legend(handles, [*labels, "sorteio independente"], loc="lower center", ncol=4, frameon=False)
    figure.tight_layout(rect=(0, 0.09, 1, 1))
    save(figure, folder / "sensibilidade_tamanho")
    return table


def corpus_figure(root, folder):
    months = pd.read_csv(root / "auditoria" / "corpus_meses.csv")
    cells = pd.read_csv(root / "auditoria" / "corpus_celulas.csv")
    figure, axes = plt.subplots(1, 2, figsize=(11, 3.6))
    names = {"exploratorio_v1": ("coleta ordenada (v1)", "#D55E00"),
             "aleatorio_v2": ("sorteio estratificado (v2)", "#0072B2")}
    for offset, (corpus, (title, color)) in enumerate(names.items()):
        data = months[months.corpus == corpus].groupby("month").publications.sum()
        if data.empty:
            continue
        axes[0].bar(data.index + (offset - 0.5) * 0.4, data / data.sum(), width=0.4, color=color,
                    label=title)
        part = cells[cells.corpus == corpus]
        share = [(part[part.field == f].share_january_first * part[part.field == f].publications).sum()
                 / part[part.field == f].publications.sum() for f in FIELDS]
        axes[1].bar([i + (offset - 0.5) * 0.4 for i in range(3)], share, width=0.4, color=color)
    axes[0].set_xticks(range(1, 13))
    axes[0].set_xlabel("mês de publicação")
    axes[0].set_ylabel("proporção")
    axes[0].legend(frameon=False)
    axes[1].set_xticks(range(3), [n.split(" ")[0] for n in FIELDS.values()])
    axes[1].set_ylabel("proporção datada de 1º de janeiro")
    figure.tight_layout()
    save(figure, folder / "auditoria_datas")


def disruption_outputs(root, folder, tables):
    pubs = pd.read_csv(root / "disrupcao" / "publicacoes_focais.csv")
    links = pd.read_csv(root / "disrupcao" / "rotulos_conexoes.csv")
    wider = pd.read_csv(root / "disrupcao" / "rotulos_conexoes_com_incompletos.csv")
    coverage = []
    for field in FIELDS:
        p, c, w = (t[t.field == field] for t in (pubs, links, wider))
        for horizon in (3, 5):
            columns = [f"{v}_h{horizon}" for v in VARIANTS]
            complete = p[p.quality == "complete"]
            all_four = int(complete.reindex(columns=columns).notna().all(axis=1).sum())
            for key, column in zip(VARIANTS, columns):
                values = complete[column].dropna() if column in complete else pd.Series(dtype=float)
                coverage.append({
                    "field": field, "horizon": horizon, "variant": VARIANTS[key],
                    "publications": len(p), "publications_measurable": len(values),
                    "publications_with_all_four": all_four,
                    "connections": len(c), "connections_labelled_median": int(c[column].notna().sum()),
                    "connections_labelled_all_publications": int(c[f"{column}_all_publications"].notna().sum()),
                    "connections_labelled_with_incomplete": int(w[column].notna().sum()),
                    "mean_share_valid_publications": c[f"share_valid_{column}"].mean(),
                    "median_value": values.median() if len(values) else None,
                    "share_zero": (values == 0).mean() if len(values) else None,
                    "share_positive": (values > 0).mean() if len(values) else None,
                })
    coverage = pd.DataFrame(coverage)
    coverage.to_csv(tables / "disrupcao_cobertura.csv", index=False)
    stability(pubs, links, tables)

    figure, axes = plt.subplots(1, 2, figsize=(11, 3.8))
    kinds = (("DI1 e demais variantes", "#0072B2",
              lambda p: p.di1_h3.notna() & (p.quality == "complete")),
             ("só variantes noR", "#56B4E9",
              lambda p: p.di1_h3.isna() & p.di1_nor_h3.notna() & (p.quality == "complete")),
             ("não mensurável ou incompleta", "#BBBBBB",
              lambda p: ~((p.quality == "complete") & (p.di1_h3.notna() | p.di1_nor_h3.notna()))))
    bottom = [0.0] * 3
    for title, color, rule in kinds:
        values = [rule(pubs[pubs.field == f]).mean() for f in FIELDS]
        axes[0].bar(range(3), values, bottom=bottom, color=color, label=title)
        bottom = [b + v for b, v in zip(bottom, values)]
    axes[0].set_xticks(range(3), [f"{n.split(' ')[0]}\n(n={int((pubs.field == f).sum())})"
                                  for f, n in FIELDS.items()])
    axes[0].set_title("(a) Publicações focais, 3 anos")
    axes[0].legend(frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.18))
    data = coverage[coverage.horizon == 3]
    for offset, (column, title, color) in enumerate((
            ("connections_labelled_median", "mediana (≥1 publicação)", "#009E73"),
            ("connections_labelled_all_publications", "todas as publicações", "#999999"))):
        totals = data.groupby("variant", sort=False)[[column, "connections"]].sum()
        axes[1].bar([i + (offset - 0.5) * 0.4 for i in range(len(totals))],
                    totals[column] / totals.connections, width=0.4, color=color, label=title)
    axes[1].set_xticks(range(4), list(VARIANTS.values()))
    axes[1].set_ylim(0, 1)
    axes[1].set_title("(b) Conexões com rótulo, 3 anos")
    axes[1].legend(frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.18))
    figure.tight_layout()
    save(figure, folder / "cobertura_disrupcao")


def stability(pubs, links, tables):
    data = pubs[(pubs.quality == "complete") & pubs.di1_h3.notna()].copy()
    rows = []
    groups = {
        "references": pd.cut(data.references_ids, [0, 10, 30, 60, 100],
                             labels=["1-10", "11-30", "31-60", "61-100"]),
        "direct_citers_h3": pd.cut(data.n_citers_h3, [-1, 0, 4, 19, 10**9],
                                   labels=["0", "1-4", "5-19", "20+"]),
    }
    groups["all"] = pd.Series("all", index=data.index)
    for factor, labels in groups.items():
        for level, part in data.groupby(labels, observed=True):
            both = part.dropna(subset=["di1_h5"])
            late = part.dropna(subset=["di1_h3_late"]) if "di1_h3_late" in part else part.iloc[:0]
            pair = part.dropna(subset=["di5_h3"])
            rows.append({
                "factor": factor, "level": level, "publications": len(part),
                "median_di1_h3": part.di1_h3.median(), "share_di1_zero": (part.di1_h3 == 0).mean(),
                "spearman_h3_h5": both.di1_h3.corr(both.di1_h5, method="spearman") if len(both) > 2 else None,
                "share_change_over_0_05_h3_h5": ((both.di1_h5 - both.di1_h3).abs() > 0.05).mean()
                if len(both) else None,
                "sign_agreement_di1_di5": ((pair.di1_h3 > 0) == (pair.di5_h3 > 0)).mean() if len(pair) else None,
                "january_first_publications": int(late.shape[0]),
                "late_date_share_change_over_0_05": ((late.di1_h3_late - late.di1_h3).abs() > 0.05).mean()
                if len(late) else None,
            })
    pd.DataFrame(rows).to_csv(tables / "disrupcao_estabilidade.csv", index=False)
    measured = links[links.di1_h3.notna()]
    by_size = []
    for level, part in links.groupby(links.n_publications.clip(upper=3)):
        valid = measured[measured.index.isin(part.index)]
        by_size.append({
            "materializing_publications": "3+" if level == 3 else str(level), "connections": len(part),
            "labelled_di1_h3": len(valid), "median_label": valid.di1_h3.median(),
            "median_range_between_publications": valid.range_di1_h3.median(),
        })
    pd.DataFrame(by_size).to_csv(tables / "disrupcao_por_conexao.csv", index=False)


def inspection_connections(root, raw, per_stratum=8):
    """Emergent pairs stratified by field and distance class, with their source expressions."""
    rows = []
    for field in FIELDS:
        path = root / "linkpred" / str(field) / "2017" / "conexoes_emergentes.csv.gz"
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            emergent = list(csv.DictReader(stream))
        chosen = []
        for kind in sorted({r["distance_class"] for r in emergent}):
            part = [r for r in emergent if r["distance_class"] == kind]
            chosen += sorted(part, key=lambda r: priority(SEED, field, r["a"], r["b"]))[:per_stratum]
        wanted = {w for r in chosen for w in r["documents"].split(";")}
        expressions = {}
        for work, _, phrases, acronyms, inside in raw_documents(raw, field):
            if work in wanted:
                for phrase, concept, _ in normalize_v2.document_concepts(phrases, acronyms, inside):
                    if concept:
                        expressions.setdefault((work, concept), phrase)
        for row in chosen:
            works = row["documents"].split(";")[:5]
            rows.append({
                "field": field, "distance_class": row["distance_class"], "a": row["a"], "b": row["b"],
                "publications": ";".join(works),
                "expressions_a": " | ".join(sorted({expressions.get((w, row["a"]), "") for w in works})),
                "expressions_b": " | ".join(sorted({expressions.get((w, row["b"]), "") for w in works})),
                "share_words": int(bool(set(row["a"].split()) & set(row["b"].split()))),
                "adamic_adar_worst_rank": row["worst_rank_adamic_adar"],
                "manual_judgement": "",
            })
    folder = root / "inspecao"
    folder.mkdir(exist_ok=True)
    pd.DataFrame(rows).to_csv(folder / "amostra_conexoes.csv", index=False, encoding="utf-8-sig")


def lexical_overlap(root):
    rows = []
    for field in FIELDS:
        for cut in CUTS:
            data = pd.read_csv(root / "linkpred" / str(field) / str(cut) / "conexoes_emergentes.csv.gz",
                               keep_default_na=False)
            shared = pd.Series([bool(set(a.split()) & set(b.split())) for a, b in zip(data.a, data.b)])
            hit = data.worst_rank_adamic_adar <= MATCH_K
            rows.append({"field": field, "cut": cut, "positives": len(data),
                         "share_token_all": shared.mean(), "aa_top1000_hits": int(hit.sum()),
                         "share_token_aa_hits": shared[hit.values].mean() if hit.any() else None})
    return pd.DataFrame(rows)


def compare_versions(metrics, networks, original_metrics, original_networks, v1_root, tables):
    previous = pd.read_csv(v1_root / "tabelas" / "metricas_completas.csv")
    previous_networks = pd.read_csv(v1_root / "tabelas" / "redes.csv")
    setups = (("v1_coleta_ordenada_normalizacao_original", previous, previous_networks),
              ("v2_sorteio_normalizacao_original", original_metrics, original_networks),
              ("v2_sorteio_normalizacao_corrigida", metrics, networks))
    pd.concat([m.assign(setup=name) for name, m, _ in setups], ignore_index=True).to_csv(
        tables / "comparacao_metricas.csv", index=False)
    pd.concat([n.assign(setup=name) for name, _, n in setups], ignore_index=True).to_csv(
        tables / "comparacao_redes_candidatos.csv", index=False)
    summary = []
    for name, table, nets in setups:
        for field in FIELDS:
            part = table[table.field == field]
            pivot = part.pivot(index="cut", columns="method", values="average_precision")
            net = nets[nets.field == field]
            summary.append({
                "setup": name, "field": field,
                "eligible_concepts_mean": net.eligible_concepts.mean(),
                "universe_mean": net.universe.mean(), "positives_mean": net.positives.mean(),
                "prevalence_mean": net.prevalence.mean(),
                "ap_adamic_adar_mean": pivot.adamic_adar.mean(),
                "lift_random_adamic_adar_mean": (
                    part[part.method == "adamic_adar"].lift_over_prevalence.mean()),
                "cuts_adamic_adar_over_popularity": int((pivot.adamic_adar > pivot.popularity).sum()),
                "cuts_adamic_adar_over_common_neighbors": int((pivot.adamic_adar > pivot.common_neighbors).sum()),
                "cuts_adamic_adar_over_resource_allocation": int(
                    (pivot.adamic_adar > pivot.resource_allocation).sum()),
            })
    pd.DataFrame(summary).to_csv(tables / "comparacao_resumo.csv", index=False)


def proposal_table(metrics, networks, tables):
    rows = []
    for net in networks.itertuples():
        part = metrics[(metrics.field == net.field) & (metrics.cut == net.cut)].set_index("method")
        rows.append({
            "Área": FIELDS[net.field], "Corte": f"{net.cut}→{net.cut + 1}",
            "Conceitos elegíveis": net.eligible_concepts, "Pares candidatos": net.universe,
            "Pares emergentes": net.positives, "Prevalência": net.prevalence,
            "AP Adamic-Adar": part.average_precision["adamic_adar"],
            "AP popularidade": part.average_precision["popularity"],
            "AA / aleatório": part.lift_over_random_expectation["adamic_adar"],
            "AA / popularidade": part.ap_over_popularity["adamic_adar"],
            "P@100 AA": part.precision_at_100["adamic_adar"],
            "R@1000 AA": part.recall_at_1000["adamic_adar"],
        })
    pd.DataFrame(rows).to_csv(tables / "tabela_proposta.csv", index=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--previous", type=Path, default=V1)
    parser.add_argument("--raw", type=Path, default=ROOT / "conceitos" / "principal-bruto.sqlite")
    args = parser.parse_args(argv)
    root = args.root
    require_definitive(root, args.raw)
    figures, tables = root / "figuras", root / "tabelas"
    figures.mkdir(exist_ok=True)
    tables.mkdir(exist_ok=True)
    metrics, networks, distances = load_results(root)
    original_metrics, original_networks, _ = load_results(root / "comparacao_original")
    metrics.to_csv(tables / "metricas_completas.csv", index=False)
    networks.to_csv(tables / "redes.csv", index=False)
    distances.to_csv(tables / "distancias.csv", index=False)
    lexical_overlap(root).to_csv(tables / "sobreposicao_lexical.csv", index=False)
    compare_versions(metrics, networks, original_metrics, original_networks, args.previous, tables)
    proposal_table(metrics, networks, tables)
    pd.DataFrame([semantic_network(root, f, figures) for f in FIELDS]).to_csv(
        tables / "subgrafos_figuras.csv", index=False)
    comparison_figure(metrics, figures)
    if (root / "sensibilidade" / "subconjuntos.csv").exists():
        size_figure(root, metrics.merge(networks[["field", "cut", "history_documents"]]),
                    figures, tables)
    corpus_figure(root, figures)
    inspection_connections(root, args.raw)
    if (root / "disrupcao" / "publicacoes_focais.csv").exists():
        disruption_outputs(root, figures, tables)
    manifest = RunManifest("fapesp_v2_figures", config={
        "subgraph_nodes": NODES, "edges_per_node": EDGES_PER_NODE, "match_method": MATCH_METHOD,
        "match_k": MATCH_K, "layout": "circular by historical Louvain communities", "seed": SEED,
        "compact_figure_field_rule": "first domain in the project order (31), fixed in advance"})
    manifest.status = "completed"
    manifest.hash_artifacts({f"{p.parent.name}/{p.name}": p
                             for p in [*figures.iterdir(), *tables.iterdir()]})
    manifest.write(root / "figuras.manifest.json")


if __name__ == "__main__":
    main()
