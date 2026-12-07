"""Offline verification, summaries and streaming export of the definitive collection."""

from __future__ import annotations

import csv
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

from slpe.characterization.publications import oa_indicators
from slpe.collection.definitive import utc
from slpe.manifest import RunManifest, file_sha256, stable_sha256


def verify_store(store):
    store.db.execute("BEGIN")
    try:
        if [tuple(row) for row in store.db.execute("PRAGMA quick_check")] != [("ok",)]:
            raise ValueError("SQLite quick_check failed")
        store.validate_checkpoint()
        incomplete = store.db.execute("""
            WITH latest AS (
                SELECT s.field,s.year,s.pages,s.received,
                       coalesce((SELECT max(r.attempt) FROM recoveries r WHERE r.field=s.field AND r.year=s.year),0) attempt
                FROM strata s
            )
            SELECT l.field,l.year FROM latest l
            LEFT JOIN definitive_pages p USING(field,year,attempt)
            GROUP BY l.field,l.year,l.pages,l.received
            HAVING l.pages!=count(p.page) OR l.received!=coalesce(sum(p.received),0)
                OR (l.pages>0 AND (min(p.page)!=1 OR max(p.page)!=l.pages))
            LIMIT 1
        """).fetchone()
        if incomplete:
            raise ValueError(
                f"Page journal disagrees with the checkpoint for {incomplete[0]}/{incomplete[1]}"
            )
        identity = store.db.execute("""
            WITH ids AS (SELECT field,year,count(*) n FROM scan_ids GROUP BY field,year),
            gaps AS (SELECT field,year,sum(n) n FROM reasons
                     WHERE reason IN ('invalid_id','scan_repeated_id') GROUP BY field,year)
            SELECT s.field,s.year FROM strata s LEFT JOIN ids USING(field,year) LEFT JOIN gaps USING(field,year)
            WHERE s.received - coalesce(gaps.n,0) != coalesce(ids.n,0)
            LIMIT 1
        """).fetchone()
        if identity:
            raise ValueError(f"Identity counts disagree for {identity[0]}/{identity[1]}")
        mismatch = store.db.execute("""
            WITH observations AS (SELECT field,year,count(*) n,sum(semantic) sem FROM works GROUP BY field,year),
            coverage AS (SELECT field,year,sum(n) n FROM definitive_coverage WHERE metric LIKE 'language/%' GROUP BY field,year)
            SELECT s.field,s.year FROM strata s
            LEFT JOIN observations o USING(field,year) LEFT JOIN semantic_counts sem USING(field,year)
            LEFT JOIN coverage c USING(field,year)
            WHERE coalesce(o.n,0)!=coalesce(c.n,0) OR coalesce(o.sem,0)!=coalesce(sem.n,0)
            LIMIT 1
        """).fetchone()
        if mismatch:
            raise ValueError(
                f"Coverage counts disagree with the catalog for {mismatch[0]}/{mismatch[1]}"
            )
        if store.db.execute(
            "SELECT a.id FROM aliases a LEFT JOIN works w ON a.canonical=w.id WHERE w.id IS NULL LIMIT 1"
        ).fetchone():
            raise ValueError("An alias refers to a missing canonical work")
        return {"sqlite_integrity": "ok", "page_journal": "ok", "coverage": "ok", "aliases": "ok"}
    finally:
        store.db.rollback()


def save_csv(path, rows):
    rows = list(rows)
    columns = list(dict.fromkeys(key for row in rows for key in row))
    if not columns:
        columns = [
            "acquisition_identity",
            "source",
            "field",
            "year",
            "metric",
            "value",
            "validity",
            "unit",
            "denominator",
        ]
    temp = path.with_name(f".{path.name}.tmp")
    with temp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def consolidate(output, contract, snapshot, reference, diagnostics, checksum):
    metadata = {
        "acquisition_identity": contract.acquisition_identity,
        "source": "OpenAlex exhaustive cursor scan",
    }
    observed = snapshot["strata"]
    by_key = {(r["field"], r["year"]): r for r in observed}
    strata = []
    factors = []
    for planned in reference["strata"]:
        key = planned["field"], planned["year"]
        row = by_key.get(key)
        cols = (
            "reconciliation",
            "coverage_detail",
            "cursor",
            "pages",
            "received",
            "unique_scan_ids",
            "accepted",
            "expected",
            "last_expected",
            "provider_count_min",
            "provider_count_max",
            "rejected_current_scan",
            "duplicates_current_scan",
            "replayed_current_scan",
            "semantic_eligible",
            "with_references",
            "potential_pdf",
            "retrieved_from",
            "retrieved_through",
            "provider_minus_characterization",
        )
        values = {k: row.get(k) if row else None for k in cols}
        if row is None:
            values["reconciliation"] = "missing_checkpoint"
        elif row["pages"] == 0:
            # Empty observations have no observed scientific denominator.
            values.update(
                accepted=None, semantic_eligible=None, with_references=None, potential_pdf=None
            )
        strata.append(
            {
                **metadata,
                "field": key[0],
                "year": key[1],
                "unit": "publications",
                "historical_population": planned["historical_population"],
                **values,
            }
        )
        if row is not None:
            cov = row["coverage_counts"]
            for metric, n in sorted(cov.items()):
                factors.append(
                    {
                        **metadata,
                        "field": key[0],
                        "year": key[1],
                        "metric": metric,
                        "value": n,
                        "validity": row["reconciliation"],
                        "unit": "publications",
                        "denominator": cov.get("pdf_indicator_known", 0)
                        if metric == "potential_pdf"
                        else row["accepted"],
                    }
                )
            for code, n in sorted(row["reasons"].items()):
                factors.append(
                    {
                        **metadata,
                        "field": key[0],
                        "year": key[1],
                        "metric": f"scan_reason/{code}",
                        "value": n,
                        "validity": row["reconciliation"],
                        "unit": "provider rows",
                        "denominator": row["received"],
                    }
                )
    by_field = defaultdict(list)
    for row in strata:
        by_field[row["field"]].append(row)
    grouped = []
    comparisons = []
    temporal = []

    def sum_metric(rows, key):
        known = [r[key] for r in rows if r.get(key) is not None]
        return sum(known) if known else None

    for domain in reference["domains"]:
        field = domain["field"]
        rows = by_field[field]
        states = Counter(r["reconciliation"] for r in rows)
        reconciled = all(r["reconciliation"] == "reconciled" for r in rows)
        totals = {
            key: sum_metric(rows, key)
            for key in ("accepted", "semantic_eligible", "with_references", "potential_pdf")
        }
        grouped.append(
            {
                **metadata,
                "field": field,
                **totals,
                "strata": len(rows),
                "reconciled_strata": states["reconciled"],
                "validity": "reconciled" if reconciled else "partial",
                "historical_population": domain["historical_population"],
                "semantic_planning_goal": domain["semantic_planning_goal"],
            }
        )
        first_focal, last_focal = contract.scope["period"]
        focal = [r for r in rows if first_focal <= r["year"] <= last_focal]
        focal_complete = len(focal) == last_focal - first_focal + 1 and all(
            r["reconciliation"] == "reconciled" for r in focal
        )
        focal_semantic = sum_metric(focal, "semantic_eligible")
        focal_pdf = sum_metric(focal, "potential_pdf")
        for row in domain["projected_from_characterization"]:
            comparisons.append(
                {
                    **metadata,
                    "field": field,
                    **row,
                    "observed_semantic": focal_semantic,
                    "observed_potential_pdf": focal_pdf,
                    "first_focal_year": first_focal,
                    "last_focal_year": last_focal,
                    "observed_scope": "complete" if focal_complete else "partial",
                    "baseline_difference_semantic": (
                        focal_semantic - float(row["semantic_conditional"])
                        if focal_complete and row["semantic_conditional"]
                        else None
                    ),
                    "baseline_difference_pdf": (
                        focal_pdf - float(row["potential_urls_conditional"])
                        if focal_complete and row["potential_urls_conditional"]
                        else None
                    ),
                }
            )
        for cut in contract.scope["cuts"]:
            anchor, emergence = map(int, cut.split("_to_"))
            ranges = {
                "observed_history": (contract.scope["period"][0], anchor),
                "predictor": (
                    anchor - contract.scope["temporal"]["history_window_years"] + 1,
                    anchor,
                ),
                "emergence": (
                    emergence,
                    emergence + contract.scope["temporal"]["emergence_horizon_years"] - 1,
                ),
            }
            for kind, (first, last) in ranges.items():
                window = [r for r in rows if first <= r["year"] <= last]
                temporal.append(
                    {
                        **metadata,
                        "field": field,
                        "cut": cut,
                        "window": kind,
                        "start": first,
                        "end": last,
                        "validity": "reconciled"
                        if len(window) == last - first + 1
                        and all(r["reconciliation"] == "reconciled" for r in window)
                        else "partial",
                        **{k: sum_metric(window, k) for k in totals},
                    }
                )
    artifacts = {
        "coverage_by_stratum.csv": strata,
        "indicator_coverage.csv": factors,
        "domain_summary.csv": grouped,
        "temporal_coverage.csv": temporal,
        "projection_comparison.csv": comparisons,
    }
    output.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest(
        "definitive_bibliography_consolidation",
        config={"scope": contract.scope},
        identifiers={
            **metadata,
            "bibliography_sha256": checksum,
            "checkpoint_sha256": stable_sha256(snapshot),
        },
        stats={"verification": diagnostics, "progress": snapshot},
    )
    manifest.status = "completed" if snapshot["complete"] else "incomplete"
    for name, rows in artifacts.items():
        save_csv(output / name, rows)
    manifest.hash_artifacts({k: output / k for k in artifacts})
    manifest.write(output / "corpus.manifest.json")
    return manifest


def verify_artifacts(output, contract, checked_database_hash, snapshot):
    target = output / "corpus.manifest.json"
    if not target.is_file():
        return "not_consolidated"
    manifest = json.loads(target.read_text(encoding="utf-8"))
    if (
        manifest["identifiers"]["acquisition_identity"] != contract.acquisition_identity
        or stable_sha256(manifest["config"]) != manifest["config_sha256"]
    ):
        raise ValueError("Corpus manifest has incompatible scope")
    for key, expected in manifest["artifact_hashes"].items():
        path = (output / key).resolve()
        if not path.is_relative_to(output.resolve()) or file_sha256(path) != expected:
            raise ValueError(f"Artifact failed verification: {key}")
    return (
        "verified"
        if (
            manifest["identifiers"]["bibliography_sha256"] == checked_database_hash
            and manifest["identifiers"]["checkpoint_sha256"] == stable_sha256(snapshot)
        )
        else "stale_database"
    )


def export_records(store, contract, path, *, fields, start, end, semantic, references, pdf):
    if end < start or not (contract.plan.year_min <= start <= end <= contract.plan.year_max):
        raise ValueError("Export period must stay in the active acquisition scope")
    if not fields or not set(fields) <= set(contract.plan.fields):
        raise ValueError("Export fields must stay in the active acquisition scope")
    opener = gzip.open if path.name.endswith(".gz") else Path.open
    rows = 0
    store.db.execute("BEGIN")
    try:
        if not path.parent.is_dir():
            raise ValueError("Create the export directory first")
        with opener(path, "xt", encoding="utf-8") as stream:
            for field in fields:
                for record in store.iter_publications(
                    field, semantic=semantic, start=start, end=end
                ):
                    if (
                        references
                        and not record["references"]
                        or pdf
                        and oa_indicators(record)[0]["potential_free_pdf"] is not True
                    ):
                        continue
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                    rows += 1
    finally:
        store.db.rollback()
    return {
        "rows": rows,
        "file": str(path),
        "sha256": file_sha256(path),
        "created_utc": utc(),
        "fields": fields,
        "start": start,
        "end": end,
        "semantic_only": semantic,
        "references_only": references,
        "potential_free_external_pdf_only": pdf,
        "source": "definitive_bibliography_checkpoint",
    }
