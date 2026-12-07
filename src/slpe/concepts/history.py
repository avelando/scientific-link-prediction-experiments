"""Incremental document concepts and temporal cooccurrence index."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from importlib.metadata import version
from itertools import combinations, islice

import networkx as nx

from slpe.concepts import extract
from slpe.manifest import file_sha256, stable_sha256


class ConceptHistory:
    @staticmethod
    def identity(source_identity, *, top_k, ngram, **extractor):
        return stable_sha256({
            "source": source_identity, "top_k": top_k, "ngram": ngram,
            "extractor": extractor,
            "extract": file_sha256(extract.__file__), "yake": version("yake"),
            "index_schema": 3,
        })

    def __init__(self, path, source_identity, *, top_k, ngram, **extractor):
        self.top_k = top_k
        self.ngram = ngram
        self.extractor = {key: value for key, value in extractor.items()
                          if key in {"lang", "dedup_limit", "min_chars"}}
        self.db = sqlite3.connect(path)
        self.signature = self.identity(source_identity, top_k=top_k, ngram=ngram, **extractor)
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS identity (signature TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, year INTEGER NOT NULL, concepts TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS documents_year ON documents(year,id);
                CREATE TABLE IF NOT EXISTS occurrences (
                    term TEXT, year INTEGER, n INTEGER NOT NULL, PRIMARY KEY(term,year)
                );
                CREATE TABLE IF NOT EXISTS pairs (
                    a TEXT, b TEXT, year INTEGER NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(a,b,year)
                );
                CREATE INDEX IF NOT EXISTS pairs_year ON pairs(year);
            """)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO identity VALUES (?)", (self.signature,))
                if self.db.execute("SELECT COUNT(*) FROM identity").fetchone()[0] != 1:
                    raise ValueError("Incompatible concept index; choose a fresh index")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def update(self, publications, *, batch_size, deadline=None):
        iterator = iter(publications)
        while batch := list(islice(iterator, batch_size)):
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("Configured time limit reached while indexing concepts")
            with self.db:
                # Serialize competing updates around the check and increment.
                self.db.execute("BEGIN IMMEDIATE")
                for record in batch:
                    pub = record["publication"]
                    work_id, year = pub["work_id"], pub["publication_year"]
                    if self.db.execute(
                        "SELECT 1 FROM documents WHERE id=?", (work_id,)
                    ).fetchone():
                        continue
                    terms = sorted(set(extract.extract_document_concepts(
                        pub["title"], pub["abstract"], top_k=self.top_k, ngram=self.ngram,
                        **self.extractor
                    )))
                    self.db.execute(
                        "INSERT INTO documents VALUES (?,?,?)", (work_id, year, json.dumps(terms))
                    )
                    self.db.executemany(
                        "INSERT INTO occurrences VALUES (?,?,1) "
                        "ON CONFLICT(term,year) DO UPDATE SET n=n+1",
                        ((term, year) for term in terms),
                    )
                    self.db.executemany(
                        "INSERT INTO pairs VALUES (?,?,?,1) "
                        "ON CONFLICT(a,b,year) DO UPDATE SET n=n+1",
                        ((a, b, year) for a, b in combinations(terms, 2)),
                    )

    def dimensions(self, start, feature_start, end, min_docs):
        # Estimate from the indexed prefix before materializing NetworkX or pair ranks.
        self.db.execute("CREATE TEMP TABLE IF NOT EXISTS eligible_plan (term TEXT PRIMARY KEY)")
        self.db.execute("DELETE FROM eligible_plan")
        self.db.execute("""
            INSERT INTO eligible_plan SELECT term FROM occurrences WHERE year BETWEEN ? AND ?
            GROUP BY term HAVING sum(n)>=?
        """, (start, end, min_docs))
        eligible = self.db.execute("SELECT count(*) FROM eligible_plan").fetchone()[0]
        blocked = self.db.execute("""
            SELECT count(*) FROM (
                SELECT DISTINCT p.a,p.b FROM pairs p JOIN eligible_plan x ON x.term=p.a
                JOIN eligible_plan y ON y.term=p.b WHERE p.year BETWEEN ? AND ?
            )
        """, (start, end)).fetchone()[0]
        recent_edges = self.db.execute("""
            SELECT count(*) FROM (
                SELECT DISTINCT a,b FROM pairs WHERE year BETWEEN ? AND ?
            )
        """, (feature_start, end)).fetchone()[0]
        known = self.db.execute("""
            SELECT count(DISTINCT term) FROM occurrences WHERE year BETWEEN ? AND ?
        """, (start, end)).fetchone()[0]
        return {"documents": sum(self.counts(start, end).values()),
                "known_concepts": known, "eligible_concepts": eligible,
                "historical_blocked_edges": blocked, "recent_edges": recent_edges,
                "universe": eligible * (eligible - 1) // 2 - blocked}

    def network(self, start, end):
        graph = nx.Graph()
        graph.add_nodes_from(
            (term, {"doc_count": n}) for term, n in self.db.execute(
                "SELECT term,sum(n) FROM occurrences WHERE year BETWEEN ? AND ? "
                "GROUP BY term ORDER BY term", (start, end),
            )
        )
        graph.add_weighted_edges_from(self.db.execute(
            "SELECT a,b,sum(n) FROM pairs WHERE year BETWEEN ? AND ? "
            "GROUP BY a,b ORDER BY a,b", (start, end),
        ))
        return graph

    def documents(self, start, end):
        for (terms,) in self.db.execute(
            "SELECT concepts FROM documents WHERE year BETWEEN ? AND ? ORDER BY year,id",
            (start, end),
        ):
            yield json.loads(terms)

    def counts(self, start, end):
        return dict(self.db.execute(
            "SELECT year,count(*) FROM documents WHERE year BETWEEN ? AND ? GROUP BY year",
            (start, end),
        ))

    def sha256(self, start, end):
        digest = hashlib.sha256()
        for row in self.db.execute(
            "SELECT id,year,concepts FROM documents WHERE year BETWEEN ? AND ? ORDER BY id",
            (start, end),
        ):
            digest.update(json.dumps(row, separators=(",", ":")).encode())
            digest.update(b"\n")
        return digest.hexdigest()

    def ledger(self, start, cut):
        return IndexedLedger(self.db, start, cut)

    def positives(self, start, cut, end, eligible, *, limit=None):
        outcome = set()
        for a, b in self.db.execute(
            "SELECT DISTINCT p.a,p.b FROM pairs p WHERE p.year>? AND p.year<=? AND NOT EXISTS "
            "(SELECT 1 FROM pairs h WHERE h.a=p.a AND h.b=p.b AND h.year BETWEEN ? AND ?)",
            (cut, end, start, cut),
        ):
            if a in eligible and b in eligible:
                outcome.add(frozenset((a, b)))
                if limit is not None and len(outcome) > limit:
                    raise ValueError("Observed positive index exceeds estimated memory allowance")
        return outcome


class IndexedLedger:
    ordered_pairs = True
    def __init__(self, db, start, cut):
        self.db = db
        self.start = start
        self.cut = cut
        self.counts = dict(db.execute(
            "SELECT term,sum(n) FROM occurrences WHERE year BETWEEN ? AND ? GROUP BY term",
            (start, cut),
        ))

    @property
    def concepts(self):
        return set(self.counts)

    def iter_pairs(self):
        yield from self.db.execute(
            "SELECT DISTINCT a,b FROM pairs WHERE year BETWEEN ? AND ? ORDER BY a,b", (self.start, self.cut)
        )

    def has_cooccurred(self, a, b):
        return self.db.execute(
            "SELECT 1 FROM pairs WHERE a=? AND b=? AND year BETWEEN ? AND ?",
            (*sorted((a, b)), self.start, self.cut),
        ).fetchone() is not None

    def is_candidate(self, a, b):
        return (a != b and a in self.counts and b in self.counts
                and not self.has_cooccurred(a, b))
