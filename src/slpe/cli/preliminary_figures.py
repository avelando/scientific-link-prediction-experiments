"""Export traceable cases, tables and figures for a completed exploratory scale."""

import argparse
import csv
import gzip
import json
import random
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd

from slpe.concepts.history import ConceptHistory
from slpe.linkpred.methods import METHODS


def save(fig, path):
    fig.tight_layout()
    for extension in ("svg", "pdf", "png"):
        fig.savefig(path.with_suffix("." + extension), dpi=320, bbox_inches="tight")
    plt.close(fig)


def network_plot(graph, nodes, groups, path, pair=None, observed=False):
    sub = graph.subgraph(nodes).copy()
    sub.add_nodes_from(nodes)
    pos = nx.spring_layout(sub, seed=41, iterations=100)
    fig, ax = plt.subplots(figsize=(9, 7))
    nx.draw_networkx_edges(sub, pos, alpha=.32, edge_color="#617683", ax=ax)
    nx.draw_networkx_nodes(sub, pos, node_size=100, node_color=[groups.get(n, -1) % 20 for n in sub],
                           vmin=0, vmax=19, cmap=plt.cm.tab20, ax=ax)
    nx.draw_networkx_labels(sub, pos, font_size=8, bbox=dict(facecolor="white", alpha=.75, edgecolor="none"), ax=ax)
    if pair:
        nx.draw_networkx_edges(sub, pos, edgelist=[pair], style="dashed", width=2,
                               edge_color="#a23f21", ax=ax)
    ax.set_title("Subgrafo induzido pelos conceitos mais frequentes" if not pair else
                 "Vizinhança no corte e associação observada no horizonte" if observed else
                 "Vizinhança no corte e par candidato")
    ax.axis("off")
    pd.DataFrame([(n, *pos[n], groups.get(n), graph.nodes[n]["doc_count"] if n in graph else 0)
                  for n in sub], columns=["term","x","y","community","documents"]).to_csv(
                      path.with_name(path.name+"-nodes.csv"), index=False)
    pd.DataFrame([(a,b,w,"historical") for a,b,w in sub.edges.data("weight")] +
                 ([(*pair, None, "observed" if observed else "candidate")] if pair else []),
                 columns=["a","b","weight","role"]).to_csv(path.with_name(path.name+"-edges.csv"), index=False)
    save(fig, path)


def cases(folder, cut, graph, groups, history, docs, file):
    config = json.loads((folder/"manifest.json").read_text())["config"]
    rng = {f"random_{s}": random.Random(s) for s in config["seeds"]}
    methods = [*METHODS, *rng]
    with closing(sqlite3.connect("")) as db, gzip.open(file, "rt", encoding="utf-8") as stream:
        db.execute("CREATE TABLE scores(a,b,label,distance,community," + ",".join(methods) + ")")
        for row in csv.DictReader(stream):
            a,b = row["a"],row["b"]
            values = [a,b,int(row["label"]),row["distance"],row["community"],
                      *(f(graph,a,b) for f in METHODS.values()), *(r.random() for r in rng.values())]
            db.execute("INSERT INTO scores VALUES (" + ",".join("?" for _ in values) + ")", values)
        future = [(i,set(json.loads(ts))) for i,ts in history.db.execute(
            "SELECT id,concepts FROM documents WHERE year=? ORDER BY id",(cut+1,))]
        examples = []
        for category, predicate, order in [("high_observed","label=1","DESC"),("high_unobserved","label=0","DESC"),
                                          ("low_observed","label=1","ASC"),("between_observed","label=1 AND community='different'","DESC")]:
            row = db.execute(f"SELECT * FROM scores WHERE {predicate} ORDER BY popularity {order},a,b LIMIT 1").fetchone()
            if not row:
                continue
            a,b,label,distance,relation,*scores = row
            evidence = [docs.loc[i].to_dict() | {"id":i} for i,ts in future if {a,b} <= ts]
            assert bool(evidence) == bool(label)
            ranks = {m: 1+db.execute(f"SELECT count(*) FROM scores WHERE {m}>? OR "
                                      f"({m}=? AND (a,b)<(?,?))",(v,v,a,b)).fetchone()[0]
                     for m,v in zip(methods,scores)}
            neighbors = {n: sorted(graph[n]) if n in graph else [] for n in (a,b)}
            freq = dict(history.db.execute("SELECT term,sum(n) FROM occurrences WHERE term IN (?,?) "
                                           "AND year BETWEEN 2013 AND ? GROUP BY term",(a,b,cut)))
            examples.append(dict(category=category,a=a,b=b,cut=cut,label=label,community_relation=relation,
                                 communities=[groups.get(a),groups.get(b)],distance=distance,neighbors=neighbors,
                                 historical_frequency=freq, prior_joint_documents=0, evidence=evidence,
                                 scores=dict(zip(methods,scores)), ranks=ranks))
            if category=="high_observed":
                nodes={a,b}
                for n in (a,b):
                    nodes.update(sorted(neighbors[n],key=lambda t:(-graph[n][t]["weight"],t))[:4])
                network_plot(graph,sorted(nodes),groups,folder/f"pair-{cut}",(a,b),True)
        (folder/f"cases-{cut}.json").write_text(json.dumps(examples,indent=2,ensure_ascii=False),encoding="utf-8")


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scale",type=Path)
    parser.add_argument("--selection",type=Path,default=Path("results/field-selection-2013-2022-v1/field_selection_indicators.csv"))
    args=parser.parse_args(argv)
    fields=pd.read_csv(args.selection)[["field","name","bibliographic_total","sample_valid","semantic_validated",
                                        "weakest_semantic_proxy_share","weakest_reference_share"]].sort_values("bibliographic_total")
    fields.to_csv(args.scale/"fields.csv",index=False)
    fig,ax=plt.subplots(figsize=(8,8))
    ax.barh(fields.name,fields.bibliographic_total/1e6,color=["#a44e23" if i in (31,26,28) else "#8099a4" for i in fields.field])
    ax.set_xlabel("Artigos no quadro bibliográfico (milhões), 2013–2022")
    save(fig,args.scale/"fields")
    all_metrics=[]
    for field in (31,26,28):
        folder=args.scale/str(field)
        docs=pd.read_csv(folder/"publications.csv",keep_default_na=False).set_index("id")
        manifest=json.loads((folder/"manifest.json").read_text())
        signature=ConceptHistory.identity(manifest["identifiers"]["bibliography"],**manifest["config"]["concepts"])
        with closing(ConceptHistory(folder/f"{signature}.sqlite",manifest["identifiers"]["bibliography"],
                                    **manifest["config"]["concepts"])) as history:
            for diag in manifest["stats"]["cuts"]:
                start,cut=diag["predictor"]
                graph=history.network(start,cut)
                partition=list(nx.community.label_propagation_communities(graph))
                groups={n:i for i,c in enumerate(partition) for n in c}
                pd.DataFrame([(n,graph.degree(n),groups[n],graph.nodes[n]["doc_count"]) for n in graph],
                             columns=["term","degree","community","documents"]).to_csv(folder/f"concepts-{cut}.csv",index=False)
                path=folder/f"structure-{cut}.json"
                path.write_text(json.dumps(dict(**diag["network"],communities=len(partition),
                                                modularity=nx.community.modularity(graph,partition),
                                                degree_distribution=dict(Counter(dict(graph.degree()).values())))))
                nodes=sorted(graph,key=lambda n:(-graph.nodes[n]["doc_count"],n))[:16]
                network_plot(graph,nodes,groups,folder/f"network-{cut}")
                cases(folder,cut,graph,groups,history,docs,folder/(diag["cut"]+".candidates.csv.gz"))
                frame=pd.read_csv(folder/(diag["cut"]+".metrics.csv"))
                all_metrics.append(frame[frame.stratum=="overall"])
    metrics=pd.concat(all_metrics)
    metrics.to_csv(args.scale/"metrics.csv",index=False)
    fig,axes=plt.subplots(1,3,figsize=(13,4),sharex=True)
    for ax,(field,subset) in zip(axes,metrics.groupby("field")):
        for name,rows in subset.groupby("method"):
            avg=rows.groupby("cut_year").average_precision.mean()
            ax.plot(avg.index,avg,marker="o",label=name)
        ax.set_title(fields.set_index("field").loc[field,"name"])
        ax.set_xticks([2017,2019,2021])
        ax.set_xlabel("Ano do corte")
    axes[0].set_ylabel("Average Precision")
    axes[-1].legend(loc="center left",bbox_to_anchor=(1,0.5))
    save(fig,args.scale/"average-precision")


if __name__=="__main__":
    main()
