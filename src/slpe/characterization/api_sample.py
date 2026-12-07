"""Resumable descriptive OpenAlex samples, one seeded draw per field and year."""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from dataclasses import dataclass
from itertools import product

from slpe.characterization.aggregates import year_range
from slpe.characterization.publications import frame_sample_size
from slpe.characterization.study import utc_now
from slpe.collection.acquire import SCHEMA, SELECT, accept_publication
from slpe.manifest import sanitized, stable_sha256
from slpe.openalex.client import OpenAlexError

API_MAX_SAMPLE = 10_000
PER_PAGE = 100
PROJECTION = SELECT + ",cited_by_count"
SOURCE = "openalex_api_sample_descriptive"


def sample_plan(yearly, fields, study, seed):
    lookup = {(r["field"], r["year"]): r for r in yearly}
    for field, year in product(fields, year_range(study)):
        aggregate = lookup.get((field, year), {})
        count = aggregate.get("bibliographic_proxy")
        planned = frame_sample_size(count, study.margin, study.confidence) if count is not None else None
        upper = frame_sample_size(10**15, study.margin, study.confidence)
        n = planned if planned is not None else upper
        state = ("needs_count" if planned is None else
                 "over_api_limit" if planned > API_MAX_SAMPLE else "ready")
        clauses = [f"primary_topic.field.id:{field}", f"publication_year:{year}",
                   f"from_publication_date:{year}-01-01", f"to_publication_date:{year}-12-31",
                   "type:" + "|".join(study.types)]
        if study.require_references:
            clauses.append("has_references:true")
        yield {"field": field, "year": year, "aggregate_population": count, "planned": planned, "source": SOURCE,
               "upper_if_unknown": upper, "state": state,
               "pages_estimate": math.ceil(n / PER_PAGE) if n <= API_MAX_SAMPLE else None,
               "seed": int(stable_sha256([seed, field, year, "api-sample"])[:7], 16),
               "filter": ",".join(clauses), "inclusion_probability": None,
               "aggregate_query": f"field/{field}/annual/bibliographic_proxy"}


@dataclass(frozen=True)
class DocumentRules:
    types: tuple[str, ...]
    require_references: bool
    min_abstract_tokens: int
    semantic_languages: tuple[str, ...]
    languages: tuple[str, ...] = ()
    require_abstract: bool = False


class ApiSamples:
    def __init__(self, path, *, read_only=False):
        self.db = (sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                   if read_only else sqlite3.connect(path))
        self.db.row_factory = sqlite3.Row
        if not read_only:
            self.db.executescript(SCHEMA + """
            CREATE TABLE IF NOT EXISTS sample_cells (
                field TEXT, year INTEGER, definition TEXT NOT NULL,
                next_page INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'pending',
                failure TEXT, PRIMARY KEY(field,year)
            );
            CREATE TABLE IF NOT EXISTS sample_pages (
                field TEXT, year INTEGER, page INTEGER, utc TEXT NOT NULL,
                api_count INTEGER, received INTEGER, valid INTEGER, reasons TEXT, ids TEXT,
                PRIMARY KEY(field,year,page)
            );
            """)

    def close(self):
        self.db.close()

    def register(self, cells):
        with self.db:
            for cell in cells:
                if cell["state"] != "ready":
                    continue
                field, year = cell["field"], cell["year"]
                data = json.dumps(cell, sort_keys=True)
                prior = self.db.execute(
                    "SELECT definition FROM sample_cells WHERE field=? AND year=?", (field, year)
                ).fetchone()
                if prior is not None and prior[0] != data:
                    raise ValueError(f"Sample frame {field}/{year} changed; start a new study to redraw")
                self.db.execute(
                    "INSERT OR IGNORE INTO sample_cells(field,year,definition) VALUES (?,?,?)",
                    (field, year, data),
                )
                if cell["planned"] == 0:
                    self.db.execute(
                        "UPDATE sample_cells SET state='completed' WHERE field=? AND year=?", (field, year)
                    )

    def fetch(self, client, cells, study):
        self.register(cells)
        rules = DocumentRules(study.types, study.require_references, study.min_tokens, study.languages)
        for cell in cells:
            if cell["state"] != "ready" or not cell["planned"]:
                continue
            field, year = cell["field"], cell["year"]
            key = (field, year)
            while True:
                page, state = self.db.execute(
                    "SELECT next_page,state FROM sample_cells WHERE field=? AND year=?", key
                ).fetchone()
                if state == "completed":
                    break
                params = {"filter": cell["filter"], "sample": cell["planned"], "seed": cell["seed"],
                          "page": page, "per_page": PER_PAGE, "select": PROJECTION}
                try:
                    result = client.get("works", params)
                    meta, raw = result.get("meta"), result.get("results")
                    expected = min(PER_PAGE, cell["planned"] - (page - 1) * PER_PAGE)
                    if not isinstance(meta, dict) or not isinstance(raw, list) or len(raw) > expected:
                        raise OpenAlexError(f"Invalid sample page for {field}/{year} page {page}")
                    if meta.get("page", page) != page or meta.get("next_cursor") is not None:
                        raise OpenAlexError(f"Unexpected pagination in sample {field}/{year}")
                    source_count = meta.get("count")
                    if type(source_count) is not int or source_count < 0:
                        raise OpenAlexError(f"Missing sample count metadata for {field}/{year}")
                    if any(not isinstance(x, dict) for x in raw):
                        raise OpenAlexError(f"Invalid sample work row for {field}/{year}")
                    with self.db:
                        stamp = utc_now()
                        decisions = Counter(
                            accept_publication(self.db, rules, row, int(field), year, stamp)
                            for row in raw
                        )
                        self.db.execute(
                            "INSERT INTO sample_pages VALUES (?,?,?,?,?,?,?,?,?)",
                            (*key, page, stamp, source_count, len(raw), decisions.pop("accepted", 0),
                             json.dumps(decisions), json.dumps(sanitized([x.get("id") for x in raw]))),
                        )
                        state = "completed" if page == cell["pages_estimate"] else "pending"
                        self.db.execute(
                            "UPDATE sample_cells SET next_page=?,state=?,failure=NULL WHERE field=? AND year=?",
                            (page + 1, state, *key),
                        )
                except (OpenAlexError, KeyboardInterrupt) as exc:
                    with self.db:
                        self.db.execute(
                            "UPDATE sample_cells SET failure=? WHERE field=? AND year=?",
                            (sanitized(str(exc)) or "Interrupted", *key),
                        )
                    raise

    def progress(self, cells=None):
        data = {}
        for field, year, body, next_page, state, error in self.db.execute(
            "SELECT * FROM sample_cells ORDER BY field,year"
        ):
            cell = json.loads(body)
            pages = list(self.db.execute(
                "SELECT * FROM sample_pages WHERE field=? AND year=? ORDER BY page", (field, year)
            ))
            reasons = Counter()
            for row in pages:
                reasons.update(json.loads(row["reasons"]))
            received = sum(row["received"] for row in pages)
            valid = sum(row["valid"] for row in pages)
            duplicates = sum(n for key, n in reasons.items() if key.startswith("duplicate"))
            meta_counts = sorted({row["api_count"] for row in pages})
            data[field, year] = {
                **cell, "state": state, "failure": error, "next_page": next_page,
                "pages": len(pages), "received": received, "valid": valid, "duplicates": duplicates,
                "invalid": received - valid - duplicates, "reasons": json.dumps(reasons, sort_keys=True),
                "deficit": cell["planned"] - valid,
                "valid_over_planned": valid / cell["planned"] if cell["planned"] else None,
                "retrieved_from": pages[0]["utc"] if pages else None,
                "retrieved_through": pages[-1]["utc"] if pages else None,
                "sample_meta_min": meta_counts[0] if pages else None,
                "sample_meta_max": meta_counts[-1] if pages else None,
                "provider_count_changed_within_sample": len(meta_counts) > 1,
            }
        if cells is None:
            return list(data.values())
        result = []
        for cell in cells:
            previous = data.get((cell["field"], cell["year"]))
            if previous is None:
                result.append(cell)
            elif cell["state"] != "ready":
                result.append({**previous, "state": "blocked_current_definition",
                               "current_planning_state": cell["state"],
                               "current_aggregate_population": cell["aggregate_population"]})
            elif any(previous[k] != cell[k] for k in ("aggregate_population", "planned", "seed", "filter")):
                result.append({**previous, "state": "stale_definition",
                               "current_aggregate_population": cell["aggregate_population"]})
            else:
                result.append(previous)
        return result

    def draw(self, cells):
        return [{**cell, "population": cell["aggregate_population"], "drawn": cell["valid"],
                 "source": SOURCE, "inclusion_probability": None}
                for cell in self.progress(cells) if cell["state"] == "completed"]

    def iter_publications(self, field, *, start, end):
        for (metadata,) in self.db.execute(
            "SELECT metadata FROM works WHERE field=? AND year BETWEEN ? AND ? ORDER BY year,id",
            (field, start, end),
        ):
            yield json.loads(metadata)
