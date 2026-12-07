"""Persistent, resumable citation relations (SQLite).

One store serves the citation network, historical bibliometric attributes and the
disruption counts. A relation is ``citing -> cited``, taken from the reference list
OpenAlex returns for the citing work. Listings keep their cursor and every page in
the database, so an interrupted run continues where it stopped, with no page limit.

Nothing unknown is reported as zero: counts are ``None`` unless a completed listing
covers the question.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from slpe.characterization.study import utc_now
from slpe.manifest import stable_sha256
from slpe.openalex.budget import BudgetStop
from slpe.openalex.client import OpenAlexError

MAX_OR_VALUES, PER_PAGE = 100, 100
SELECT = "id,publication_date,referenced_works,updated_date"
EARLIEST = "1000-01-01"

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY, publication_date TEXT, references_state TEXT NOT NULL,
    origin TEXT NOT NULL, data_version TEXT, retrieved_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS citations (
    citing TEXT NOT NULL, cited TEXT NOT NULL, PRIMARY KEY(citing,cited)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS citations_by_cited ON citations(cited,citing);
CREATE TABLE IF NOT EXISTS listings (
    key TEXT PRIMARY KEY, date_from TEXT NOT NULL, date_to TEXT NOT NULL, cursor TEXT,
    state TEXT NOT NULL, expected INTEGER, pages INTEGER NOT NULL DEFAULT 0, updated_utc TEXT);
CREATE TABLE IF NOT EXISTS listing_targets (
    key TEXT NOT NULL, target TEXT NOT NULL, PRIMARY KEY(target,key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS listing_results (
    key TEXT NOT NULL, work TEXT NOT NULL, PRIMARY KEY(key,work)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS answers (
    key TEXT PRIMARY KEY, body TEXT NOT NULL, retrieved_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reference_checks (
    id TEXT PRIMARY KEY, found INTEGER NOT NULL, checked_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reference_versions (
    citing TEXT NOT NULL, replaced_utc TEXT NOT NULL, previous_data_version TEXT,
    new_data_version TEXT, removed TEXT NOT NULL, added TEXT NOT NULL);
"""


def short_id(value):
    return str(value).rsplit("/", 1)[-1]


def batches(values, size=MAX_OR_VALUES):
    values = sorted(set(values))
    return [values[i:i + size] for i in range(0, len(values), size)]


class CitationStore:
    def __init__(self, path, *, read_only=False):
        self.read_only = read_only
        if read_only:
            self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        else:
            self.db = sqlite3.connect(path)
            self.db.executescript(SCHEMA)  # only adds missing tables

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- records -----------------------------------------------------------
    def add_work(self, work, publication_date, references, *, origin, data_version=None,
                 declared=None):
        """Record a work and its reference list, atomically.

        ``references`` is ``None`` when the list is unknown, which is not the same as
        empty. A list is *complete* when it is non-empty and agrees with ``declared``
        (if given), or when ``declared`` is zero. A complete list replaces the stored
        one, and the difference is kept in ``reference_versions``. Any other list only
        adds relations. A list older than the stored one from the same origin is ignored.
        """
        cited = None if references is None else {short_id(r) for r in references} - {work}
        complete = cited is not None and (
            declared == 0 or (bool(cited) and declared in (None, len({short_id(r) for r in references}))))
        if not self.db.in_transaction:
            self.db.execute("BEGIN")
        self.db.execute("SAVEPOINT add_work")
        try:
            self._store_work(work, publication_date, cited, complete, origin, data_version)
        except BaseException:
            self.db.execute("ROLLBACK TO add_work")
            self.db.execute("RELEASE add_work")
            raise
        self.db.execute("RELEASE add_work")

    def _store_work(self, work, publication_date, cited, complete, origin, data_version):
        row = self.db.execute("SELECT references_state,origin,data_version FROM works WHERE id=?",
                              (work,)).fetchone()
        stale = bool(row and row[1] == origin and row[2] and data_version and data_version < row[2])
        state = "unknown" if cited is None else "listed"
        if row is None:
            self.db.execute("INSERT INTO works VALUES (?,?,?,?,?,?)",
                            (work, publication_date, state, origin, data_version, utc_now()))
        elif not stale:
            self.db.execute(
                "UPDATE works SET publication_date=coalesce(?,publication_date), "
                "references_state=CASE WHEN ?='listed' THEN 'listed' ELSE references_state END "
                "WHERE id=?", (publication_date, state, work))
        if cited is None or stale:
            return
        previous = self.references(work)
        removed = previous - cited if complete else set()
        added = cited - previous
        if row is not None and row[0] == "listed" and complete and (removed or added):
            self.db.execute("INSERT INTO reference_versions VALUES (?,?,?,?,?,?)",
                            (work, utc_now(), row[2], data_version,
                             json.dumps(sorted(removed)), json.dumps(sorted(added))))
        self.db.executemany("DELETE FROM citations WHERE citing=? AND cited=?",
                            ((work, r) for r in sorted(removed)))
        self.db.executemany("INSERT OR IGNORE INTO citations VALUES (?,?)",
                            ((work, r) for r in sorted(added)))
        if row is not None and complete and (removed or added):
            self.db.execute("UPDATE works SET origin=?,data_version=?,retrieved_utc=? WHERE id=?",
                            (origin, data_version, utc_now(), work))

    def import_corpus(self, path, *, origin="openalex_random_sample"):
        """Load reference lists already collected, so they are never requested again."""
        source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            with self.db:
                count = 0
                for work, metadata in source.execute("SELECT id,metadata FROM works"):
                    record = json.loads(metadata)
                    pub = record["publication"]
                    declared = pub.get("referenced_works_count")
                    references = [r["cited_id"] for r in record.get("references") or []]
                    if declared and not references:
                        references = None
                    self.add_work(work, pub.get("publication_date"), references, origin=origin,
                                  data_version=record.get("openalex_updated_date") or pub.get("collected_utc"),
                                  declared=declared)
                    count += 1
        finally:
            source.close()
        return count

    def work(self, work):
        row = self.db.execute("SELECT publication_date,references_state FROM works WHERE id=?",
                              (work,)).fetchone()
        return None if row is None else {"publication_date": row[0], "references_state": row[1]}

    def reference_check(self, work):
        """``True``/``False`` if this identifier was already looked up, else ``None``."""
        try:
            row = self.db.execute("SELECT found FROM reference_checks WHERE id=?", (work,)).fetchone()
        except sqlite3.OperationalError:  # read-only store created before this table
            return None
        return None if row is None else bool(row[0])

    def record_reference_checks(self, results):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO reference_checks VALUES (?,?,?)",
                                ((work, int(found), utc_now()) for work, found in results))

    def references(self, work):
        return {row[0] for row in
                self.db.execute("SELECT cited FROM citations WHERE citing=?", (work,))}

    # --- cached single answers (counts, reference rows) --------------------
    def answer(self, client, path, params):
        key = stable_sha256([path, params])
        row = self.db.execute("SELECT body FROM answers WHERE key=?", (key,)).fetchone()
        if row:
            return json.loads(row[0])
        body = client.get(path, params)
        if "meta" in body:
            body = {"count": body["meta"]["count"],
                    "ids": [short_id(w["id"]) for w in body.get("results", [])]}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO answers VALUES (?,?,?)",
                            (key, json.dumps(body), utc_now()))
        return body

    def count(self, client, filters):
        return self.answer(client, "works", {"filter": filters, "select": "id", "per_page": 1})["count"]

    # --- listings ----------------------------------------------------------
    @staticmethod
    def listing_key(targets, date_from, date_to):
        return stable_sha256(["cites", sorted(set(targets)), date_from, date_to])

    def listing_state(self, targets, date_from, date_to):
        row = self.db.execute("SELECT state,expected,pages FROM listings WHERE key=?",
                              (self.listing_key(targets, date_from, date_to),)).fetchone()
        return None if row is None else {"state": row[0], "expected": row[1], "pages": row[2]}

    def citers(self, client, targets, date_from, date_to, *, max_pages=None):
        """Distinct works citing any target in the window, or ``None`` if incomplete.

        A budget stop propagates and leaves the listing pending with its cursor. So does
        reaching ``max_pages`` pages in this call, which also returns ``None``.
        """
        targets = sorted(set(targets))
        if not 0 < len(targets) <= MAX_OR_VALUES:
            raise ValueError(f"A listing takes 1 to {MAX_OR_VALUES} targets")
        key = self.listing_key(targets, date_from, date_to)
        row = self.db.execute("SELECT state,cursor,expected FROM listings WHERE key=?", (key,)).fetchone()
        if self.read_only and (row is None or row[0] != "complete"):
            raise BudgetStop("listing not stored and the store is read-only")
        if row is None or row[0] == "incomplete":
            with self.db:
                self.db.execute("DELETE FROM listing_results WHERE key=?", (key,))
                self.db.execute("INSERT OR REPLACE INTO listings VALUES (?,?,?,'*','pending',NULL,0,?)",
                                (key, date_from, date_to, utc_now()))
                self.db.executemany("INSERT OR IGNORE INTO listing_targets VALUES (?,?)",
                                    ((key, t) for t in targets))
            state, cursor, expected = "pending", "*", None
        else:
            state, cursor, expected = row
        filters = (f"cites:{'|'.join(targets)},from_publication_date:{date_from},"
                   f"to_publication_date:{date_to}")
        restarted, fetched = False, 0
        while state == "pending" and (max_pages is None or fetched < max_pages):
            try:
                page = client.get("works", {"filter": filters, "select": SELECT,
                                            "per_page": PER_PAGE, "cursor": cursor})
            except OpenAlexError as exc:
                # A stored cursor may expire between days; start the listing again once.
                if "HTTP 4" not in str(exc) or cursor == "*" or restarted:
                    raise
                restarted, cursor, expected = True, "*", None
                with self.db:
                    self.db.execute("DELETE FROM listing_results WHERE key=?", (key,))
                continue
            fetched += 1
            meta, results = page["meta"], page["results"]
            expected = meta["count"] if expected is None else expected
            cursor = meta.get("next_cursor")
            finished = not cursor or not results
            with self.db:
                for item in results:
                    work = short_id(item["id"])
                    self.add_work(work, item.get("publication_date"), item.get("referenced_works"),
                                  origin="openalex_cites_filter", data_version=item.get("updated_date"))
                    self.db.execute("INSERT OR IGNORE INTO listing_results VALUES (?,?)", (key, work))
                if finished:
                    received = self.db.execute("SELECT count(*) FROM listing_results WHERE key=?",
                                               (key,)).fetchone()[0]
                    state = "complete" if received == expected else "incomplete"
                self.db.execute("UPDATE listings SET cursor=?,state=?,expected=?,pages=pages+1,"
                                "updated_utc=? WHERE key=?", (cursor, state, expected, utc_now(), key))
        if state != "complete":
            return None
        return {row[0] for row in
                self.db.execute("SELECT work FROM listing_results WHERE key=?", (key,))}

    # --- historical attributes ---------------------------------------------
    def covered(self, target, date_from, date_to):
        """Whether a completed listing contains every citer of ``target`` in the window."""
        return self.db.execute(
            "SELECT 1 FROM listing_targets t JOIN listings l ON l.key=t.key WHERE t.target=? "
            "AND l.state='complete' AND l.date_from<=? AND l.date_to>=? LIMIT 1",
            (target, date_from, date_to)).fetchone() is not None

    def citations_until(self, target, cutoff_year):
        """Citations received up to 31 December of the cut, using citing dates only.

        Current cumulative counts are never used. ``None`` means not retrieved.
        """
        end = f"{cutoff_year}-12-31"
        if not self.covered(target, EARLIEST, end):
            return None
        return self.db.execute(
            "SELECT count(*) FROM citations c JOIN works w ON w.id=c.citing "
            "WHERE c.cited=? AND w.publication_date<=?", (target, end)).fetchone()[0]
