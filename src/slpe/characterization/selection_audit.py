"""Read-only audit of the field characterization snapshot."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date

import pandas as pd

from slpe.characterization.aggregates import StudyConfig
from slpe.characterization.api_sample import sample_plan
from slpe.characterization.publications import document_indicators
from slpe.manifest import file_sha256, stable_sha256


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_table(root, name):
    return pd.read_csv(root / "tables" / f"{name}.csv")


def contained(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Invalid artifact path: {name}")
    return path


def read_only(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.with_name(path.name + "-wal").is_file():
        raise ValueError(f"Há um WAL ativo para {path.name}. Audite após o fechamento do gravador.")
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))


def validate_inputs(root, required_run):
    results = read_json(root / "results.manifest.json")
    figures = read_json(root / "figures.manifest.json")
    acquisitions = [(p, read_json(p)) for p in sorted(root.glob("acquisition-*.manifest.json"))]
    if not acquisitions:
        raise ValueError("Manifestos de aquisição ausentes")
    acquisitions.sort(key=lambda item: item[1]["run_utc"])
    originals = [
        (root / "results.manifest.json", results),
        (root / "figures.manifest.json", figures),
        *acquisitions,
    ]
    hashes = {}
    audit = []

    def check(check_id, valid, detail, severity="blocking"):
        audit.append({"check": check_id, "state": "pass" if valid else severity, "detail": detail})

    def digest(name):
        if name not in hashes:
            hashes[name] = file_sha256(contained(root, name))
        return hashes[name]

    taxo = results["identifiers"]["taxonomy"]
    check("run_identity", results["identifiers"]["study_run"] == required_run, required_run)
    check(
        "result_state",
        results["status"] in {"completed", "completed_with_qualifications"}
        and not results["errors"],
        results["status"],
    )
    taxonomy = read_json(root / "taxonomy.json")
    check(
        "taxonomy_identity",
        taxonomy.get("version") == taxo and stable_sha256(taxonomy["tables"]) == taxo,
        taxo,
    )
    latest_files = {}
    for path, manifest in originals:
        digest(path.name)
        check(
            f"config_hash/{path.name}",
            stable_sha256(manifest["config"]) == manifest["config_sha256"],
            manifest["status"],
        )
        check(
            f"taxonomy_link/{path.name}",
            path.name == "figures.manifest.json" or manifest["identifiers"].get("taxonomy") == taxo,
            str(taxo),
            severity="warning" if path.name.startswith("acquisition-") else "blocking",
        )
        if path.name.startswith("acquisition-"):
            latest_files.update(manifest["artifact_hashes"])
            check(
                f"effective_config/{path.name}",
                manifest["config_sha256"] == results["config_sha256"],
                "Mesma configuração efetiva do resultado",
                severity="warning" if path != acquisitions[-1][0] else "blocking",
            )
            check(
                f"history/{path.name}",
                True,
                f"{manifest['status']}; {len(manifest['errors'])} erros",
            )
            continue
        for name, expected in manifest["artifact_hashes"].items():
            check(f"{path.name}/{name}", digest(name) == expected, name)
    for name, expected in latest_files.items():
        check(f"latest_acquisition/{name}", digest(name) == expected, name)
    sample_hash = digest("api-samples.sqlite")
    check(
        "sample_identity",
        results["identifiers"]["remote_sample_sha256"] == sample_hash,
        str(sample_hash),
    )
    digest("planned-usage.json")
    if any(x["state"] == "blocking" for x in audit):
        failed = ", ".join(x["check"] for x in audit if x["state"] == "blocking")
        raise ValueError(f"Integridade dos dados de entrada: {failed}")
    return results, hashes, audit


def sqlite_sample(root, study, seed, as_of, progress):
    """Cross-check page journals, frozen configuration and stored publication filters."""
    indexed = progress.set_index(["field", "year"])
    disagreements = Counter()
    per_cell = {}
    semantic_reasons = Counter()
    languages = Counter()
    study_rules = StudyConfig(**study)
    fields = sorted({str(f) for f in progress["field"]})
    aggregate = [
        {
            "field": str(r.field),
            "year": r.year,
            "bibliographic_proxy": int(r.aggregate_population)
            if pd.notna(r.aggregate_population)
            else None,
        }
        for r in progress.itertuples()
    ]
    frozen_plan = {
        (int(row["field"]), row["year"]): row
        for row in sample_plan(aggregate, fields, study_rules, seed)
    }
    with read_only(root / "api-samples.sqlite") as db:
        integrity = db.execute("PRAGMA quick_check").fetchall()
        cells = db.execute(
            "SELECT field,year,definition,next_page,state FROM sample_cells"
        ).fetchall()
        pages = db.execute(
            """SELECT field,year,page,received,valid,reasons,utc,api_count,json_array_length(ids)
               FROM sample_pages ORDER BY field,year,page"""
        )
        journal = {}
        for field, year, page, received, valid, reasons, stamp, api_count, ids in pages:
            key = (int(field), year)
            counts = journal.setdefault(key, Counter())
            disagreements["page_sequence"] += page != counts["pages"] + 1
            disagreements["page_identity_counts"] += ids != received
            counts.update({"pages": 1, "received": received, "valid": valid})
            decisions = json.loads(reasons)
            counts["duplicates"] += sum(
                n for k, n in decisions.items() if k.startswith("duplicate")
            )
            counts["invalid"] += sum(
                n for k, n in decisions.items() if not k.startswith("duplicate") and k != "accepted"
            )
            disagreements["page_accounting"] += received != valid + sum(
                n for k, n in decisions.items() if k != "accepted"
            )
            disagreements["page_provenance"] += not stamp or api_count is None
        cell_keys = set()
        for field, year, raw, next_page, state in cells:
            key = (int(field), year)
            cell_keys.add(key)
            if key not in indexed.index:
                disagreements["unexpected_cell"] += 1
                continue
            expected = indexed.loc[key]
            definition = json.loads(raw)
            disagreements["frozen_definition"] += any(
                definition[name] != expected[name]
                for name in ("filter", "seed", "planned", "aggregate_population")
            )
            disagreements["configured_design"] += definition != frozen_plan[key]
            disagreements["journal_totals"] += any(
                journal.get(key, {}).get(k, 0) != expected[k]
                for k in ("pages", "received", "valid", "duplicates", "invalid")
            )
            disagreements["checkpoint_state"] += (
                next_page != expected["next_page"] or state != expected["state"]
            )
        disagreements["missing_cell"] = len(set(indexed.index) - cell_keys)

        for work_id, field, year, stored_semantic, payload in db.execute(
            "SELECT id,field,year,semantic,metadata FROM works NOT INDEXED"
        ):
            key = (field, year)
            counts = per_cell.setdefault(key, Counter())
            record = json.loads(payload)
            pub = record["publication"]
            work_date = pub["publication_date"]
            within_scope = (
                pub["work_id"] == work_id
                and pub["primary_field_id"] == field
                and pub["publication_year"] == year
                and date.fromisoformat(work_date).year == year
                and (not study_rules.types or pub["type"] in study_rules.types)
                and (not study_rules.require_references or bool(record["references"]))
            )
            disagreements["stored_scope"] += not within_scope
            flags, _, categories = document_indicators(record, study_rules, as_of)
            counts["sqlite_valid"] += 1
            counts["stored_semantic_flag"] += stored_semantic
            counts["semantic_revalidated"] += flags["semantic_validated"]
            counts["semantic_with_references"] += (
                flags["semantic_validated"] and flags["references"] is True
            )
            semantic_reasons[(field, year, categories["semantic_status"])] += 1
            languages[(field, year, pub.get("language") or "unknown")] += 1
    disagreements["sqlite_quick_check"] += integrity != [("ok",)]
    counts = pd.DataFrame([{"field": k[0], "year": k[1], **v} for k, v in per_cell.items()])
    reasons = pd.DataFrame(
        [
            {"field": f, "year": y, "reason": reason, "count": n}
            for (f, y, reason), n in sorted(semantic_reasons.items())
        ]
    )
    language_counts = pd.DataFrame(
        [
            {"field": f, "year": y, "language": lang, "count": n}
            for (f, y, lang), n in sorted(languages.items())
        ],
        columns=["field", "year", "language", "count"],
    )
    return counts, reasons, language_counts, disagreements


def window_audit(years, windows, metrics):
    """Check both propagation of inconsistent cells and the corresponding published totals."""
    annual = years.set_index(["field", "year"]).sort_index()
    failures = []
    observed = windows[windows["window"].isin(["observed_history", "predictor", "emergence"])]
    for row in observed.to_dict("records"):
        period = annual.loc[row["field"]].reindex(range(row["start"], row["end"] + 1))
        for metric in metrics:
            values = period[metric]
            bad = period[f"{metric}_state"].str.startswith("inconsistent", na=False).any()
            consistent = (
                pd.isna(row[metric]) and str(row[f"{metric}_state"]).startswith("inconsistent")
                if bad
                else pd.isna(row[metric])
                if values.isna().any()
                else row[metric] == values.sum()
            )
            if not consistent:
                failures.append((row["field"], row["cut"], row["window"], metric))
    return failures
