"""Plan and operate a definitive bibliography tied to a verified frozen decision."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import asdict, replace
from pathlib import Path

from slpe.collection.acquire import corpus_lock
from slpe.collection.definitive import (
    GB,
    approval_record,
    free_space,
    load_contract,
    plan_acquisition,
    quote_terms,
    utc,
    write_json,
)
from slpe.collection.definitive_output import (
    consolidate,
    export_records,
    verify_artifacts,
    verify_store,
)
from slpe.collection.definitive_store import (
    DefinitiveBibliography,
    Reporter,
    guard_disk,
    inspect_candidates,
    status,
)
from slpe.config import load_config
from slpe.logging_utils import redact
from slpe.manifest import RunManifest, file_sha256
from slpe.openalex.budget import OFFICIAL_API, BudgetStop
from slpe.openalex.client import OpenAlexClient, OpenAlexError, OpenAlexTemporaryError


def emit(value, *, line=False):
    print(json.dumps(value, ensure_ascii=True, indent=None if line else 2), flush=True)


def api_settings(path, contract, *, environment):
    config = load_config(path, env=environment)
    if config.openalex.base_url != OFFICIAL_API or not 1 <= config.openalex.max_retries <= 10:
        raise ValueError("Use the official OpenAlex API and between 1 and 10 attempts")
    return replace(
        config.openalex,
        cache_enabled=False,
        budget_policy=asdict(contract.budget),
        min_interval_seconds=max(0.1, config.openalex.min_interval_seconds),
    )


def live_config(path, contract):
    config = api_settings(path, contract, environment=dict(os.environ))
    if not config.api_key:
        raise ValueError(
            "Set OPENALEX_API_KEY in this PowerShell process; this command does not read .env"
        )
    return config


def budget_quote(path, contract):
    with OpenAlexClient.from_config(live_config(path, contract)) as client:
        quote = client.budget_snapshot()
        quote_terms(quote, contract.budget)
    return quote


def parse_scope(args, contract):
    selected = set()
    for value in args.stratum:
        field, year = map(int, value.split(":"))
        selected.add((field, year))
    for field in args.field:
        selected.update(
            (field, y) for y in range(contract.plan.year_min, contract.plan.year_max + 1)
        )
    if not selected <= set(contract.plan.strata()):
        raise ValueError("Operational selection contains strata outside the approved scope")
    if args.order:
        if len(args.order) != len(set(args.order)) or set(args.order) != set(contract.plan.fields):
            raise ValueError("Processing order must contain each approved domain once")
        contract = replace(contract, plan=replace(contract.plan, fields=tuple(args.order)))
    return selected, contract


def execute(args, contract, reference, selected):
    if not contract.authorized:
        raise ValueError(
            "Collection is blocked pending separate, real user and advisor approval references"
        )
    path = contract.database
    if args.command != "run" and not path.is_file():
        raise ValueError("Use run to initialize the definitive bibliography")
    if args.command == "extend" and not contract.extensions:
        raise ValueError("An explicitly approved versioned extension is required")
    if args.command == "run" and contract.extensions:
        raise ValueError("Initialize the focal scope first; use extend for an approved extension")
    config = live_config(args.config, contract)
    guard_disk(path, contract.operations["min_free_gb"] * GB)
    path.parent.mkdir(parents=True, exist_ok=True)
    effective = {
        "scientific_scope": contract.scope,
        "approval": contract.approval,
        "extensions": contract.extensions,
        "effective_acquisition": asdict(contract.plan),
        "policy": asdict(contract.budget),
        "operations": contract.operations,
        "projection": contract.plan.projection.split(","),
        "command": args.command,
        "selected_strata": sorted(selected),
        "source_is_mutable": True,
    }
    manifest = RunManifest(
        "definitive_bibliographic_acquisition",
        config=effective,
        identifiers={
            "acquisition_identity": contract.acquisition_identity,
            "selection_approval_sha256": contract.scope["selection_approval_sha256"],
            "approval_evidence_sha256": file_sha256(contract.paths["approval_evidence"]),
            "taxonomy": contract.scope["taxonomy_version"],
        },
    )
    record = path.parent / "runs" / f"{manifest.run_id}.manifest.json"
    source = contract.paths["characterization"] / "api-samples.sqlite"
    try:
        with corpus_lock(path):
            if path.is_file():
                with closing(DefinitiveBibliography(path)) as existing:
                    row = existing.db.execute(
                        "SELECT value FROM settings WHERE key='definitive_identity'"
                    ).fetchone()
                    if row is None or row[0] != contract.acquisition_identity:
                        raise ValueError("Existing database belongs to a different acquisition")
            return execute_with_lock(
                args, contract, reference, selected, manifest, record, source, config
            )
    except (KeyboardInterrupt, OpenAlexError, sqlite3.Error, OSError, ValueError) as exc:
        manifest.status = (
            "interrupted" if isinstance(exc, (KeyboardInterrupt, OSError)) else "incomplete"
        )
        manifest.errors.append(redact(str(exc) or "Interrupted by operator"))
    return finish_manifest(manifest, record)


def execute_with_lock(args, contract, reference, selected, manifest, record, source, config):
    path = contract.database
    with closing(
        DefinitiveBibliography(path, contract.plan, extend=args.command == "extend")
    ) as store:
        store.bind(contract)
        store.start_run(manifest.run_id, manifest.run_utc, record)
        try:
            expected_sample = contract.characterization_manifest["identifiers"][
                "remote_sample_sha256"
            ]
            manifest.stats["reuse_import"] = store.import_candidates(
                source, contract.plan, expected_sample
            )
            with OpenAlexClient.from_config(config) as client:
                client.on_reservation = lambda endpoint, cost: store.reserve_request(
                    manifest.run_id, endpoint, cost
                )
                try:
                    quote = client.budget_snapshot()
                    _, _, balance = quote_terms(quote, contract.budget)
                    manifest.stats["initial_live_quote"] = quote
                    if balance <= 0:
                        raise BudgetStop("OpenAlex daily allowance is exhausted")
                    scope = (
                        store.recover(selected, contract.plan)
                        if args.command == "recover"
                        else selected
                    )
                    reporter = Reporter(
                        store,
                        client,
                        manifest.run_id,
                        contract,
                        reference,
                        lambda snapshot: emit({"progress": snapshot}, line=True),
                    )
                    store.collect(
                        contract.plan,
                        client,
                        selected=scope or None,
                        before_page=reporter.before_page,
                        after_page=reporter.after_page,
                    )
                finally:
                    manifest.stats["api"] = client.stats.as_dict()
                    manifest.stats["last_live_quote"] = client.last_budget_snapshot
            snapshot = status(store, contract, reference)
            manifest.status = "completed" if snapshot["complete"] else "incomplete"
        except (KeyboardInterrupt, OpenAlexError, sqlite3.Error, OSError, ValueError) as exc:
            manifest.status = (
                "interrupted"
                if isinstance(exc, (KeyboardInterrupt, BudgetStop, OpenAlexTemporaryError, OSError))
                else "incomplete"
            )
            manifest.errors.append(redact(str(exc) or "Interrupted by operator"))
        store.finish_run(
            manifest.run_id,
            manifest.status,
            manifest.errors[-1] if manifest.errors else None,
            manifest.stats.get("api"),
        )
        manifest.stats["collection"] = status(store, contract, reference)
        # Layout and projections are needed for auditing incomplete runs too. Data hashes are issued offline.
        manifest.stats["reference_artifact"] = file_sha256(path.parent / "acquisition-plan.json")
    return finish_manifest(manifest, record)


def finish_manifest(manifest, record):
    manifest.write(record)
    emit(
        {
            "status": manifest.status,
            "manifest": str(record),
            "errors": manifest.errors,
            "states": manifest.stats.get("collection", {}).get("states", {}),
        }
    )
    return 0 if manifest.status == "completed" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "validate",
            "record-approval",
            "budget",
            "plan",
            "disk",
            "run",
            "resume",
            "recover",
            "extend",
            "status",
            "verify",
            "consolidate",
            "export",
        ),
    )
    parser.add_argument("--config", type=Path, default=Path("config/acquisition-definitive.yaml"))
    parser.add_argument("--user-reference")
    parser.add_argument("--advisor-reference")
    parser.add_argument("--live-budget", action="store_true")
    parser.add_argument("--field", type=int, action="append", default=[])
    parser.add_argument("--stratum", action="append", default=[])
    parser.add_argument("--order", type=int, nargs="+")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--semantic", action="store_true")
    parser.add_argument("--with-references", action="store_true")
    parser.add_argument("--with-potential-pdf", action="store_true")
    args = parser.parse_args(argv)
    try:
        contract = load_contract(args.config, deep=args.command != "status")
        selected, contract = parse_scope(args, contract)
        policy = api_settings(args.config, contract, environment={})
        if args.command == "record-approval":
            approval_record(contract, args.user_reference, args.advisor_reference)
            emit({"recorded_provenance": str(contract.paths["approval_evidence"])})
            return 0
        if args.command == "validate":
            emit(
                {
                    "scope": contract.scope,
                    "effective_plan": asdict(contract.plan),
                    "ready_for_execution": contract.authorized,
                    "approval_references": contract.approval,
                    "extension": contract.extensions,
                }
            )
            return 0
        if args.command == "budget":
            emit(
                {
                    "observed_utc": utc(),
                    "provider": budget_quote(args.config, contract),
                    "policy": asdict(contract.budget),
                }
            )
            return 0
        if args.live_budget and args.command != "plan":
            raise ValueError("--live-budget is an option of plan")
        quote = budget_quote(args.config, contract) if args.live_budget else None
        reference = plan_acquisition(contract, policy.max_retries, quote)
        out = contract.paths["output"]
        if args.command == "plan":
            reference["sample_reuse_assessment"] = inspect_candidates(
                contract.paths["characterization"] / "api-samples.sqlite", contract.plan
            )
            write_json(out / "acquisition-plan.json", reference)
            emit(
                {
                    "plan": str(out / "acquisition-plan.json"),
                    "approval_state": reference["approval_state"],
                    "reference_strata": reference["reference_strata_known"],
                    "historical_population": reference["historical_population_known_sum"],
                    "request_scenarios": reference["request_scenarios_known_strata"],
                    "storage": reference["conditional_storage"],
                    "reuse": reference["sample_reuse_assessment"],
                }
            )
            return 0
        if args.command == "disk":
            emit(
                {
                    **free_space(out, contract.operations["min_free_gb"] * GB),
                    "storage": reference["conditional_storage"],
                }
            )
            return 0
        if args.command in {"run", "resume", "recover", "extend"}:
            return execute(args, contract, reference, selected)
        if not contract.database.is_file():
            if args.command == "status":
                emit(
                    {
                        "status": "not_started",
                        "approval_state": reference["approval_state"],
                        "strata": reference["strata"],
                        "observed": None,
                    }
                )
                return 0
            raise ValueError("No definitive bibliography is initialized")
        lock = (
            corpus_lock(contract.database)
            if args.command in {"verify", "consolidate"}
            else nullcontext()
        )
        with lock, closing(DefinitiveBibliography(contract.database)) as store:
            snapshot = status(store, contract, reference)
            if args.command == "status":
                emit(snapshot)
                return 0
            if args.command == "export":
                if args.output is None:
                    raise ValueError("Provide --output FILE.jsonl or FILE.jsonl.gz")
                details = export_records(
                    store,
                    contract,
                    args.output,
                    fields=args.field or list(contract.plan.fields),
                    start=args.start if args.start is not None else contract.plan.year_min,
                    end=args.end if args.end is not None else contract.plan.year_max,
                    semantic=args.semantic,
                    references=args.with_references,
                    pdf=args.with_potential_pdf,
                )
                write_json(
                    args.output.with_name(args.output.name + ".manifest.json"),
                    {
                        **details,
                        "selection_scope_sha256": contract.acquisition_identity,
                        "corpus_complete_at_export": snapshot["complete"],
                    },
                    exclusive=True,
                )
                emit(details)
                return 0
            diagnostics = verify_store(store)
            checksum = store.corpus_sha256()
            if args.command == "consolidate":
                manifest = consolidate(out, contract, snapshot, reference, diagnostics, checksum)
                emit({"manifest": str(out / "corpus.manifest.json"), "status": manifest.status})
            else:
                artifacts_state = verify_artifacts(out, contract, checksum, snapshot)
                emit(
                    {
                        "verification": diagnostics,
                        "complete": snapshot["complete"],
                        "corpus_sha256": checksum,
                        "consolidated_artifacts": artifacts_state,
                    }
                )
                return 2 if artifacts_state == "stale_database" else 0
            return 0
    except (KeyError, ValueError, TypeError, sqlite3.Error, OSError, OpenAlexError) as exc:
        parser.exit(2, "Definitive acquisition: " + redact(str(exc)) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
