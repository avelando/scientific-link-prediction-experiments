"""Operate one bounded document worker and policy-safe metadata supplementation."""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from slpe.collection.definitive import quote_terms
from slpe.config import load_config
from slpe.manifest import file_sha256, stable_sha256
from slpe.openalex.budget import money
from slpe.openalex.client import OpenAlexClient
from slpe.pdf.document_adapters import (
    CATALOGS,
    PMC,
    XML,
    arxiv_file,
    pmc_files,
    pmc_versions,
    verify_provider_digest,
)
from slpe.pdf.document_content import extract_representation, inspect_document
from slpe.pdf.document_policy import documented_candidates
from slpe.pdf.document_rights import license_terms
from slpe.pdf.document_scope import ensure_space
from slpe.pdf.document_store import filter_strata, json_data, object_path
from slpe.pdf.document_temporal import version_evidence
from slpe.pdf.document_transfer import DocumentFailure, StorageStop, retrieve

SUPPLEMENTAL_FIELDS = (
    "open_access",
    "best_oa_location",
    "primary_location",
    "locations",
    "locations_count",
    "has_content",
    "content_urls",
    "ids",
)


def publish(store, temporary_path, kind):
    size = temporary_path.stat().st_size
    digest = file_sha256(temporary_path)
    path = object_path(store.config, digest, kind)
    if path.is_file():
        if file_sha256(path) != digest:
            raise ValueError("Existing stored object has an invalid hash")
    else:
        ensure_space(
            store.config, store.bytes_present(), size, incoming_object=size, destination=path.parent
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(path.suffix + "." + uuid4().hex + ".part")
        try:
            with temporary_path.open("rb") as source, partial.open("xb") as out:
                shutil.copyfileobj(source, out, length=65536)
                out.flush()
                os.fsync(out.fileno())
            if file_sha256(partial) != digest:
                raise ValueError("Stored object differs from validated temporary file")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
    return digest, size


def failure_detail(error):
    return {
        "code": error.code,
        "http_status": error.http_status,
        "bytes_received": error.bytes_received,
        "final_url": error.final_url,
        "retry_after_seconds": error.retry_after,
    }


def resolve_catalog(store, item, location, path, official_fetch):
    policy = store.config.policy
    identifier = location["repository_id"]
    received = 0
    if location["mechanism"] == "arxiv_oai_index":
        files = arxiv_file(path, identifier, policy)
    else:
        files = []
        for version in pmc_versions(path, identifier):
            metadata = Path(path.parent) / "version.json"
            request = {
                **location,
                "mechanism": "pmc_cloud_metadata",
                "url": f"https://{PMC}/metadata/{version}.json",
            }
            received += official_fetch(request, metadata, 1_000_000).bytes_received
            files.extend(pmc_files(metadata, version, policy))
            metadata.unlink()
    for candidate in files:
        source = "arxiv_gcs" if candidate["mechanism"].startswith("arxiv_") else "pmc_cloud"
        locator = stable_sha256(
            [candidate["url"], candidate["license_raw"], candidate["catalog_hash"]]
        )
        payload = {
            **candidate,
            "source": source,
            "locator": locator,
            "declared_available_date": None,
            "license": license_terms(candidate["license_raw"])[0],
        }
        store.db.execute(
            """INSERT OR IGNORE INTO locations(doc,locator,priority,source,state,details)
                         VALUES(?,?,0,?,'pending',?)""",
            (item["id"], locator, source, json_data(payload)),
        )
    if files:
        store.db.execute(
            "UPDATE documents SET category='authorized_location' WHERE id=?", (item["id"],)
        )
    return len(files), received


def retrieve_item(store, source, item, client, fetch=retrieve):
    if not source.current(item["field"], item["year"], item["proof"]):
        with store.db:
            store.db.execute("UPDATE documents SET active=0 WHERE id=?", (item["id"],))
        return
    location = json.loads(item["details"])
    publication = json.loads(item["metadata"])
    options = store.config.options
    attempt = store.begin_attempt(item)
    root = store.config.paths["temporary"]
    root.mkdir(parents=True, exist_ok=True)
    temporary = None
    artifact = None
    transfer = None

    def check_space(size):
        ensure_space(store.config, store.bytes_present(), size)

    def gate(host):
        if not source.current(item["field"], item["year"], item["proof"]):
            raise DocumentFailure("bibliographic_checkpoint_changed", temporary=True)
        store.rate_gate(host)
        if not source.current(item["field"], item["year"], item["proof"]):
            raise DocumentFailure("bibliographic_checkpoint_changed", temporary=True)

    try:
        check_space(0)
        with TemporaryDirectory(prefix="document-", dir=root) as path:
            extension = "xml" if location["mechanism"] in XML else "pdf"
            if options.get("pdf_only") and extension != "pdf":
                with store.db:
                    store.settle(item, attempt, "policy_denied",
                                 {"code": "pdf_only_policy", "original_url": location["url"]})
                return None
            temporary = Path(path) / ("download." + extension)

            def official_fetch(details, target, limit):
                return fetch(
                    client,
                    store.config.policy,
                    details,
                    target,
                    max_bytes=limit,
                    before_request=gate,
                    check_space=check_space,
                )

            catalog = location["mechanism"] in CATALOGS
            transfer = official_fetch(
                location, temporary, 1_000_000 if catalog else int(options["max_file_mb"] * 10**6)
            )
            if catalog:
                with store.db:
                    matches, metadata_bytes = resolve_catalog(
                        store, item, location, temporary, official_fetch
                    )
                    store.settle(
                        item,
                        attempt,
                        "catalog_resolved",
                        {
                            **asdict(transfer),
                            "bytes_received": transfer.bytes_received + metadata_bytes,
                            "representations_found": matches,
                            "catalog_sha256": file_sha256(temporary),
                        },
                    )
                return None
            verify_provider_digest(temporary, location)
            _, validation = inspect_document(temporary, location, publication, options)
            if not source.current(item["field"], item["year"], item["proof"]):
                raise DocumentFailure("bibliographic_checkpoint_changed", temporary=True)
            if validation["license_permissions"]["local_storage"] != "allowed":
                with store.db:
                    store.settle(
                        item,
                        attempt,
                        "item_rights_pending",
                        {
                            **asdict(transfer),
                            "original_url": location["url"],
                            "license_permissions": validation["license_permissions"],
                        },
                    )
                return None
            if location.get("repository_version"):
                observed = datetime.now(timezone.utc).date().isoformat()
                validation["temporal_evidence"] = version_evidence(
                    location["repository_version"],
                    location["source"],
                    observed_on=observed,
                    version_date=location.get("official_version_date"),
                    basis="verified_official_version_object_capture",
                )
                validation["proved_version_access_date"] = observed
                validation["temporal_availability"] = (
                    "public_exact_object_at_capture_prior_history_unverified"
                )
                validation["catalog_hash"] = location.get("catalog_hash")
                revision = location["repository_version"].rsplit(
                    "v" if location["mechanism"] == "arxiv_gcs_pdf" else ".", 1
                )[-1]
                if revision.isdigit():
                    validation["temporal_evidence"]["revision_number"] = int(revision)
            key, size = publish(store, temporary, extension)
            artifact = key
            with store.db:
                store.file_entry(key, extension, size)
                store.db.execute(
                    """INSERT OR IGNORE INTO representations
                    (doc,locator,digest,version,format,acquired,identity,validation)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        item["id"],
                        item["locator"],
                        key,
                        validation["document_version"],
                        extension,
                        time.time(),
                        validation["state"],
                        json_data(validation),
                    ),
                )
                store.settle(
                    item,
                    attempt,
                    "file_validated",
                    {
                        **asdict(transfer),
                        "original_url": location["url"],
                        "artifact_sha256": key,
                        "structural_validation": validation["structure"],
                        "identity": validation["state"],
                    },
                )
                affected = store.db.execute(
                    "SELECT DISTINCT doc FROM representations WHERE digest=?", (key,)
                )
                for (other_doc,) in affected:
                    store.update_job(other_doc)
    except DocumentFailure as error:
        meta = failure_detail(error)
        meta["original_url"] = location["url"]
        if transfer is not None:
            meta.update(asdict(transfer))
        count = item["attempts"] + 1
        repeat = error.temporary and (
            count < options["max_attempts"] or error.code == "pmc_peak_volume_limit"
        )
        pause = (
            error.retry_after
            if error.retry_after is not None
            else min(30 * (2 ** min(count - 1, 5)), 900)
        )
        state = (
            "retry" if repeat else "policy_denied" if error.http_status in {401, 403} else "failed"
        )
        with store.db:
            if error.code == "pmc_peak_volume_limit":
                store.db.execute(
                    "UPDATE locations SET attempts=max(0,attempts-1) WHERE doc=? AND locator=?",
                    (item["id"], item["locator"]),
                )
            if error.defer_source:
                deadline = time.time() + (
                    max(3600, pause) if error.http_status in {401, 403} else max(1, pause)
                )
                store.suspend_source(location["source"], deadline, error.code)
            store.settle(item, attempt, state, meta, retry_at=time.time() + pause if repeat else 0)
            if error.code == "bibliographic_checkpoint_changed":
                store.db.execute("UPDATE documents SET active=0 WHERE id=?", (item["id"],))
    except (StorageStop, OSError, KeyboardInterrupt):
        with store.db:
            store.db.execute(
                "UPDATE locations SET attempts=max(0,attempts-1) WHERE doc=? AND locator=?",
                (item["id"], item["locator"]),
            )
            store.settle(item, attempt, "retry", {"code": "operator_or_storage_interruption"})
        raise
    return artifact


def extract_pending(store, source, pairs, *, selected_source=None, limit=None):
    where, params = filter_strata(pairs)
    source_filter = ""
    if selected_source:
        source_filter = " AND l.source=?"
        params.append(selected_source)
    query = f"""SELECT r.*,d.work,d.field,d.year,d.proof,d.metadata,l.details,l.source
        FROM representations r JOIN documents d ON d.id=r.doc
        JOIN locations l ON l.doc=r.doc AND l.locator=r.locator
        JOIN files f ON f.digest=r.digest
        WHERE d.active=1 AND {where} AND r.quality IS NULL AND f.state='present'{source_filter}
        ORDER BY r.acquired,r.doc,r.locator LIMIT 1"""
    count = 0
    while limit is None or count < limit:
        row = store.db.execute(query, params).fetchone()
        if row is None:
            break
        if not source.current(row["field"], row["year"], row["proof"]):
            with store.db:
                store.db.execute("UPDATE documents SET active=0 WHERE id=?", (row["doc"],))
            continue
        validation = json.loads(row["validation"])
        location = json.loads(row["details"])
        document = json.loads(row["metadata"])
        stored = object_path(store.config, row["digest"], row["format"])
        quality = "identity_or_rights_unresolved"
        extraction = {
            "method": None,
            "flags": [],
            "processing_digest": store.config.processing_digest,
        }
        text = None
        text_size = None
        if validation["state"] in {"compatible", "confirmed"} and validation["rights"]:
            try:
                if file_sha256(stored) != row["digest"]:
                    raise DocumentFailure("stored_artifact_hash_mismatch")
                payload, _ = inspect_document(stored, location, document, store.config.options)
                root = store.config.paths["temporary"]
                root.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(prefix="extract-", dir=root) as space:
                    temp = Path(space) / "representation.jsonl.gz"
                    ensure_space(store.config, store.bytes_present(), 0)
                    provenance = {
                        "work": row["work"],
                        "field": row["field"],
                        "year": row["year"],
                        "document_version": row["version"],
                        "source": row["source"],
                        "fetched_unix_utc": row["acquired"],
                        "raw_sha256": row["digest"],
                        "version_policy": validation["temporal_availability"],
                        "repository_version_id": validation.get("repository_version_id"),
                        "temporal_evidence": validation.get("temporal_evidence"),
                        "license_permissions": validation.get("license_permissions"),
                        "identity": validation["state"],
                        "license": validation["rights"],
                        "processing_digest": store.config.processing_digest,
                    }
                    extraction = extract_representation(
                        stored,
                        temp,
                        payload,
                        store.config.options,
                        provenance,
                        check_space=lambda size: ensure_space(
                            store.config, store.bytes_present(), size
                        ),
                    )
                    quality = extraction["quality"]
                    text, text_size = publish(store, temp, "jsonl.gz")
            except DocumentFailure as error:
                quality = "extraction_failed"
                extraction = {"method": None, "flags": [error.code]}
        extraction["processing_digest"] = store.config.processing_digest
        with store.db:
            if text is not None:
                store.file_entry(text, "jsonl.gz", text_size)
            store.db.execute(
                """UPDATE representations SET text_digest=?,quality=?,extraction=?
                WHERE (doc,locator,digest)=(?,?,?)""",
                (text, quality, json_data(extraction), row["doc"], row["locator"], row["digest"]),
            )
            store.update_job(row["doc"])
        count += 1
    return count


def target_state(store, pairs):
    opt = store.config.options
    if opt["mode"] != "target":
        return {}, []
    target = opt["target"]
    where, params = filter_strata(pairs)
    quality = " AND r.quality='usable'" if target["requires_text"] else ""
    eligible = store.db.execute(
        f"""SELECT DISTINCT d.work,d.field,d.year FROM documents d
        JOIN representations r ON r.doc=d.id WHERE d.active=1 AND {where}
        AND r.identity IN ('compatible','confirmed') AND json_extract(r.validation,'$.rights') IS NOT NULL {quality}
        AND NOT EXISTS(SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
          WHERE a.digest=r.digest AND other.work!=d.work)""",
        params,
    )
    group = {p: 0 for p in group_keys(pairs, target["scope"])}
    for _, field, year in eligible:
        key = next(iter(group_keys([(field, year)], target["scope"])))
        group[key] += 1
    return group, [k for k, n in group.items() if n >= target["count"]]


def group_keys(pairs, scope):
    return {
        (field if scope != "year" else None, year if scope != "field" else None)
        for field, year in pairs
    }


def remaining_pairs(pairs, reached):
    return {
        pair
        for pair in pairs
        if not any((a is None or pair[0] == a) and (b is None or pair[1] == b) for a, b in reached)
    }


def operate(store, source, pairs, client, *, selected_source=None, emit=print):
    store.reopen_interrupted()
    proofs = source.stratum_proofs()
    store.sync_strata(proofs)
    selected = {key: val for key, val in proofs.items() if key in pairs}
    last_report = start = time.monotonic()
    attempted = extracted = 0
    previous_active = None
    while True:
        processed = extract_pending(store, source, pairs, selected_source=selected_source, limit=25)
        extracted += processed
        _, reached = target_state(store, pairs)
        active = remaining_pairs(pairs, reached)
        if not active:
            break
        if previous_active != active:
            store.defer_other_queue(active, selected_source)
            previous_active = active
        allowed = {key: val for key, val in selected.items() if key in active}
        if store.queue_depth() <= store.config.options["max_queue"] // 2:
            store.enqueue(
                source,
                allowed,
                selected_source=selected_source,
                before_batch=lambda: ensure_space(
                    store.config,
                    store.bytes_present(),
                    0,
                    destination=store.config.paths["database"].parent,
                ),
            )
        item = store.next_work(active, selected_source=selected_source)
        if item is None:
            if processed == 25:
                continue
            break
        retrieve_item(store, source, item, client)
        if selected_source:
            store.defer_other_queue(active, selected_source)
        attempted += 1
        now = time.monotonic()
        if attempted == 1 or now - last_report >= store.config.options["report_seconds"]:
            from slpe.pdf.document_outputs import summary

            snapshot = summary(store, pairs)
            elapsed = now - start
            rate = attempted / elapsed if attempted >= 2 and elapsed > 0 else None
            emit(
                snapshot
                | {
                    "current": {
                        "field": item["field"],
                        "year": item["year"],
                        "source": item["location_source"],
                        "work": item["work"],
                    },
                    "run_attempts_per_second": rate,
                    "current_queue_eta_seconds_approximate": (
                        snapshot["work_remaining_in_queue_approximate"] / rate if rate else None
                    ),
                    "run_extractions_per_second": extracted / (now - start)
                    if extracted >= 2 and now > start
                    else None,
                }
            )
            last_report = now
    return {"attempted": attempted, "processed_representations": extracted}


def supplement(store, source, pairs, *, selected_work=None):
    cap = store.config.options["supplemental_cap"]
    if not cap:
        raise ValueError("Metadata supplementation is disabled")
    settings = load_config(store.config.paths["bibliography_config"], env=dict(os.environ)).openalex
    if not settings.api_key:
        raise ValueError(
            "An authenticated process OpenAlex key is required for live pricing validation"
        )
    settings = replace(
        settings,
        cache_enabled=False,
        budget_policy=asdict(source.contract.budget),
        min_interval_seconds=max(1, settings.min_interval_seconds),
    )
    where, params = filter_strata(pairs)
    by_work = " AND d.work=?" if selected_work else ""
    if selected_work:
        params.append(selected_work)
    options = store.config.options
    count = 0
    history = store.db.execute(
        f"""SELECT d.* FROM documents d WHERE d.active=1 AND {where}
        AND d.state='not_eligible' AND (d.category IN ('locations_incomplete','no_location_known','source_pending')
            OR json_extract(d.metadata,'$.locations_truncated')=1)
        AND NOT EXISTS(SELECT 1 FROM supplemental s WHERE s.doc=d.id){by_work} ORDER BY d.id LIMIT ?""",
        [*params, cap],
    ).fetchall()
    with OpenAlexClient.from_config(settings) as client:

        def verify_price(endpoint):
            if endpoint.startswith("works/"):
                quote = client.budget_snapshot()
                quote_terms(quote, source.contract.budget)
                if money(quote.get("endpoint_costs_usd", {}).get("singleton")) != 0:
                    raise ValueError("Singleton is not confirmed free for this account")

        client.before_request = verify_price
        for row in history:
            if not source.current(row["field"], row["year"], row["proof"]):
                continue
            if not row["work"].startswith("W") or not row["work"][1:].isdigit():
                raise ValueError("Invalid OpenAlex canonical identifier")
            response = client.get(
                "works/" + row["work"], {"select": "id," + ",".join(SUPPLEMENTAL_FIELDS)}
            )
            if response.get("id") not in {row["work"], "https://openalex.org/" + row["work"]}:
                with store.db:
                    store.db.execute(
                        "INSERT INTO supplemental VALUES(?,?,?,?)",
                        (row["id"], time.time(), "identity_mismatch", "{}"),
                    )
                continue
            candidates, duplicates = documented_candidates(
                response,
                store.config.policy,
                options["version_order"],
                options["prefer_structured"],
            )
            allowed = any(c.decision == "allowed" for c in candidates)
            prior = {
                (r[0], r[1])
                for r in store.db.execute(
                    "SELECT locator,source FROM locations WHERE doc=?", (row["id"],)
                )
            }
            added = {(c.identity, c.source) for c in candidates} - prior
            with store.db:
                ensure_space(store.config, store.bytes_present(), 0)
                store.add_locations(row["id"], candidates)
                queued = store.db.execute(
                    "SELECT count(*) FROM documents WHERE active=1 AND state IN ('queued','downloading','retry')"
                ).fetchone()[0]
                if allowed:
                    store.db.execute(
                        "UPDATE documents SET state=?,category='authorized_location' WHERE id=?",
                        (
                            "queued" if queued < options["max_queue"] else "deferred_capacity",
                            row["id"],
                        ),
                    )
                store.db.execute(
                    "INSERT INTO supplemental VALUES(?,?,?,?)",
                    (
                        row["id"],
                        time.time(),
                        "retrieved",
                        json_data(
                            {
                                "fields": sorted(
                                    key for key in SUPPLEMENTAL_FIELDS if key in response
                                ),
                                "new_location_fingerprints": sorted(added),
                                "raw_duplicate_locations": duplicates,
                            }
                        ),
                    ),
                )
            count += 1
        return {
            "supplemented": count,
            "api": client.stats.as_dict(),
            "pricing": "verified_free_singletons",
        }
