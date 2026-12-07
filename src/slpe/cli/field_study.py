"""Definitive OpenAlex field characterization with frozen, reusable inputs."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from slpe.characterization.aggregates import (
    aggregate_rows,
    completion_state,
    diagnostic,
    effective_config,
    options,
    plan_queries,
    select_fields,
    temporal_rows,
)
from slpe.characterization.api_sample import ApiSamples, sample_plan
from slpe.characterization.publications import bibliography_draw, summarize_publications
from slpe.characterization.study import QueryJournal, freeze_taxonomy, taxonomy_queries, utc_now
from slpe.characterization.study_report import make_figures, summaries, write_table
from slpe.collection.acquire import Bibliography, corpus_lock
from slpe.config import load_config
from slpe.logging_utils import configure_logging, redact
from slpe.manifest import RunManifest, file_sha256, sanitized, stable_sha256
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexError, OpenAlexTemporaryError


def verify(root, manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    artifacts = manifest.get("artifact_hashes", {})
    if not artifacts or stable_sha256(manifest["config"]) != manifest["config_sha256"]:
        raise ValueError(f"No verified artifacts or configuration mismatch in {manifest_path.name}")
    for name, sha in artifacts.items():
        target = (root / name).resolve()
        if not target.is_relative_to(root.resolve()) or file_sha256(target) != sha:
            raise ValueError(f"Artifact missing or modified: {name}")
    return manifest


def utilization_plan(journal, fields, study, as_of, quota=None, taxonomy=None, *, seed=0,
                     attempts=1, sample_progress=()):
    questions = list(plan_queries(fields, study, as_of))
    audited = aggregate_rows(journal, fields, taxonomy, study, as_of) if taxonomy else ([], [], [], [])
    yearly, _, _, notes = audited
    disputed = {key for note in notes if note["severity"] == "blocking" and note["issue"] != "query_pending"
                for key in (note["query"], *note["related_queries"])}
    completed = {s["id"] for s in journal.status() if s["complete"] and s["id"] not in disputed}
    fingerprints = {stable_sha256(q.params) for q in questions if q.id in completed}
    pending = [q for q in questions if q.id not in completed]
    remaining = []
    for q in pending:
        key = stable_sha256(q.params)
        if key not in fingerprints:
            fingerprints.add(key)
            remaining.append(q)
    groups = {k: 0 for k in fields}
    if taxonomy is not None:
        for node in taxonomy["tables"]["subfields"].values():
            if node["field_id"] in fields:
                groups[node["field_id"]] += 1
    annual_cells = []
    for field in fields:
        rows = journal.results(f"field/{field}/annual/bibliographic_proxy")
        if rows is None:
            annual_cells = []
            break
        annual_cells += [r["count"] for r in rows]
    # The current taxonomy contains fewer than 100 fields/subfields per query.
    # The estimate states its assumptions and excludes retries and extra empty pages.
    aggregate_pages = 0
    for q in remaining:
        parts = q.id.split("/")
        groups_expected = (study.year_max - study.year_min + 1 if parts[2] == "annual" else
                           groups.get(parts[1], 0) + 1 if parts[-1] == "primary_subfield" else
                           len(taxonomy["tables"]["fields"]) + 1 if taxonomy and parts[0] == "global" else
                           1)
        aggregate_pages += max(1, math.ceil(groups_expected / 100))
    individual_pages = sum(math.ceil(n / 100) for n in annual_cells) if annual_cells else None
    cells = list(sample_plan(yearly, fields, study, seed))
    previous_samples = {(row["field"], row["year"]): row for row in sample_progress}
    for cell in cells:
        old = previous_samples.get((cell["field"], cell["year"]))
        if old and old["planned"] == cell["planned"] and old["seed"] == cell["seed"]:
            cell["pages_already_acquired"] = old["pages"]
        else:
            cell["pages_already_acquired"] = 0
    sample_pages = sum(max(0, (row["pages_estimate"] or 0) - row["pages_already_acquired"])
                      for row in cells) if study.individual_design == "api_sample" else 0
    total_pages = aggregate_pages + sample_pages
    list_price = (quota or {}).get("endpoint_costs_usd", {}).get("list")
    try:
        cost = Decimal(list_price) * total_pages if list_price is not None else None
    except (InvalidOperation, TypeError):
        cost = None
    remaining_usd = (quota or {}).get("daily_remaining_usd")
    try:
        free_days = (1 + max(0, math.ceil(
            (cost - Decimal(remaining_usd)) / Decimal((quota or {})["daily_budget_usd"])
        ))) if cost is not None and remaining_usd is not None and (
            Decimal((quota or {})["daily_budget_usd"]) > 0
        ) else None
    except (InvalidOperation, KeyError, TypeError):
        free_days = None
    return {
        "fields": len(fields), "aggregate_queries": len(questions), "pending": len(pending),
        "pending_unique_requests": len(remaining),
        "estimated_aggregate_pages": aggregate_pages, "estimated_budget_checks": total_pages,
        "estimated_requests": total_pages * 2 + int(quota is not None),
        "estimated_retry_request_upper_bound": total_pages * attempts * (1 + attempts),
        "estimated_metered_usd_with_listing_retry_ceiling": str(cost * attempts) if cost is not None else None,
        "as_of": as_of.isoformat(),
        "individual": {
            "population_counts_known": sum(row["aggregate_population"] is not None for row in cells),
            "planned_documents": sum(row["planned"] for row in cells if row["planned"] is not None)
                if all(row["planned"] is not None for row in cells) else None,
            "documents_upper_if_unknown": sum(row["planned"] if row["planned"] is not None
                                              else row["upper_if_unknown"] for row in cells),
            "pending_listing_pages": sample_pages,
            "metered_usd": str(Decimal(list_price) * sample_pages) if list_price is not None else None,
            "blocked_strata": sum(row["state"] == "over_api_limit" for row in cells),
            "estimates_include_unknown_stratum_upper": any(row["state"] == "needs_count" for row in cells),
            "extra_metadata_requests": 0,
            "strata": cells,
        }, "lookup_in_plan": int(quota is not None),
        "estimated_metered_usd": str(cost) if cost is not None else None,
        "estimated_days_on_reported_quota": free_days, "quota": quota, "searches": 0,
        "taxonomy_requests_already_made": sum(
            row["pages"] for row in journal.status() if row["id"].startswith("taxonomy/")
        ),
        "full_api_frame_estimate": {
            "provider_records_before_local_validation": sum(annual_cells) if annual_cells else None,
            "listing_pages_excluding_retries": individual_pages,
            "metered_usd": str(Decimal(list_price) * individual_pages)
                if list_price is not None and individual_pages is not None else None,
            "storage_forecast_bytes": None,
        },
        "individual_design": study.individual_design,
        "assumptions": ["One page per category query unless observed otherwise",
                        "No retries or trailing empty pages in estimate",
                        "One live budget lookup per metered attempt",
                        "Remote projection supplies individual metadata in sample pages",
                        "Any additional citation/host validation is outside this plan",
                        "Request upper bound includes retries on both listing and quota checks"],
    }


def write_acquisition_config(destination, database, fields, study, config):
    import yaml

    declaration = {
        "openalex": {"budget": config.openalex.budget_policy},
        "acquisition": {
            "mode": "exhaustive", "fields": [int(f) for f in fields],
            "year_min": study.year_min, "year_max": study.year_max, "types": list(study.types),
            "require_references": study.require_references, "per_page": 100,
            "require_abstract": False, "languages": [], "include_characterization_metadata": True,
            "semantic_languages": list(study.languages), "min_abstract_tokens": study.min_tokens,
            "database": str(database),
        },
    }
    with destination.open("x", encoding="utf-8") as stream:
        yaml.safe_dump(declaration, stream, sort_keys=False, allow_unicode=True)


def sample_progress(root, cells=None):
    path = root / "api-samples.sqlite"
    if not path.is_file():
        return cells or []
    with closing(ApiSamples(path, read_only=True)) as store:
        return store.progress(cells)


def reuse_run(previous, root, journal, study):
    source_taxonomy = previous / "taxonomy.json"
    with closing(sqlite3.connect((previous / "queries.sqlite").as_uri() + "?mode=ro", uri=True)) as old:
        old.row_factory = sqlite3.Row
        old.execute("BEGIN")
        frozen_hash = old.execute("SELECT value FROM identity WHERE name='taxonomy_file'").fetchone()
        if not frozen_hash or file_sha256(source_taxonomy) != frozen_hash[0]:
            raise ValueError("Previous taxonomy integrity check failed")
        taxonomy = json.loads(source_taxonomy.read_text(encoding="utf-8"))
        if stable_sha256(taxonomy["tables"]) != taxonomy["version"]:
            raise ValueError("Previous taxonomy content hash is invalid")
        prior = old.execute("SELECT value FROM identity WHERE name='as_of'").fetchone()
        as_of = date.fromisoformat(study.as_of or (prior[0] if prior else date.today().isoformat()))
        fields = select_fields(taxonomy, study)
        journal.set_setting("as_of", as_of.isoformat())
        journal.set_setting("created", journal.get_setting("created") or utc_now())
        journal.set_setting("reused_from", str(previous))
        dest = root / "taxonomy.json"
        if dest.exists() and file_sha256(dest) != frozen_hash[0]:
            raise ValueError("Destination already has a different frozen taxonomy")
        if not dest.exists():
            temporary = dest.with_suffix(".tmp")
            shutil.copyfile(source_taxonomy, temporary)
            if file_sha256(temporary) != frozen_hash[0]:
                raise ValueError("Taxonomy changed during copy")
            temporary.replace(dest)
        journal.set_setting("taxonomy_file", frozen_hash[0])
        copied = journal.import_compatible(old, [*taxonomy_queries(), *plan_queries(fields, study, as_of)])
    return {"taxonomy_reused": taxonomy["version"], "queries_copied": len(copied),
            "as_of": as_of.isoformat(), "origin": str(previous)}


def audited_rows(journal, fields, taxonomy, study, as_of):
    yearly, _, _, notes = aggregate_rows(journal, fields, taxonomy, study, as_of)
    journal.update_reconciliation(notes)
    return yearly, notes


def acquire_phase(args, root, journal, taxonomy, fields, study, config, as_of, queries, client):
    action = args.command
    selected = None
    if action == "sample":
        if study.individual_design != "api_sample":
            raise ValueError("sample requires field_study.individual_design: api_sample")
        yearly, _ = audited_rows(journal, fields, taxonomy, study, as_of)
        cells = list(sample_plan(yearly, fields, study, config.seed))
        ready = [cell for cell in cells if cell["state"] == "ready"]
        if not ready:
            raise ValueError("No sample cells are ready. Run counts and consult the sample cap in plan.")
        with closing(ApiSamples(root / "api-samples.sqlite")) as store:
            store.fetch(client, ready, study)
            progress = store.progress(cells)
        if any(row["state"] != "completed" or (row.get("planned") and not row.get("valid"))
               for row in progress):
            return "incomplete"
        return "completed_with_qualifications"
    if action == "counts":
        selected = {q.id for q in queries if q.id.endswith("/annual/bibliographic_proxy")}
    if action == "recover":
        audited_rows(journal, fields, taxonomy, study, as_of)
        active = journal.get_setting("pending_recovery")
        if active:
            raise ValueError("Resume the pending selective recovery before starting another")
        target = set(args.query) or {
            q["id"] for q in journal.status() if q["kind"] == "group" and
            (q["reconciliation"] == "inconsistent" or q["failure"])
        }
        if not target:
            raise ValueError("No aggregate query selected for recovery")
        selected = journal.reset_queries(target, pending=True)
    elif action == "resume" and journal.get_setting("pending_recovery"):
        selected = set(json.loads(journal.get_setting("pending_recovery")))
    for query in queries:
        if selected is None or query.id in selected:
            journal.fetch(client, query)
    _, notes = audited_rows(journal, fields, taxonomy, study, as_of)
    if journal.get_setting("pending_recovery") and (action == "recover" or action == "resume"):
        with journal.db:
            journal.db.execute("DELETE FROM identity WHERE name='pending_recovery'")
    if selected is not None:
        notes = [n for n in notes if {n["query"], *n["related_queries"]} & selected]
    return completion_state(notes)


def comparison(yearly, draw, study):
    records = {(x["field"], x["year"]): x for x in draw}
    results = []
    for row in yearly:
        cell = records.get((row["field"], row["year"]), {})
        aggregate = row.get("bibliographic_proxy")
        local = cell.get("local_frame")
        origin = cell.get("local_source_count_last")
        local_delta = local - aggregate if local is not None and aggregate is not None else None
        source_delta = origin - aggregate if origin is not None and aggregate is not None else None
        validation_delta = (cell["received"] - local
                            if local is not None and cell.get("received") is not None else None)
        if not cell:
            interpretation = "individual_unavailable"
        elif cell.get("source") == "openalex_api_sample_descriptive":
            interpretation = "remote_sample_unknown_inclusion"
        elif aggregate is None:
            interpretation = "aggregate_unavailable"
        elif source_delta:
            interpretation = "provider_population_or_calendar_filter_difference_unresolved"
        elif local_delta and validation_delta and -local_delta == validation_delta:
            interpretation = "partly_explained_by_local_validation_or_deduplication"
        elif local_delta:
            interpretation = "unexplained_frame_difference"
        else:
            interpretation = "counts_match_population_identity_unverified"
        results.append({"field": row["field"], "year": row["year"], "openalex_total": aggregate,
             "local_frame": local, "received": cell.get("received"), "valid": cell.get("valid"),
             "planned": cell.get("planned", cell.get("drawn")), "analyzed": cell.get("drawn", cell.get("valid")),
             "aggregate_retrieved_from": row.get("aggregate_population_retrieved_from"),
             "aggregate_retrieved_through": row.get("aggregate_population_retrieved_through"),
             "duplicates": cell.get("duplicates"), "invalid": cell.get("invalid"),
             "local_provider_total": origin, "local_minus_openalex": local_delta,
             "relative_frame_difference": local_delta / aggregate if local_delta is not None and aggregate else None,
             "local_provider_minus_openalex": source_delta, "removed_locally": validation_delta,
             "retrieved_from": cell.get("retrieved_from"), "retrieved_through": cell.get("retrieved_through"),
             "document_types": "|".join(study.types), "require_references": study.require_references,
             "join_allowed_for_inference": False, "interpretation": interpretation,
             "inclusion_probability": cell.get("inclusion_probability"), "source": cell.get("source")})
    return results


def extract_individual(root, store, draw, taxonomy, study, as_of):
    temporary = root / "frame_draw.jsonl.gz.partial"
    with (temporary.open("wb") as raw,
          gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed,
          io.TextIOWrapper(compressed, encoding="utf-8", newline="\n") as stream):
        def write_draw(row):
            stream.write(json.dumps(row, sort_keys=True) + "\n")
        data = summarize_publications(store, draw, taxonomy, study, as_of, write_draw)
    membership = root / "frame_draw.jsonl.gz"
    temporary.replace(membership)
    return data, membership


def export_results(root, journal, taxonomy, fields, study, config, as_of, local):
    tables = root / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    current = root / "results.manifest.json"
    yearly, distributions, global_years, notes = aggregate_rows(
        journal, fields, taxonomy, study, as_of
    )
    temporal = temporal_rows(yearly, fields, config.temporal, study, as_of)
    dataset, draw, local_hash, artifacts = {}, [], None, {}
    manifest = RunManifest("field_characterization_results", config=effective_config(config, study))
    manifest.params.update(as_of=as_of.isoformat(),
                           started=journal.get_setting("created"))
    aggregate_state = completion_state(notes)
    journal.update_reconciliation(notes)
    api_path = root / "api-samples.sqlite"
    cells = []
    if study.individual_design == "api_sample":
        if local is not None:
            raise ValueError("Choose sample or census and reuse the run to use a local bibliography")
        cells = list(sample_plan(yearly, fields, study, config.seed))
        if api_path.is_file():
            with closing(ApiSamples(api_path, read_only=True)) as store:
                draw = store.draw(cells)
                dataset, membership = extract_individual(root, store, draw, taxonomy, study, as_of)
                artifacts[membership.name] = membership
                artifacts[api_path.name] = api_path
        coverage = sample_progress(root, cells)
        for cell in coverage:
            if cell["state"] != "completed" or (cell.get("planned") and not cell.get("valid")):
                notes.append(diagnostic("individual", "sample_cell_incomplete",
                                        f"{cell['field']}/{cell['year']}: {cell['state']}"))
            elif cell.get("deficit") or cell.get("provider_count_changed_within_sample"):
                notes.append(diagnostic("individual", "sample_loss_or_population_change",
                                        f"{cell['field']}/{cell['year']}", severity="warning"))
        notes.append(diagnostic("individual", "remote_inclusion_unknown", severity="warning"))
    elif study.individual_design != "none" and local is not None:
        with closing(Bibliography(local)) as store:
            store.db.execute("BEGIN")
            draw = bibliography_draw(store, fields, study, config.seed)
            dataset, membership = extract_individual(root, store, draw, taxonomy, study, as_of)
            local_hash = stable_sha256([
                store.corpus_sha256(int(field), start=study.year_min, end=study.year_max)
                for field in fields
            ])
            artifacts[membership.name] = membership
    elif study.individual_design != "none":
        notes.append(diagnostic("individual", "individual_records_unavailable",
                                "Requires a compatible reconciled local frame"))
    # A valid separate local frame is informational even when counts are identical.
    populations = comparison(yearly, sample_progress(root, cells) if cells else draw, study)
    if any(row["local_minus_openalex"] for row in populations):
        notes.append(diagnostic("individual", "local_frame_size_differs", severity="warning"))
    dataset["population_comparison"] = populations
    if cells:
        dataset["api_sample_progress"] = sample_progress(root, cells)
    dataset["sample_design"] = draw
    summary, breadth, disruption = summaries(
        yearly, temporal, distributions, dataset, fields, taxonomy, study, as_of
    )
    dataset.update(field_summary=summary, field_year_statistics=yearly,
                   field_temporal_coverage=temporal, field_disruption_eligibility=disruption,
                   field_distributions=distributions, global_classification=global_years,
                   subfield_diversity=breadth, query_audit=journal.status(),
                   indicator_coverage=notes)
    for level, rows in taxonomy["tables"].items():
        dataset[f"taxonomy_{level}"] = list(rows.values())
    if taxonomy["issues"]:
        dataset["taxonomy_issues"] = taxonomy["issues"]
    current.unlink(missing_ok=True)
    for name, rows in dataset.items():
        paths = write_table(tables, name, rows, study.formats)
        artifacts.update({f"tables/{key}": value for key, value in paths.items()})
    artifacts["taxonomy.json"] = root / "taxonomy.json"
    artifacts["queries.sqlite"] = root / "queries.sqlite"
    manifest.identifiers = {"taxonomy": taxonomy["version"], "local_bibliography": local_hash,
                            "study_run": root.name, "remote_sample_sha256": file_sha256(api_path) if api_path.name in artifacts else None}
    manifest.stats = {"fields": len(fields), "diagnostics": len(notes),
                      "individual_drawn": sum(r["drawn"] for r in draw),
                      "aggregate_status": aggregate_state,
                      "reconciliation_attempts": journal.history(),
                      "reused_from": journal.get_setting("reused_from"),
                      "individual_design": study.individual_design,
                      "indicator_limitations": [
                          "Titles, validated text, location details, topics and score distributions require individual metadata",
                          "Disruption estimates here are maturity and reference proxies only",
                          "Downloaded or verified PDFs and text-use permission are unobserved",
                          "HT/Taylor-FPC inference refers to the local frame with valid responses",
                          "Remote samples have unidentified inclusion probabilities",
                          "Quantile and matrix interval estimates are unavailable",
                      ],
                      "api_executions": journal.usage(),
                      "retrieval_window": {"from": taxonomy["retrieved_from"], "through": max(
                          (q["finished"] or q["started"] or taxonomy["retrieved_through"])
                          for q in journal.status()
                      )}}
    manifest.status = completion_state(notes)
    manifest.hash_artifacts(artifacts)
    manifest.params["finished"] = utc_now()
    manifest.write(current)
    return manifest.status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "validate", "taxonomy", "reuse", "plan", "counts", "acquire", "status", "resume",
        "inconsistencies", "recover", "sample", "process", "figures", "verify",
    ))
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--previous-taxonomy", type=Path)
    parser.add_argument("--bibliography", type=Path)
    parser.add_argument("--from-run", type=Path, help="Import compatible pages and taxonomy without API calls")
    parser.add_argument("--query", action="append", default=[], help="Select aggregate query IDs for recovery")
    parser.add_argument("--write-acquisition-config", type=Path,
                        help="Export an exhaustive local-frame config without starting acquisition")
    parser.add_argument("--quote", action="store_true", help="Read live quota (free endpoint) for plan")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, env={})
        study = options(cfg)
        effective = effective_config(cfg, study)
    except (ValueError, TypeError, OSError, OpenAlexError) as exc:
        parser.error(str(exc))
    if args.command == "validate":
        print(json.dumps(effective, indent=2))
        return 0
    if args.run is None:
        parser.error("--run is required; pick a separate directory for each fresh characterization")
    root = args.run.resolve()
    db = root / "queries.sqlite"
    taxonomy_path = root / "taxonomy.json"
    if args.command in {"taxonomy", "reuse"}:
        root.mkdir(parents=True, exist_ok=True)
    elif not db.is_file():
        parser.error("The run does not exist; use taxonomy to initialize it")
    if args.command == "verify":
        try:
            verified = verify(root, root / "results.manifest.json")
            images = root / "figures.manifest.json"
            if images.exists():
                verify(root, images)
            print(json.dumps({"verified": len(verified["artifact_hashes"]),
                              "result_status": verified["status"]}))
            return 0
        except (OSError, KeyError, ValueError) as exc:
            parser.error(str(exc))
    if args.command == "figures":
        try:
            verified = verify(root, root / "results.manifest.json")
            result_file = root / "results.manifest.json"
            image_manifest = RunManifest("field_characterization_figures",
                                         config={"source": file_sha256(result_file)})
            artifacts = make_figures(
                root / "tables", root / "figures", set(verified["artifact_hashes"])
            )
            if not artifacts:
                raise ValueError("No available indicators to plot")
            image_manifest.hash_artifacts({"results.manifest.json": result_file, **artifacts})
            image_manifest.status = verified["status"]
            image_manifest.write(root / "figures.manifest.json")
            print(json.dumps({"figures": len(artifacts) // 2, "source": stable_sha256(verified)}))
            return 0
        except (OSError, KeyError, ValueError) as exc:
            parser.error(str(exc))
    try:
        with corpus_lock(db), closing(QueryJournal(db, stable_sha256(sanitized(effective)))) as journal:
            if args.command == "reuse":
                if args.from_run is None or args.from_run.resolve() == root:
                    raise ValueError("reuse requires --from-run pointing to a different completed taxonomy")
                result = reuse_run(args.from_run.resolve(), root, journal, study)
                print(json.dumps(result, indent=2))
                return 0
            default_as_of = study.as_of or datetime.now(timezone.utc).date().isoformat()
            as_of = date.fromisoformat(journal.get_setting("as_of") or default_as_of)
            journal.set_setting("as_of", as_of.isoformat())
            journal.set_setting("created", journal.get_setting("created") or utc_now())
            if args.command in {"status", "inconsistencies"}:
                notes, samples = [], []
                if taxonomy_path.is_file():
                    taxonomy = freeze_taxonomy(journal, taxonomy_path)
                    fields = select_fields(taxonomy, study)
                    yearly, _, _, notes = aggregate_rows(journal, fields, taxonomy, study, as_of)
                    journal.update_reconciliation(notes)
                    if study.individual_design == "api_sample":
                        samples = sample_progress(root, list(sample_plan(yearly, fields, study, cfg.seed)))
                status = journal.status()
                if args.command == "inconsistencies":
                    status = [r for r in status if r["reconciliation"] == "inconsistent" or r["failure"]]
                    notes = [n for n in notes if n["issue"] != "query_pending"]
                print(json.dumps({"as_of": as_of.isoformat(), "queries": status,
                                  "pending": [x["id"] for x in status if not x["complete"]],
                                  "diagnostics": notes, "individual": samples,
                                  "recoveries": journal.history(), "api_executions": journal.usage()},
                                 indent=2))
                return 0
            if args.command == "process":
                taxonomy = freeze_taxonomy(journal, taxonomy_path)
                fields = select_fields(taxonomy, study)
                local = args.bibliography.resolve() if args.bibliography else None
                if local is not None and not local.is_file():
                    raise ValueError("Supplied bibliography does not exist")
                status = export_results(root, journal, taxonomy, fields, study, cfg, as_of, local)
                print(json.dumps({"status": status, "manifest": str(root / "results.manifest.json")}))
                return 0 if status.startswith("completed") else 2
            if args.command == "plan":
                taxonomy = freeze_taxonomy(journal, taxonomy_path)
                fields = select_fields(taxonomy, study)
                quota = None
                if args.quote:
                    with OpenAlexClient.from_config(load_config(args.config).openalex) as client:
                        quota = client.budget_snapshot()
                plan = utilization_plan(journal, fields, study, as_of, quota, taxonomy, seed=cfg.seed,
                                        attempts=cfg.openalex.max_retries,
                                        sample_progress=sample_progress(root) if study.individual_design ==
                                        "api_sample" and (root / "api-samples.sqlite").is_file() else ())
                if args.write_acquisition_config:
                    write_acquisition_config(args.write_acquisition_config, root / "bibliography.sqlite",
                                             fields, study, cfg)
                print(json.dumps(plan, indent=2))
                return 0
            cfg = load_config(args.config)
            configure_logging()
            manifest = RunManifest("field_characterization_acquisition", config=effective)
            manifest.params.update(action=args.command, as_of=as_of.isoformat())
            api = replace(cfg.openalex, cache_enabled=False)
            with OpenAlexClient.from_config(api) as client:
                try:
                    taxonomy = freeze_taxonomy(
                        journal, taxonomy_path, client if args.command == "taxonomy" else None,
                        args.previous_taxonomy,
                    )
                    fields = select_fields(taxonomy, study)
                    manifest.identifiers["taxonomy"] = taxonomy["version"]
                    queries = list(plan_queries(fields, study, as_of))
                    journal.register(queries)
                    if args.command != "taxonomy":
                        manifest.status = acquire_phase(args, root, journal, taxonomy, fields, study, cfg,
                                                        as_of, queries, client)
                except (BudgetStop, OpenAlexTemporaryError, KeyboardInterrupt) as exc:
                    manifest.status = "interrupted"
                    manifest.errors.append(redact(str(exc)) or "Interrupted")
                except (ValueError, OpenAlexError, OSError) as exc:
                    manifest.status = "failed"
                    manifest.errors.append(redact(str(exc)))
                finally:
                    journal.account(client.stats.as_dict(), manifest.status)
            manifest.stats = {"queries": journal.status(), "api": journal.usage(),
                              "recovery_history": journal.history(),
                              "individual": sample_progress(root) if (root / "api-samples.sqlite").is_file() else [],
                              "taxonomy_fields": taxonomy.get("fields_observed") if
                              "taxonomy" in manifest.identifiers else None}
            manifest.hash_artifacts({"taxonomy.json": taxonomy_path, "queries.sqlite": db,
                                     "api-samples.sqlite": root / "api-samples.sqlite"})
            path = root / f"acquisition-{manifest.run_id}.manifest.json"
            manifest.write(path)
            print(json.dumps({"status": manifest.status, "manifest": str(path),
                              "errors": manifest.errors}))
            return 0 if manifest.status.startswith("completed") else 2
    except (ValueError, OSError, sqlite3.Error, OpenAlexError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
