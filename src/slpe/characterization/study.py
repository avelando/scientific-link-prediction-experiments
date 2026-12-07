"""Frozen inputs and resumable query pages for definitive field characterization."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone

from slpe.manifest import file_sha256, sanitized, stable_sha256
from slpe.openalex.client import OpenAlexError

LEVELS = {
    "domains": (),
    "fields": ("domain",),
    "subfields": ("domain", "field"),
    "topics": ("domain", "field", "subfield"),
}
UNKNOWN = "(unknown)"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def identifier(value, level):
    value = value.get("id") if isinstance(value, dict) else value
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    bare_topic = re.fullmatch(r"(?:https?://(?:api\.)?openalex\.org/)?(T[0-9]+)",
                              str(value).rstrip("/"), re.IGNORECASE)
    if level == "topics" and bare_topic:
        return bare_topic[1].upper()
    match = re.fullmatch(
        rf"(?:(?:https?://(?:api\.)?openalex\.org/)?{level}/)?"
        + (r"(T[0-9]+)" if level == "topics" else r"([0-9]+)"),
        str(value).rstrip("/"), re.IGNORECASE,
    )
    return match[1].upper() if match else None


@dataclass(frozen=True)
class Query:
    id: str
    endpoint: str
    params: dict
    kind: str = "group"

    @property
    def payload_key(self):
        return {"group": "group_by", "list": "results"}[self.kind]


class QueryJournal:
    """Only complete validated pages are committed. The same run never refreshes them."""

    def __init__(self, path, identity=None):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS identity (name TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS queries (
                id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                endpoint TEXT NOT NULL, params TEXT NOT NULL, kind TEXT NOT NULL,
                cursor TEXT DEFAULT '*', complete INTEGER DEFAULT 0,
                started TEXT, finished TEXT, failure TEXT
            );
            CREATE TABLE IF NOT EXISTS pages (
                query_id TEXT, ordinal INTEGER, cursor TEXT, retrieved_utc TEXT, total INTEGER,
                rows TEXT, PRIMARY KEY(query_id,ordinal), UNIQUE(query_id,cursor)
            );
            CREATE TABLE IF NOT EXISTS query_aliases (
                alias TEXT PRIMARY KEY, source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS seen (
                query_id TEXT, key TEXT, PRIMARY KEY(query_id,key)
            );
            CREATE TABLE IF NOT EXISTS reconciliation (
                query_id TEXT PRIMARY KEY, issues TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS query_history (
                attempt INTEGER PRIMARY KEY, query_id TEXT NOT NULL, archived_utc TEXT NOT NULL,
                reason TEXT NOT NULL, snapshot TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attempts (
                utc TEXT NOT NULL, api TEXT NOT NULL, state TEXT NOT NULL
            );
            """)
            with self.db:
                if identity is not None:
                    self.db.execute(
                        "INSERT OR IGNORE INTO identity VALUES ('configuration',?)", (identity,)
                    )
                row = self.db.execute("SELECT value FROM identity WHERE name='configuration'").fetchone()
                if identity is not None and row[0] != identity:
                    raise ValueError("Configuration differs from this run; use a new run directory")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def get_setting(self, name):
        row = self.db.execute("SELECT value FROM identity WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def set_setting(self, name, value):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO identity VALUES (?,?)", (name, value))
            if self.get_setting(name) != value:
                raise ValueError(f"Frozen run setting changed: {name}")

    def register(self, queries):
        with self.db:
            for q in queries:
                signature = stable_sha256([q.endpoint, q.kind, q.params])
                self.db.execute(
                    "INSERT OR IGNORE INTO queries(id,fingerprint,endpoint,params,kind) VALUES (?,?,?,?,?)",
                    (q.id, signature, q.endpoint, json.dumps(q.params, sort_keys=True), q.kind),
                )
                result = self.db.execute(
                    "SELECT fingerprint FROM queries WHERE id=?", (q.id,)
                ).fetchone()
                if result[0] != signature:
                    raise ValueError(f"Query definition changed in frozen run: {q.id}")

    def status(self):
        rows = [dict(r) for r in self.db.execute("""
            SELECT q.id,q.endpoint,q.params,q.kind,q.complete,q.started,q.finished,q.failure,
                   count(p.ordinal) AS pages,min(p.total) AS source_count_min,
                   max(p.total) AS source_count_max, a.source AS shared_response_from
            FROM queries q
            LEFT JOIN query_aliases a ON a.alias=q.id
            LEFT JOIN pages p ON p.query_id=coalesce(a.source,q.id)
            GROUP BY q.id ORDER BY q.id
        """)]
        decisions = dict(self.db.execute("SELECT query_id,issues FROM reconciliation"))
        for row in rows:
            problems = json.loads(decisions.get(row["id"], "[]"))
            row["issues"] = problems
            row["reconciliation"] = ("inconsistent" if problems else
                                     ("reconciled" if row["kind"] != "group" or row["id"] in decisions
                                      else "unverified") if row["complete"] else
                                     "failed_or_interrupted" if row["failure"] else "pending")
        return rows

    def update_reconciliation(self, notes):
        disputed = {}
        for note in notes:
            if note.get("severity") != "blocking" or note["issue"] == "query_pending":
                continue
            for query in {note["query"], *note.get("related_queries", [])}:
                disputed.setdefault(query, []).append(note)
        verified = {r[0]: "[]" for r in self.db.execute(
            "SELECT id FROM queries WHERE kind='group' AND complete=1"
        )}
        verified.update({key: json.dumps(value) for key, value in disputed.items()})
        previous = dict(self.db.execute("SELECT query_id,issues FROM reconciliation"))
        if verified == previous:
            return
        with self.db:
            self.db.execute("DELETE FROM reconciliation")
            self.db.executemany("INSERT INTO reconciliation VALUES (?,?)", verified.items())

    def history(self):
        return [dict(row) for row in self.db.execute("""
            SELECT attempt,query_id,archived_utc,reason FROM query_history ORDER BY attempt
        """)]

    def reset_queries(self, selected, *, pending=False):
        current = {r["id"]: r for r in self.status()}
        aliases = dict(self.db.execute("SELECT alias,source FROM query_aliases"))
        if any(q not in current or current[q]["kind"] != "group" for q in selected):
            raise ValueError("Recovery accepts registered aggregate query IDs only")
        roots = {aliases.get(q, q) for q in selected}
        affected = roots | {a for a, original in aliases.items() if original in roots}
        with self.db:
            for qid in sorted(affected):
                query = dict(self.db.execute("SELECT * FROM queries WHERE id=?", (qid,)).fetchone())
                payload = [dict(r) for r in self.db.execute(
                    "SELECT * FROM pages WHERE query_id=? ORDER BY ordinal", (qid,)
                )]
                snapshot = {"query": query, "pages": payload, "shared_response_from": aliases.get(qid),
                            "issues": current[qid]["issues"]}
                self.db.execute("INSERT INTO query_history(query_id,archived_utc,reason,snapshot)"
                                " VALUES (?,?,?,?)",
                                (qid, utc_now(), "selective_reconciliation", json.dumps(snapshot)))
                for table in ("pages", "seen"):
                    self.db.execute(f"DELETE FROM {table} WHERE query_id=?", (qid,))
                self.db.execute("DELETE FROM query_aliases WHERE alias=?", (qid,))
                self.db.execute("DELETE FROM reconciliation WHERE query_id=?", (qid,))
                self.db.execute("UPDATE queries SET cursor='*',complete=0,started=NULL,finished=NULL,"
                                "failure=NULL WHERE id=?", (qid,))
            if pending:
                self.db.execute("INSERT INTO identity VALUES ('pending_recovery',?)",
                                (json.dumps(sorted(affected)),))
        return affected

    def import_compatible(self, old, queries):
        """Copy compatible raw pages from a read-only prior run without touching it."""
        self.register(queries)
        copied = []
        with self.db:
            for q in queries:
                expected = stable_sha256([q.endpoint, q.kind, q.params])
                previous = old.execute(
                    "SELECT * FROM queries WHERE id=? AND fingerprint=?", (q.id, expected)
                ).fetchone()
                active = self.db.execute("SELECT started FROM queries WHERE id=?", (q.id,)).fetchone()
                if previous is None or not previous["started"] or active[0]:
                    continue
                alias = old.execute("SELECT source FROM query_aliases WHERE alias=?", (q.id,)).fetchone()
                origin = alias[0] if alias else q.id
                self.db.executemany(
                    "INSERT INTO pages VALUES (?,?,?,?,?,?)",
                    ((q.id, *row) for row in old.execute(
                        "SELECT ordinal,cursor,retrieved_utc,total,rows FROM pages WHERE query_id=?",
                        (origin,),
                    )),
                )
                self.db.executemany("INSERT INTO seen VALUES (?,?)", (
                    (q.id, key) for (key,) in old.execute("SELECT key FROM seen WHERE query_id=?", (origin,))
                ))
                self.db.execute("UPDATE queries SET cursor=?,complete=?,started=?,finished=?,failure=? "
                                "WHERE id=?", tuple(previous[k] for k in (
                                    "cursor", "complete", "started", "finished", "failure",
                                )) + (q.id,))
                copied.append(q.id)
        return copied

    def fetch(self, client, query):
        self.register([query])
        while True:
            cursor, complete = self.db.execute(
                "SELECT cursor,complete FROM queries WHERE id=?", (query.id,)
            ).fetchone()
            if complete:
                return
            # Share exact requests inside the frozen run. Incomplete pages of a
            # previously started query keep their own cursor.
            if cursor == "*":
                shared = self.db.execute("""
                    SELECT q.id,q.started,q.finished FROM queries q
                    WHERE q.complete=1 AND q.fingerprint=(
                        SELECT fingerprint FROM queries WHERE id=?
                    ) AND NOT EXISTS (SELECT 1 FROM query_aliases a WHERE a.alias=q.id)
                    AND NOT EXISTS (SELECT 1 FROM reconciliation c
                                    WHERE c.query_id=q.id AND c.issues!='[]')
                    ORDER BY q.id LIMIT 1
                """, (query.id,)).fetchone()
                if shared is not None:
                    with self.db:
                        self.db.execute("INSERT INTO query_aliases VALUES (?,?)", (query.id, shared[0]))
                        self.db.execute(
                            "UPDATE queries SET complete=1,cursor=NULL,started=?,finished=?,"
                            "failure=NULL WHERE id=?", (shared[1], shared[2], query.id),
                        )
                    return
            with self.db:
                self.db.execute(
                    "UPDATE queries SET started=coalesce(started,?) WHERE id=?", (utc_now(), query.id)
                )
            try:
                payload = client.get(query.endpoint, {**query.params, "cursor": cursor, "per_page": 100})
                meta = payload.get("meta")
                rows = payload.get(query.payload_key)
                if not isinstance(meta, dict) or not isinstance(rows, list):
                    raise OpenAlexError(f"Invalid OpenAlex response for {query.id}")
                count = meta.get("count")
                next_cursor = meta.get("next_cursor")
                if (type(count) is not int or count < 0
                        or (next_cursor is not None
                            and (not isinstance(next_cursor, str) or not next_cursor))
                        or ("next_cursor" not in meta and len(rows) >= 100)):
                    raise OpenAlexError(f"Invalid or truncated pagination for {query.id}")
                keys = []
                for row in rows:
                    if not isinstance(row, dict):
                        raise OpenAlexError(f"Invalid result row for {query.id}")
                    if query.kind == "group":
                        key = row.get("key")
                        if type(row.get("count")) is not int or row["count"] < 0:
                            raise OpenAlexError(f"Invalid group count for {query.id}")
                        if key is not None and not isinstance(key, (int, str, bool)):
                            raise OpenAlexError(f"Invalid group key for {query.id}")
                    else:
                        key = identifier(row.get("id"), query.endpoint)
                        if key is None:
                            raise OpenAlexError(f"Invalid identifier for {query.id}")
                    keys.append(UNKNOWN if key in (None, "unknown") else str(key))
                with self.db:
                    ordinal = self.db.execute(
                        "SELECT count(*) FROM pages WHERE query_id=?", (query.id,)
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT INTO pages VALUES (?,?,?,?,?,?)",
                        (query.id, ordinal, cursor, utc_now(), count, json.dumps(sanitized(rows))),
                    )
                    self.db.executemany("INSERT INTO seen VALUES (?,?)",
                                        ((query.id, key) for key in keys))
                    if next_cursor is not None and self.db.execute(
                        "SELECT 1 FROM pages WHERE query_id=? AND cursor=?", (query.id, next_cursor)
                    ).fetchone():
                        raise OpenAlexError(f"Repeated cursor for {query.id}")
                    total_rows = self.db.execute(
                        "SELECT count(*) FROM seen WHERE query_id=?", (query.id,)
                    ).fetchone()[0]
                    if query.kind == "list" and next_cursor is None and (
                        total_rows != count or self.db.execute(
                            "SELECT 1 FROM pages WHERE query_id=? AND total!=?", (query.id, count)
                        ).fetchone()
                    ):
                        raise OpenAlexError(f"Taxonomy count changed or is incomplete for {query.id}")
                    self.db.execute(
                        "UPDATE queries SET cursor=?,complete=?,finished=?,failure=NULL WHERE id=?",
                        (next_cursor, int(next_cursor is None),
                         utc_now() if next_cursor is None else None, query.id),
                    )
            except (OpenAlexError, sqlite3.IntegrityError, KeyboardInterrupt) as exc:
                message = (f"Duplicate result or cursor in {query.id}"
                           if isinstance(exc, sqlite3.IntegrityError)
                           else str(exc) or "Interrupted")
                with self.db:
                    self.db.execute("UPDATE queries SET failure=? WHERE id=?",
                                    (sanitized(message), query.id))
                if isinstance(exc, sqlite3.IntegrityError):
                    raise OpenAlexError(message) from None
                raise

    def results(self, query_id):
        state = self.db.execute("SELECT complete FROM queries WHERE id=?", (query_id,)).fetchone()
        if not state or not state[0]:
            return None
        shared = self.db.execute("SELECT source FROM query_aliases WHERE alias=?", (query_id,)).fetchone()
        query_id = shared[0] if shared else query_id
        return [record for (rows,) in self.db.execute(
            "SELECT rows FROM pages WHERE query_id=? ORDER BY ordinal", (query_id,)
        ) for record in json.loads(rows)]

    def account(self, stats, state):
        with self.db:
            self.db.execute("INSERT INTO attempts VALUES (?,?,?)",
                            (utc_now(), json.dumps(sanitized(stats)), state))

    def usage(self):
        return [{"utc": utc, "api": json.loads(api), "state": state}
                for utc, api, state in self.db.execute("SELECT utc,api,state FROM attempts ORDER BY rowid")]


def validate_taxonomy(source):
    tables = {}
    issues = []
    for level, parents in LEVELS.items():
        index = {}
        for raw in source[level]:
            key = identifier(raw.get("id"), level)
            if not key or key in index:
                raise ValueError(f"Invalid or duplicate {level} identifier: {key}")
            name = raw.get("display_name")
            row = {"id": key, "name": name, "valid": isinstance(name, str) and bool(name.strip())}
            if not row["valid"]:
                issues.append({"level": level, "id": key, "issue": "missing_name"})
            for parent in parents:
                value = raw.get(parent)
                pid = identifier(value, parent + "s")
                known = tables[parent + "s"].get(pid)
                row[parent + "_id"] = pid
                if not known or not known["valid"]:
                    row["valid"] = False
                    issues.append({"level": level, "id": key, "issue": f"invalid_{parent}"})
                elif isinstance(value, dict) and value.get("display_name") not in (None, known["name"]):
                    row["valid"] = False
                    issues.append({"level": level, "id": key, "issue": f"{parent}_name_mismatch"})
            for child in ("field", "subfield"):
                ancestor = tables.get(child + "s", {}).get(row.get(child + "_id"))
                if ancestor and any(
                    row.get(p + "_id") != ancestor.get(p + "_id") for p in LEVELS[child + "s"]
                ):
                    row["valid"] = False
                    issues.append({"level": level, "id": key, "issue": f"inconsistent_{child}_ancestry"})
            index[key] = row
        if not index:
            raise ValueError(f"Empty taxonomy level: {level}")
        tables[level] = index
    return tables, issues


def taxonomy_queries():
    return [
        Query(f"taxonomy/{level}", level,
              {"select": ",".join(("id", "display_name", *parents))}, "list")
        for level, parents in LEVELS.items()
    ]


def freeze_taxonomy(journal, destination, client=None, previous=None):
    if destination.is_file():
        if file_sha256(destination) != journal.get_setting("taxonomy_file"):
            raise ValueError("Frozen taxonomy hash mismatch")
        return json.loads(destination.read_text(encoding="utf-8"))
    if client is None:
        raise ValueError("Run taxonomy first to freeze the source")
    queries = taxonomy_queries()
    journal.register(queries)
    for query in queries:
        journal.fetch(client, query)
    tables, issues = validate_taxonomy({
        q.endpoint: journal.results(q.id) for q in queries
    })
    summary = {"fields_expected": 26, "fields_observed": len(tables["fields"])}
    if summary["fields_observed"] != summary["fields_expected"]:
        issues.append({"level": "fields", "issue": "field_count_changed", **summary})
    changes = []
    if previous is not None:
        baseline = json.loads(previous.read_text(encoding="utf-8"))
        if stable_sha256(baseline["tables"]) != baseline["version"]:
            raise ValueError("Previous taxonomy hash is invalid")
        for level, index in tables.items():
            old = baseline["tables"][level]
            for key in sorted(index.keys() | old.keys()):
                if index.get(key) != old.get(key):
                    changes.append({"level": level, "id": key, "before": old.get(key),
                                    "after": index.get(key)})
    timestamps = [row for row in journal.status() if row["id"].startswith("taxonomy/")]
    result = {"tables": tables, "issues": issues, "changes": changes, **summary,
              "version": stable_sha256(tables), "retrieved_from": min(x["started"] for x in timestamps),
              "retrieved_through": max(x["finished"] for x in timestamps)}
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    journal.set_setting("taxonomy_file", file_sha256(temporary))
    temporary.replace(destination)
    return result


def years_before(day, horizon):
    try:
        return day.replace(year=day.year - horizon)
    except ValueError:
        return date(day.year - horizon, 2, 28)
