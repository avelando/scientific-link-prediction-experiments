"""Transactional OpenAlex bibliography and resumable cursor acquisition."""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote
from uuid import uuid4

from slpe.collection import WORKS_SELECT
from slpe.collection.schema import normalize_work
from slpe.logging_utils import redact
from slpe.manifest import stable_sha256
from slpe.openalex.budget import Budget, BudgetStop, money
from slpe.openalex.client import OpenAlexError, OpenAlexTemporaryError

__all__ = ["Acquisition", "AcquisitionBudget", "Bibliography", "Budget", "BudgetStop",
           "corpus_lock"]

SELECT = (
    WORKS_SELECT + ",open_access,best_oa_location,primary_location,locations,locations_count,"
    "has_content,content_urls,ids"
)
WORK_ID = re.compile(r"(?:https?://openalex\.org/)?(W[0-9]+)", re.IGNORECASE)
DOI = re.compile(r"10\.\d{4,9}/\S+")


@dataclass(frozen=True)
class Acquisition:
    fields: tuple[int, ...]
    year_min: int
    year_max: int
    mode: str
    types: tuple[str, ...]
    languages: tuple[str, ...] = ()
    require_abstract: bool = False
    require_references: bool = False
    min_abstract_tokens: int = 20
    semantic_languages: tuple[str, ...] = ("en",)
    per_page: int = 100
    target: int | None = None
    target_per_field: int | None = None
    target_per_year: int | None = None
    target_per_field_year: int | None = None

    semantic_target: int | None = None
    semantic_target_per_field: int | None = None
    semantic_target_per_year: int | None = None
    semantic_target_per_field_year: int | None = None
    include_characterization_metadata: bool = False
    definitive_metadata: bool = False
    include_authorships: bool = False

    @property
    def projection(self):
        if self.definitive_metadata:
            return SELECT + ",cited_by_count,updated_date" + (
                ",authorships,is_authors_truncated" if self.include_authorships else ""
            )
        return SELECT + ",cited_by_count" if self.include_characterization_metadata else SELECT

    def objectives(self):
        scopes = ("global", "field", "year", "field_year")
        for purpose, prefix in (("bibliography", ""), ("semantic", "semantic_")):
            names = ("target", "target_per_field", "target_per_year", "target_per_field_year")
            for scope, name in zip(scopes, names, strict=True):
                limit = getattr(self, prefix + name)
                if limit is not None:
                    yield purpose, scope, limit

    def __post_init__(self):
        if not self.fields or len(set(self.fields)) != len(self.fields) or min(self.fields) <= 0:
            raise ValueError("Supply distinct positive OpenAlex field IDs")
        if not 1 <= self.year_min <= self.year_max <= 9999 or not 1 <= self.per_page <= 100:
            raise ValueError("Invalid year range or page size (1–100)")
        if self.min_abstract_tokens < 1:
            raise ValueError("min_abstract_tokens must be positive")
        targets = list(self.objectives())
        if self.mode not in {"exhaustive", "target"}:
            raise ValueError("Choose exhaustive or target acquisition explicitly")
        if bool(targets) != (self.mode == "target"):
            raise ValueError("Target mode needs targets; exhaustive mode needs none")
        if len({purpose for purpose, _, _ in targets}) != len(targets):
            raise ValueError("Specify one scope for each document purpose")
        if any(type(limit) is not int or limit <= 0 for _, _, limit in targets):
            raise ValueError("Acquisition targets must be positive integers")
        for token in (*self.types, *self.languages, *self.semantic_languages):
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", token):
                raise ValueError("Invalid type or language code")

    def strata(self):
        return [(f, y) for y in range(self.year_min, self.year_max + 1)
                for f in sorted(self.fields)]

    def ordered_strata(self):
        if not self.definitive_metadata:
            return self.strata()
        return [(field, year) for field in self.fields for year in range(self.year_min, self.year_max + 1)]

    def filters(self, field, year):
        clauses = [f"primary_topic.field.id:{field}", f"publication_year:{year}"]
        if self.definitive_metadata:
            clauses.extend([f"from_publication_date:{year}-01-01", f"to_publication_date:{year}-12-31"])
        for name, values in (("type", self.types), ("language", self.languages)):
            if values:
                clauses.append(name + ":" + "|".join(values))
        return ",".join(clauses)


class CursorRepeated(OpenAlexError):
    """The pagination cycle cannot be continued from the current cursor."""


class AcquisitionBudget:
    """Check live pricing and reserve the upper bound before each actual attempt."""

    def __init__(self, client, store, budget, run_id):
        self.client = client
        self.store = store
        self.budget = budget
        self.run_id = run_id
        self.attempts = 0
        self.reserved = Decimal(0)

    def __call__(self, path):
        if path == "rate-limit":
            self.reserve(path, Decimal(0))
            return
        if path != "works":
            raise BudgetStop("Budget is configured for bibliographic listing only")
        data = self.client.get("rate-limit").get("rate_limit")
        if not isinstance(data, dict):
            raise BudgetStop("Missing live rate-limit information")
        costs = data.get("endpoint_costs_usd")
        price = money(costs.get("list") if isinstance(costs, dict) else None)
        day_limit = money(data.get("daily_budget_usd"))
        used = money(data.get("daily_used_usd"))
        remaining = money(data.get("daily_remaining_usd"))
        if self.budget.free_only and (
            money(data.get("prepaid_balance_usd")) != 0
            or day_limit > money(self.budget.free_tier_usd)
        ):
            raise BudgetStop("Free-only collection requires a verified free account without prepaid balance")
        if price > remaining:
            raise BudgetStop("OpenAlex daily budget is exhausted")
        if self.budget.daily_usd is not None and used + price > money(self.budget.daily_usd):
            raise BudgetStop("Configured daily budget reached")
        self.reserve(path, price)

    def reserve(self, path, price):
        with self.store.db:
            if self.budget.request_limit is not None and self.attempts >= self.budget.request_limit:
                raise BudgetStop("Configured request limit reached")
            if self.budget.run_usd is not None and self.reserved + price > money(self.budget.run_usd):
                raise BudgetStop("Configured execution budget reached")
            self.store.db.execute(
                "INSERT INTO requests VALUES (?, ?, ?, ?)",
                (self.run_id, path, str(price), datetime.now(timezone.utc).isoformat()),
            )
        self.attempts += 1
        self.reserved += price


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strata (
    field INTEGER, year INTEGER, cursor TEXT, status TEXT NOT NULL DEFAULT 'pending',
    received INTEGER NOT NULL DEFAULT 0, accepted INTEGER NOT NULL DEFAULT 0,
    expected INTEGER, last_expected INTEGER, pages INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(field, year)
);
CREATE TABLE IF NOT EXISTS visited (
    field INTEGER, year INTEGER, cursor TEXT, PRIMARY KEY(field, year, cursor)
);
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY, doi TEXT UNIQUE, field INTEGER NOT NULL, year INTEGER NOT NULL,
    semantic INTEGER NOT NULL, metadata TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS works_by_field_year ON works(field, year, id);
CREATE TABLE IF NOT EXISTS aliases (id TEXT PRIMARY KEY, canonical TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reasons (
    field INTEGER, year INTEGER, reason TEXT, n INTEGER NOT NULL,
    PRIMARY KEY(field, year, reason)
);
CREATE INDEX IF NOT EXISTS works_semantic_scope ON works(semantic,field,year);
CREATE TABLE IF NOT EXISTS semantic_counts (
    field INTEGER, year INTEGER, n INTEGER NOT NULL, PRIMARY KEY(field,year)
);
CREATE TABLE IF NOT EXISTS scan_ids (
    field INTEGER, year INTEGER, work_id TEXT, PRIMARY KEY(field,year,work_id)
);
CREATE TABLE IF NOT EXISTS recoveries (
    attempt INTEGER PRIMARY KEY, field INTEGER NOT NULL, year INTEGER NOT NULL,
    started TEXT NOT NULL, previous_scan TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stratum_faults (
    field INTEGER, year INTEGER, kind TEXT, detail TEXT, utc TEXT, PRIMARY KEY(field,year)
);
CREATE TABLE IF NOT EXISTS requests (run_id TEXT, endpoint TEXT, price TEXT, utc TEXT);
CREATE INDEX IF NOT EXISTS requests_by_run ON requests(run_id);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, started TEXT NOT NULL, status TEXT NOT NULL,
    manifest_path TEXT NOT NULL, detail TEXT, api_stats TEXT
);
"""


@contextmanager
def corpus_lock(path):
    """Serialize acquisition against a corpus even before checkpoint initialization."""
    with closing(sqlite3.connect(str(path) + ".lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        yield


def accept_publication(db, plan, raw, field, year, collected_utc):
    match = WORK_ID.fullmatch(str(raw.get("id", "")).strip())
    if not match:
        return "invalid_id"
    work_id = match[1].upper()
    if db.execute("SELECT 1 FROM works WHERE id=?", (work_id,)).fetchone():
        return "duplicate_id"
    if db.execute("SELECT 1 FROM aliases WHERE id=?", (work_id,)).fetchone():
        return "duplicate_id_alias"
    record = prepare_publication(plan, raw, field, year, collected_utc)
    return record if isinstance(record, str) else insert_publication(db, record, field, year)


def prepare_publication(plan, raw, field, year, collected_utc):
    match = WORK_ID.fullmatch(str(raw.get("id", "")).strip())
    if not match:
        return "invalid_id"
    work_id = match[1].upper()
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        return "invalid_title"
    try:
        pub_date = date.fromisoformat(raw.get("publication_date") or "")
    except (TypeError, ValueError):
        return "invalid_date"
    if pub_date.year != year or raw.get("publication_year") != year:
        return "outside_year"
    if not isinstance(raw.get("primary_topic"), dict):
        return "no_primary_topic"
    inverted = raw.get("abstract_inverted_index")
    malformed_abstract = inverted is not None and (
        not isinstance(inverted, dict) or any(
            positions is not None and not isinstance(positions, list)
            for positions in inverted.values()
        )
    )
    refs = raw.get("referenced_works")
    candidates = refs if isinstance(refs, list) else []
    valid_refs = sorted({
        ref[1].upper() for value in candidates if isinstance(value, str)
        if (ref := WORK_ID.fullmatch(value)) and ref[1].upper() != work_id
    })
    topics = raw.get("topics")
    work = normalize_work({
        **raw, "id": work_id, "referenced_works": valid_refs,
        "abstract_inverted_index": None if malformed_abstract else inverted,
        "topics": topics if isinstance(topics, list) else [],
    }, collected_utc=collected_utc)
    pub = work.publication
    if pub["primary_field_id"] != field:
        return "outside_field"
    if plan.types and pub["type"] not in plan.types:
        return "outside_types"
    if plan.languages and pub["language"] not in plan.languages:
        return "outside_languages"
    usable_abstract = (pub["abstract_tokens"] >= plan.min_abstract_tokens
                       and not pub["abstract_collisions"])
    definitive = getattr(plan, "definitive_metadata", False)
    if definitive:
        usable_abstract = (usable_abstract and not malformed_abstract
                           and not pub["abstract_invalid_positions"] and not pub["abstract_truncated"])
    if plan.require_abstract and not usable_abstract:
        return "missing_or_short_abstract"
    if plan.require_references and not work.references:
        return "missing_references"
    doi = unquote(pub["doi"] or "").strip().lower()
    doi = doi if DOI.fullmatch(doi) else None
    pub["doi"] = doi
    semantic = usable_abstract and (
        not plan.semantic_languages or pub["language"] in plan.semantic_languages
    )
    metadata = {
        "publication": pub, "topics": work.topics, "references": work.references,
        "primary_topic": raw["primary_topic"],
        **({"cited_by_count": raw.get("cited_by_count")}
           if "cited_by_count" in raw else {}),
        "abstract_index_malformed": malformed_abstract,
        "invalid_or_duplicate_reference_ids": len(candidates) - len(valid_refs),
        **{field: raw.get(field) for field in (
            "open_access", "best_oa_location", "primary_location", "locations",
            "locations_count", "has_content", "content_urls", "ids",
        )},
    }
    if definitive:
        declared = raw.get("locations_count")
        locations = raw.get("locations")
        metadata.update(
            abstract_inverted_index=inverted if not malformed_abstract else None,
            topics_openalex=topics if isinstance(topics, list) else [],
            openalex_updated_date=raw.get("updated_date"),
            locations_truncated=(declared > len(locations)
                                 if type(declared) is int and isinstance(locations, list) else None),
            cited_by_count_as_of=collected_utc if type(raw.get("cited_by_count")) is int else None,
        )
        if plan.include_authorships:
            # Keep links and roles; raw unstructured affiliations are not used by these experiments.
            source = raw.get("authorships")
            metadata["authorships"] = [
                {key: row[key] for key in ("author_position", "author", "institutions", "is_corresponding")
                 if key in row} for row in source if isinstance(row, dict)
            ] if isinstance(source, list) else None
            metadata["is_authors_truncated"] = raw.get("is_authors_truncated")
    return work_id, doi, semantic, metadata


def insert_publication(db, record, field, year):
    work_id, doi, semantic, metadata = record
    if doi is not None:
        canonical = db.execute("SELECT id FROM works WHERE doi=?", (doi,)).fetchone()
        if canonical:
            db.execute("INSERT INTO aliases VALUES (?,?)", (work_id, canonical[0]))
            return "duplicate_doi"
    db.execute(
        "INSERT INTO works VALUES (?,?,?,?,?,?)",
        (work_id, doi, field, year, int(semantic), json.dumps(metadata, ensure_ascii=False)),
    )
    return "accepted"

class Bibliography:
    def __init__(self, path, plan=None, *, extend=False):
        if plan is None:
            self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        else:
            self.db = sqlite3.connect(path, timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
        self.db.row_factory = sqlite3.Row
        try:
            if plan is None:
                if self.db.execute("SELECT 1 FROM settings WHERE key='identity'").fetchone() is None:
                    raise ValueError("Uninitialized bibliography")
                return
            self.db.executescript(SCHEMA)
            identity_plan = {key: value for key, value in asdict(plan).items()
                             if not (key.startswith("semantic_target") and value is None)
                             and not (key in {"include_characterization_metadata", "definitive_metadata",
                                              "include_authorships"} and not value)}
            if plan.definitive_metadata:
                identity_plan["fields"] = sorted(plan.fields)
            if plan.mode == "exhaustive":
                for key in ("year_min", "year_max"):
                    identity_plan.pop(key)
            identity = stable_sha256({"schema": 1, "plan": identity_plan, "select": plan.projection})
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO settings VALUES ('identity', ?)", (identity,)
                )
                saved, = self.db.execute(
                    "SELECT value FROM settings WHERE key = 'identity'"
                ).fetchone()
                if saved != identity:
                    raise ValueError("Acquisition options differ from this checkpoint; use its original plan")
                self.db.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('plan', ?)",
                    (json.dumps(asdict(plan)),),
                )
                self.db.execute("INSERT OR IGNORE INTO settings VALUES ('generation', ?)",
                                (uuid4().hex,))
                existing = {tuple(row) for row in self.db.execute("SELECT field,year FROM strata")}
                requested = set(plan.strata())
                if existing and existing != requested and not (
                    extend and plan.mode == "exhaustive" and existing < requested
                ):
                    raise ValueError("Use extend with an exhaustive period that contains the original period")
                self.db.execute(
                    "INSERT OR IGNORE INTO semantic_counts "
                    "SELECT field,year,count(*) FROM works WHERE semantic=1 GROUP BY field,year"
                )
                self.db.executemany(
                    "INSERT OR IGNORE INTO strata(field,year,cursor) VALUES (?,?, '*')",
                    plan.strata(),
                )
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def reserve_request(self, run_id, endpoint, price):
        with self.db:
            self.db.execute(
                "INSERT INTO requests VALUES (?,?,?,?)",
                (run_id, endpoint, str(price), datetime.now(timezone.utc).isoformat()),
            )

    def start_run(self, run_id, started, manifest_path):
        with self.db:
            self.db.execute(
                "UPDATE runs SET status='interrupted',detail='Previous process did not finish' "
                "WHERE status='running'"
            )
            self.db.execute(
                "UPDATE stratum_faults SET kind='interrupted',detail='Previous process did not finish' "
                "WHERE kind='processing'"
            )
            self.db.execute("INSERT INTO runs VALUES (?,?,'running',?,NULL,NULL)",
                            (run_id, started, str(manifest_path)))

    def finish_run(self, run_id, status, detail, api_stats):
        with self.db:
            self.db.execute("UPDATE runs SET status=?,detail=?,api_stats=? WHERE run_id=?",
                            (status, detail, json.dumps(api_stats), run_id))

    @staticmethod
    def scope_key(scope, field, year):
        return {
            "global": (), "field": (field,), "year": (year,), "field_year": (field, year),
        }[scope]

    def goal_rows(self, plan, strata):
        goals = []
        if plan is None:
            return goals
        for purpose, scope, target in plan.objectives():
            counts = Counter()
            for row in strata:
                key = self.scope_key(scope, row["field"], row["year"])
                counts[key] += row["semantic_eligible" if purpose == "semantic" else "accepted"]
            goals.extend(
                {"purpose": purpose, "scope": scope, "group": key, "target": target,
                 "accepted": n, "deficit": max(0, target - n)}
                for key, n in sorted(counts.items())
            )
        return goals

    def classification_counts(self):
        return {
            (f, y): (semantic or 0, bib or 0, pdf or 0)
            for f, y, semantic, bib, pdf in self.db.execute("""
                SELECT field,year,sum(semantic),
                    sum(json_array_length(metadata,'$.references')>0),
                    sum(coalesce(
                        json_extract(metadata,'$.best_oa_location.pdf_url') IS NOT NULL
                        OR json_extract(metadata,'$.primary_location.pdf_url') IS NOT NULL
                        OR json_extract(metadata,'$.has_content.pdf')=1
                        OR json_extract(metadata,'$.content_urls.pdf') IS NOT NULL
                        OR EXISTS (SELECT 1 FROM json_each(metadata,'$.locations')
                                   WHERE type='object'
                                   AND json_extract(value,'$.pdf_url') IS NOT NULL),0))
                FROM works GROUP BY field,year
            """)
        }

    def progress(self, plan=None):
        strata = [dict(row) for row in self.db.execute(
            "SELECT field,year,status,cursor,received,accepted,expected,last_expected,pages "
            "FROM strata ORDER BY year,field"
        )]
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        fault = {
            (r["field"], r["year"]): dict(r) for r in self.db.execute("SELECT * FROM stratum_faults")
        } if "stratum_faults" in tables else {}
        recovery = defaultdict(list)
        if "recoveries" in tables:
            for f, y, started, previous in self.db.execute(
                "SELECT field,year,started,previous_scan FROM recoveries ORDER BY attempt"
            ):
                recovery[f, y].append({"started": started, "previous_scan": json.loads(previous)})
        classifications = self.classification_counts()
        by_stratum = defaultdict(Counter)
        for f, y, reason, n in self.db.execute("SELECT field,year,reason,n FROM reasons"):
            by_stratum[f, y][reason] = n
        reasons = Counter()
        for row in strata:
            key = row["field"], row["year"]
            category = by_stratum[key]
            reasons.update(category)
            prior = recovery[key]
            duplicate_ids = max(category["scan_repeated_id"],
                                0 if prior else category["duplicate_id"] +
                                category["duplicate_id_alias"])
            sem, bib, pdf = classifications.get(key, (0, 0, 0))
            row.update(semantic_eligible=sem, with_references=bib, potential_pdf=pdf,
                       duplicate_ids=duplicate_ids, reasons=dict(category), recoveries=prior,
                       fault=fault.get(key))
            row["source_coverage"] = row["received"] / row["expected"] if row["expected"] else None
            counts = (row["expected"], row["last_expected"])
            inconsistent = duplicate_ids or any(n is not None and n != row["received"] for n in counts)
            if counts[0] != counts[1] and all(n is not None for n in counts):
                row["coverage_detail"] = "source_count_changed"
            elif duplicate_ids:
                row["coverage_detail"] = "repeated_ids_or_cross_stratum"
            elif inconsistent:
                row["coverage_detail"] = "source_count_mismatch"
            if prior and row["status"] == "exhausted":
                missing = self.db.execute("""
                    SELECT count(*) FROM works w WHERE w.field=? AND w.year=?
                    AND NOT EXISTS (SELECT 1 FROM scan_ids s WHERE s.field=w.field
                        AND s.year=w.year AND s.work_id=w.id)
                """, key).fetchone()[0]
                row["retained_missing_current_scan"] = missing
                if missing:
                    inconsistent = True
                    row["coverage_detail"] = "retained_ids_not_seen_in_new_scan"
            if row["fault"]:
                row["reconciliation"] = row["fault"]["kind"]
            elif row["status"] == "exhausted":
                row["reconciliation"] = "inconsistent" if inconsistent else "reconciled"
            else:
                row["reconciliation"] = row["status"]
        if plan is None:
            saved = self.db.execute("SELECT value FROM settings WHERE key='plan'").fetchone()
            if saved:
                plan = Acquisition(**json.loads(saved[0]))
        run = self.db.execute(
            "SELECT * FROM runs ORDER BY started DESC,run_id DESC LIMIT 1"
        ).fetchone()
        latest = dict(run) if run is not None else None
        if latest and latest["api_stats"] is not None:
            latest["api_stats"] = json.loads(latest["api_stats"])
        return {
            "latest_run": latest,
            "valid": sum(row["accepted"] for row in strata),
            "semantic_eligible": sum(row["semantic_eligible"] for row in strata),
            "with_references": sum(row["with_references"] for row in strata),
            "potential_pdf": sum(row["potential_pdf"] for row in strata),
            "full_text_available": None,
            "received": sum(row["received"] + sum(
                x["previous_scan"]["received"] for x in row["recoveries"]
            ) for row in strata),
            "duplicates": sum(n for key, n in reasons.items() if key.startswith("duplicate_")),
            "rejections": sum(n for key, n in reasons.items() if key not in {"after_target", "replay_existing"}
                              and not key.startswith(("duplicate_", "semantic_", "scan_"))),
            "reasons": {key: n for key, n in reasons.items()
                        if not key.startswith(("semantic_", "scan_"))},
            "semantic_ineligibility": {key: n for key, n in reasons.items()
                                       if key.startswith("semantic_")},
            "targets": self.goal_rows(plan, strata),
            "requests_reserved": self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0],
            "estimated_reserved_usd": str(sum(
                (Decimal(price) for (price,) in self.db.execute("SELECT price FROM requests")),
                Decimal(0),
            )),
            "strata": strata,
        }

    def target_remaining(self, plan, field, year):
        remaining = {}
        for purpose, scope, target in plan.objectives():
            conditions = []
            args = []
            if scope in {"field", "field_year"}:
                conditions.append("field=?")
                args.append(field)
            if scope in {"year", "field_year"}:
                conditions.append("year=?")
                args.append(year)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            query = ("SELECT coalesce(sum(n),0) FROM semantic_counts" if purpose == "semantic"
                     else "SELECT coalesce(sum(accepted),0) FROM strata")
            count = self.db.execute(query + where, args).fetchone()[0]
            remaining[purpose] = max(0, target - count)
        return remaining

    def fault(self, field, year, kind, detail):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO stratum_faults VALUES (?,?,?,?,?)",
                (field, year, kind, detail, datetime.now(timezone.utc).isoformat()),
            )

    def recover(self, selected, plan):
        rows = self.progress(plan)["strata"]
        keys = {(r["field"], r["year"]) for r in rows}
        if selected and not selected <= keys:
            raise ValueError("Selected recovery stratum is absent")
        problems = {"inconsistent", "recoverable_failure", "permanent_failure", "interrupted"}
        selected = selected or {
            (r["field"], r["year"]) for r in rows if r["reconciliation"] in problems
        }
        if not selected:
            raise ValueError("No problematic strata to recover")
        with self.db:
            for row in rows:
                field, year = row["field"], row["year"]
                if (field, year) not in selected or row["reconciliation"] == "pending":
                    continue
                if row["reconciliation"] not in problems:
                    raise ValueError(f"Stratum {field}/{year} is {row['reconciliation']}")
                # An interruption with an intact cursor resumes instead of restarting.
                if row["reconciliation"] in {"interrupted", "recoverable_failure"}:
                    continue
                row.pop("recoveries")
                self.db.execute(
                    "INSERT INTO recoveries(field,year,started,previous_scan) VALUES (?,?,?,?)",
                    (field, year, datetime.now(timezone.utc).isoformat(), json.dumps(row)),
                )
                for table in ("visited", "scan_ids", "reasons", "stratum_faults"):
                    self.db.execute(f"DELETE FROM {table} WHERE field=? AND year=?", (field, year))
                self.db.execute(
                    "UPDATE strata SET cursor='*',status='pending',received=0,pages=0,"
                    "expected=NULL,last_expected=NULL WHERE field=? AND year=?", (field, year),
                )
        return selected

    def accept(self, plan, raw, field, year, collected_utc):
        return accept_publication(self.db, plan, raw, field, year, collected_utc)

    def record_page(self, field, year, cursor, next_cursor, timestamp, count, received, accepted, reasons):
        """Optional scientific journal written in the same transaction as the checkpoint."""

    def commit_page(self, plan, field, year, cursor, remaining, payload):
        meta = payload.get("meta")
        rows = payload.get("results")
        if (not isinstance(meta, dict) or "next_cursor" not in meta
                or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)):
            raise OpenAlexError("Invalid OpenAlex cursor response")
        if plan.definitive_metadata and len(rows) > plan.per_page:
            raise OpenAlexError("OpenAlex returned more records than requested for the page")
        next_cursor = meta["next_cursor"]
        if next_cursor is not None and (not isinstance(next_cursor, str) or not next_cursor):
            raise OpenAlexError("Invalid OpenAlex next cursor")
        count = meta.get("count")
        if count is not None and (type(count) is not int or count < 0):
            raise OpenAlexError("Invalid OpenAlex source count")
        with self.db:
            self.db.execute("INSERT INTO visited VALUES (?,?,?)", (field, year, cursor))
            if next_cursor is not None and self.db.execute(
                "SELECT 1 FROM visited WHERE field=? AND year=? AND cursor=?",
                (field, year, next_cursor),
            ).fetchone():
                raise CursorRepeated("OpenAlex cursor repeated; checkpoint was preserved")
            timestamp = datetime.now(timezone.utc).isoformat()
            reasons = Counter()
            if isinstance(remaining, int):
                remaining = {"bibliography": remaining}
            goals = remaining or {}
            new = Counter()
            recovered = self.db.execute(
                "SELECT 1 FROM recoveries WHERE field=? AND year=? LIMIT 1", (field, year)
            ).fetchone()
            for i, raw in enumerate(rows):
                if goals and all(new[key] >= count for key, count in goals.items()):
                    reasons["after_target"] += len(rows) - i
                    break
                wid = WORK_ID.fullmatch(str(raw.get("id", "")).strip())
                if wid:
                    work_id = wid[1].upper()
                    recorded = self.db.execute(
                        "INSERT OR IGNORE INTO scan_ids VALUES (?,?,?)", (field, year, work_id)
                    )
                    if not recorded.rowcount:
                        reasons["scan_repeated_id"] += 1
                result = self.accept(plan, raw, field, year, timestamp)
                if result == "accepted":
                    new["bibliography"] += 1
                    (semantic, metadata), = self.db.execute(
                        "SELECT semantic,metadata FROM works WHERE id=?", (work_id,)
                    ).fetchall()
                    new["semantic"] += semantic
                    if not semantic:
                        pub = json.loads(metadata)["publication"]
                        reason = ("abstract" if pub["abstract_tokens"] < plan.min_abstract_tokens
                                  or pub["abstract_collisions"] else "language")
                        reasons[f"semantic_ineligible_{reason}"] += 1
                elif recovered and result in {"duplicate_id", "duplicate_id_alias"}:
                    reasons["replay_existing"] += 1
                else:
                    reasons[result] += 1
            accepted = new["bibliography"]
            if new["semantic"]:
                self.db.execute(
                    "INSERT INTO semantic_counts VALUES (?,?,?) ON CONFLICT(field,year) "
                    "DO UPDATE SET n=n+excluded.n", (field, year, new["semantic"]),
                )
            status = "pending"
            if goals and all(new[key] >= count for key, count in goals.items()):
                status = "target_met"
            elif next_cursor is None:
                status = "exhausted"
            self.db.execute("DELETE FROM stratum_faults WHERE field=? AND year=?", (field, year))
            self.db.executemany(
                "INSERT INTO reasons VALUES (?,?,?,?) ON CONFLICT(field,year,reason) "
                "DO UPDATE SET n=n+excluded.n",
                [(field, year, reason, n) for reason, n in reasons.items()],
            )
            self.db.execute(
                "UPDATE strata SET cursor=?, status=?, received=received+?, accepted=accepted+?, "
                "expected=coalesce(expected,?),last_expected=?,pages=pages+1 "
                "WHERE field=? AND year=? AND cursor=?",
                (next_cursor, status, len(rows), accepted, count, count, field, year, cursor),
            )
            self.record_page(field, year, cursor, next_cursor, timestamp, count, len(rows), accepted, reasons)

    def validate_checkpoint(self):
        corrupt = self.db.execute("""
            WITH work_counts AS (
                SELECT field,year,COUNT(*) AS n FROM works GROUP BY field,year
            ), page_counts AS (
                SELECT field,year,COUNT(*) AS n FROM visited GROUP BY field,year
            )
            SELECT s.field,s.year FROM strata s
            LEFT JOIN work_counts w USING(field,year)
            LEFT JOIN page_counts p USING(field,year)
            WHERE s.accepted!=coalesce(w.n,0) OR s.pages!=coalesce(p.n,0)
                OR (s.status='pending' AND s.cursor IS NULL)
                OR (s.status='exhausted' AND s.cursor IS NOT NULL)
                OR (s.status='pending' AND EXISTS (
                    SELECT 1 FROM visited v WHERE v.field=s.field AND v.year=s.year
                    AND v.cursor=s.cursor
                ))
            LIMIT 1
        """).fetchone()
        if corrupt is not None:
            raise ValueError(f"Inconsistent acquisition checkpoint for field {corrupt[0]} "
                             f"and year {corrupt[1]}")

    def collect(self, plan, client, *, selected=None, before_page=None, after_page=None):
        self.validate_checkpoint()
        for field, year in plan.ordered_strata():
            if selected is not None and (field, year) not in selected:
                continue
            replay = selected is not None and self.db.execute(
                "SELECT 1 FROM recoveries WHERE field=? AND year=? LIMIT 1", (field, year)
            ).fetchone()
            while True:
                cursor, status = self.db.execute(
                    "SELECT cursor,status FROM strata WHERE field=? AND year=?", (field, year)
                ).fetchone()
                if status != "pending":
                    break
                if cursor is None:
                    raise ValueError("Inconsistent cursor checkpoint")
                remaining = {} if replay else self.target_remaining(plan, field, year)
                if remaining and not any(remaining.values()):
                    with self.db:
                        self.db.execute(
                            "UPDATE strata SET status='target_met' WHERE field=? AND year=?",
                            (field, year),
                        )
                    break
                self.fault(field, year, "processing", "Fetching source page")
                try:
                    if before_page is not None:
                        before_page(field, year)
                    payload = client.get("works", {
                        "filter": plan.filters(field, year), "select": plan.projection, "cursor": cursor,
                        "per_page": plan.per_page, "sort": "publication_date:asc",
                    })
                    self.commit_page(plan, field, year, cursor, remaining, payload)
                except (KeyboardInterrupt, OpenAlexError, sqlite3.Error, OSError) as exc:
                    if isinstance(exc, CursorRepeated):
                        kind = "inconsistent"
                    elif isinstance(exc, (KeyboardInterrupt, BudgetStop)):
                        kind = "interrupted"
                    elif isinstance(exc, (OpenAlexTemporaryError, sqlite3.Error, OSError)):
                        kind = "recoverable_failure"
                    else:
                        kind = "permanent_failure"
                    self.fault(field, year, kind, redact(str(exc)) or "Interrupted")
                    raise
                if after_page is not None:
                    after_page(field, year)

    def probability_sample(self, size, seed, *, by_field_year=False):
        """Sample IDs uniformly within a verified exhausted bibliography."""
        rng = random.Random(seed)
        strata = (
            [(f, y) for f, y in self.db.execute("SELECT field,year FROM strata ORDER BY field,year")]
            if by_field_year else [(None, None)]
        )
        for field, year in strata:
            where = "WHERE field=? AND year=?" if by_field_year else ""
            args = (field, year) if by_field_year else ()
            count = self.db.execute(f"SELECT COUNT(*) FROM works {where}", args).fetchone()[0]
            n = min(size, count)
            wanted = iter(sorted(rng.sample(range(count), n)))
            pick = next(wanted, None)
            if pick is None:
                continue
            for i, (work_id, work_field, work_year) in enumerate(self.db.execute(
                f"SELECT id,field,year FROM works {where} ORDER BY id", args
            )):
                if i == pick:
                    yield {"work_id": work_id, "field": work_field, "year": work_year,
                           "inclusion_probability": n / count, "frame_size": count,
                           "stratum_size": n}
                    pick = next(wanted, None)
                    if pick is None:
                        break

    def corpus_sha256(self, field=None, *, start=1, end=9999):
        digest = hashlib.sha256()
        rows = self.db.execute(
            "SELECT metadata FROM works WHERE (? IS NULL OR field=?) AND year BETWEEN ? AND ? ORDER BY id",
            (field, field, start, end),
        )
        for (metadata,) in rows:
            digest.update(metadata.encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()

    def iter_publications(self, field, *, semantic=False, start=1, end=9999):
        rows = self.db.execute(
            "SELECT metadata FROM works WHERE field=? AND year BETWEEN ? AND ? "
            "AND (?=0 OR semantic=1) ORDER BY year,id",
            (field, start, end, int(semantic)),
        )
        for (metadata,) in rows:
            yield json.loads(metadata)
