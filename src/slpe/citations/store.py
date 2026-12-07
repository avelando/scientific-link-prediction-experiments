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

from slpe.characterization.study import utc_now
from slpe.manifest import stable_sha256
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
"""


def short_id(value):
    return str(value).rsplit("/", 1)[-1]


def batches(values, size=MAX_OR_VALUES):
    values = sorted(set(values))
    return [values[i:i + size] for i in range(0, len(values), size)]


class CitationStore:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- records -----------------------------------------------------------
    def add_work(self, work, publication_date, references, *, origin, data_version=None):
        """``references`` is ``None`` when the list is unknown, which is not the same as empty."""
        state = "unknown" if references is None else "listed"
        self.db.execute(
            "INSERT INTO works VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "publication_date=coalesce(excluded.publication_date,publication_date), "
            "references_state=CASE WHEN excluded.references_state='listed' THEN 'listed' "
            "ELSE references_state END",
            (work, publication_date, state, origin, data_version, utc_now()))
        if references:
            self.db.executemany("INSERT OR IGNORE INTO citations VALUES (?,?)",
                                ((work, short_id(r)) for r in references if short_id(r) != work))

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
                                  data_version=record.get("openalex_updated_date") or pub.get("collected_utc"))
                    count += 1
        finally:
            source.close()
        return count

    def work(self, work):
        row = self.db.execute("SELECT publication_date,references_state FROM works WHERE id=?",
                              (work,)).fetchone()
        return None if row is None else {"publication_date": row[0], "references_state": row[1]}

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

    def citers(self, client, targets, date_from, date_to):
        """Distinct works citing any target in the window, or ``None`` if incomplete.

        A budget stop propagates and leaves the listing pending with its cursor.
        """
        targets = sorted(set(targets))
        if not 0 < len(targets) <= MAX_OR_VALUES:
            raise ValueError(f"A listing takes 1 to {MAX_OR_VALUES} targets")
        key = self.listing_key(targets, date_from, date_to)
        row = self.db.execute("SELECT state,cursor,expected FROM listings WHERE key=?", (key,)).fetchone()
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
        restarted = False
        while state == "pending":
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
