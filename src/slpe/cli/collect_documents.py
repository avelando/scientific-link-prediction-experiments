"""Incremental free full-text acquisition for the approved definitive bibliography."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path

import pymupdf

from slpe.collection.acquire import corpus_lock
from slpe.collection.definitive import write_json
from slpe.logging_utils import redact
from slpe.manifest import RunManifest
from slpe.openalex.client import OpenAlexError
from slpe.pdf.document_outputs import (
    conditional_plan,
    consolidation,
    export,
    retain,
    summary,
    verify,
)
from slpe.pdf.document_pipeline import extract_pending, operate, supplement
from slpe.pdf.document_scope import (
    BibliographicSource,
    bibliography_contract,
    ensure_space,
    load_document_config,
    storage_snapshot,
)
from slpe.pdf.document_store import Documents
from slpe.pdf.document_transfer import DocumentFailure, StorageStop, make_client


def print_json(value, *, streaming=False):
    print(json.dumps(value, ensure_ascii=True, indent=None if streaming else 2), flush=True)


def scope(args, contract):
    available = set(contract.plan.strata())
    if not set(args.field) <= set(contract.plan.fields):
        raise ValueError("Field is outside the frozen bibliography")
    if not set(args.year) <= set(range(contract.plan.year_min, contract.plan.year_max + 1)):
        raise ValueError("Year is outside the frozen bibliography")
    exact = {tuple(map(int, value.split(":"))) for value in args.stratum}
    if not exact <= available:
        raise ValueError("Stratum is outside the frozen bibliography")
    return {
        pair
        for pair in available
        if (not args.field or pair[0] in args.field)
        and (not args.year or pair[1] in args.year)
        and (not exact or pair in exact)
    }


def gate_source(config, name):
    if name and name not in config.policy.rules:
        raise ValueError("Name a source defined in the policy file")


def read_scope(store, proofs, pairs):
    mismatched = {
        (f, y)
        for f, y, digest, policy in store.db.execute(
            "SELECT DISTINCT field,year,proof,policy FROM documents WHERE active=1"
        )
        if proofs.get((f, y)) != digest or policy != store.config.policy.digest
    }
    return (pairs & proofs.keys()) - mismatched


def execute_network(store, source, pairs, args, provenance):
    configuration = {
        "options": store.config.options,
        "source_policy": store.config.policy.rules,
        "scope": provenance,
        "pymupdf": pymupdf.VersionBind,
        "command": args.command,
    }
    manifest = RunManifest(
        "definitive_document_acquisition",
        config=configuration,
        identifiers={
            "source": provenance,
            "policy_sha256": store.config.policy.digest,
            "processing_sha256": store.config.processing_digest,
            "reconciled_strata": {
                f"{f}:{y}": proof
                for (f, y), proof in source.stratum_proofs().items()
                if (f, y) in pairs
            },
        },
    )
    try:
        if args.command == "supplement":
            result = supplement(store, source, pairs, selected_work=args.work)
        else:
            with make_client(store.config.options["user_agent"]) as client:
                result = operate(
                    store,
                    source,
                    pairs,
                    client,
                    selected_source=args.source,
                    emit=lambda value: print_json({"progress": value}, streaming=True),
                )
        manifest.stats = result | summary(store, pairs)
        manifest.status = "completed_with_qualifications"
    except (
        KeyboardInterrupt,
        StorageStop,
        OSError,
        sqlite3.Error,
        DocumentFailure,
        OpenAlexError,
        ValueError,
    ) as exc:
        manifest.status = "interrupted"
        manifest.errors.append(redact(str(exc) or "interrupted_by_operator"))
    path = store.config.paths["output"] / "runs" / f"{manifest.run_id}.manifest.json"
    manifest.write(path)
    print_json(
        {
            "status": manifest.status,
            "manifest": str(path),
            "errors": manifest.errors,
            "operation": args.command,
        }
    )
    return 0 if not manifest.errors else 2


def main(argv=None):
    from slpe.pdf.document_ocr import ocr_status
    from slpe.pdf.document_source_audit import audit_sources

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "validate",
            "policies",
            "audit-sources",
            "ocr-status",
            "plan",
            "disk",
            "inventory",
            "run",
            "status",
            "resume",
            "recover",
            "supplement",
            "extract",
            "consolidate",
            "verify",
            "retain",
            "export",
        ),
    )
    parser.add_argument("--config", type=Path, default=Path("config/document_acquisition.yaml"))
    parser.add_argument("--field", type=int, action="append", default=[])
    parser.add_argument("--year", type=int, action="append", default=[])
    parser.add_argument("--stratum", action="append", default=[])
    parser.add_argument("--source")
    parser.add_argument("--work")
    parser.add_argument("--failure", action="append", choices=("retry", "failed"), default=[])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cutoff-year", type=int)
    parser.add_argument("--revalidate", action="store_true")
    parser.add_argument("--confirm-removal", action="store_true")
    args = parser.parse_args(argv)
    flag_scope = {
        "work": {"recover", "supplement"},
        "source": {"run", "resume", "recover", "extract", "export"},
        "failure": {"recover"},
        "output": {"export"},
        "cutoff_year": {"export"},
        "revalidate": {"verify"},
        "confirm_removal": {"retain"},
    }
    for option, commands in flag_scope.items():
        if getattr(args, option) and args.command not in commands:
            parser.error(f"--{option.replace('_', '-')} is incompatible with {args.command}")
    if args.cutoff_year is not None and not 1 <= args.cutoff_year <= 9999:
        parser.error("Cutoff year must be between 1 and 9999")
    try:
        config = load_document_config(args.config)
        if args.command == "ocr-status":
            print_json(ocr_status(config.options))
            return 0
        gate_source(config, args.source)
        contract = bibliography_contract(
            config, deep=args.command not in {"status", "disk", "policies"}
        )
        pairs = scope(args, contract)
        ready = contract.authorized and contract.database.is_file()
        source = BibliographicSource(contract) if ready else None
        proofs = source.stratum_proofs() if source else {}
        eligible = {k: value for k, value in proofs.items() if k in pairs}
        if args.command == "validate":
            print_json(
                {
                    "status": "ready_for_reconciled_strata"
                    if eligible
                    else "bibliographic_dependency_pending",
                    "references_recorded": contract.authorized,
                    "bibliographic_database_present": contract.database.is_file(),
                    "selected_strata": len(pairs),
                    "reconciled_strata": [list(k) for k in sorted(eligible)],
                    "policy_sha256": config.policy.digest,
                    "pymupdf": pymupdf.VersionBind,
                    "ocr_enabled": config.options["ocr"],
                    "retention": config.options["retention"],
                }
            )
            return 0
        if args.command == "policies":
            print_json({"sha256": config.policy.digest, "rules": config.policy.rules})
            return 0
        if args.command == "audit-sources":
            report = audit_sources(
                config,
                contract,
                config.paths["source_policy"].with_name("document_sources_v5.yaml"),
            )
            print_json(report)
            return 0
        if args.command == "disk":
            print_json(storage_snapshot(config))
            return 0
        if args.command == "plan":
            report = conditional_plan(config, contract, source, eligible)
            path = config.paths["output"] / "document_acquisition_plan.json"
            write_json(path, report)
            print_json(
                {
                    "plan": str(path),
                    "status": report["status"],
                    "scenarios": report["conditional_storage_examples"],
                }
            )
            return 0
        if args.command == "status" and not config.paths["database"].is_file():
            print_json(
                {
                    "status": "not_started",
                    "observed": None,
                    "bibliographic_reconciled_strata": len(eligible),
                }
            )
            return 0
        if source is None or not eligible:
            raise ValueError("No approved reconciled bibliographic stratum is available")
        if (
            args.stratum
            and pairs != eligible.keys()
            and args.command
            in {
                "run",
                "resume",
                "inventory",
                "supplement",
            }
        ):
            raise ValueError("An explicitly selected bibliographic stratum is not reconciled")
        readonly = args.command in {"status", "verify", "export"}
        path = config.paths["database"]
        if args.command not in {"inventory", "run"} and not path.is_file():
            raise ValueError("Initialize the document store with inventory")
        if not readonly:
            ensure_space(config, 0, 0, destination=path.parent)
            path.parent.mkdir(parents=True, exist_ok=True)
        lock = nullcontext() if args.command == "status" else corpus_lock(path)
        with lock, closing(Documents(config, read_only=readonly)) as store:
            provenance = store.bind(source, read_only=readonly)
            if readonly:
                store.db.execute("BEGIN")
                valid = read_scope(store, proofs, pairs)
            else:
                store.sync_strata(proofs)
                valid = set(eligible)
            if args.command == "inventory":
                print_json(
                    store.enqueue(
                        source,
                        eligible,
                        before_batch=lambda: ensure_space(
                            config, store.bytes_present(), 0, destination=path.parent
                        ),
                    )
                )
            elif args.command in {"run", "resume", "supplement"}:
                return execute_network(store, source, valid, args, provenance)
            elif args.command == "status":
                print_json(
                    summary(store, valid)
                    | {
                        "excluded_or_stale_strata": sorted(pairs - valid),
                        "full_scientific_strata": len(contract.plan.strata()),
                    }
                )
            elif args.command == "recover":
                print_json(
                    {
                        "locations_updated": store.recover(
                            valid,
                            source=args.source,
                            work=args.work,
                            failures=tuple(args.failure or ["retry", "failed"]),
                        )
                    }
                )
            elif args.command == "extract":
                print_json(
                    {
                        "processed_representations": extract_pending(
                            store, source, valid, selected_source=args.source
                        )
                    }
                )
            elif args.command == "consolidate":
                print_json({"status": consolidation(store, source, pairs)})
            elif args.command == "verify":
                result = verify(store, revalidate=args.revalidate)
                print_json(result | {"excluded_or_stale_strata": sorted(pairs - valid)})
                return 2 if result["errors"] or result["manifest"] == "stale" else 0
            elif args.command == "retain":
                print_json(
                    {"removed_pdf_files": retain(store, confirm=args.confirm_removal, pairs=valid)}
                )
            elif args.command == "export":
                if not args.output:
                    raise ValueError("Specify an export JSONL path with --output")
                result = export(
                    store, valid, args.output, selected_source=args.source, cutoff=args.cutoff_year
                )
                write_json(
                    args.output.with_name(args.output.name + ".manifest.json"),
                    result | provenance,
                    exclusive=True,
                )
                print_json(result)
        return 0
    except (
        ValueError,
        KeyError,
        TypeError,
        sqlite3.Error,
        OSError,
        DocumentFailure,
        StorageStop,
        OpenAlexError,
    ) as exc:
        parser.exit(2, "Document acquisition: " + redact(str(exc)) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
