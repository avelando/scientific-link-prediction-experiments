"""Describe what the containment rule and the cleanup rules change. No link prediction.

``sample``   contextualized decisions for manual inspection, with the longer
             expressions that caused each removal
``summary``  how often each rule acts, and cut dimensions per configuration

Reads only local files (stored YAKE output and concept indexes). It deliberately
computes no ranking metric, so it cannot be used to pick a normalization by result.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from slpe.cli import fapesp_linkpred as exact_run
from slpe.cli.fapesp_v2_index import (
    ABLATIONS,
    CONFIGURATIONS,
    ROOT,
    decisions,
    index_path,
    raw_documents,
)
from slpe.cli.preliminary_experiments import priority
from slpe.manifest import RunManifest, file_sha256

FIELDS, SEED = (31, 26, 28), 20261207
# Examples named in the audit request; reported for transparency, never used by a rule.
CITED = ("special relativity", "chemical potential", "random variable", "hamiltonian",
         "rna interference", "myotonic dystrophy", "tyrosine kinase", "leqslant", "overline",
         "paper we determine", "endolymphatic hydrop", "endolymphatic hydrops")


def containing(phrase, phrases):
    """Longer extracted expressions of the same document that contain this one."""
    surface = phrase.lower()
    pattern = re.compile(rf"(?<![\w-]){re.escape(surface)}(?![\w-])")
    return [p for p in phrases
            if len(p.split()) > len(surface.split()) and pattern.search(p.lower())]


def document_rows(work, year, phrases, acronyms, inside):
    """One row per expression with the decision of each configuration."""
    by_configuration = {name: decisions(name, phrases, acronyms, inside)
                        for name in CONFIGURATIONS + ABLATIONS}
    for position, phrase in enumerate(phrases):
        chosen = {name: rows[position] for name, rows in by_configuration.items()}
        yield {
            "work": work, "year": year, "expression": phrase,
            **{f"concept_{name}": chosen[name][1] or "" for name in chosen},
            "reason_corrigida": chosen["corrigida"][2],
            "reason_conservadora_limpa": chosen["conservadora_limpa"][2],
            "longer_expressions": " | ".join(containing(phrase, phrases)),
        }


def field_decisions(raw, field):
    """All rows plus, per conservative concept, in how many documents it was kept or removed."""
    rows, kept, removed = [], Counter(), Counter()
    for document in raw_documents(raw, field):
        document_result = list(document_rows(*document))
        rows += document_result
        survivors = {r["concept_corrigida"] for r in document_result if r["concept_corrigida"]}
        for concept in {r["concept_conservadora"] for r in document_result
                        if r["reason_corrigida"] == "fragment" and r["concept_conservadora"]}:
            if concept not in survivors:
                removed[concept] += 1
        kept.update(survivors)
    return rows, kept, removed


def categories(row):
    if row["reason_corrigida"] == "fragment" and row["concept_conservadora"]:
        yield "removed_by_containment"
    if row["concept_conservadora"] != row["concept_conservadora_limpa"]:
        yield row["reason_conservadora_limpa"]


def write_table(path, rows, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def sample_and_summary(args):
    sample, cited, rules = [], [], []
    for field in args.field:
        rows, kept, removed = field_decisions(args.raw, field)
        strata = defaultdict(list)
        counts = Counter()
        for row in rows:
            concept = row["concept_conservadora"]
            for category in categories(row):
                counts[category] += 1
                words = min(len(concept.split()), 3)
                mixed = int(category == "removed_by_containment" and kept[concept] > 0)
                strata[category, words, mixed].append(row)
        for (category, words, mixed), pool in sorted(strata.items()):
            pool = sorted(pool, key=lambda r: priority(SEED, field, r["work"], r["expression"]))
            for row in pool[:args.per_stratum]:
                concept = row["concept_conservadora"]
                sample.append({
                    "field": field, "category": category, "words": words,
                    "kept_in_other_documents": mixed,
                    "documents_kept_corrigida": kept[concept],
                    "documents_removed_corrigida": removed[concept],
                    **row, "manual_judgement": "",
                })
        mixed_concepts = sum(1 for c in removed if kept[c])
        rules.append({
            "field": field, "expressions": len(rows),
            "expressions_removed_by_containment": counts["removed_by_containment"],
            "concepts_removed_in_some_document": len(removed),
            "of_which_kept_in_other_documents": mixed_concepts,
            "of_which_never_kept": len(removed) - mixed_concepts,
            "latex_residue": counts["latex_residue"], "discourse": counts["discourse"],
            "head_not_singularized": counts["head_not_singularized"],
        })
        for name in CITED:
            matching = [r for r in rows if name in (r["concept_conservadora"], r["expression"].lower())]
            cited.append({
                "field": field, "case": name, "expressions": len(matching),
                **{f"documents_{c}": len({r["work"] for r in matching if r[f"concept_{c}"]})
                   for c in CONFIGURATIONS + ABLATIONS},
                "example_longer_expression": next(
                    (r["longer_expressions"] for r in matching
                     if r["reason_corrigida"] == "fragment"), ""),
            })
        print(rules[-1], flush=True)
    folder = args.root / "inspecao"
    write_table(folder / "amostra_decisoes_ablacao.csv", sample, "utf-8-sig")
    write_table(folder / "casos_citados.csv", cited, "utf-8-sig")
    write_table(args.root / "tabelas" / "ablacao_regras.csv", rules)
    return [folder / "amostra_decisoes_ablacao.csv", folder / "casos_citados.csv",
            args.root / "tabelas" / "ablacao_regras.csv"]


def dimensions(args):
    """Network and candidate sizes per cut, without scoring any pair."""
    rows = []
    for configuration in CONFIGURATIONS + ABLATIONS:
        for field in args.field:
            path = index_path(args.root, configuration, field)
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                for cut in exact_run.CUTS:
                    data = exact_run.load_cut(db, cut)
                    m = len(data["eligible"])
                    universe = m * (m - 1) // 2 - len(data["blocked"])
                    rows.append({
                        "configuration": configuration, "field": field, "cut": cut,
                        "nodes": len(data["nodes"]), "edges": len(data["weights"]),
                        "eligible_concepts": m, "universe": universe,
                        "positives": len(data["positives"]),
                        "prevalence": len(data["positives"]) / universe,
                    })
        print(configuration, "dimensions done", flush=True)
    path = args.root / "tabelas" / "ablacao_dimensoes.csv"
    write_table(path, rows)
    return [path]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["sample", "summary", "all"], nargs="?", default="all")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--raw", type=Path, default=ROOT / "conceitos" / "principal-bruto.sqlite")
    parser.add_argument("--field", type=int, action="append")
    parser.add_argument("--per-stratum", type=int, default=8)
    args = parser.parse_args(argv)
    args.field = args.field or list(FIELDS)
    artifacts = []
    if args.step in ("sample", "all"):
        artifacts += sample_and_summary(args)
    if args.step in ("summary", "all"):
        artifacts += dimensions(args)
    manifest = RunManifest("fapesp_v2_ablation", config={
        "step": args.step, "fields": args.field, "per_stratum": args.per_stratum, "seed": SEED})
    manifest.identifiers["raw_sha256"] = file_sha256(args.raw)
    manifest.status = "completed"
    manifest.hash_artifacts({p.name: p for p in artifacts})
    manifest.write(args.root / "inspecao" / f"ablacao_{args.step}.manifest.json")


if __name__ == "__main__":
    main()
