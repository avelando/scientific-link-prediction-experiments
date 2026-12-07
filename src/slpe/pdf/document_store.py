"""Transactional document inventory, checkpoints, attempts and artifact registry."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from slpe.manifest import file_sha256, stable_sha256
from slpe.pdf.document_policy import candidate_document, documented_candidates
from slpe.pdf.document_transfer import DocumentFailure

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS policies(digest TEXT PRIMARY KEY,recorded REAL,rules TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS configurations(digest TEXT PRIMARY KEY,recorded REAL,options TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inventory_cursor(field INTEGER, year INTEGER, proof TEXT, policy TEXT, last_id TEXT,
    done INTEGER, PRIMARY KEY(field,year,proof,policy));
CREATE TABLE IF NOT EXISTS documents(
    id INTEGER PRIMARY KEY, work TEXT NOT NULL, field INTEGER NOT NULL, year INTEGER NOT NULL,
    proof TEXT NOT NULL, policy TEXT NOT NULL, semantic INTEGER, metadata TEXT NOT NULL,
    category TEXT NOT NULL, state TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(work,proof,policy)
);
CREATE INDEX IF NOT EXISTS document_queue ON documents(active,state,field,year,id);
CREATE INDEX IF NOT EXISTS document_strata ON documents(field,year,active,proof,policy);
CREATE TABLE IF NOT EXISTS locations(
    doc INTEGER NOT NULL, locator TEXT NOT NULL, priority INTEGER NOT NULL, source TEXT NOT NULL,
    state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
    details TEXT NOT NULL, PRIMARY KEY(doc,locator)
);
CREATE INDEX IF NOT EXISTS location_queue ON locations(doc,state,retry_at,priority);
CREATE TABLE IF NOT EXISTS attempts(
    id INTEGER PRIMARY KEY, doc INTEGER NOT NULL, locator TEXT NOT NULL, source TEXT NOT NULL,
    started REAL NOT NULL, finished REAL, state TEXT NOT NULL, details TEXT
);
CREATE INDEX IF NOT EXISTS attempts_doc ON attempts(doc,locator);
CREATE TABLE IF NOT EXISTS files(
    digest TEXT PRIMARY KEY, kind TEXT NOT NULL, size INTEGER NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS storage_totals(id INTEGER PRIMARY KEY CHECK(id=1), bytes INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS storage_insert AFTER INSERT ON files WHEN NEW.state='present'
BEGIN UPDATE storage_totals SET bytes=bytes+NEW.size WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS storage_state AFTER UPDATE OF state ON files
BEGIN UPDATE storage_totals SET bytes=bytes+CASE WHEN NEW.state='present' THEN NEW.size ELSE 0 END
    -CASE WHEN OLD.state='present' THEN OLD.size ELSE 0 END WHERE id=1; END;
CREATE TABLE IF NOT EXISTS representations(
    doc INTEGER NOT NULL, locator TEXT NOT NULL, digest TEXT NOT NULL, version TEXT NOT NULL,
    format TEXT NOT NULL, acquired REAL NOT NULL, identity TEXT NOT NULL,
    validation TEXT NOT NULL, text_digest TEXT, quality TEXT, extraction TEXT,
    PRIMARY KEY(doc,locator,digest)
);
CREATE INDEX IF NOT EXISTS representations_digest ON representations(digest);
CREATE INDEX IF NOT EXISTS representation_text ON representations(text_digest);
CREATE TABLE IF NOT EXISTS sources(source TEXT PRIMARY KEY,last REAL NOT NULL,paused_until REAL,
    pause_reason TEXT,utc_day TEXT,requests INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS supplemental(doc INTEGER PRIMARY KEY,time REAL,state TEXT,details TEXT);
CREATE TABLE IF NOT EXISTS deletions(id INTEGER PRIMARY KEY,digest TEXT NOT NULL,requested REAL,state TEXT,completed REAL,
    proof TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS deletion_digest ON deletions(digest,id);
INSERT OR IGNORE INTO storage_totals VALUES(1,0);
"""


def json_data(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def compact_publication(record, semantic):
    pub = record["publication"]
    return {
        k: pub.get(k)
        for k in (
            "work_id",
            "title",
            "doi",
            "language",
            "type",
            "publication_date",
            "publication_year",
            "collected_utc",
        )
    } | {
        "semantic_eligible": bool(semantic),
        "has_bibliographic_references": bool(record.get("references")),
        "open_access": (record.get("open_access") or {}).get("is_oa"),
        "locations_truncated": record.get("locations_truncated"),
    }


def filter_strata(pairs, alias="d"):
    if not pairs:
        return "0", []
    return (
        "(" + " OR ".join(f"({alias}.field=? AND {alias}.year=?)" for _ in pairs) + ")",
        [part for pair in sorted(pairs) for part in pair],
    )


def peak_pmc(now):
    try:
        local = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
        return local.weekday() < 5 and 5 <= local.hour < 21
    except ZoneInfoNotFoundError:
        return True


class Documents:
    def __init__(self, config, *, read_only=False):
        self.config = config
        path = config.paths["database"]
        if read_only:
            self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript(SCHEMA)
            with self.db:
                self.db.execute(
                    "UPDATE locations SET state='policy_pending' WHERE state='pending' "
                    "AND json_extract(details,'$.decision')='pending'"
                )
        self.db.row_factory = sqlite3.Row

    def close(self):
        self.db.close()

    def bind(self, source, *, read_only=False):
        contract = source.contract
        identity = {
            "acquisition_identity": contract.acquisition_identity,
            "bibliography_generation": source.generation,
            "taxonomy_version": contract.scope["taxonomy_version"],
            "selection_sha256": contract.scope["selection_approval_sha256"],
            "bibliography_options": {
                "types": list(contract.plan.types),
                "semantic_languages": list(contract.plan.semantic_languages),
                "min_abstract_tokens": contract.plan.min_abstract_tokens,
                "projection": contract.plan.projection,
            },
            "layout": {k: str(v) for k, v in self.config.layout().items()},
            "priority": {k: self.config.options[k] for k in ("version_order", "prefer_structured")},
        }
        return self.bind_identity(identity, read_only=read_only)

    def bind_identity(self, identity, *, read_only=False):
        row = self.db.execute("SELECT value FROM settings WHERE key='source'").fetchone()
        if row and json.loads(row["value"]) != identity:
            raise ValueError(
                "Document store belongs to another bibliography generation, projection or storage layout"
            )
        if not row and read_only:
            raise ValueError("Document store lacks bibliographic provenance")
        if not read_only:
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO settings VALUES('source',?)", (json_data(identity),)
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO policies VALUES(?,?,?)",
                    (self.config.policy.digest, time.time(), json_data(self.config.policy.rules)),
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO configurations VALUES(?,?,?)",
                    (
                        stable_sha256(self.config.options),
                        time.time(),
                        json_data(self.config.options),
                    ),
                )
        return identity

    def sync_strata(self, proofs):
        with self.db:
            active = self.db.execute(
                "SELECT DISTINCT field,year,proof,policy FROM documents WHERE active=1"
            ).fetchall()
            for f, y, digest, policy in active:
                if proofs.get((f, y)) != digest or policy != self.config.policy.digest:
                    self.db.execute(
                        "UPDATE documents SET active=0 WHERE field=? AND year=? AND proof=? AND policy=?",
                        (f, y, digest, policy),
                    )

    def reopen_interrupted(self):
        with self.db:
            self.db.execute(
                "UPDATE attempts SET state='interrupted',finished=? WHERE state='started'",
                (time.time(),),
            )
            self.db.execute(
                "UPDATE locations SET state='retry',retry_at=0 WHERE state='downloading'"
            )
            self.db.execute("UPDATE documents SET state='queued' WHERE state='downloading'")

    def enqueue(self, source, proofs, *, before_batch=lambda: None, selected_source=None):
        inserted = 0
        cap = self.config.options["max_queue"]
        queued = self.queue_depth()
        selector, args = self.queue_selector(proofs, selected_source)
        with self.db:
            promoted = self.db.execute(
                "UPDATE documents SET state='queued' WHERE id IN (SELECT d.id FROM documents d "
                f"WHERE d.active=1 AND d.state='deferred_capacity' AND {selector} ORDER BY d.id LIMIT ?)",
                [*args, max(0, cap - queued)],
            ).rowcount
        queued += promoted
        policy = self.config.policy
        options = self.config.options
        for (field, year), proof in sorted(proofs.items()):
            cursor_key = (field, year, proof, policy.digest)
            row = self.db.execute(
                "SELECT last_id,done FROM inventory_cursor WHERE (field,year,proof,policy)=(?,?,?,?)",
                cursor_key,
            ).fetchone()
            after = row["last_id"] if row else ""
            if row and row["done"]:
                continue
            while queued < cap:
                before_batch()
                batch = list(
                    source.rows(
                        field, year, after, size=min(options["inventory_batch_size"], cap - queued)
                    )
                )
                if not source.current(field, year, proof):
                    break
                with self.db:
                    for work, semantic, metadata in batch:
                        candidates, duplicate = documented_candidates(
                            metadata, policy, options["version_order"], options["prefer_structured"]
                        )
                        compact = compact_publication(metadata, semantic)
                        compact["duplicate_locations"] = duplicate
                        allowed = any(x.decision == "allowed" for x in candidates)
                        catalog = any(x.decision == "catalog_required" for x in candidates)
                        hosted_only = bool(
                            candidates and all(x.source == "openalex_content" for x in candidates)
                        )
                        category = (
                            "authorized_location"
                            if allowed
                            else "catalog_rights_pending"
                            if catalog
                            else "hosted_metered_only"
                            if hosted_only
                            else "source_pending"
                            if any(x.decision == "pending" for x in candidates)
                            else "blocked_policy"
                            if candidates
                            else "locations_incomplete"
                            if compact["locations_truncated"]
                            else "no_location_known"
                        )
                        selectable = (allowed or catalog) and (
                            not selected_source
                            or any(
                                c.source == selected_source
                                and c.decision in {"allowed", "catalog_required"}
                                for c in candidates
                            )
                        )
                        state = (
                            "queued"
                            if selectable
                            else "deferred_capacity"
                            if allowed or catalog
                            else "not_eligible"
                        )
                        result = self.db.execute(
                            """INSERT OR IGNORE INTO documents
                            (work,field,year,proof,policy,semantic,metadata,category,state)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
                            (
                                work,
                                field,
                                year,
                                proof,
                                policy.digest,
                                semantic,
                                json_data(compact),
                                category,
                                state,
                            ),
                        )
                        if result.rowcount:
                            self.add_locations(result.lastrowid, candidates)
                            if selectable and not self.reuse_current_representation(
                                result.lastrowid
                            ):
                                queued += 1
                            inserted += 1
                        after = work
                    self.db.execute(
                        "INSERT OR REPLACE INTO inventory_cursor VALUES(?,?,?,?,?,?)",
                        (*cursor_key, after, int(not batch)),
                    )
                if not batch:
                    break
            if queued >= cap:
                break
        return {"new_publications": inserted, "queued": queued, "capacity": cap}

    def queue_depth(self):
        return self.db.execute(
            "SELECT count(*) FROM documents WHERE active=1 AND state IN ('queued','downloading','retry')"
        ).fetchone()[0]

    def queue_selector(self, pairs, selected_source):
        where, args = filter_strata(pairs)
        if selected_source:
            where += " AND EXISTS(SELECT 1 FROM locations l WHERE l.doc=d.id AND l.source=? AND l.state IN ('pending','retry'))"
            args.append(selected_source)
        return where, args

    def defer_other_queue(self, pairs, selected_source):
        where, args = self.queue_selector(pairs, selected_source)
        with self.db:
            self.db.execute(
                "UPDATE documents AS d SET state='deferred_capacity' WHERE d.active=1 "
                f"AND d.state IN ('queued','retry') AND NOT ({where})",
                args,
            )

    def reuse_current_representation(self, doc):

        row = self.db.execute(
            """
            SELECT r.*, f.kind, f.state AS raw_state
            FROM documents current JOIN documents original ON original.work=current.work
                AND original.proof=current.proof AND original.id!=current.id
            JOIN representations r ON r.doc=original.id JOIN files f ON f.digest=r.digest
            JOIN locations l ON l.doc=current.id AND l.locator=r.locator
            WHERE current.id=? AND l.state='pending' AND r.quality='usable'
                AND json_extract(r.extraction,'$.processing_digest')=?
            ORDER BY l.priority,r.acquired LIMIT 1
        """,
            (doc, self.config.processing_digest),
        ).fetchone()
        if (
            not row
            or file_sha256(object_path(self.config, row["text_digest"], "jsonl.gz"))
            != row["text_digest"]
        ):
            return False
        if (
            row["raw_state"] == "present"
            and file_sha256(object_path(self.config, row["digest"], row["kind"])) != row["digest"]
        ):
            return False
        self.db.execute(
            """INSERT INTO representations
            SELECT ?,locator,digest,version,format,acquired,identity,validation,text_digest,quality,extraction
            FROM representations WHERE (doc,locator,digest)=(?,?,?)""",
            (doc, row["doc"], row["locator"], row["digest"]),
        )
        self.db.execute(
            "UPDATE locations SET state='reused_verified' WHERE doc=? AND locator=?",
            (doc, row["locator"]),
        )
        self.update_job(doc)
        return (
            self.db.execute("SELECT state FROM documents WHERE id=?", (doc,)).fetchone()[0]
            == "complete"
        )

    def add_locations(self, doc, candidates):
        self.db.executemany(
            """INSERT OR IGNORE INTO locations(doc,locator,priority,source,state,details)
            VALUES(?,?,?,?,?,?)""",
            [
                (
                    doc,
                    x.identity,
                    idx,
                    x.source,
                    {"allowed": "pending", "catalog_required": "pending",
                     "pending": "policy_pending"}.get(x.decision, x.decision),
                    json_data(candidate_document(x)),
                )
                for idx, x in enumerate(candidates)
            ],
        )

    def next_work(self, pairs, *, selected_source=None, skip_groups=()):
        where, params = filter_strata(pairs)
        now = time.time()
        statement = f"""SELECT d.*,l.locator,l.source AS location_source,l.attempts,l.details
            FROM documents d JOIN locations l ON l.doc=d.id LEFT JOIN sources s ON s.source=l.source
            WHERE d.active=1 AND d.state IN ('queued','retry') AND {where}
                AND l.state IN ('pending','retry') AND l.retry_at <= ?
                AND coalesce(s.paused_until,0) <= ?"""
        params += [now, now]
        if selected_source:
            statement += " AND l.source=?"
            params.append(selected_source)
        for field, year in skip_groups:
            if field is not None:
                statement += (
                    " AND NOT (d.field=?" + (" AND d.year=?" if year is not None else "") + ")"
                )
                params.extend([field] if year is None else [field, year])
            elif year is not None:
                statement += " AND d.year!=?"
                params.append(year)
        return self.db.execute(
            statement + " ORDER BY d.id,l.priority,l.locator LIMIT 1", params
        ).fetchone()

    def begin_attempt(self, item):
        with self.db:
            self.db.execute("UPDATE documents SET state='downloading' WHERE id=?", (item["id"],))
            self.db.execute(
                "UPDATE locations SET state='downloading',attempts=attempts+1 WHERE doc=? AND locator=?",
                (item["id"], item["locator"]),
            )
            return self.db.execute(
                "INSERT INTO attempts(doc,locator,source,started,state) VALUES(?,?,?,?,'started')",
                (item["id"], item["locator"], item["location_source"], time.time()),
            ).lastrowid

    def settle(self, item, attempt, state, detail, *, retry_at=0):
        self.db.execute(
            "UPDATE locations SET state=?,retry_at=? WHERE doc=? AND locator=?",
            (state, retry_at, item["id"], item["locator"]),
        )
        self.db.execute(
            "UPDATE attempts SET state=?,details=?,finished=? WHERE id=?",
            (state, json_data(detail), time.time(), attempt),
        )
        self.update_job(item["id"])

    def update_job(self, doc):
        preferred = self.db.execute(
            """SELECT 1 FROM representations r JOIN documents d ON d.id=r.doc WHERE r.doc=?
            AND r.identity IN ('compatible','confirmed') AND r.quality='usable'
            AND NOT EXISTS(SELECT 1 FROM representations a JOIN documents other ON other.id=a.doc
                WHERE a.digest=r.digest AND other.work!=d.work) LIMIT 1""",
            (doc,),
        ).fetchone()
        waiting = self.db.execute(
            "SELECT state FROM locations WHERE doc=? AND state IN ('pending','retry') "
            "ORDER BY state LIMIT 1",
            (doc,),
        ).fetchone()
        version_waiting = self.db.execute(
            """SELECT 1 FROM locations WHERE doc=?
            AND source IN ('pmc_cloud','arxiv_oai','arxiv_gcs') AND state IN ('pending','retry') LIMIT 1""",
            (doc,),
        ).fetchone()
        raw = self.db.execute(
            "SELECT 1 FROM representations WHERE doc=? LIMIT 1", (doc,)
        ).fetchone()
        state = (
            "complete"
            if preferred and not version_waiting
            else "queued"
            if waiting and waiting[0] == "pending"
            else "retry"
            if waiting
            else "validated_limited"
            if raw
            else "alternatives_exhausted"
        )
        self.db.execute("UPDATE documents SET state=? WHERE id=?", (state, doc))

    def rate_gate(self, source, now=time.time, nap=time.sleep):
        current = now()
        global_rate = self.config.options["global_interval_seconds"]
        gap = self.config.policy.rules[source]["minimum_interval_seconds"]
        row = self.db.execute(
            "SELECT last,paused_until,utc_day,requests FROM sources WHERE source=?", (source,)
        ).fetchone()
        last_global = self.db.execute("SELECT max(last) FROM sources").fetchone()[0] or 0.0
        if row is not None and row[1] and row[1] > current:
            raise DocumentFailure("source_suspended", temporary=True, retry_after=row[1] - current)
        today = datetime.fromtimestamp(current, timezone.utc).date().isoformat()
        requests = row[3] if row is not None and row[2] == today else 0
        if source == "pmc" and requests >= 100 and peak_pmc(current):
            raise DocumentFailure(
                "pmc_peak_volume_limit", temporary=True, retry_after=3600, defer_source=True
            )
        wait = max(last_global + global_rate, (row[0] if row else 0.0) + gap) - current
        if wait > 0:
            nap(wait)
        with self.db:
            self.db.execute(
                """INSERT INTO sources VALUES(?,?,NULL,NULL,?,?)
                ON CONFLICT(source) DO UPDATE SET last=excluded.last,utc_day=excluded.utc_day,requests=excluded.requests""",
                (source, now(), today, requests + 1),
            )

    def suspend_source(self, source, until, reason):
        self.db.execute(
            """INSERT INTO sources VALUES(?,0,?,?,NULL,0) ON CONFLICT(source)
            DO UPDATE SET paused_until=max(coalesce(paused_until,0),excluded.paused_until),pause_reason=excluded.pause_reason""",
            (source, until, reason),
        )

    def bytes_present(self):
        return self.db.execute("SELECT bytes FROM storage_totals WHERE id=1").fetchone()[0]

    def file_entry(self, digest, kind, size):
        self.db.execute(
            """INSERT INTO files VALUES(?,?,?,'present') ON CONFLICT(digest)
            DO UPDATE SET state='present'""",
            (digest, kind, size),
        )

    def recover(self, pairs, *, source=None, work=None, failures=("retry", "failed")):
        where, params = filter_strata(pairs)
        params.extend(failures)
        condition = f"""d.active=1 AND {where} AND l.state IN ({",".join("?" for _ in failures)})"""
        if source:
            condition += " AND l.source=?"
            params.append(source)
        if work:
            condition += " AND d.work=?"
            params.append(work)
        query = f"""SELECT l.doc,l.locator FROM locations l JOIN documents d ON d.id=l.doc
            WHERE {condition} AND d.state!='complete'"""
        n = 0
        # Keyset batches keep selective recovery bounded even over a large stratum.
        first = 0
        while True:
            rows = self.db.execute(
                query + " AND l.doc>? ORDER BY l.doc LIMIT 1000", [*params, first]
            ).fetchall()
            if not rows:
                return n
            with self.db:
                for doc, locator in rows:
                    self.db.execute(
                        "UPDATE locations SET state='pending',attempts=0,retry_at=0 WHERE doc=? AND locator=?",
                        (doc, locator),
                    )
                    self.update_job(doc)
                    n += 1
            # Matched states were changed in this batch. Leave the final publication eligible for remaining matches.
            first = max(0, rows[-1][0] - 1)


def object_path(config, digest, kind):
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or kind not in {"pdf", "xml", "jsonl.gz"}:
        raise ValueError("Invalid artifact key")
    root = config.paths["text_root" if kind == "jsonl.gz" else "pdf_root"]
    path = root / digest[:2] / f"{digest}.{kind}"
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Artifact path escapes storage root")
    return path
