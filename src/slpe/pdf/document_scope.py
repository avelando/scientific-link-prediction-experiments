"""Configuration and reconciliation gate for the Task 4 bibliography."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import yaml

from slpe.collection.definitive import GB, free_space, load_contract
from slpe.collection.definitive_store import DefinitiveBibliography
from slpe.manifest import stable_sha256
from slpe.pdf.document_ocr import ocr_status
from slpe.pdf.document_policy import SourcePolicy
from slpe.pdf.document_transfer import StorageStop

PATHS = (
    "bibliography_config",
    "source_policy",
    "database",
    "pdf_root",
    "text_root",
    "temporary",
    "output",
)
VERSIONS = {"publishedVersion", "acceptedVersion", "submittedVersion", "unknown"}


@dataclass(frozen=True)
class Configuration:
    paths: dict
    options: dict
    policy: SourcePolicy

    @property
    def processing_digest(self):
        return stable_sha256(
            {
                k: self.options.get(k)
                for k in (
                    "ocr",
                    "max_pages",
                    "min_text_chars",
                    "max_text_chars",
                    "title_similarity",
                    "license_policy",
                    "ocr_languages",
                    "ocr_tessdata",
                    "ocr_engine_version",
                )
            }
        )

    def layout(self):
        return {k: self.paths[k] for k in ("pdf_root", "text_root", "temporary")}


def load_document_config(config):
    raw = yaml.safe_load(config.read_text(encoding="utf-8"))["documents"]
    paths = {k: (config.resolve().parent / raw[k]).resolve() for k in PATHS}
    options = {k: v for k, v in raw.items() if k not in PATHS}
    for key in (
        "max_queue",
        "inventory_batch_size",
        "max_attempts",
        "max_pages",
        "max_text_chars",
        "min_text_chars",
    ):
        if type(options[key]) is not int or options[key] < 1:
            raise ValueError(f"{key} requires a positive integer")
    for key in (
        "min_free_gb",
        "max_temporary_mb",
        "max_file_mb",
        "report_seconds",
        "global_interval_seconds",
    ):
        if not isinstance(options[key], (int, float)) or not 0 < options[key] < 1e6:
            raise ValueError(f"{key} requires a positive bounded value")
    limit = options.get("max_storage_gb")
    if limit is not None and (type(limit) not in {int, float} or not 0 < limit < 1e6):
        raise ValueError("max_storage_gb must be null or a positive number")
    options["max_storage_gb"] = limit
    if (
        options["max_file_mb"] > options["max_temporary_mb"]
        or options["max_pages"] > 2000
        or not 0.75 <= options["title_similarity"] <= 1
        or set(options["version_order"]) != VERSIONS
        or len(options["version_order"]) != len(VERSIONS)
        or options["retention"] not in {"keep", "processed_only", "keep_fields"}
        or not isinstance(options["user_agent"], str)
        or not options["user_agent"].isascii()
        or not options["user_agent"].strip()
        or any(ord(c) < 32 for c in options["user_agent"])
        or type(options["ocr"]) is not bool
        or type(options["supplemental_cap"]) is not int
        or not 0 <= options["supplemental_cap"] <= 10000
    ):
        raise ValueError("Invalid identity, rendition, retention, storage or client settings")
    if options["mode"] not in {"exhaustive", "target"}:
        raise ValueError("Unknown mode")
    if options["mode"] == "target":
        target = options.get("target") or {}
        if (
            target.get("scope") not in {"field", "year", "field_year"}
            or type(target.get("count")) is not int
            or target["count"] < 1
            or type(target.get("requires_text")) is not bool
        ):
            raise ValueError("Target mode requires scope, positive count and requires_text")
    roots = [paths[k] for k in ("pdf_root", "text_root", "temporary")]
    if any(a.is_relative_to(b) for a in roots for b in roots if a is not b):
        raise ValueError("PDF, text and temporary storage roots must be disjoint")
    if paths["database"] in {paths["bibliography_config"], paths["source_policy"]}:
        raise ValueError("Document database must be independent")
    policy = options.get("license_policy") or {}
    if (
        not isinstance(policy, dict)
        or set(policy) - {"noncommercial_research", "private_adaptation"}
        or any(type(value) is not bool for value in policy.values())
    ):
        raise ValueError("Invalid licence policy")
    if options["ocr"]:
        probe = ocr_status(options)
        if not probe["ready"]:
            raise ValueError("OCR preflight: " + probe["diagnostic"])
        options.update(ocr_tessdata=probe["tessdata"], ocr_engine_version=probe["version"])
    return Configuration(paths, options, SourcePolicy.load(paths["source_policy"], policy))


def validate_paths(config, contract):
    protected = {contract.paths["selection"], contract.paths["characterization"]}
    if config.paths["database"] == contract.database:
        raise ValueError("The bibliographic database is read-only in the document pipeline")
    for item in ("database", "pdf_root", "text_root", "temporary", "output"):
        candidate = config.paths[item]
        if any(candidate.is_relative_to(x) or x.is_relative_to(candidate) for x in protected):
            raise ValueError("Document output must be separate from the frozen evidence")
        if candidate == contract.database or contract.database.is_relative_to(candidate):
            raise ValueError("Document output overlaps the bibliographic database")


def bibliography_contract(config, *, deep):
    contract = load_contract(config.paths["bibliography_config"], deep=deep)
    validate_paths(config, contract)
    return contract


class BibliographicSource:
    def __init__(self, contract):
        if not contract.authorized or not contract.database.is_file():
            raise ValueError(
                "Reconciled definitive bibliography and verified approval references are required"
            )
        self.contract = contract
        with closing(DefinitiveBibliography(contract.database)) as source:
            values = dict(
                source.db.execute(
                    "SELECT key,value FROM settings WHERE key IN ('generation','definitive_identity')"
                )
            )
            if values.get("definitive_identity") != contract.acquisition_identity or not values.get(
                "generation"
            ):
                raise ValueError("Bibliographic checkpoint is outside the frozen scope")
            self.generation = values["generation"]

    def stratum_proofs(self):
        with closing(DefinitiveBibliography(self.contract.database)) as store:
            store.db.execute("BEGIN")
            generation = store.db.execute(
                "SELECT value FROM settings WHERE key='generation'"
            ).fetchone()[0]
            if generation != self.generation:
                raise ValueError("The bibliographic database generation changed")
            progress = store.progress(self.contract.plan)
        expected = set(self.contract.plan.strata())
        proofs = {}
        for row in progress["strata"]:
            key = row["field"], row["year"]
            if key in expected and row["reconciliation"] == "reconciled":
                proofs[key] = stable_sha256(
                    [
                        self.generation,
                        key,
                        row["accepted"],
                        row["received"],
                        row["pages"],
                        len(row["recoveries"]),
                        row["retrieved_through"],
                    ]
                )
        return proofs

    def rows(self, field, year, after="", size=100):
        with closing(DefinitiveBibliography(self.contract.database)) as store:
            for row in store.db.execute(
                "SELECT id,semantic,metadata FROM works WHERE field=? AND year=? AND id>? ORDER BY id LIMIT ?",
                (field, year, after, size),
            ):
                yield row["id"], row["semantic"], json.loads(row["metadata"])

    def current(self, field, year, proof):
        # Validate the stable, indexed checkpoint before each network operation.
        with closing(DefinitiveBibliography(self.contract.database)) as store:
            store.db.execute("BEGIN")
            value = store.db.execute(
                """
                SELECT s.status,s.accepted,s.received,s.pages,
                       (SELECT count(*) FROM recoveries r WHERE r.field=s.field AND r.year=s.year),
                       (SELECT max(retrieved_utc) FROM definitive_pages d WHERE d.field=s.field
                        AND d.year=s.year AND d.attempt=coalesce((SELECT max(r.attempt) FROM recoveries r
                          WHERE r.field=s.field AND r.year=s.year),0)),
                       (SELECT value FROM settings WHERE key='generation'),
                       (SELECT kind FROM stratum_faults f WHERE f.field=s.field AND f.year=s.year)
                FROM strata s WHERE s.field=? AND s.year=?
            """,
                (field, year),
            ).fetchone()
        if (
            value is None
            or value[0] != "exhausted"
            or value[7] is not None
            or value[6] != self.generation
        ):
            return False
        return stable_sha256([self.generation, (field, year), *tuple(value)[1:6]]) == proof


def storage_snapshot(config):
    return {
        k: checked_free_space(path, config.options["min_free_gb"] * GB)
        for k, path in {**config.layout(), "database": config.paths["database"].parent}.items()
    }


def checked_free_space(path, reserve):
    if path.anchor and not Path(path.anchor).exists():
        raise StorageStop("storage_volume_unavailable")
    return free_space(path, reserve)


def ensure_space(config, present_bytes, temporary_bytes, *, incoming_object=0, destination=None):
    opt = config.options
    if temporary_bytes > opt["max_temporary_mb"] * 10**6:
        raise StorageStop("temporary_storage_limit")
    db_path = config.paths["database"]
    db_bytes = sum(
        file.stat().st_size
        for file in (db_path, db_path.with_name(db_path.name + "-wal"))
        if file.is_file()
    )
    if opt["max_storage_gb"] is not None and (
        present_bytes + db_bytes + temporary_bytes + incoming_object > opt["max_storage_gb"] * GB
    ):
        raise StorageStop("configured_storage_limit")
    paths = [config.paths["temporary"]]
    if destination is not None:
        paths.extend([destination, db_path.parent])
    for path in paths:
        if not checked_free_space(path, opt["min_free_gb"] * GB + incoming_object)[
            "reserve_available"
        ]:
            raise StorageStop("minimum_free_space_reserve")
