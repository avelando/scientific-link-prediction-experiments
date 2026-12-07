"""Figures (Portuguese) and consolidated tables, drawn only from exported results."""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd
from matplotlib.lines import Line2D

from slpe.manifest import RunManifest

FIELDS = {31: "Física e Astronomia", 26: "Matemática", 28: "Neurociência"}
CUTS = (2017, 2019, 2021)
METHODS = {
    "common_neighbors": ("Vizinhos comuns", "#0072B2", "o"),
    "jaccard": ("Jaccard", "#E69F00", "s"),
    "adamic_adar": ("Adamic-Adar", "#009E73", "^"),
    "resource_allocation": ("Alocação de recursos", "#CC79A7", "D"),
    "preferential_attachment": ("Ligação preferencial", "#D55E00", "v"),
    "popularity": ("Popularidade", "#000000", "x"),
}
CLASSES = {"2": "distância 2", "3": "distância 3", "4": "distância 4", "5": "distância 5",
           ">5": "acima de 5", "disconnected": "componentes distintos", "absent": "conceito ausente"}
CORPUS_NOTE = ("Corpus principal: 3.400 artigos por área e ano, quase todos datados de 1º de janeiro "
               "(coleta ordenada por data); não é uma amostra representativa.")
NODES, EDGES_PER_NODE, MATCH_METHOD, MATCH_K, LAYOUT_SEED = 40, 3, "adamic_adar", 1000, 41


def save(figure, path):
    figure.savefig(path.with_suffix(".pdf"), bbox_inches="tight")
    figure.savefig(path.with_suffix(".png"), dpi=320, bbox_inches="tight")
    plt.close(figure)


def semantic_network(root, field, folder):
    base = root / "linkpred" / str(field) / "2017"
    nodes = pd.read_csv(base / "rede_nos.csv.gz", keep_default_na=False)
    chosen = (nodes[nodes.eligible == 1]
              .sort_values(["doc_freq_history", "concept"], ascending=[False, True]).head(NODES))
    names = set(chosen.concept)
    parts = []
    for chunk in pd.read_csv(base / "rede_arestas.csv.gz", keep_default_na=False, chunksize=200_000):
        parts.append(chunk[chunk.source.isin(names) & chunk.target.isin(names)])
    edges = pd.concat(parts)
    historical = nx.Graph()
    historical.add_nodes_from(sorted(names))
    historical.add_weighted_edges_from(edges[["source", "target", "weight"]].itertuples(index=False))
    backbone = set()
    for node in historical:
        strongest = sorted(historical[node], key=lambda n: (-historical[node][n]["weight"], n))
        backbone.update(tuple(sorted((node, n))) for n in strongest[:EDGES_PER_NODE])
    shown = historical.edge_subgraph(backbone)

    emergent = pd.read_csv(base / "conexoes_emergentes.csv.gz", keep_default_na=False)
    emergent = emergent[emergent.a.isin(names) & emergent.b.isin(names)]
    hit = emergent[f"worst_rank_{MATCH_METHOD}"] <= MATCH_K
    predicted = list(emergent[hit][["a", "b"]].itertuples(index=False, name=None))
    missed = list(emergent[~hit][["a", "b"]].itertuples(index=False, name=None))

    # The layout sees only the historical network and is shared by both panels.
    weighted = shown.copy()
    weighted.add_nodes_from(historical)
    layout = nx.spring_layout(weighted, seed=LAYOUT_SEED, weight=None, k=0.55, iterations=300)
    communities = nx.community.louvain_communities(historical, weight="weight", seed=LAYOUT_SEED)
    color = {n: plt.cm.Set2(i % 8) for i, group in enumerate(communities) for n in group}
    frequency = dict(zip(chosen.concept, chosen.doc_freq_history))
    sizes = [60 + 340 * frequency[n] / max(frequency.values()) for n in historical]

    figure, axes = plt.subplots(1, 2, figsize=(17, 9.4))
    for axis in axes:
        nx.draw_networkx_nodes(historical, layout, node_size=sizes,
                               node_color=[color[n] for n in historical], ax=axis)
        nx.draw_networkx_labels(historical, layout, font_size=7.5, ax=axis)
        axis.axis("off")
    for axis, alpha in zip(axes, (0.45, 0.16)):
        nx.draw_networkx_edges(historical, layout, edgelist=list(backbone), alpha=alpha,
                               edge_color="#555555", ax=axis)
    if missed:
        nx.draw_networkx_edges(historical, layout, edgelist=missed, edge_color="#D55E00",
                               style="dashed", width=1.0, alpha=0.8, ax=axes[1])
    if predicted:
        nx.draw_networkx_edges(historical, layout, edgelist=predicted, edge_color="#0072B2",
                               width=2.6, ax=axes[1])
    axes[0].set_title("(a) Rede histórica de coocorrência, 2013–2017")
    axes[1].set_title("(b) Conexões inéditas observadas em 2018")
    axes[1].legend(handles=[
        Line2D([], [], color="#555555", alpha=0.4, label="aresta histórica (2013–2017)"),
        Line2D([], [], color="#D55E00", ls="--",
               label=f"observada em 2018, fora do top-{MATCH_K} (n={len(missed)})"),
        Line2D([], [], color="#0072B2", lw=2.6,
               label=f"observada e prevista: Adamic-Adar, top-{MATCH_K} (n={len(predicted)})"),
    ], loc="upper center", bbox_to_anchor=(0.5, 0.0), frameon=False)
    figure.suptitle(f"{FIELDS[field]}: subgrafo dos {NODES} conceitos mais frequentes")
    figure.text(0.5, 0.005, (
        f"Seleção: {NODES} conceitos elegíveis com maior frequência documental em 2013–2017; todos "
        f"rotulados. Arestas históricas: união das {EDGES_PER_NODE} mais pesadas de cada nó.\n"
        "Conexões de 2018: todas as inéditas entre os nós exibidos. Posições calculadas somente com a "
        "rede histórica. Cores: comunidades de Louvain no subgrafo.\n" + CORPUS_NOTE
    ), ha="center", fontsize=8.5)
    figure.tight_layout(rect=(0, 0.07, 1, 0.96))
    save(figure, folder / f"rede_semantica_{field}_2017_2018")
    pd.DataFrame([(n, *layout[n], frequency[n]) for n in historical],
                 columns=["concept", "x", "y", "doc_freq"]).to_csv(
                     folder / f"rede_semantica_{field}_nos.csv", index=False)
    pd.DataFrame(
        [(a, b, "historica") for a, b in sorted(backbone)]
        + [(a, b, "observada_nao_prevista") for a, b in missed]
        + [(a, b, "observada_prevista") for a, b in predicted],
        columns=["a", "b", "papel"],
    ).to_csv(folder / f"rede_semantica_{field}_arestas.csv", index=False)
    possible = sum(1 for a, b in combinations(names, 2) if not historical.has_edge(a, b))
    return {"field": field, "nodes": NODES, "historical_edges_among_nodes": historical.number_of_edges(),
            "historical_edges_drawn": len(backbone), "pairs_without_history": possible,
            "emergent_observed": len(emergent), "emergent_predicted": len(predicted)}


def performance(metrics, folder, column, label, name, *, log=False, reference=None):
    figure, axes = plt.subplots(1, 3, figsize=(13, 4.2), sharey=True)
    for axis, field in zip(axes, FIELDS):
        subset = metrics[metrics.field == field]
        for method, (title, color, marker) in METHODS.items():
            rows = subset[subset.method == method].sort_values("cut")
            axis.plot(rows.cut, rows[column], color=color, marker=marker, label=title)
        if reference:
            rows = subset[subset.method == "popularity"].sort_values("cut")
            axis.plot(rows.cut, reference(rows), color="#888888", ls=":", label="Aleatório (esperado)")
        if log:
            axis.set_yscale("log")
        axis.set_title(FIELDS[field])
        axis.set_xticks(CUTS, [f"{c}→{c + 1}" for c in CUTS])
        axis.grid(alpha=0.25)
    axes[0].set_ylabel(label)
    axes[-1].legend(loc="center left", bbox_to_anchor=(1, 0.5), frameon=False)
    figure.text(0.5, -0.02, CORPUS_NOTE, ha="center", fontsize=8.5)
    figure.tight_layout()
    save(figure, folder / name)


def distances(manifests, folder):
    figure, axes = plt.subplots(1, 3, figsize=(13, 4.4), sharey=True)
    palette = plt.cm.viridis([0.05, 0.25, 0.45, 0.62, 0.74, 0.86, 0.98])
    for axis, field in zip(axes, FIELDS):
        positions, ticks = [], []
        for index, cut in enumerate(CUTS):
            stats = manifests[field, cut]
            for offset, (key, hatch) in enumerate((("positive_distance_classes", None),
                                                   ("negative_sample_distance_classes", "//"))):
                counts = stats[key]
                total, bottom = sum(counts.values()), 0
                x = index * 2.4 + offset
                for color, (kind, title) in zip(palette, CLASSES.items()):
                    share = counts.get(kind, 0) / total
                    axis.bar(x, share, bottom=bottom, color=color, hatch=hatch, width=0.9,
                             label=title if (index, offset) == (0, 0) else None)
                    bottom += share
                positions.append(x)
                ticks.append(f"{'emerg.' if offset == 0 else 'não'}\n{cut}")
        axis.set_xticks(positions, ticks, fontsize=7.5)
        axis.set_title(FIELDS[field])
    axes[0].set_ylabel("Proporção de pares")
    axes[-1].legend(loc="center left", bbox_to_anchor=(1, 0.5), frameon=False)
    figure.text(0.5, -0.04, "emerg.: todos os pares que emergiram; não (hachurado): amostra uniforme "
                "de 2.000 pares que não emergiram. Distância na rede preditora do corte.\n" + CORPUS_NOTE,
                ha="center", fontsize=8.5)
    figure.tight_layout()
    save(figure, folder / "distancia_pares")


def sensitivity(root, metrics, folder, tables):
    """AP ratios against popularity in the main corpus and in the probability sample."""
    paths = [root / "amostra_aleatoria" / "linkpred" / str(f) / str(c) / "metricas.csv"
             for f in FIELDS for c in CUTS]
    if not all(p.exists() for p in paths):
        return False
    other = pd.concat([pd.read_csv(p) for p in paths], ignore_index=True)
    both = pd.concat([metrics.assign(corpus="principal"), other.assign(corpus="amostra_aleatoria")])
    both.to_csv(tables / "sensibilidade_corpus.csv", index=False)
    figure, axes = plt.subplots(1, 3, figsize=(13, 4.2), sharey=True)
    for axis, field in zip(axes, FIELDS):
        for corpus, style, title in (("principal", "-", "principal"),
                                     ("amostra_aleatoria", "--", "amostra aleatória")):
            subset = both[(both.field == field) & (both.corpus == corpus)]
            base = subset[subset.method == "popularity"].set_index("cut").average_precision
            for method in ("adamic_adar", "common_neighbors"):
                name, color, marker = METHODS[method]
                rows = subset[subset.method == method].set_index("cut").average_precision
                axis.plot(CUTS, [rows[c] / base[c] for c in CUTS], color=color, marker=marker,
                          ls=style, label=f"{name}, {title}")
        axis.axhline(1, color="#000000", lw=0.8, ls=":")
        axis.set_title(FIELDS[field])
        axis.set_xticks(CUTS, [f"{c}→{c + 1}" for c in CUTS])
        axis.grid(alpha=0.25)
    axes[0].set_ylabel("AP do método / AP da popularidade")
    axes[-1].legend(loc="center left", bbox_to_anchor=(1, 0.5), frameon=False)
    figure.text(0.5, -0.02, "Linha pontilhada em 1: empate com a popularidade. Amostra aleatória: "
                "550 a 830 artigos por área e ano (OpenAlex sample + seed).", ha="center", fontsize=8.5)
    figure.tight_layout()
    save(figure, folder / "sensibilidade_corpus")
    return True


def disruption_figure(root, folder):
    path = root / "disrupcao" / "publicacoes_focais.csv"
    if not path.exists():
        return False
    table = pd.read_csv(path)
    figure, axes = plt.subplots(1, 4, figsize=(14, 4.2))
    titles = {"di1": "DI1 (original)", "di5": "DI5", "di1_nor": "DI1noR", "di5_nor": "DI5noR"}
    for axis, (index, title) in zip(axes, titles.items()):
        column = f"{index}_h3"
        values = [table[(table.field == f)][column].dropna() for f in FIELDS]
        axis.boxplot(values, showfliers=True, flierprops={"markersize": 2.5})
        axis.set_xticks([1, 2, 3], [f"{n.split(' ')[0]}\n(n={len(v)})"
                                    for n, v in zip(FIELDS.values(), values)], fontsize=8)
        axis.axhline(0, color="#888888", lw=0.7, ls=":")
        axis.set_title(title)
    figure.suptitle("Piloto: publicações de 2018 que materializam conexões emergentes "
                    "(citações de 2018 a 2021)")
    figure.tight_layout()
    save(figure, folder / "disrupcao_piloto")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("results/preliminary_fapesp_v1"))
    args = parser.parse_args(argv)
    root = args.results
    figures, tables = root / "figuras", root / "tabelas"
    figures.mkdir(exist_ok=True)
    tables.mkdir(exist_ok=True)
    manifests, metrics = {}, []
    for field in FIELDS:
        for cut in CUTS:
            base = root / "linkpred" / str(field) / str(cut)
            manifests[field, cut] = json.loads(
                (base / "manifest.json").read_text(encoding="utf-8"))["stats"]
            metrics.append(pd.read_csv(base / "metricas.csv"))
    metrics = pd.concat(metrics, ignore_index=True)
    for reference in ("popularity", "preferential_attachment"):
        base = metrics[metrics.method == reference].set_index(["field", "cut"]).average_precision
        metrics[f"ap_over_{reference}"] = [
            row.average_precision / base[row.field, row.cut] for row in metrics.itertuples()]
    metrics.to_csv(tables / "metricas_completas.csv", index=False)
    networks = pd.DataFrame([manifests[f, c]["network"] for f in FIELDS for c in CUTS])
    networks.to_csv(tables / "redes.csv", index=False)
    pd.DataFrame([
        {"field": f, "cut": c, "group": key, "distance_class": k, "pairs": v}
        for (f, c), stats in manifests.items()
        for key in ("positive_distance_classes", "negative_sample_distance_classes")
        for k, v in stats[key].items()
    ]).to_csv(tables / "distancias.csv", index=False)

    subgraphs = [semantic_network(root, field, figures) for field in FIELDS]
    pd.DataFrame(subgraphs).to_csv(tables / "subgrafos_figuras.csv", index=False)
    performance(metrics, figures, "lift_over_prevalence", "AP / prevalência (escala log)",
                "ap_relativa", log=True, reference=lambda r: [1] * len(r))
    performance(metrics, figures, "average_precision", "Average Precision (escala log)",
                "ap_absoluta", log=True, reference=lambda r: r.prevalence)
    performance(metrics, figures, "precision_at_100", "Precision@100", "precision_100",
                reference=lambda r: r.prevalence)
    performance(metrics, figures, "recall_at_1000", "Recall@1000", "recall_1000",
                reference=lambda r: 1000 / r.universe)
    distances(manifests, figures)
    sensitivity(root, metrics, figures, tables)
    disruption_figure(root, figures)

    manifest = RunManifest("fapesp_figures", config={
        "subgraph_nodes": NODES, "edges_per_node": EDGES_PER_NODE, "match_method": MATCH_METHOD,
        "match_k": MATCH_K, "layout_seed": LAYOUT_SEED})
    manifest.hash_artifacts({f"{p.parent.name}/{p.name}": p
                             for p in [*figures.iterdir(), *tables.iterdir()]})
    manifest.write(root / "figuras.manifest.json")
    print(pd.DataFrame(subgraphs).to_string(index=False))


if __name__ == "__main__":
    main()
