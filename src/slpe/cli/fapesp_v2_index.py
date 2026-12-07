"""Temporal concept indexes for the original and the corrected normalization.

All indexes come from the same stored YAKE output, so they differ only in the
normalization rules. The schema is the one ``slpe.concepts.history`` uses.

``original``            first version of the normalizer
``corrigida``           ``normalize_v2``, including removal of contained phrases
``conservadora``        ``corrigida`` without removal by containment (ablation)
``conservadora_limpa``  ``conservadora`` plus the rules of ``concepts.cleanup``
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import Counter
from contextlib import closing
from itertools import combinations
from pathlib import Path

from slpe.cli.preliminary_experiments import priority
from slpe.concepts import cleanup, extract, normalize_v2
from slpe.manifest import RunManifest, file_sha256
from slpe.sqlite_publish import publish_database, temporary_database

CONFIGURATIONS = ("corrigida", "original")
ABLATIONS = ("conservadora", "conservadora_limpa")
ROOT = Path("results/preliminary_fapesp_v2")


def decisions(configuration, phrases, acronyms, inside):
    """``[(expression, concept or None, rule)]`` of one document under one configuration."""
    if configuration == "original":
        found = [(p, extract.normalize_concept(p)) for p in phrases]
        return [(p, c if c and len(c) >= 3 else None, "original") for p, c in found]
    if configuration == "corrigida":
        return normalize_v2.document_concepts(phrases, acronyms, inside)
    if configuration not in ABLATIONS:
        raise ValueError(f"Unknown normalization configuration: {configuration}")
    rows = normalize_v2.document_concepts(phrases, acronyms, [])  # containment not used
    if configuration == "conservadora":
        return rows
    result = []
    for phrase, concept, rule in rows:
        cleaned, reason = cleanup.clean_decision(phrase, concept, acronyms)
        result.append((phrase, cleaned, reason or rule))
    return result


def terms_of(configuration, phrases, acronyms, inside):
    """Sorted distinct concepts of one document under one configuration."""
    rows = decisions(configuration, phrases, acronyms, inside)
    return sorted({concept for _, concept, _ in rows if concept})


def raw_documents(raw, field):
    with closing(sqlite3.connect(raw.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for work_id, year, phrases, acronyms, inside in db.execute(
            "SELECT id,year,phrases,acronyms,inside FROM raw WHERE field=? ORDER BY year,id", (field,)
        ):
            yield work_id, year, json.loads(phrases), json.loads(acronyms), json.loads(inside)


def write_index(path, documents):
    """``documents`` yields ``(work id, year, concepts)``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = temporary_database(path)
    occurrences, pairs = Counter(), Counter()
    with closing(sqlite3.connect(temporary)) as db:
        db.executescript("""
            CREATE TABLE documents (id TEXT PRIMARY KEY, year INTEGER NOT NULL, concepts TEXT NOT NULL);
            CREATE TABLE occurrences (term TEXT, year INTEGER, n INTEGER NOT NULL, PRIMARY KEY(term,year));
            CREATE TABLE pairs (a TEXT, b TEXT, year INTEGER NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(a,b,year));
        """)
        for work_id, year, terms in documents:
            db.execute("INSERT INTO documents VALUES (?,?,?)", (work_id, year, json.dumps(terms)))
            occurrences.update((term, year) for term in terms)
            pairs.update((a, b, year) for a, b in combinations(terms, 2))
        db.executemany("INSERT INTO occurrences VALUES (?,?,?)",
                       ((*key, n) for key, n in sorted(occurrences.items())))
        db.executemany("INSERT INTO pairs VALUES (?,?,?,?)",
                       ((*key, n) for key, n in sorted(pairs.items())))
        db.executescript("CREATE INDEX documents_year ON documents(year,id);"
                         "CREATE INDEX pairs_year ON pairs(year);")
        db.commit()
    return publish_database(temporary, path)


def index_path(root, configuration, field):
    return root / "indices" / configuration / str(field) / "conceitos.sqlite"


def write_gz_concepts(path, raw, field):
    """Shareable table of extracted expressions and both normalized forms, without text."""
    import gzip

    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["work", "year", "yake_rank", "expression", "original", "corrected", "rule"])
        for work_id, year, phrases, acronyms, inside in raw_documents(raw, field):
            rows = normalize_v2.document_concepts(phrases, acronyms, inside)
            for rank, (phrase, concept, rule) in enumerate(rows, 1):
                writer.writerow([work_id, year, rank, phrase,
                                 extract.normalize_concept(phrase) or "", concept or "", rule])


def build(args):
    manifest = RunManifest("fapesp_v2_index", config={
        "configurations": list(args.configuration), "fields": args.field})
    manifest.identifiers.update(
        raw_sha256=file_sha256(args.raw),
        normalize_v2_sha256=file_sha256(normalize_v2.__file__),
        extract_sha256=file_sha256(extract.__file__),
        cleanup_sha256=file_sha256(cleanup.__file__))
    summary = []
    for field in args.field:
        rules = Counter()
        for configuration in args.configuration:
            vocabulary, mentions, documents = Counter(), 0, 0
            expanded = 0

            def rows():
                nonlocal mentions, documents, expanded
                for work_id, year, phrases, acronyms, inside in raw_documents(args.raw, field):
                    terms = terms_of(configuration, phrases, acronyms, inside)
                    if configuration != "original":
                        rules.update(f"{configuration}:{r}" for _, _, r in
                                     decisions(configuration, phrases, acronyms, inside))
                    vocabulary.update(terms)
                    mentions += len(terms)
                    documents += 1
                    yield work_id, year, terms

            write_index(index_path(args.root, configuration, field), rows())
            summary.append({
                "field": field, "configuration": configuration, "documents": documents,
                "vocabulary": len(vocabulary), "mentions": mentions,
                "concepts_per_document": mentions / documents,
                "concepts_in_3_or_more_documents": sum(n >= 3 for n in vocabulary.values()),
                "share_vocabulary_in_one_document": (
                    sum(n == 1 for n in vocabulary.values()) / len(vocabulary)),
            })
            print(summary[-1], flush=True)
        manifest.stats[f"rules_{field}"] = dict(rules)
        if "corrigida" in args.configuration:
            write_gz_concepts(args.root / "indices" / f"conceitos_{field}.csv.gz", args.raw, field)
    table = args.root / "tabelas"
    table.mkdir(parents=True, exist_ok=True)
    path = table / f"vocabulario{args.suffix}.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, summary[0])
        writer.writeheader()
        writer.writerows(summary)
    manifest.status = "completed"
    manifest.write(args.root / "indices" / f"manifest{args.suffix}.json")


def inspection(args):
    """Stratified concept sample for manual review: field x document-frequency band."""
    bands = ((1, 1), (2, 2), (3, 9), (10, 10**9))
    out = []
    for field in args.field:
        seen = {}
        for work_id, _, phrases, acronyms, inside in raw_documents(args.raw, field):
            for phrase, concept, rule in normalize_v2.document_concepts(phrases, acronyms, inside):
                original = extract.normalize_concept(phrase)
                key = concept or original
                if not key:
                    continue
                entry = seen.setdefault((concept is not None, key), {
                    "works": [], "expressions": set(), "originals": set(), "rules": set()})
                if not entry["works"] or entry["works"][-1] != work_id:
                    entry["works"].append(work_id)
                entry["expressions"].add(phrase)
                entry["originals"].add(original or "")
                entry["rules"].add(rule)
        for kept in (True, False):
            for low, high in bands:
                pool = [key for (is_kept, key), e in seen.items()
                        if is_kept is kept and low <= len(e["works"]) <= high]
                for key in sorted(pool, key=lambda k: priority(args.seed, field, low, k))[:args.per_stratum]:
                    entry = seen[kept, key]
                    out.append({
                        "field": field, "kept": int(kept),
                        "df_band": f"{low}" if low == high else f"{low}+" if high > 10**6 else f"{low}-{high}",
                        "concept": key if kept else "",
                        "original_forms": " | ".join(sorted(entry["originals"])[:6]),
                        "expressions": " | ".join(sorted(entry["expressions"])[:6]),
                        "rules": " | ".join(sorted(entry["rules"])),
                        "documents": len(entry["works"]),
                        "example_works": ";".join(entry["works"][:5]),
                        "manual_judgement": "",
                    })
    folder = args.root / "inspecao"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "amostra_conceitos.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, out[0])
        writer.writeheader()
        writer.writerows(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["build", "inspection"])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--raw", type=Path, default=ROOT / "conceitos" / "principal-bruto.sqlite")
    parser.add_argument("--field", type=int, action="append")
    parser.add_argument("--suffix", default="")
    parser.add_argument("--configuration", action="append", choices=CONFIGURATIONS + ABLATIONS)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--per-stratum", type=int, default=10)
    args = parser.parse_args(argv)
    args.field = args.field or [31, 26, 28]
    args.configuration = args.configuration or list(CONFIGURATIONS)
    if set(args.configuration) & set(ABLATIONS) and not args.suffix:
        args.suffix = "_ablacao"  # never overwrite the tables of the first two configurations
    {"build": build, "inspection": inspection}[args.step](args)


if __name__ == "__main__":
    main()
