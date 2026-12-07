"""Tables and Portuguese figures of version 2 link prediction, from exported results only.

Each normalization writes to ``consolidado/<configuration>/``; the comparison of the
four goes to ``consolidado/comparacao/``. Only cuts that pass verification are read.
Bibliometric results are consolidated by ``fapesp_v2_bibliometrics``.

Ratios, never to be mixed: ``ap_over_prevalence`` = AP / (positives / candidates);
``ap_over_expected_random`` = AP / expected AP of a uniformly random ranking;
``ap_over_popularity`` = AP / AP of the popularity baseline.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd
from matplotlib.lines import Line2D

from slpe.cli.fapesp_figures import CUTS, FIELDS, METHODS, save
from slpe.cli.fapesp_v2_corpus import require_definitive
from slpe.cli.fapesp_v2_index import (
    ABLATIONS,
    CONFIGURATIONS,
    decisions,
    index_path,
    raw_documents,
)
from slpe.cli.fapesp_v2_linkpred import cut_problems, linkpred_root
from slpe.cli.preliminary_experiments import priority
from slpe.concepts import cleanup, extract, normalize_v2
from slpe.manifest import RunManifest, file_sha256

ROOT = Path("results/preliminary_fapesp_v2")
V1 = Path("results/preliminary_fapesp_v1")
NODES, EDGES_PER_NODE, MATCH_METHOD, MATCH_K, SEED = 30, 2, "adamic_adar", 1000, 41
ALL = ("original", "corrigida", "conservadora", "conservadora_limpa")
assert set(ALL) == set(CONFIGURATIONS + ABLATIONS)
STYLES = {"original": ("original", "#999999", "x"), "corrigida": ("corrigida", "#0072B2", "o"),
          "conservadora": ("conservadora", "#E69F00", "s"),
          "conservadora_limpa": ("conservadora limpa (exploratória)", "#009E73", "^")}
KS = (10, 50, 100, 500, 1000)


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


def semantic_network(root, field, folder, cut=2017, configuration="corrigida"):
    base = linkpred_root(root, configuration) / "linkpred" / str(field) / str(cut)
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
    figure, axes = plt.subplots(1, 2, figsize=(16, 9.4))
    for axis in axes:
        for node, (x, y) in layout.items():
            axis.scatter(x, y, s=25 + 220 * frequency[node] / largest,
                         color=plt.cm.tab10(community[node] % 10), zorder=3)
            angle = math.degrees(math.atan2(y, x))
            flip = x < -1e-9
            axis.text(1.07 * x, 1.07 * y, node, fontsize=8.5, rotation=angle - 180 if flip else angle,
                      rotation_mode="anchor", ha="right" if flip else "left", va="center")
        axis.set_xlim(-2.15, 2.15)
        axis.set_ylim(-2.15, 2.15)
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
    figure.suptitle(f"{FIELDS[field]}: os {NODES} conceitos elegíveis mais frequentes "
                    f"(normalização {configuration.replace('_', ' ')})")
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


def add_ratios(table, keys):
    """Unambiguous ratio names; ``lift_over_*`` of the raw exports are renamed."""
    table = table.rename(columns={"lift_over_prevalence": "ap_over_prevalence",
                                  "lift_over_random_expectation": "ap_over_expected_random"})
    for reference in ("popularity", "preferential_attachment"):
        part = table[table.method == reference]
        base = {tuple(map(str, row[:-1])): row[-1]
                for row in part[[*keys, "average_precision"]].itertuples(index=False, name=None)}
        table[f"ap_over_{reference}"] = [
            row[-1] / base[tuple(map(str, row[:-1]))]
            for row in table[[*keys, "average_precision"]].itertuples(index=False, name=None)]
    return table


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
    metrics = add_ratios(pd.concat(metrics, ignore_index=True), ["field", "cut"])
    return metrics, pd.DataFrame(networks), pd.DataFrame(distances)


def cut_axes(axis):
    axis.set_xticks(CUTS, [f"{c}→{c + 1}" for c in CUTS])
    axis.grid(alpha=0.25)


def comparison_figure(metrics, folder):
    rows = (("ap_over_expected_random", "AP / AP esperada\nde um ranking aleatório", True),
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
    """Sensitivity to the number of documents (corrected normalization only)."""
    subsets = pd.read_csv(root / "sensibilidade" / "subconjuntos.csv")
    full = metrics.assign(design="full", fraction=1.0, seed=0)
    parts = [subsets.assign(history_documents=float("nan")), full]
    independent_path = root / "sensibilidade" / "amostra_independente.csv"
    if independent_path.exists():
        parts.append(pd.read_csv(independent_path).assign(fraction=float("nan")))
    keys = ["design", "field", "cut", "fraction", "seed"]
    columns = ["lift_over_prevalence", "lift_over_random_expectation"]
    parts = [p.rename(columns={"ap_over_prevalence": columns[0],
                               "ap_over_expected_random": columns[1]}) for p in parts]
    table = add_ratios(pd.concat(parts, ignore_index=True), keys)
    documents = {(r.field, r.cut): r.history_documents for r in full.itertuples()}
    independent = table.design == "independent_draw"
    table.loc[independent, "fraction"] = [
        r.documents_window / documents[r.field, r.cut] for r in table[independent].itertuples()]
    table.to_csv(tables / "sensibilidade_tamanho.csv", index=False)

    rows = (("ap_over_expected_random", "AP / AP aleatória esperada"),
            ("ap_over_popularity", "AP / AP da popularidade"),
            ("positives", "conexões emergentes"))
    figure, axes = plt.subplots(3, 3, figsize=(11, 8.2), sharex=True, sharey="row")
    colors = {2017: "#0072B2", 2019: "#009E73", 2021: "#D55E00"}
    for line, (column, label) in enumerate(rows):
        for axis, field in zip(axes[line], FIELDS):
            data = table[(table.field == field) & (table.method == MATCH_METHOD)]
            for cut, color in colors.items():
                part = data[(data.cut == cut) & (data.design != "independent_draw")]
                mean = part.groupby("fraction")[column].mean()
                axis.plot(mean.index, mean.values, color=color, label=f"{cut}→{cut + 1}")
                axis.scatter(part.fraction, part[column], color=color, s=12)
                other = data[(data.cut == cut) & (data.design == "independent_draw")]
                axis.scatter(other.fraction, other[column], color=color, marker="D",
                             facecolor="none", s=36)
            if column == "ap_over_popularity":
                axis.axhline(1, color="#000000", lw=0.8, ls=":")
            if line == 0:
                axis.set_title(FIELDS[field])
            if line == 2:
                axis.set_xticks([0.25, 0.5, 1.0], ["25%", "50%", "100%"])
                axis.set_xlabel("fração dos artigos")
            axis.grid(alpha=0.25)
        axes[line][0].set_ylabel(label)
    handles, labels = axes[0][0].get_legend_handles_labels()
    handles.append(Line2D([], [], marker="D", ls="", mfc="none", color="#555555"))
    figure.legend(handles, [*labels, "amostra independente (outro sorteio)"], loc="lower center",
                  ncol=4, frameon=False)
    figure.suptitle("Adamic-Adar conforme o volume documental (normalização corrigida)")
    figure.tight_layout(rect=(0, 0.05, 1, 0.97))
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


def inspection_connections(root, raw, tables, configuration="corrigida", per_stratum=8):
    """Emergent pairs stratified by field and distance class, with their source expressions."""
    rows = []
    for field in FIELDS:
        path = linkpred_root(root, configuration) / "linkpred" / str(field) / "2017" / "conexoes_emergentes.csv.gz"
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
                for phrase, concept, _ in decisions(configuration, phrases, acronyms, inside):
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
    pd.DataFrame(rows).to_csv(tables / "amostra_conexoes.csv", index=False, encoding="utf-8-sig")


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


def compare_versions(setups, tables):
    """``setups``: ``[(name, metrics, networks)]``. Described side by side, never ranked."""
    summary = []
    for name, table, nets in setups:
        table = table.rename(columns={"lift_over_prevalence": "ap_over_prevalence",
                                      "lift_over_random_expectation": "ap_over_expected_random"})
        for field in FIELDS:
            part = table[table.field == field]
            aa = part[part.method == "adamic_adar"]
            pivot = part.pivot(index="cut", columns="method", values="average_precision")
            net = nets[nets.field == field]
            summary.append({
                "setup": name, "field": field,
                "eligible_concepts_mean": net.eligible_concepts.mean(),
                "universe_mean": net.universe.mean(), "positives_mean": net.positives.mean(),
                "prevalence_mean": net.prevalence.mean(),
                "ap_adamic_adar_mean": pivot.adamic_adar.mean(),
                "ap_over_prevalence_adamic_adar_mean": aa.ap_over_prevalence.mean(),
                "ap_over_expected_random_adamic_adar_mean": (
                    aa.ap_over_expected_random.mean() if "ap_over_expected_random" in aa else None),
                "ap_over_popularity_adamic_adar_mean": (pivot.adamic_adar / pivot.popularity).mean(),
                **{f"precision_at_{k}_adamic_adar_mean": aa[f"precision_at_{k}"].mean() for k in KS},
                **{f"recall_at_{k}_adamic_adar_mean": aa[f"recall_at_{k}"].mean() for k in KS},
                "cuts_adamic_adar_highest_ap": int((pivot.idxmax(axis=1) == "adamic_adar").sum()),
            })
    result = pd.DataFrame(summary)
    result.to_csv(tables / "comparacao_resumo.csv", index=False)
    return result


def comparability(networks):
    """Per field and cut: candidates and positives of each normalization."""
    rows = []
    for field in FIELDS:
        for cut in CUTS:
            row = {"field": field, "cut": cut}
            sizes = set()
            for name, table in networks.items():
                net = table[(table.field == field) & (table.cut == cut)].iloc[0]
                row |= {f"candidates_{name}": int(net.universe), f"positives_{name}": int(net.positives),
                        f"prevalence_{name}": net.prevalence}
                sizes.add((int(net.universe), int(net.positives)))
            row["directly_comparable"] = int(len(sizes) == 1)
            rows.append(row)
    return pd.DataFrame(rows)


def normalization_figure(metrics, networks, folder):
    rows = (("ap_over_expected_random", "AP / AP aleatória\nesperada (Adamic-Adar)"),
            ("precision_at_100", "Precision@100\n(Adamic-Adar)"),
            ("universe", "pares candidatos\n(milhões)"),
            ("positives", "conexões emergentes"))
    figure, axes = plt.subplots(4, 3, figsize=(11, 10), sharex=True, sharey="row")
    for line, (column, label) in enumerate(rows):
        for axis, field in zip(axes[line], FIELDS):
            for name in ALL:
                if column in ("universe", "positives"):
                    table = networks[name]
                    scale = 1e6 if column == "universe" else 1
                else:
                    table = metrics[name][metrics[name].method == MATCH_METHOD]
                    scale = 1
                data = table[table.field == field].sort_values("cut")
                title, color, marker = STYLES[name]
                axis.plot(data.cut, data[column] / scale, color=color, marker=marker, ms=4, label=title)
            if line == 0:
                axis.set_title(FIELDS[field])
            cut_axes(axis)
        axes[line][0].autoscale(axis="y")
        axes[line][0].set_ylim(bottom=0)  # after every field of the row was plotted
        axes[line][0].set_ylabel(label)
    figure.legend(*axes[0][0].get_legend_handles_labels(), loc="lower center", ncol=4, frameon=False)
    figure.text(0.5, 0.045, (
        "Cada normalização define outro conjunto de candidatos e de positivos: as curvas descrevem "
        "a dependência das medidas, não uma disputa entre normalizações."), ha="center", fontsize=9)
    figure.tight_layout(rect=(0, 0.065, 1, 1))
    save(figure, folder / "comparacao_normalizacoes")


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
            "AA / aleatório esperado": part.ap_over_expected_random["adamic_adar"],
            "AA / popularidade": part.ap_over_popularity["adamic_adar"],
            "P@100 AA": part.precision_at_100["adamic_adar"],
            "R@1000 AA": part.recall_at_1000["adamic_adar"],
        })
    pd.DataFrame(rows).to_csv(tables / "tabela_por_corte.csv", index=False)


def verified(root, configuration):
    """Refuse to consolidate anything incomplete or altered; return input hashes."""
    identifiers = {}
    for field in FIELDS:
        identifiers[f"index_{configuration}_{field}_sha256"] = file_sha256(
            index_path(root, configuration, field))
        for cut in CUTS:
            problems = cut_problems(root, configuration, field, cut)
            if problems:
                raise SystemExit(f"{configuration}/{field}/{cut}: {'; '.join(problems)}")
            identifiers[f"metrics_{configuration}_{field}_{cut}_sha256"] = file_sha256(
                linkpred_root(root, configuration) / "linkpred" / str(field) / str(cut) / "metricas.csv")
    return identifiers


def finish(folder, name, config, identifiers):
    manifest = RunManifest(name, config=config)
    manifest.identifiers.update(identifiers)
    manifest.status = "completed"
    manifest.hash_artifacts({p.relative_to(folder).as_posix(): p for p in sorted(folder.rglob("*"))
                             if p.is_file() and p.name != "manifest.json"})
    manifest.write(folder / "manifest.json")


def folders(base):
    figures, tables = base / "figuras", base / "tabelas"
    figures.mkdir(parents=True, exist_ok=True)
    tables.mkdir(parents=True, exist_ok=True)
    return figures, tables


def consolidate_configuration(root, raw, configuration, identifiers):
    base = root / "consolidado" / configuration
    figures, tables = folders(base)
    source = linkpred_root(root, configuration)
    metrics, networks, distances = load_results(source)
    metrics.to_csv(tables / "metricas_completas.csv", index=False)
    networks.to_csv(tables / "redes.csv", index=False)
    distances.to_csv(tables / "distancias.csv", index=False)
    lexical_overlap(source).to_csv(tables / "sobreposicao_lexical.csv", index=False)
    proposal_table(metrics, networks, tables)
    pd.DataFrame([semantic_network(root, f, figures, configuration=configuration) for f in FIELDS]
                 ).to_csv(tables / "subgrafos_figuras.csv", index=False)
    comparison_figure(metrics, figures)
    inspection_connections(root, raw, tables, configuration)
    inputs = dict(identifiers)
    if configuration == "corrigida" and (root / "sensibilidade" / "subconjuntos.csv").exists():
        size_figure(root, metrics.merge(networks[["field", "cut", "history_documents"]]),
                    figures, tables)
        for name in ("subconjuntos.csv", "amostra_independente.csv"):
            inputs[f"{name}_sha256"] = file_sha256(root / "sensibilidade" / name)
    finish(base, "fapesp_v2_figures", {
        "configuration": configuration, "subgraph_nodes": NODES, "edges_per_node": EDGES_PER_NODE,
        "node_rule": "highest document frequency in the history, independent of any ranking",
        "match_method": MATCH_METHOD, "match_k": MATCH_K,
        "layout": "circular by historical Louvain communities", "seed": SEED}, inputs)


def consolidate_comparison(root, previous, identifiers):
    base = root / "consolidado" / "comparacao"
    figures, tables = folders(base)
    metrics, networks = {}, {}
    for name in ALL:
        metrics[name], networks[name], _ = load_results(linkpred_root(root, name))
    long = pd.concat([
        metrics[name].merge(networks[name][["field", "cut", "eligible_concepts"]])
        .assign(configuration=name) for name in ALL], ignore_index=True)
    long = long.rename(columns={"universe": "candidates"})
    long.to_csv(tables / "metricas_36_experimentos.csv", index=False)
    comparability(networks).to_csv(tables / "comparabilidade_universos.csv", index=False)
    setups = [(name, metrics[name], networks[name]) for name in ALL]
    first = previous / "tabelas" / "metricas_completas.csv"
    if first.exists():
        setups.insert(0, ("v1_coleta_ordenada", pd.read_csv(first),
                          pd.read_csv(previous / "tabelas" / "redes.csv")))
    compare_versions(setups, tables)
    normalization_figure(metrics, networks, figures)
    corpus_figure(root, figures)
    finish(base, "fapesp_v2_comparison", {
        "configurations": list(ALL), "experiments": len(ALL) * len(FIELDS) * len(CUTS),
        "note": "candidate sets differ between normalizations; no ranking of them"}, identifiers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--previous", type=Path, default=V1)
    parser.add_argument("--raw", type=Path, default=ROOT / "conceitos" / "principal-bruto.sqlite")
    parser.add_argument("--configuration", action="append", choices=ALL,
                        help="Repeat to select several; all four when omitted")
    parser.add_argument("--skip-comparison", action="store_true")
    args = parser.parse_args(argv)
    require_definitive(args.root, args.raw)
    common = {
        "corpus_sha256": file_sha256(args.root / "corpus" / "corpus.sqlite"),
        "raw_sha256": file_sha256(args.raw),
        "extract_py_sha256": file_sha256(extract.__file__),
        "normalize_v2_py_sha256": file_sha256(normalize_v2.__file__),
        "cleanup_py_sha256": file_sha256(cleanup.__file__),
    }
    for configuration in args.configuration or ALL:
        consolidate_configuration(args.root, args.raw, configuration,
                                  common | verified(args.root, configuration))
        print(configuration, "consolidated", flush=True)
    if not args.skip_comparison:
        identifiers = dict(common)
        for name in ALL:
            identifiers |= verified(args.root, name)
        consolidate_comparison(args.root, args.previous, identifiers)
        print("comparison consolidated", flush=True)


if __name__ == "__main__":
    main()
