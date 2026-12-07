"""Exact link-prediction comparison and network exports from existing concept indexes.

Reads the concept databases of a completed preliminary run (read-only) and writes
only below ``--output``. No OpenAlex request is made.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from xml.sax.saxutils import quoteattr

import networkx as nx
import numpy as np
from scipy import sparse

from slpe.linkpred.exact import METHOD_ORDER, ExactScorer
from slpe.manifest import RunManifest, file_sha256
from slpe.pairs.candidates import DIST_ABSENT, DIST_DISCONNECTED, distance_class

CUTS = (2017, 2019, 2021)
HISTORY_START, WINDOW, HORIZON, MIN_DOCS, CUTOFF = 2013, 5, 1, 3, 5
KS = (10, 50, 100, 500, 1000)
NEGATIVE_DRAW, SEED, EXPORT_TOP, MATCH_K = 2000, 20260101, 100, 1000


def open_index(folder):
    databases = list(Path(folder).glob("*.sqlite"))
    if len(databases) != 1:
        raise ValueError(f"Expected one concept index in {folder}")
    return databases[0], sqlite3.connect(databases[0].resolve().as_uri() + "?mode=ro", uri=True)


def load_cut(db, cut):
    feature_start, end = cut - WINDOW + 1, cut + HORIZON

    def counts(first, last):
        return dict(db.execute("SELECT term,sum(n) FROM occurrences WHERE year BETWEEN ? AND ? "
                               "GROUP BY term ORDER BY term", (first, last)))

    history, window = counts(HISTORY_START, cut), counts(feature_start, cut)
    eligible = sorted(t for t, n in history.items() if n >= MIN_DOCS)
    nodes = sorted(window)
    node_id = {t: i for i, t in enumerate(nodes)}
    eligible_id = {t: i for i, t in enumerate(eligible)}
    m = len(eligible)
    edges, blocked, future = {}, set(), set()
    for a, b, year, n in db.execute("SELECT a,b,year,n FROM pairs WHERE year BETWEEN ? AND ?",
                                    (HISTORY_START, end)):
        if feature_start <= year <= cut:
            key = node_id[a] * len(nodes) + node_id[b]
            edges[key] = edges.get(key, 0) + n
        i, j = eligible_id.get(a), eligible_id.get(b)
        if i is None or j is None:
            continue
        (blocked if year <= cut else future).add(min(i, j) * m + max(i, j))
    positives = future - blocked
    keys = np.fromiter(edges.keys(), np.int64, len(edges))
    weights = np.fromiter(edges.values(), np.int64, len(edges))
    order = np.argsort(keys)
    keys, weights = keys[order], weights[order]
    return {
        "cut": cut, "feature_start": feature_start, "emergence_end": end,
        "history_counts": history, "window_counts": window, "eligible": eligible, "nodes": nodes,
        "rows": [node_id.get(t, -1) for t in eligible],
        "edge_a": keys // len(nodes), "edge_b": keys % len(nodes), "weights": weights,
        "blocked": [divmod(k, m) for k in blocked], "positives": [divmod(k, m) for k in positives],
    }


def adjacency_matrix(data):
    n = len(data["nodes"])
    a, b = data["edge_a"], data["edge_b"]
    half = sparse.csr_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
    return half + half.T


def describe_graph(data):
    graph = nx.Graph()
    nodes = data["nodes"]
    graph.add_nodes_from(nodes)
    graph.add_edges_from((nodes[a], nodes[b]) for a, b in zip(data["edge_a"], data["edge_b"]))
    components = sorted(nx.connected_components(graph), key=lambda c: (-len(c), min(c)))
    communities = list(nx.community.label_propagation_communities(graph))
    component = {t: i for i, group in enumerate(components) for t in group}
    community = {t: i for i, group in enumerate(communities) for t in group}
    n, e = graph.number_of_nodes(), graph.number_of_edges()
    stats = {
        "nodes": n, "edges": e, "density": nx.density(graph), "mean_degree": 2 * e / n,
        "max_degree": max(d for _, d in graph.degree()), "components": len(components),
        "giant_component_fraction": len(components[0]) / n, "communities": len(communities),
        "largest_community_fraction": max(map(len, communities)) / n,
        "modularity": nx.community.modularity(graph, communities),
    }
    return graph, component, community, stats


class Relations:
    def __init__(self, graph, component, community):
        self.graph, self.component, self.community = graph, component, community

    def __call__(self, a, b):
        if a not in self.graph or b not in self.graph:
            return distance_class(DIST_ABSENT, CUTOFF), ""
        same = int(self.community[a] == self.community[b])
        if self.component[a] != self.component[b]:
            return distance_class(DIST_DISCONNECTED, CUTOFF), same
        return distance_class(nx.shortest_path_length(self.graph, a, b), CUTOFF), same


def write_csv(path, header, rows):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def export_network(data, graph, component, community, folder):
    nodes, window, history = data["nodes"], data["window_counts"], data["history_counts"]
    strength = np.zeros(len(nodes), np.int64)
    np.add.at(strength, data["edge_a"], data["weights"])
    np.add.at(strength, data["edge_b"], data["weights"])
    eligible = set(data["eligible"])
    columns = ["concept", "doc_freq_window", "doc_freq_history", "degree", "weighted_degree",
               "community", "component", "eligible"]
    table = [(t, window[t], history[t], graph.degree(t), int(strength[i]), community[t],
              component[t], int(t in eligible)) for i, t in enumerate(nodes)]
    write_csv(folder / "rede_nos.csv.gz", columns, table)

    def edges():
        for a, b, w in zip(data["edge_a"], data["edge_b"], data["weights"]):
            yield nodes[a], nodes[b], int(w)

    span = [data["feature_start"], data["cut"]]
    write_csv(folder / "rede_arestas.csv.gz", ["source", "target", "weight", "window_start", "cut"],
              ((*edge, *span) for edge in edges()))
    # Streamed by hand: networkx would hold the whole XML tree in memory.
    with gzip.open(folder / "rede.graphml.gz", "wt", encoding="utf-8") as stream:
        stream.write('<?xml version="1.0" encoding="utf-8"?>\n'
                     '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">\n')
        stream.write('<key id="window_start" for="graph" attr.name="window_start" attr.type="int"/>\n'
                     '<key id="cut" for="graph" attr.name="cut" attr.type="int"/>\n')
        for name in columns[1:]:
            stream.write(f'<key id="{name}" for="node" attr.name="{name}" attr.type="int"/>\n')
        stream.write('<key id="weight" for="edge" attr.name="weight" attr.type="int"/>\n'
                     f'<graph edgedefault="undirected"><data key="window_start">{span[0]}</data>'
                     f'<data key="cut">{span[1]}</data>\n')
        for term, *values in table:
            cells = "".join(f'<data key="{k}">{v}</data>' for k, v in zip(columns[1:], values))
            stream.write(f"<node id={quoteattr(term)}>{cells}</node>\n")
        for a, b, w in edges():
            stream.write(f"<edge source={quoteattr(a)} "
                         f'target={quoteattr(b)}><data key="weight">{w}</data></edge>\n')
        stream.write("</graph>\n</graphml>\n")


def export_pairs(db, data, result, relation, folder):
    terms, cut = data["eligible"], data["cut"]
    pos_i, pos_j = result["positives"]
    positive = [(terms[i], terms[j]) for i, j in zip(pos_i, pos_j)]
    wanted = set(positive)
    documents = {pair: [] for pair in positive}
    for work, concepts in db.execute("SELECT id,concepts FROM documents WHERE year>? AND year<=? "
                                     "ORDER BY id", (cut, data["emergence_end"])):
        found = sorted(set(json.loads(concepts)))
        for x, a in enumerate(found):
            for b in found[x + 1:]:
                if (a, b) in wanted:
                    documents[a, b].append(work)
    ranks, scores = result["positive_ranks"], result["positive_scores"]
    relations = {pair: relation(*pair) for pair in positive}
    write_csv(
        folder / "conexoes_emergentes.csv.gz",
        ["a", "b", "cut", "emergence_year", "n_documents", "documents", "distance_class",
         "same_community"]
        + [f"{kind}_{m}" for m in METHOD_ORDER for kind in ("best_rank", "worst_rank")],
        ((a, b, cut, data["emergence_end"], len(documents[a, b]), ";".join(documents[a, b]),
          *relations[a, b], *(int(ranks[m][side][n]) for m in METHOD_ORDER for side in (0, 1)))
         for n, (a, b) in enumerate(positive)),
    )

    header = (["a", "b", "label", "selection", "inclusion_probability", "distance_class",
               "same_community"] + list(METHOD_ORDER))
    rows = [(a, b, 1, "all_positives", 1.0, *relations[a, b], *(scores[m][n] for m in METHOD_ORDER))
            for n, (a, b) in enumerate(positive)]
    neg_i, neg_j, matrix = result["negative_sample"]
    probability = result["negative_inclusion_probability"]
    for i, j, values in zip(neg_i, neg_j, matrix):
        a, b = terms[i], terms[j]
        rows.append((a, b, 0, "uniform_negative_sample", probability, *relation(a, b), *values))
    write_csv(folder / "pontuacoes_individuais.csv.gz", header, rows)

    top = []
    for method in METHOD_ORDER:
        values, left, right = result["top"][method]
        for rank, (value, i, j) in enumerate(zip(values, left, right), 1):
            a, b = terms[i], terms[j]
            top.append((method, rank, a, b, value, int((a, b) in wanted)))
    write_csv(folder / "ranking_topo.csv", ["method", "position", "a", "b", "score", "label"], top)

    summary = {}
    for pair, (kind, _) in relations.items():
        summary[kind] = summary.get(kind, 0) + 1
    sample = {}
    for row in rows[len(positive):]:
        sample[row[5]] = sample.get(row[5], 0) + 1
    return summary, sample


def run(source, output, field, cut):
    path, connection = open_index(source / str(field))
    folder = output / "linkpred" / str(field) / str(cut)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest("fapesp_linkpred", config={
        "field": field, "cut": cut, "history_start": HISTORY_START, "window_years": WINDOW,
        "horizon_years": HORIZON, "min_concept_docs": MIN_DOCS, "distance_cutoff": CUTOFF,
        "ks": list(KS), "negative_draw": NEGATIVE_DRAW, "seed": SEED, "methods": list(METHOD_ORDER),
        "evaluation": "exhaustive_universe",
    })
    manifest.identifiers["concept_index_sha256"] = file_sha256(path)
    with closing(connection) as db:
        data = load_cut(db, cut)
        scorer = ExactScorer(adjacency_matrix(data), data["rows"],
                             [data["window_counts"][t] for t in data["nodes"]],
                             data["blocked"], data["positives"])
        result = scorer.evaluate(KS, negative_draw=NEGATIVE_DRAW, seed=SEED + field + cut,
                                 export_top=EXPORT_TOP)
        if len(result["positives"][0]) != len(data["positives"]):
            raise ValueError("Scored positives disagree with the temporal index")

        # Cross-check against the independent universe counts of the previous run.
        earlier = source / str(field) / "manifest.json"
        previous = (json.loads(earlier.read_text(encoding="utf-8")) if earlier.exists()
                    else {"stats": {}})
        old = next((c for c in previous["stats"].get("cuts", []) if c["predictor"][1] == cut), None)
        if old and (old["universe"], old["universe_positives"]) != (
                result["universe"], len(data["positives"])):
            raise ValueError("Universe differs from the previous run")

        graph, component, community, network = describe_graph(data)
        export_network(data, graph, component, community, folder)
        positive_distances, negative_distances = export_pairs(
            db, data, result, Relations(graph, component, community), folder)
        documents = dict(db.execute("SELECT year,count(*) FROM documents GROUP BY year"))

    with_neighbors = int((result["positive_scores"]["common_neighbors"] > 0).sum())
    network.update(
        field=field, cut=cut, window_start=data["feature_start"], eligible_concepts=len(data["eligible"]),
        absent_eligible_concepts=data["rows"].count(-1), universe=result["universe"],
        positives=len(data["positives"]), prevalence=len(data["positives"]) / result["universe"],
        positives_with_common_neighbor=with_neighbors,
        history_documents=sum(documents.get(y, 0) for y in range(data["feature_start"], cut + 1)),
        emergence_documents=documents.get(cut + 1, 0),
    )
    write_csv(folder / "metricas.csv", ["field", "cut", *result["metrics"][0]],
              ((field, cut, *row.values()) for row in result["metrics"]))
    manifest.stats.update(
        network=network, positive_distance_classes=positive_distances,
        negative_sample_distance_classes=negative_distances,
        negative_inclusion_probability=result["negative_inclusion_probability"],
        matches_previous_universe=bool(old) or None,
    )
    manifest.hash_artifacts({p.name: p for p in sorted(folder.iterdir()) if p.name != "manifest.json"})
    manifest.write(folder / "manifest.json")
    print(field, cut, result["universe"], len(data["positives"]), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("results/preliminary_experiments/full-all"))
    parser.add_argument("--output", type=Path, default=Path("results/preliminary_fapesp_v1"))
    parser.add_argument("--field", type=int, action="append")
    parser.add_argument("--cut", type=int, action="append", choices=CUTS)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    for field in args.field or (31, 26, 28):
        for cut in args.cut or CUTS:
            done = args.output / "linkpred" / str(field) / str(cut) / "manifest.json"
            if done.exists() and not args.overwrite:
                print(field, cut, "already completed", flush=True)
                continue
            run(args.source, args.output, field, cut)


if __name__ == "__main__":
    main()
