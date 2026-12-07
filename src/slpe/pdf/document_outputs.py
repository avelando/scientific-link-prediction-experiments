"""Observed coverage, conditional plans, integrity verification and explicit retention."""

from __future__ import annotations

import csv
import hashlib
import json
import time
from collections import Counter

from slpe.collection.definitive import write_json
from slpe.manifest import RunManifest, file_sha256, stable_sha256
from slpe.pdf.document_content import inspect_document
from slpe.pdf.document_policy import documented_candidates
from slpe.pdf.document_scope import storage_snapshot
from slpe.pdf.document_store import filter_strata, json_data, object_path


def conditional_plan(config, contract, source=None, proofs=None):
    projections = {}
    reference = contract.paths["selection"] / "acquisition_scenarios.csv"
    with reference.open(newline="", encoding="utf-8") as input_file:
        for row in csv.DictReader(input_file):
            f = int(row["field"])
            if (
                f in contract.plan.fields
                and row["scenario"] == "intermediario"
                and row["potential_urls_conditional"]
            ):
                projections[f] = float(row["potential_urls_conditional"])
    options = config.options
    strata = []
    # A live bibliography is always read through its reconciled stratum checkpoint.
    for (field, year), proof in sorted((proofs or {}).items()):
        categories = Counter()
        locators = Counter()
        after = ""
        while True:
            rows = list(source.rows(field, year, after, size=options["inventory_batch_size"]))
            if not rows:
                break
            for wid, semantic, metadata in rows:
                choices, dup = documented_candidates(
                    metadata, config.policy, options["version_order"], options["prefer_structured"]
                )
                categories["bibliography"] += 1
                categories["semantic"] += semantic
                categories["source_locations"] += len(choices)
                categories["duplicate_locations"] += dup
                sources = {choice.source for choice in choices if choice.decision == "allowed"}
                categories["works_with_permitted_route"] += bool(sources)
                categories["truncated_locations"] += bool(metadata.get("locations_truncated"))
                categories["work_marked_open_access"] += (metadata.get("open_access") or {}).get(
                    "is_oa"
                ) is True
                for choice in choices:
                    locators[
                        choice.source,
                        choice.host,
                        choice.type or "unknown",
                        choice.decision,
                        choice.license or "unknown",
                        choice.version,
                    ] += 1
                after = wid
        if not source.current(field, year, proof):
            raise ValueError("The bibliographic stratum changed during planning")
        strata.append(
            {
                "field": field,
                "year": year,
                "proof": proof,
                "observed_inventory": dict(categories),
                "locations_by_policy_and_license": [
                    {
                        "source": k[0],
                        "host": k[1],
                        "host_type": k[2],
                        "decision": k[3],
                        "license": k[4],
                        "version": k[5],
                        "locations": value,
                    }
                    for k, value in sorted(locators.items())
                ],
            }
        )
    n = sum(projections.values())
    return {
        "status": "offline_inventory" if strata else "planning_only_no_eligible_bibliography",
        "acquisition_identity": contract.acquisition_identity,
        "policy_sha256": config.policy.digest,
        "selection_approval_references_recorded": contract.authorized,
        "full_scope_strata": len(contract.plan.strata()),
        "identified_reconciled_strata_in_plan": len(strata),
        "strata": strata if strata else None,
        "historical_conditional_external_pdf_paths_by_field": projections,
        "conditional_storage_examples": [
            {
                "publication_count_if_all_retrieved": round(n),
                "assumed_pdf_mb": mb,
                "pdf_only_gb": n * mb / 1000,
            }
            for mb in (0.5, 1, 2, 5)
        ],
        "network": {
            "download_attempts_observed": None,
            "successful_retrieval_fraction": None,
            "openalex_supplemental_max_per_invocation": options["supplemental_cap"],
            "metered_content_endpoints": "disabled",
        },
        "storage": storage_snapshot(config),
        "global_storage_limit_gb": options["max_storage_gb"],
        "license_policy": config.policy.license_policy,
        "official_policy": config.policy.rules,
    }


def summary(store, pairs):
    where, params = filter_strata(pairs)
    db = store.db
    states = {
        r[0]: r[1]
        for r in db.execute(
            f"SELECT state,count(*) FROM documents d WHERE d.active=1 AND {where} GROUP BY state",
            params,
        )
    }
    scoped = f" JOIN documents d ON d.id=doc WHERE d.active=1 AND {where} "
    counts = db.execute(
        f"""SELECT count(a.id),count(a.finished),coalesce(sum(json_extract(a.details,'$.bytes_received')),0),
        coalesce(sum(json_extract(a.details,'$.http_status')=200),0)
        FROM attempts a JOIN documents d ON d.id=a.doc WHERE d.active=1 AND {where}""",
        params,
    ).fetchone()
    classifications = db.execute(
        f"""SELECT count(*),count(DISTINCT digest),count(DISTINCT d.work),
        count(DISTINCT CASE WHEN identity IN ('confirmed','compatible') AND NOT EXISTS(
           SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
           WHERE a.digest=r.digest AND other.work!=d.work) THEN d.work END),
        count(DISTINCT CASE WHEN quality='usable' AND NOT EXISTS(
           SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
           WHERE a.digest=r.digest AND other.work!=d.work) THEN d.work END),
        count(DISTINCT CASE WHEN text_digest IS NOT NULL THEN d.work END),
        sum(CASE WHEN format='pdf' THEN 1 ELSE 0 END),
        sum(CASE WHEN format='xml' THEN 1 ELSE 0 END),
        count(DISTINCT CASE WHEN json_extract(r.validation,'$.repository_version_id') IS NOT NULL
            THEN d.work || ':' || json_extract(r.validation,'$.repository_version_id') END)
        FROM representations r JOIN documents d ON d.id=r.doc WHERE d.active=1 AND {where}""",
        params,
    ).fetchone()
    authorized = db.execute(
        f"""SELECT count(*) FROM documents d WHERE active=1 AND {where}
        AND category='authorized_location'""",
        params,
    ).fetchone()[0]
    location_counts = [
        dict(r)
        for r in db.execute(
            f"""SELECT source,l.state,count(*) AS locations
        FROM locations l{scoped} GROUP BY source,l.state ORDER BY source,l.state""",
            params,
        )
    ]
    inventory = {}
    for row in db.execute(
        f"""SELECT d.field,d.year,d.category,d.semantic,d.state,count(*) works
        FROM documents d WHERE active=1 AND {where} GROUP BY d.field,d.year,d.category,d.semantic,d.state""",
        params,
    ):
        key = f"{row['field']}:{row['year']}"
        inventory.setdefault(key, []).append(dict(row))
    return {
        "source": "document_checkpoint",
        "selected_strata": len(pairs),
        "publication_states": states,
        "inventory": inventory,
        "publications_analyzed": sum(states.values()),
        "permitted_publications": authorized,
        "attempts_started": counts[0],
        "attempts_finished": counts[1],
        "bytes_transferred_reported": counts[2],
        "responses_logged_200": counts[3],
        "structurally_valid_representations": classifications[0],
        "structurally_valid_pdf_representations": classifications[6] or 0,
        "structurally_valid_xml_representations": classifications[7] or 0,
        "distinct_catalogued_work_versions": classifications[8],
        "unique_valid_file_hashes": classifications[1],
        "works_with_records": classifications[2],
        "identities_confirmed_or_compatible": classifications[3],
        "works_with_eligible_text": classifications[4],
        "works_with_extracted_text": classifications[5],
        "shared_content_duplicates": classifications[0] - classifications[1],
        "artifact_bytes_present": store.bytes_present(),
        "storage": storage_snapshot(store.config),
        "source_suspensions": [
            dict(r)
            for r in db.execute(
                "SELECT source,paused_until,pause_reason FROM sources WHERE paused_until>? ORDER BY source",
                (time.time(),),
            )
        ],
        "location_states": location_counts,
        "work_remaining_in_queue_approximate": sum(
            n
            for key, n in states.items()
            if key in {"queued", "retry", "downloading", "deferred_capacity"}
        ),
    }


def snapshot_digest(db):
    sha = hashlib.sha256()
    for name in (
        "settings",
        "policies",
        "configurations",
        "inventory_cursor",
        "documents",
        "locations",
        "attempts",
        "files",
        "representations",
        "deletions",
        "supplemental",
    ):
        sha.update(name.encode("ascii"))
        for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid"):
            sha.update(json_data(tuple(row)).encode("utf-8"))
            sha.update(b"\n")
    return sha.hexdigest()


def consolidation(store, source, pairs):
    config = store.config
    output = config.paths["output"]
    proof = source.stratum_proofs()
    scopes = [f"{f}:{y}" for f, y in sorted(pairs & proof.keys())]
    result = summary(store, pairs)
    result["temporal_coverage"] = temporal_coverage(
        store, pairs, source.contract.scope.get("cuts", ())
    )
    result["reconciled_bibliographic_strata_included"] = scopes
    result["bibliographic_scope_total_strata"] = len(source.contract.plan.strata())
    finished = store.db.execute(
        "SELECT field,year,proof FROM inventory_cursor WHERE policy=? AND done=1",
        (config.policy.digest,),
    )
    completed = {(f, y) for f, y, value in finished if proof.get((f, y)) == value}
    result["all_requested_reconciled_strata_inventoried"] = pairs <= completed
    result["all_scientific_strata_selected"] = pairs == set(source.contract.plan.strata())
    result["retrieval_all_known_routes_processed"] = (
        result["all_requested_reconciled_strata_inventoried"]
        and not result["work_remaining_in_queue_approximate"]
    )
    from slpe.pdf.document_pipeline import target_state

    if config.options["mode"] == "target":
        target = config.options["target"]
        result["target"] = [
            {"field": f, "year": y, "verified": n, "deficit": max(0, target["count"] - n)}
            for (f, y), n in target_state(store, pairs)[0].items()
        ]
    write_json(output / "document_coverage.json", result)
    write_json(
        output / "source_policies.json",
        {"sha256": config.policy.digest, "source_policies": config.policy.rules},
    )
    identity = json.loads(
        store.db.execute("SELECT value FROM settings WHERE key='source'").fetchone()[0]
    )
    manifest = RunManifest(
        "definitive_document_consolidation",
        config={"options": config.options, "scope": identity, "policy": config.policy.rules},
        stats=result,
        identifiers={
            "document_store": snapshot_digest(store.db),
            "bibliographic_strata": {k: proof[tuple(map(int, k.split(":")))] for k in scopes},
            **identity,
        },
    )
    manifest.status = (
        "completed_with_qualifications"
        if result["retrieval_all_known_routes_processed"]
        and result["all_scientific_strata_selected"]
        else "incomplete"
    )
    manifest.hash_artifacts(
        {k: output / k for k in ("document_coverage.json", "source_policies.json")}
    )
    manifest.write(output / "document_acquisition.manifest.json")
    return manifest.status


def verify(store, *, revalidate=False):
    errors = Counter()
    if [tuple(row) for row in store.db.execute("PRAGMA quick_check")] != [("ok",)]:
        errors["sqlite_integrity"] += 1
    for digest, kind, size, state in store.db.execute(
        "SELECT digest,kind,size,state FROM files ORDER BY digest"
    ):
        path = object_path(store.config, digest, kind)
        if state == "present" and (
            not path.is_file() or path.stat().st_size != size or file_sha256(path) != digest
        ):
            errors["present_hash_or_size_mismatch"] += 1
        if state == "removed" and (
            path.exists()
            or not store.db.execute(
                "SELECT 1 FROM deletions WHERE digest=? AND state='complete'", (digest,)
            ).fetchone()
        ):
            errors["invalid_removal_record"] += 1
    errors["unfinished_removal_records"] += store.db.execute(
        "SELECT count(*) FROM deletions WHERE state='planned'"
    ).fetchone()[0]
    if revalidate:
        rows = store.db.execute("""SELECT r.digest,r.format,r.identity,l.details,d.metadata
            FROM representations r JOIN files f ON f.digest=r.digest JOIN documents d ON d.id=r.doc
            JOIN locations l ON l.doc=r.doc AND l.locator=r.locator WHERE f.state='present'""")
        from slpe.pdf.document_transfer import DocumentFailure

        for digest, kind, expected, candidate, work in rows:
            try:
                _, checked = inspect_document(
                    object_path(store.config, digest, kind),
                    json.loads(candidate),
                    json.loads(work),
                    store.config.options,
                )
                errors["revalidation_changed"] += checked["state"] != expected
            except (DocumentFailure, OSError):
                errors["revalidation_failed"] += 1
    path = store.config.paths["output"] / "document_acquisition.manifest.json"
    manifests = "not_consolidated"
    if path.is_file():
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        for name, expected in snapshot["artifact_hashes"].items():
            artifact = (path.parent / name).resolve()
            if (
                not artifact.is_relative_to(path.parent.resolve())
                or file_sha256(artifact) != expected
            ):
                errors["manifest_artifact_mismatch"] += 1
        errors["manifest_config_mismatch"] += (
            stable_sha256(snapshot["config"]) != snapshot["config_sha256"]
        )
        manifests = (
            "current"
            if snapshot_digest(store.db) == snapshot["identifiers"]["document_store"]
            else "stale"
        )
    return {"errors": {k: n for k, n in errors.items() if n}, "manifest": manifests}


def retain(store, *, confirm, pairs=None):
    strategy = store.config.options["retention"]
    if not confirm or strategy == "keep":
        raise ValueError(
            "Removal needs a configured retention strategy and explicit --confirm-removal"
        )
    keep_fields = set(store.config.options.get("retain_fields") or [])
    db = store.db
    removed = 0
    for (digest,) in db.execute(
        "SELECT digest FROM files WHERE kind='pdf' AND state='present' ORDER BY digest"
    ):
        rows = db.execute(
            """SELECT d.work,d.field,d.year,r.identity,r.quality,r.text_digest,r.validation
            FROM representations r JOIN documents d ON d.id=r.doc WHERE r.digest=?""",
            (digest,),
        ).fetchall()
        if not rows or len({r["work"] for r in rows}) != 1:
            continue
        if pairs is not None and any((r["field"], r["year"]) not in pairs for r in rows):
            continue
        if strategy == "keep_fields" and any(r["field"] in keep_fields for r in rows):
            continue
        if any(
            r["identity"] not in {"confirmed", "compatible"}
            or r["quality"] != "usable"
            or not r["text_digest"]
            or not json.loads(r["validation"])["rights"]
            or file_sha256(object_path(store.config, r["text_digest"], "jsonl.gz"))
            != r["text_digest"]
            for r in rows
        ):
            continue
        path = object_path(store.config, digest, "pdf")
        existing = db.execute(
            "SELECT id,state FROM deletions WHERE digest=? ORDER BY id DESC LIMIT 1", (digest,)
        ).fetchone()
        if file_sha256(path) != digest and (
            path.exists() or not existing or existing["state"] != "planned"
        ):
            raise ValueError("Raw file verification failed before authorized removal")
        proof = {
            "work": rows[0]["work"],
            "text_hashes": sorted({r["text_digest"] for r in rows}),
            "policy": strategy,
            "raw_sha256": digest,
            "raw_recovery_guaranteed": False,
        }
        with db:
            intent = (
                existing["id"]
                if existing and existing["state"] == "planned"
                else db.execute(
                    "INSERT INTO deletions(digest,requested,state,completed,proof) VALUES(?,?,'planned',NULL,?)",
                    (digest, time.time(), json_data(proof)),
                ).lastrowid
            )
        path.unlink(missing_ok=True)
        with db:
            db.execute("UPDATE files SET state='removed' WHERE digest=?", (digest,))
            db.execute(
                "UPDATE deletions SET state='complete',completed=? WHERE id=?",
                (time.time(), intent),
            )
        removed += 1
    return removed


def temporal_coverage(store, pairs, cuts):
    where, params = filter_strata(pairs)
    result = []
    for cut in cuts:
        year = int(cut.split("_to_")[0])
        day = f"{year:04d}-12-31"
        grouped = store.db.execute(
            f"""SELECT field, admissibility, count(*) FROM (
            SELECT d.field,d.work,max(CASE
              WHEN json_extract(r.validation,'$.temporal_evidence.official_public_release') > ? THEN 0
              WHEN json_extract(r.validation,'$.proved_version_access_date') <= ? THEN 3
              WHEN json_extract(r.validation,'$.temporal_evidence.official_version_date') > ? THEN 0
              WHEN json_extract(r.validation,'$.temporal_evidence.official_version_date') IS NOT NULL THEN 2
              ELSE 1 END) admissibility
            FROM representations r JOIN documents d ON d.id=r.doc
            WHERE d.active=1 AND {where} AND r.quality='usable'
            AND NOT EXISTS(SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
                WHERE a.digest=r.digest AND other.work!=d.work) GROUP BY d.field,d.work
        ) GROUP BY field, admissibility""",
            [day, day, day, *params],
        )
        category = {0: "incompatible", 1: "unknown", 2: "partial", 3: "confirmed"}
        result.extend(
            {"field": f, "cut": cut, "state": category[state], "unique_publications": n}
            for f, state, n in grouped
        )
    return result


def export(store, pairs, path, *, selected_source=None, cutoff=None):
    where, params = filter_strata(pairs)
    condition = ""
    if selected_source:
        condition = " AND l.source=?"
        params.append(selected_source)
    if cutoff is not None:
        condition += (
            " AND json_extract(r.validation,'$.proved_version_access_date') <= ?"
            " AND coalesce(json_extract(r.validation,'$.temporal_evidence.official_public_release'),'') <= ?"
        )
        params.extend([f"{cutoff:04d}-12-31"] * 2)
    query = f"""SELECT d.work,d.field,d.year,d.semantic,r.version,r.format,r.digest,r.text_digest,r.identity,
        r.validation,r.extraction,r.acquired,l.source,f.state AS raw_retention
        FROM representations r JOIN documents d ON d.id=r.doc JOIN files f ON f.digest=r.digest
        JOIN locations l ON l.doc=r.doc AND l.locator=r.locator
        WHERE d.active=1 AND {where} AND r.quality='usable' AND r.identity IN ('compatible','confirmed')
        AND NOT EXISTS(SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
          WHERE a.digest=r.digest AND other.work!=d.work) {condition}
        """
    if cutoff is not None:
        query = f"""WITH eligible AS ({query}), ranked AS (
            SELECT eligible.*,dense_rank() OVER(PARTITION BY work ORDER BY coalesce(
                json_extract(validation,'$.temporal_evidence.official_public_release'),
                json_extract(validation,'$.temporal_evidence.official_version_date'),
                json_extract(validation,'$.proved_version_access_date')) DESC,
                json_extract(validation,'$.temporal_evidence.revision_number') DESC,
                coalesce(json_extract(validation,'$.repository_version_id'),version) DESC) selected_rank
            FROM eligible) SELECT * FROM ranked WHERE selected_rank=1 ORDER BY field,year,work,format"""
    else:
        query += " ORDER BY d.field,d.year,d.work,r.acquired"
    count = 0
    with path.open("x", encoding="utf-8") as stream:
        for raw in store.db.execute(query, params):
            row = dict(raw)
            row["text_location"] = str(object_path(store.config, row["text_digest"], "jsonl.gz"))
            row["validation"] = json.loads(row["validation"])
            row["extraction"] = json.loads(row["extraction"])
            stream.write(json_data(row) + "\n")
            count += 1
    return {
        "representations": count,
        "export_sha256": file_sha256(path),
        "cutoff_year": cutoff,
        "same_work_may_have_multiple_representations": True,
        "source": "document_checkpoint",
        "artifact": str(path),
    }
