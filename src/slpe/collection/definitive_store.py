"""Definitive bibliography extensions to the shared page transaction and cursor store."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime

from slpe.characterization.publications import oa_indicators
from slpe.collection.acquire import (
    DOI,
    WORK_ID,
    Bibliography,
    insert_publication,
    prepare_publication,
)
from slpe.collection.definitive import GB, free_space, utc
from slpe.manifest import stable_sha256
from slpe.openalex.budget import BudgetStop

DEFINITIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS definitive_origins(
    id TEXT PRIMARY KEY, doi TEXT, field INTEGER, year INTEGER, retrieved_utc TEXT,
    fingerprint TEXT NOT NULL, scope_fingerprint TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS origins_doi ON definitive_origins(doi);
CREATE TABLE IF NOT EXISTS definitive_source(
    id INTEGER PRIMARY KEY CHECK(id=1), source_path TEXT NOT NULL, sha256 TEXT NOT NULL, imported_utc TEXT NOT NULL,
    accepted INTEGER NOT NULL, diagnostics TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS definitive_coverage(
    field INTEGER, year INTEGER, metric TEXT, n INTEGER NOT NULL, PRIMARY KEY(field,year,metric)
);
CREATE TABLE IF NOT EXISTS definitive_observations(
    id TEXT, fingerprint TEXT, disposition TEXT NOT NULL, canonical TEXT, field INTEGER, year INTEGER,
    first_seen_utc TEXT NOT NULL, metadata TEXT NOT NULL, PRIMARY KEY(id,fingerprint,disposition,field,year)
);
CREATE TABLE IF NOT EXISTS definitive_pages(
    field INTEGER, year INTEGER, attempt INTEGER, page INTEGER, retrieved_utc TEXT NOT NULL,
    cursor TEXT NOT NULL, next_cursor TEXT, source_count INTEGER, received INTEGER NOT NULL, accepted INTEGER NOT NULL,
    PRIMARY KEY(field,year,attempt,page)
);
CREATE TABLE IF NOT EXISTS definitive_live(
    run_id TEXT PRIMARY KEY, field INTEGER, year INTEGER, updated_utc TEXT, metrics TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS definitive_approval(
    scope_sha256 TEXT PRIMARY KEY, evidence TEXT NOT NULL
);
"""


def metadata_fingerprint(document, *, source_common=False):
    pub = {key: value for key, value in document["publication"].items() if key != "collected_utc"}
    if source_common:
        keys = (
            "topics",
            "references",
            "primary_topic",
            "open_access",
            "best_oa_location",
            "primary_location",
            "locations",
            "locations_count",
            "has_content",
            "content_urls",
            "ids",
            "cited_by_count",
        )
        version = {key: document.get(key) for key in keys}
    else:
        version = {
            key: value
            for key, value in document.items()
            if key not in {"publication", "cited_by_count_as_of"}
        }
    return stable_sha256({"publication": pub, **version})


def scope_fingerprint(pub):
    return stable_sha256(
        [pub.get(k) for k in ("publication_year", "publication_date", "type", "primary_field_id")]
    )


def compatible_doi_version(publication, canonical):
    return publication["title"].casefold().strip() == canonical["title"].casefold().strip() and all(
        publication[key] == canonical[key]
        for key in ("doi", "type", "publication_year", "primary_field_id")
    )


def reusable_record(record, plan, wid, field, year):
    pub = record["publication"]
    doi = pub.get("doi")
    try:
        day = datetime.fromisoformat(pub["publication_date"]).date()
    except (TypeError, ValueError):
        return False
    return (
        WORK_ID.fullmatch(wid) is not None
        and pub.get("work_id") == wid
        and (doi is None or DOI.fullmatch(doi) is not None and doi == doi.lower())
        and pub.get("primary_field_id") == field
        and year == day.year == pub.get("publication_year")
        and pub.get("type") in plan.types
        and bool((pub.get("title") or "").strip())
        and isinstance(record.get("references"), list)
        and isinstance(record.get("topics"), list)
        and isinstance(record.get("primary_topic"), dict)
        and bool(pub.get("collected_utc"))
    )


def candidates(source, plan):
    """Only stream the approved field–year intervals. Do not mutate the source."""
    if not source.is_file() or source.with_name(source.name + "-wal").exists():
        raise ValueError("Close the sample writer and use its verified database")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        for field in plan.fields:
            yield from db.execute(
                "SELECT id,doi,field,year,metadata FROM works WHERE field=? AND year BETWEEN ? AND ?",
                (field, plan.year_min, plan.year_max),
            )


def inspect_candidates(source, plan):
    diagnostic = Counter()
    by_field = defaultdict(Counter)
    for wid, doi, field, year, raw in candidates(source, plan):
        record = json.loads(raw)
        allowed = reusable_record(record, plan, wid, field, year) and doi == record[
            "publication"
        ].get("doi")
        state = "compatible" if allowed else "incompatible"
        diagnostic[state] += 1
        by_field[field][state] += 1
    return {
        "totals": dict(diagnostic),
        "by_field": dict(by_field),
        "observed_in_exhaustive_scan": None,
    }


def semantic_exclusion(publication, record, plan):
    pub = publication
    if (
        record["abstract_index_malformed"]
        or pub["abstract_collisions"]
        or pub["abstract_invalid_positions"]
        or pub["abstract_truncated"]
    ):
        return "abstract_malformed"
    if not pub["abstract"]:
        return "abstract_missing_or_empty"
    if pub["abstract_tokens"] < plan.min_abstract_tokens:
        return "abstract_short"
    if plan.semantic_languages and pub["language"] not in plan.semantic_languages:
        return "language_not_target" if pub["language"] else "language_unknown"
    return None


class DefinitiveBibliography(Bibliography):
    def bind(self, contract):
        self.db.executescript(DEFINITIVE_SCHEMA)
        # Scope and approvals are recorded independently of any operational ordering.
        with self.db:
            row = self.db.execute(
                "SELECT value FROM settings WHERE key='definitive_identity'"
            ).fetchone()
            if row is not None and row[0] != contract.acquisition_identity:
                raise ValueError("The checkpoint belongs to another frozen approval")
            if row is None and self.db.execute("SELECT 1 FROM works LIMIT 1").fetchone():
                raise ValueError("The existing corpus has no definitive provenance")
            self.db.execute(
                "INSERT OR IGNORE INTO settings VALUES ('definitive_identity', ?)",
                (contract.acquisition_identity,),
            )
            for proof in (contract.approval, *contract.extensions):
                self.db.execute(
                    "INSERT OR IGNORE INTO definitive_approval VALUES (?,?)",
                    (stable_sha256(proof), json.dumps(proof, ensure_ascii=False)),
                )

    def import_candidates(self, source, plan, sha256):
        row = self.db.execute(
            "SELECT sha256,accepted,diagnostics FROM definitive_source"
        ).fetchone()
        if row:
            if row[0] != sha256:
                raise ValueError("Sample source changed after reuse was initialized")
            return {"compatible": row[1], **json.loads(row[2])}
        rejected = 0
        accepted = 0
        with self.db:
            for wid, doi, field, year, raw in candidates(source, plan):
                record = json.loads(raw)
                pub = record["publication"]
                if not reusable_record(record, plan, wid, field, year) or doi != pub.get("doi"):
                    rejected += 1
                    continue
                self.db.execute(
                    "INSERT INTO definitive_origins VALUES (?,?,?,?,?,?,?)",
                    (
                        wid,
                        doi,
                        field,
                        year,
                        pub["collected_utc"],
                        metadata_fingerprint(record, source_common=True),
                        scope_fingerprint(pub),
                    ),
                )
                accepted += 1
            diagnostic = {"incompatible": rejected}
            self.db.execute(
                "INSERT INTO definitive_source VALUES (1,?,?,?,?,?)",
                (str(source), sha256, utc(), accepted, json.dumps(diagnostic)),
            )
        return {"compatible": accepted, **diagnostic}

    def add_coverage(self, field, year, counts):
        self.db.executemany(
            "INSERT INTO definitive_coverage VALUES (?,?,?,?) ON CONFLICT(field,year,metric) "
            "DO UPDATE SET n=n+excluded.n",
            [(field, year, key, value) for key, value in counts.items() if value],
        )

    def retain(self, record, result, canonical, field, year, time):
        wid, _, _, metadata = record
        digest = metadata_fingerprint(metadata)
        self.db.execute(
            "INSERT OR IGNORE INTO definitive_observations VALUES (?,?,?,?,?,?,?,?)",
            (
                wid,
                digest,
                result,
                canonical,
                field,
                year,
                time,
                json.dumps(metadata, ensure_ascii=False),
            ),
        )

    def accept(self, plan, raw, field, year, collected_utc):
        record = prepare_publication(plan, raw, field, year, collected_utc)
        if isinstance(record, str):
            if record in {"outside_field", "outside_year", "outside_types"}:
                raw_id = WORK_ID.fullmatch(str(raw.get("id", "")).strip())
                if raw_id:
                    wid = raw_id[1].upper()
                    source = self.db.execute(
                        "SELECT 1 FROM definitive_origins WHERE id=?", (wid,)
                    ).fetchone()
                    live = self.db.execute("SELECT 1 FROM works WHERE id=?", (wid,)).fetchone()
                    if source or live:
                        observed = {
                            "id": wid,
                            "primary_topic": raw.get("primary_topic"),
                            "type": raw.get("type"),
                            "publication_year": raw.get("publication_year"),
                            "publication_date": raw.get("publication_date"),
                        }
                        digest = stable_sha256(observed)
                        self.db.execute(
                            "INSERT OR IGNORE INTO definitive_observations VALUES (?,?,?,?,?,?,?,?)",
                            (
                                wid,
                                digest,
                                "scope_changed",
                                wid,
                                field,
                                year,
                                collected_utc,
                                json.dumps(observed, ensure_ascii=False),
                            ),
                        )
                        self.add_coverage(field, year, {"scope_changed": 1})
                        return "outside_scope_changed"
            return record

        wid, doi, semantic, metadata = record
        pub = metadata["publication"]
        old = self.db.execute("SELECT metadata,field,year FROM works WHERE id=?", (wid,)).fetchone()
        if old:
            prior = json.loads(old[0])
            if (old[1], old[2]) != (field, year):
                self.add_coverage(field, year, {"scope_changed": 1})
                self.retain(record, "scope_changed", wid, field, year, collected_utc)
                return "duplicate_id_scope_changed"
            elif metadata_fingerprint(prior) != metadata_fingerprint(metadata):
                self.add_coverage(field, year, {"later_version_observed": 1})
                self.retain(record, "later_version", wid, field, year, collected_utc)
            return "duplicate_id"
        alias = self.db.execute(
            "SELECT w.id,w.metadata FROM aliases a JOIN works w ON a.canonical=w.id WHERE a.id=?",
            (wid,),
        ).fetchone()
        if alias:
            if not compatible_doi_version(pub, json.loads(alias[1])["publication"]):
                self.retain(
                    record, "known_alias_identity_changed", alias[0], field, year, collected_utc
                )
                self.add_coverage(field, year, {"doi_conflict": 1})
                return "duplicate_doi_conflict"
            self.retain(record, "known_doi_alias", alias[0], field, year, collected_utc)
            return "duplicate_id_alias"
        decision = insert_publication(self.db, record, field, year)
        if decision == "duplicate_doi":
            canonical, canonical_metadata = self.db.execute(
                "SELECT id,metadata FROM works WHERE doi=?", (doi,)
            ).fetchone()
            other = json.loads(canonical_metadata)["publication"]
            different = not compatible_doi_version(pub, other)
            self.retain(
                record,
                "doi_conflict" if different else "doi_alias_same_title_type_year",
                canonical,
                field,
                year,
                collected_utc,
            )
            if different:
                self.db.execute("DELETE FROM aliases WHERE id=?", (wid,))
                self.add_coverage(field, year, {"doi_conflict": 1})
                return "duplicate_doi_conflict"
            return decision

        scope = self.db.execute(
            "SELECT fingerprint,scope_fingerprint FROM definitive_origins WHERE id=?", (wid,)
        ).fetchone()
        origin = "new_in_scan"
        if scope is not None:
            if scope[1] != scope_fingerprint(pub):
                origin = "sample_scope_changed"
                self.retain(record, origin, wid, field, year, collected_utc)
            elif scope[0] == metadata_fingerprint(metadata, source_common=True):
                origin = "sample_reobserved_unchanged"
            else:
                origin = "sample_reobserved_modified"
        elif (
            doi is not None
            and self.db.execute("SELECT 1 FROM definitive_origins WHERE doi=?", (doi,)).fetchone()
        ):
            origin = "sample_doi_reobserved_with_different_id"

        flags, _ = oa_indicators(metadata)
        potential_pdf = flags["potential_free_pdf"]
        reason = semantic_exclusion(pub, metadata, plan)
        coverage = {
            "semantic": int(semantic),
            "has_abstract": bool(pub["abstract"]),
            "with_references": bool(metadata["references"]),
            "potential_pdf": potential_pdf is True,
            "pdf_indicator_known": potential_pdf is not None,
            "hosted_pdf_indicated": flags["hosted_openalex_pdf"] is True,
            "locations_truncated": metadata["locations_truncated"] is True,
            "language/" + (pub["language"] or "unknown"): 1,
            origin: 1,
        }
        if reason:
            coverage["semantic_reason/" + reason] = 1
        self.add_coverage(field, year, coverage)
        return decision

    def record_page(
        self, field, year, cursor, next_cursor, timestamp, count, received, accepted, reasons
    ):
        attempt = self.db.execute(
            "SELECT coalesce(max(attempt),0) FROM recoveries WHERE field=? AND year=?",
            (field, year),
        ).fetchone()[0]
        ordinal = self.db.execute(
            "SELECT pages FROM strata WHERE field=? AND year=?", (field, year)
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO definitive_pages VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                field,
                year,
                attempt,
                ordinal,
                timestamp,
                cursor,
                next_cursor,
                count,
                received,
                accepted,
            ),
        )

    def classification_counts(self):
        values = defaultdict(Counter)
        for field, year, kind, n in self.db.execute(
            "SELECT field,year,metric,n FROM definitive_coverage"
        ):
            values[field, year][kind] = n
        return {
            key: (c["semantic"], c["with_references"], c["potential_pdf"])
            for key, c in values.items()
        }

    def progress(self, plan=None):
        result = super().progress(plan)
        coverage = defaultdict(dict)
        for field, year, key, n in self.db.execute(
            "SELECT field,year,metric,n FROM definitive_coverage"
        ):
            coverage[field, year][key] = n
        criteria = defaultdict(list)
        records = self.db.execute("""
            SELECT p.field,p.year,min(p.source_count),max(p.source_count),
                   count(*)-count(p.source_count),min(p.retrieved_utc), max(p.retrieved_utc), count(*)
            FROM definitive_pages p WHERE p.attempt=coalesce(
                (SELECT max(r.attempt) FROM recoveries r WHERE r.field=p.field AND r.year=p.year),0)
            GROUP BY p.field,p.year
        """)
        for field, year, *metrics in records:
            criteria[field, year] = metrics
        for row in result["strata"]:
            key = row["field"], row["year"]
            reason = row["reasons"]
            row["coverage_counts"] = coverage[key]
            row["unique_scan_ids"] = (
                row["received"] - reason.get("invalid_id", 0) - reason.get("scan_repeated_id", 0)
            )
            row["rejected_current_scan"] = sum(
                n
                for code, n in reason.items()
                if not code.startswith(("semantic_", "scan_", "duplicate_"))
                and code != "replay_existing"
            )
            row["duplicates_current_scan"] = sum(
                n for code, n in reason.items() if code.startswith("duplicate_")
            )
            row["replayed_current_scan"] = reason.get("replay_existing", 0)
            if key in criteria:
                low, high, unknown, first, last, pages = criteria[key]
                row.update(
                    provider_count_min=low,
                    provider_count_max=high,
                    pages_without_provider_count=unknown,
                    retrieved_from=first,
                    retrieved_through=last,
                    journal_pages=pages,
                )
                if row["status"] == "exhausted" and (
                    low != high
                    or unknown
                    or row["unique_scan_ids"] != high
                    or any(
                        reason.get(k)
                        for k in (
                            "duplicate_doi_conflict",
                            "duplicate_id_scope_changed",
                            "outside_scope_changed",
                        )
                    )
                ):
                    row["reconciliation"] = "inconsistent"
                    if unknown:
                        row["coverage_detail"] = "missing_provider_count"
                    elif low != high:
                        row["coverage_detail"] = "provider_count_changed_within_scan"
                    elif row["unique_scan_ids"] != high:
                        row["coverage_detail"] = "unique_id_count_mismatch"
                    else:
                        row["coverage_detail"] = "unresolved_identity_conflict"
            elif row["pages"] or row["status"] == "exhausted":
                row.update(reconciliation="inconsistent", coverage_detail="missing_page_journal")
        return result


def guard_disk(path, reserve, *, disk_usage=None):
    result = free_space(path.parent, reserve, **({"disk_usage": disk_usage} if disk_usage else {}))
    if not result["reserve_available"]:
        raise BudgetStop(
            f"Insufficient disk space: {result['free_bytes']} bytes free, reserve {int(reserve)}"
        )
    return result


def runtime_estimate(pages_done, elapsed, remaining_pages):
    speed = pages_done / elapsed if elapsed > 0 and pages_done >= 2 else None
    return {
        "elapsed_seconds": elapsed,
        "pages_per_second": speed,
        "eta_seconds_active_approximate": remaining_pages / speed
        if speed and remaining_pages is not None
        else None,
    }


def status(store, contract, plan_reference):
    store.db.execute("BEGIN")
    try:
        row = store.db.execute(
            "SELECT value FROM settings WHERE key='definitive_identity'"
        ).fetchone()
        if row is None or row[0] != contract.acquisition_identity:
            raise ValueError("The database does not belong to this definitive selection")
        snapshot = store.progress(contract.plan)
        reference = {(r["field"], r["year"]): r for r in plan_reference["strata"]}
        expected = set(contract.plan.strata())
        actual = {(r["field"], r["year"]) for r in snapshot["strata"]}
        for row in snapshot["strata"]:
            key = row["field"], row["year"]
            historical = reference.get(key, {}).get("historical_population")
            row["historical_population"] = historical
            row["provider_minus_characterization"] = (
                row["expected"] - historical
                if (row["expected"] is not None and historical is not None)
                else None
            )
        names = {d["id"]: d["name"] for d in getattr(contract, "scope", {}).get("domains", [])}
        for row in snapshot["strata"]:
            row["field_name"] = names.get(row["field"])
        planned = snapshot["strata"] + [
            {
                "field": field,
                "year": year,
                "reconciliation": "pending_extension",
                "pages": 0,
                "historical_population": reference.get((field, year), {}).get(
                    "historical_population"
                ),
            }
            for field, year in sorted(expected - actual)
        ]
        snapshot["states"] = dict(Counter(r["reconciliation"] for r in planned))
        snapshot["complete"] = actual == expected and all(
            r["reconciliation"] == "reconciled" for r in planned
        )
        snapshot["required_strata"] = len(expected)
        snapshot["missing_checkpoint_strata"] = len(expected - actual)
        demand = []
        for row in planned:
            if row["reconciliation"] == "reconciled":
                continue
            observed = row.get("expected")
            historical = row.get("historical_population")
            target = observed if observed is not None else historical
            if target is None:
                demand.append(None)
            elif row.get("status") == "exhausted" or row["reconciliation"] == "permanent_failure":
                demand.append((target + contract.plan.per_page - 1) // contract.plan.per_page + 1)
            else:
                remaining = max(0, target - row.get("received", 0))
                demand.append(
                    (remaining + contract.plan.per_page - 1) // contract.plan.per_page + 1
                )
        snapshot["remaining_pages_approximate"] = sum(demand) if None not in demand else None
        current = snapshot["latest_run"]
        stat = (
            store.db.execute(
                "SELECT field,year,updated_utc,metrics FROM definitive_live WHERE run_id=?",
                (current["run_id"],),
            ).fetchone()
            if current
            else None
        )
        snapshot["activity"] = (
            {"field": stat[0], "year": stat[1], "last_sampled_utc": stat[2], **json.loads(stat[3])}
            if stat
            else None
        )
        active = next((r for r in snapshot["strata"] if r["reconciliation"] == "processing"), None)
        if active is not None:
            snapshot["processing_stratum"] = {"field": active["field"], "year": active["year"]}
        snapshot["page_count_current_scans"] = sum(r["pages"] for r in snapshot["strata"])
        snapshot["page_count_all_attempts"] = store.db.execute(
            "SELECT count(*) FROM definitive_pages"
        ).fetchone()[0]
        current_origin = store.db.execute(
            "SELECT sha256,accepted,diagnostics FROM definitive_source"
        ).fetchone()
        snapshot["reuse"] = (
            {
                "source_sha256": current_origin[0],
                "compatible_candidates": current_origin[1],
                **json.loads(current_origin[2]),
            }
            if current_origin
            else None
        )
        snapshot["approval_scope_sha256"] = contract.acquisition_identity
        snapshot["unit"] = "publications and OpenAlex requests"
        return snapshot
    finally:
        store.db.rollback()


class Reporter:
    def __init__(self, store, client, run_id, contract, report, emit):
        self.store = store
        self.client = client
        self.run_id = run_id
        self.contract = contract
        self.report = report
        self.emit = emit
        self.started = time.monotonic()
        self.recent = self.started
        self.pages = 0

    def before_page(self, _field, _year):
        guard_disk(self.contract.database, self.contract.operations["min_free_gb"] * GB)

    def after_page(self, field, year):
        self.pages += 1
        if (
            self.pages == 1
            or time.monotonic() - self.recent >= self.contract.operations["report_interval_seconds"]
        ):
            self.update(field, year)

    def update(self, field, year):
        self.recent = time.monotonic()
        snapshot = status(self.store, self.contract, self.report)
        metrics = runtime_estimate(
            self.pages, self.recent - self.started, snapshot["remaining_pages_approximate"]
        )
        metrics["live_quote_before_last_metered_attempt"] = getattr(
            self.client, "last_budget_snapshot", None
        )
        metrics["api"] = self.client.stats.as_dict()
        metrics["pages_in_run"] = self.pages
        path = self.contract.database
        files = (path, path.with_name(path.name + "-wal"))
        size = sum(item.stat().st_size for item in files if item.is_file())
        remaining = snapshot["remaining_pages_approximate"]
        measured_unit = size / snapshot["valid"] if snapshot["valid"] >= 1000 else None
        metrics["storage"] = {
            "database_and_wal_bytes": size,
            "bytes_per_stored_record_observed": measured_unit,
            "projected_bytes_if_observed_size_persists": (
                round(measured_unit * (snapshot["valid"] + remaining * self.contract.plan.per_page))
                if measured_unit is not None and remaining is not None
                else None
            ),
        }
        with self.store.db:
            self.store.db.execute(
                "INSERT OR REPLACE INTO definitive_live VALUES (?,?,?,?,?)",
                (self.run_id, field, year, utc(), json.dumps(metrics)),
            )
        self.emit(
            {
                "field": field,
                "year": year,
                "states": snapshot["states"],
                "pages": snapshot["page_count_all_attempts"],
                "received": snapshot["received"],
                "valid": snapshot["valid"],
                "semantic": snapshot["semantic_eligible"],
                "potential_pdf": snapshot["potential_pdf"],
                "duplicates": snapshot["duplicates"],
                "rejected": snapshot["rejections"],
                **metrics,
            }
        )
