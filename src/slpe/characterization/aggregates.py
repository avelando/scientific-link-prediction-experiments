"""Query plans and coverage indicators for the disjoint primary-field frame."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date

from slpe.characterization.fields import _base_filter
from slpe.characterization.study import UNKNOWN, Query, identifier, years_before


@dataclass(frozen=True)
class StudyConfig:
    year_min: int
    year_max: int
    types: tuple[str, ...]
    languages: tuple[str, ...] = ("en",)
    field_ids: tuple[str, ...] = ()
    domain_ids: tuple[str, ...] = ()
    horizons: tuple[int, ...] = (3, 5)
    external_weights: tuple[float, ...] = (.1, .2, .3)
    min_tokens: int = 20
    margin: float = .03
    confidence: float = .95
    individual_design: str = "sample"
    formats: tuple[str, ...] = ("csv",)
    as_of: str | None = None
    thematic_by_year: bool = True
    require_references: bool = False

    def __post_init__(self):
        if not 1 <= self.year_min <= self.year_max <= 9998:
            raise ValueError("Invalid characterization year range")
        if not self.types or any(
            not isinstance(x, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", x)
            for x in (*self.types, *self.languages)
        ):
            raise ValueError("Invalid document types or languages")
        if any(not values or len(set(values)) != len(values) for values in (
            self.horizons, self.formats,
        )):
            raise ValueError("Specify distinct nonempty horizons and formats")
        if any(type(h) is not int or not 1 <= h <= 100 for h in self.horizons):
            raise ValueError("Horizons must be integer years in [1, 100]")
        if any(not 0 < w < 1 for w in self.external_weights):
            raise ValueError("External weight thresholds must be in (0, 1)")
        if not 0 < self.margin < 1 or not 0 < self.confidence < 1 or self.min_tokens < 1:
            raise ValueError("Invalid margin, confidence, or semantic token threshold")
        if self.individual_design not in {"sample", "api_sample", "census", "none"}:
            raise ValueError("Choose sample, api_sample, census or none for individual records")
        if set(self.formats) - {"csv", "parquet"}:
            raise ValueError("Output formats are csv and parquet")
        if self.as_of is not None and date.fromisoformat(self.as_of) > date.today():
            raise ValueError("as_of cannot be in the future")


def options(config):
    values = dict(config.raw.get("field_study") or {})
    values.setdefault("year_min", config.characterization.year_min)
    values.setdefault("year_max", config.characterization.year_max)
    values.setdefault("types", config.corpus.types)
    values.setdefault("languages", ["en"] if config.corpus.require_english_abstract else [])
    for name in ("types", "languages", "horizons", "external_weights", "formats"):
        if name in values:
            values[name] = tuple(values[name])
    for name, level in (("field_ids", "fields"), ("domain_ids", "domains")):
        if name in values:
            values[name] = tuple(identifier(x, level) for x in values[name])
            if None in values[name]:
                raise ValueError(f"Invalid identifier in {name}")
    study = StudyConfig(**values)
    temporal = config.temporal
    if temporal.cuts and any(
        min(temporal.full_history_start, cut.history_start) < study.year_min
        or cut.cut + temporal.emergence_horizon_years > study.year_max
        or cut.history_start > cut.cut
        or cut.emergence_year != cut.cut + 1
        or cut.cut - cut.history_start + 1 != temporal.history_window_years
        for cut in temporal.cuts
    ):
        raise ValueError("Temporal cuts need complete history, predictor and emergence within study years")
    return study


def effective_config(cfg, study):
    from slpe.openalex.budget import Budget

    return {
        "field_study": asdict(study), "temporal": asdict(cfg.temporal), "seed": cfg.seed,
        "api": {"base_url": cfg.openalex.base_url, "timeout": cfg.openalex.timeout_seconds,
                "attempts": cfg.openalex.max_retries, "budget": asdict(Budget(**cfg.openalex.budget_policy)),
                "cache": "fresh_per_run_and_frozen_on_resume"},
        "schema": 1,
    }


def select_fields(taxonomy, study):
    fields = taxonomy["tables"]["fields"]
    if set(study.field_ids) - fields.keys() or set(study.domain_ids) - taxonomy["tables"]["domains"].keys():
        raise ValueError("Configured field/domain absent from frozen taxonomy")
    selected = {k: v for k, v in fields.items() if (
        (not study.field_ids or k in study.field_ids)
        and (not study.domain_ids or v["domain_id"] in study.domain_ids)
    )}
    if not selected:
        raise ValueError("No fields match the configuration")
    return selected


def year_range(study):
    return range(study.year_min, study.year_max + 1)


def joining(*parts):
    return ",".join(x for x in parts if x)


def group(key, filters, by="publication_year"):
    return Query(key, "works", {"filter": filters, "group_by": by})


def plan_queries(fields, study, as_of):
    years = year_range(study)
    type_filter = "type:" + "|".join(study.types)
    language = "language:" + "|".join(study.languages) if study.languages else ""
    for y in years:
        yield group(f"global/{y}/classification", f"publication_year:{y}",
                    "primary_topic.field.id:include_unknown")

    for f in fields:
        base = _base_filter(f, study.year_min, study.year_max)
        eligible = joining(base, type_filter, "has_references:true" if study.require_references else "")
        metrics = {
            "all_works": base,
            "type_scope": joining(base, type_filter),
            "bibliographic_proxy": eligible,
            "abstract": joining(eligible, "has_abstract:true"),
            "english": joining(eligible, "language:en"),
            "semantic_proxy": joining(eligible, "has_abstract:true", language),
            "references": joining(eligible, "has_references:true")
                if not study.require_references else eligible,
            "cited": joining(eligible, "cited_by_count:>0"),
            "open_access": joining(eligible, "is_oa:true"),
            "journal_article": joining(base, "type:article,primary_location.source.type:journal"),
            "article_type": joining(base, "type:article"),
            "article_or_conference_type": joining(base, "type:article|conference-paper"),
            "oa_semantic_proxy": joining(eligible, "is_oa:true,has_abstract:true", language),
            "oa_references": joining(eligible, "is_oa:true",
                                     "has_references:true" if not study.require_references else ""),
            "conference_type": joining(base, "type:conference-paper"),
            "conference_source": joining(base, "primary_location.source.type:conference"),
        }
        for label, filters in metrics.items():
            yield group(f"field/{f}/annual/{label}", filters)
        for horizon in study.horizons:
            cap = years_before(as_of, horizon)
            if cap >= date(study.year_min, 1, 1):
                truncated = min(cap, date(study.year_max, 12, 31))
                filters = joining(f"primary_topic.field.id:{f}",
                                  f"from_publication_date:{study.year_min}-01-01",
                                  f"to_publication_date:{truncated.isoformat()}", type_filter)
                yield group(f"field/{f}/annual/mature_{horizon}", joining(
                    filters, "has_references:true" if study.require_references else ""
                ))
                yield group(f"field/{f}/annual/potential_disruption_{horizon}",
                            joining(filters, "has_references:true"))
        for y in years:
            base_year = f"primary_topic.field.id:{f},publication_year:{y}"
            corpus_year = joining(base_year, type_filter,
                                  "has_references:true" if study.require_references else "")
            yield group(f"field/{f}/{y}/document_type", base_year, "type:include_unknown")
            yield group(f"field/{f}/{y}/oa_status", corpus_year, "open_access.oa_status:include_unknown")
            if study.thematic_by_year:
                yield group(f"field/{f}/{y}/primary_subfield", corpus_year,
                            "primary_topic.subfield.id:include_unknown")
        if not study.thematic_by_year:
            yield group(f"field/{f}/all/primary_subfield", eligible,
                        "primary_topic.subfield.id:include_unknown")


def ratio(a, b):
    return a / b if a is not None and b else None


def safe_total(values):
    values = list(values)
    return sum(values) if values and None not in values else None


def diversity(weights, universe=None):
    weights = [w for w in weights if w > 0]
    if not weights:
        return {key: None for key in (
            "categories", "entropy", "entropy_associated", "entropy_possible",
            "effective", "largest", "concentration", "gini_simpson",
        )}
    total = sum(weights)
    p = [w / total for w in weights]
    h = -sum(x * math.log(x) for x in p)
    concentration = sum(x * x for x in p)
    return {"categories": len(p), "entropy": h,
            "entropy_associated": h / math.log(len(p)) if len(p) > 1 else 0.0,
            "entropy_possible": h / math.log(universe) if universe and universe > 1 else (
                0.0 if universe == 1 else None),
            "effective": math.exp(h), "largest": max(p), "concentration": concentration,
            "gini_simpson": 1 - concentration}


def diagnostic(query, issue, detail=None, *, severity="blocking", related=()):
    return {"query": query, "issue": issue, "detail": detail, "severity": severity,
            "related_queries": list(related)}


def completion_state(notes):
    if any(note["severity"] == "blocking" for note in notes):
        return "incomplete"
    return "completed_with_qualifications" if notes else "completed"


def aggregate_rows(journal, fields, taxonomy, study, as_of):
    status = {row["id"]: row for row in journal.status()}
    yearly, distributions, notes, global_years = [], [], [], []
    queries = list(plan_queries(fields, study, as_of))
    annual = {}
    grouped = {}
    annual_metrics = {f: [] for f in fields}
    for q in queries:
        if "/annual/" in q.id:
            _, fid, _, name = q.id.split("/")
            annual_metrics[fid].append((name, q.id))
    for q in queries:
        rows = journal.results(q.id)
        st = status.get(q.id, {})
        if rows is None:
            notes.append(diagnostic(q.id, "query_pending", st.get("failure")))
            continue
        expected = st["source_count_min"]
        if st["source_count_max"] != expected or sum(x["count"] for x in rows) != expected:
            notes.append(diagnostic(q.id, "source_count_disagrees",
                                    "Group partition does not reconcile with provider total"))
            continue
        if "/annual/" in q.id:
            buckets = {}
            limits = re.findall(r"(?:from|to)_publication_date:(\d{1,4})-", q.params["filter"])
            valid_range = range(int(limits[0]), int(limits[-1]) + 1) if limits else year_range(study)
            bad = False
            for row in rows:
                key = str(row.get("key"))
                if not key.isdecimal() or int(key) not in valid_range:
                    notes.append(diagnostic(q.id, "outside_year_bucket", key))
                    bad = True
                    continue
                buckets[int(key)] = row["count"]
            if not bad and sum(buckets.values()) == expected:
                annual[q.id] = buckets
        else:
            grouped[q.id] = (rows, expected)
    for y in year_range(study):
        qid = f"global/{y}/classification"
        source = grouped.get(qid)
        known = Counter()
        unclassified = unknown_taxonomy = total = None
        if source is not None:
            rows, total = source
            unclassified = unknown_taxonomy = 0
            for row in rows:
                raw = row.get("key")
                key = identifier(raw, "fields")
                if raw in (None, "unknown", UNKNOWN):
                    unclassified += row["count"]
                elif key in taxonomy["tables"]["fields"] and taxonomy["tables"]["fields"][key]["valid"]:
                    known[key] += row["count"]
                else:
                    unknown_taxonomy += row["count"]
        if unknown_taxonomy:
            notes.append(diagnostic(qid, "unknown_taxonomy_bucket", str(y), severity="warning"))
        global_years.append({"year": y, "total": total, "primary_classified": sum(known.values())
                             if total is not None else None, "unclassified": unclassified,
                             "unknown_taxonomy": unknown_taxonomy, "query": qid,
                             "source": "api_aggregate"})
        for f, d in fields.items():
            row = {"field": f, "field_name": d["name"], "domain": d["domain_id"], "year": y,
                   "source": "api_aggregate", "primary_partition_total": safe_total([
                       known[k] for k in fields
                   ]) if total else total}
            capture = status.get(f"field/{f}/annual/bibliographic_proxy", {})
            row["aggregate_population_retrieved_from"] = capture.get("started")
            row["aggregate_population_retrieved_through"] = capture.get("finished")
            for label, qid in annual_metrics[f]:
                value = annual.get(qid)
                row[label] = value.get(y, 0) if value is not None else None
                row[f"{label}_state"] = ("observed" if value is not None else
                                         "inconsistent" if any(n["query"] == qid
                                                               and n["issue"] != "query_pending"
                                                               for n in notes) else "missing")
            for h in study.horizons:
                if date(y, 1, 1) > years_before(as_of, h):
                    for label in (f"mature_{h}", f"potential_disruption_{h}"):
                        row[label], row[f"{label}_state"] = 0, "structural_zero"
            comparisons = {
                "type_scope": ("all_works",),
                "bibliographic_proxy": ("type_scope",),
                "abstract": ("bibliographic_proxy",), "english": ("bibliographic_proxy",),
                "semantic_proxy": ("abstract", "bibliographic_proxy", *(
                    ("english",) if study.languages == ("en",) else ()
                )),
                "references": ("bibliographic_proxy",), "cited": ("bibliographic_proxy",),
                "open_access": ("bibliographic_proxy",),
                "oa_semantic_proxy": ("open_access", "semantic_proxy"),
                "oa_references": ("open_access", "references"),
                "article_or_conference_type": ("all_works",),
                "article_type": ("article_or_conference_type", "all_works"),
                "journal_article": ("article_type",), "conference_source": ("all_works",),
                "conference_type": ("article_or_conference_type",),
            }
            for h in study.horizons:
                comparisons[f"mature_{h}"] = ("bibliographic_proxy",)
                comparisons[f"potential_disruption_{h}"] = (f"mature_{h}", "references")
            for label, parents in comparisons.items():
                n = row[label]
                for parent in parents:
                    if n is not None and row[parent] is not None and n > row[parent]:
                        notes.append(diagnostic(f"field/{f}/annual/{label}", "cross_query_drift",
                                                f"{y}: {label}={n} > {parent}={row[parent]}",
                                                related=[f"field/{f}/annual/{parent}"]))
                        row[label], row[f"{label}_state"] = None, "inconsistent"
                        break
                    if row.get(f"{parent}_state", "").startswith("inconsistent"):
                        row[label], row[f"{label}_state"] = None, "inconsistent_dependency"
                        break
            for label in ("abstract", "english", "semantic_proxy", "references", "cited", "open_access"):
                row[f"{label}_fraction"] = ratio(row[label], row["bibliographic_proxy"])
            for label in ("oa_semantic_proxy", "oa_references"):
                row[f"{label}_fraction"] = ratio(row[label], row["open_access"])
            row["uncited"] = (row["bibliographic_proxy"] - row["cited"]
                              if row["cited_fraction"] is not None else None)
            row["without_references"] = (row["bibliographic_proxy"] - row["references"]
                                         if row["references_fraction"] is not None else None)
            row["primary_population_count"] = known[f] if total is not None else None
            row["primary_share"] = ratio(row["primary_population_count"], row["primary_partition_total"])
            if total is not None and row["all_works"] is not None and row["all_works"] != known[f]:
                notes.append(diagnostic(qid, "classification_counts_differ",
                                        f"field {f}: year vs publication-date frame or source drift",
                                        severity="warning",
                                        related=[f"field/{f}/annual/all_works"]))
            yearly.append(row)
    for key, (rows, denominator) in grouped.items():
        if not key.startswith("field/"):
            continue
        _, f, y, family = key.split("/")
        if not rows:
            rows = [{"key": None, "count": 0}]
        for bucket in rows:
            raw = bucket.get("key")
            if family == "primary_subfield":
                subfield = taxonomy["tables"]["subfields"].get(identifier(raw, "subfields"))
                category = (subfield["id"] if subfield and subfield["valid"]
                            and subfield["field_id"] == f else UNKNOWN)
                issue = None if category != UNKNOWN else "unmapped_or_incompatible"
            else:
                category = str(raw).split("/")[-1] if raw not in (None, "unknown") else UNKNOWN
                issue = None if category != UNKNOWN else "unknown"
            distributions.append({"field": f, "year": None if y == "all" else int(y),
                                  "family": family, "category": category, "raw_category": raw,
                                  "count": bucket["count"], "denominator": denominator,
                                  "share": ratio(bucket["count"], denominator), "issue": issue,
                                  "source": "api_aggregate", "query": key})
    for f in fields:
        previous = None
        for row in (r for r in yearly if r["field"] == f):
            value = row["all_works"]
            row["growth_absolute"] = (value - previous if value is not None and previous is not None
                                      else None)
            row["growth_relative"] = ratio(row["growth_absolute"], previous)
            previous = value
    return yearly, distributions, global_years, notes


def temporal_rows(yearly, fields, temporal, study, as_of):
    index = {(r["field"], r["year"]): r for r in yearly}
    rows = []
    for f in fields:
        for cut in temporal.cuts:
            emerged = cut.cut + temporal.emergence_horizon_years
            windows = [
                ("observed_history", temporal.full_history_start, cut.cut),
                ("predictor", cut.history_start, cut.cut),
                ("emergence", cut.cut + 1, emerged),
                *[(f"citation_observation_{h}", emerged + 1, emerged + h) for h in study.horizons],
            ]
            for name, start, end in windows:
                years = [index.get((f, y), {}) for y in range(start, end + 1)]
                observation_only = name.startswith("citation_observation_")
                row = {"field": f, "cut": cut.name, "window": name, "start": start, "end": end,
                       "years_with_data": sum(x.get("all_works") is not None for x in years),
                       "window_calendar_complete": date(end, 12, 31) <= as_of}
                for metric in ("bibliographic_proxy", "semantic_proxy", "references", "open_access",
                               *[f"{m}_{h}" for h in study.horizons for m in (
                                   "mature", "potential_disruption",
                               )]):
                    row[metric] = None if observation_only else safe_total(y.get(metric) for y in years)
                    states = [y.get(f"{metric}_state", "missing") for y in years]
                    row[f"{metric}_state"] = ("calendar_window_only" if observation_only else
                        "inconsistent_dependency" if any(x.startswith("inconsistent") for x in states)
                        else "missing" if row[metric] is None else "observed")
                rows.append(row)
    return rows
