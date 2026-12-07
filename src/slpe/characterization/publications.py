"""Publication-level indicators on a reconciled local bibliography."""

from __future__ import annotations

import json
import math
import random
from collections import Counter, defaultdict
from datetime import date
from itertools import product
from statistics import NormalDist
from urllib.parse import urlsplit

from slpe.characterization.aggregates import diversity, ratio, year_range
from slpe.characterization.inference import design_summary
from slpe.characterization.study import UNKNOWN, identifier, years_before
from slpe.manifest import stable_sha256

OPEN_LICENSE = {
    "cc0", "cc-by", "cc-by-sa", "cc-by-nd", "cc-by-nc", "cc-by-nc-sa", "cc-by-nc-nd",
}
WEIGHT_EPS = 1e-12


def mapping(value):
    return value if isinstance(value, dict) else {}


def frame_sample_size(population, margin, confidence):
    if population <= 1:
        return population
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    n0 = z * z * .25 / (margin * margin)
    return min(population, math.ceil(population * n0 / (population - 1 + n0)))


def field_assignment(record, taxonomy):
    tables = taxonomy["tables"]
    issues = Counter()
    primary = mapping(record.get("primary_topic"))
    first = identifier(primary.get("id"), "topics")
    first_node = tables["topics"].get(first, {})
    first_field = first_node["field_id"] if first_node.get("valid") else None
    primary_claim = identifier(primary.get("field"), "fields")
    subfield_claim = identifier(primary.get("subfield"), "subfields")
    if (primary_claim not in (None, first_field)
            or subfield_claim not in (None, first_node.get("subfield_id"))):
        first_field = None
        issues["primary_hierarchy_mismatch"] += 1
    if first_field is None:
        issues["unknown_primary"] += 1

    unique = {}
    for topic in record.get("topics") or []:
        topic = mapping(topic)
        tid = identifier(topic.get("topic_id") or topic.get("id"), "topics")
        frozen = tables["topics"].get(tid, {})
        if not frozen.get("valid"):
            issues["unmapped_topic"] += 1
            continue
        claim_field = identifier(topic.get("field_id") or topic.get("field"), "fields")
        claim_subfield = identifier(topic.get("subfield_id") or topic.get("subfield"), "subfields")
        if (claim_field not in (None, frozen["field_id"])
                or claim_subfield not in (None, frozen["subfield_id"])):
            issues["topic_hierarchy_mismatch"] += 1
            continue
        raw = topic.get("score")
        if raw is None:
            issues["missing_score"] += 1
            score = None
        elif (type(raw) not in (int, float) or not math.isfinite(raw) or not 0 <= raw <= 1):
            issues["invalid_score"] += 1
            score = None
        else:
            score = float(raw)
        if tid in unique:
            issues["duplicate_topic"] += 1
        if tid not in unique or (score is not None and (
            unique[tid] is None or score > unique[tid]
        )):
            unique[tid] = score
    if not unique:
        issues["no_valid_topics"] += 1
    uniform_mass = Counter(tables["topics"][tid]["field_id"] for tid in unique)
    score_mass = Counter()
    for tid, score in unique.items():
        if score and score > 0:
            score_mass[tables["topics"][tid]["field_id"]] += score
    total = sum(score_mass.values())
    uniform = {f: n / len(unique) for f, n in uniform_mass.items()}
    if unique and not total:
        issues["weighted_uniform_fallback"] += 1
    weighted = {f: n / total for f, n in score_mass.items()} if total else uniform.copy()
    return first_field, unique, {"uniform": uniform, "weighted": weighted}, issues


def dominant(weights):
    if not weights:
        return UNKNOWN
    highest = max(weights.values())
    winners = [f for f, w in weights.items() if abs(w - highest) <= WEIGHT_EPS]
    return winners[0] if len(winners) == 1 else "(tie)"


def external_weight(primary, distribution):
    return 1 - distribution[primary] if primary in distribution else None


def direct_pdf(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return bool(host and parsed.scheme in {"http", "https"}
                and not (host == "openalex.org" or host.endswith(".openalex.org")))


def oa_indicators(record):
    best = mapping(record.get("best_oa_location"))
    primary = mapping(record.get("primary_location"))
    supplied = record.get("locations")
    locations = supplied if isinstance(supplied, list) else None
    content = mapping(record.get("has_content"))
    declared = record.get("locations_count")
    truncated = (declared > len(locations) if type(declared) is int and locations is not None else None)
    known = locations is not None or bool(best) or bool(primary)
    candidates = {}
    for loc in (best, primary, *(locations or [])):
        loc = mapping(loc)
        url = loc.get("pdf_url")
        if ((loc.get("is_oa") is True or loc is best) and direct_pdf(url)):
            candidates.setdefault(url, loc)
    best_url = best.get("pdf_url")
    available = True if candidates else (
        None if locations is None or truncated is not False
        or any(mapping(loc).get("is_oa") is None and direct_pdf(mapping(loc).get("pdf_url"))
               for loc in (locations or [])) else False
    )
    potential_locations = {
        (str(loc.get("id") or loc.get("landing_page_url") or loc.get("pdf_url") or loc))
        for loc in (mapping(x) for x in locations or []) if loc.get("is_oa") is True
    }
    potential_locations.update(
        str(loc.get("id") or loc.get("landing_page_url") or loc.get("pdf_url") or loc)
        for loc in (best, primary) if loc and (loc is best or loc.get("is_oa") is True)
    )
    known_license = {str(loc.get("license")).lower() for loc in candidates.values()}
    first = candidates.get(best_url) if isinstance(best_url, str) else None
    representative = first or next(iter(candidates.values()), {})
    source = mapping(representative.get("source"))
    url = representative.get("pdf_url")
    return {
        "best_oa_location": bool(best) if "best_oa_location" in record else None,
        "best_oa_pdf": direct_pdf(best_url) if "best_oa_location" in record else None,
        "primary_location_known": bool(primary) if "primary_location" in record else None,
        "primary_open_pdf": (primary.get("is_oa") is True and direct_pdf(primary.get("pdf_url")))
            if "primary_location" in record else None,
        "potential_free_pdf": available,
        "alternative_free_pdf": (True if any(u != best_url for u in candidates) else
                                 False if locations is not None and truncated is False
                                 and available is not None else None),
        "multiple_oa_locations": (True if len(potential_locations) >= 2 else
                                  False if locations is not None and truncated is False else None),
        "locations_truncated": truncated,
        "locations_unknown": not known,
        "open_license_on_observed_pdf": bool(known_license & OPEN_LICENSE) if candidates else None,
        "license_unknown_on_observed_pdf": bool(known_license & {"none", "", "unknown"}) if candidates else None,
        "hosted_openalex_pdf": content.get("pdf") if type(content.get("pdf")) is bool else None,
        "hosted_openalex_tei": content.get("grobid_xml")
            if type(content.get("grobid_xml")) is bool else None,
        "automated_acquisition_permitted": None,
        "text_reuse_permitted": None,
        "verified_full_text": None,
    }, ({
        "pdf_license": representative.get("license") or UNKNOWN,
        "pdf_version": representative.get("version") or UNKNOWN,
        "pdf_host": source.get("display_name") or urlsplit(url).hostname or UNKNOWN,
        "pdf_host_type": source.get("type") or UNKNOWN,
    } if url else {})


def nonnegative_count(value):
    return value if type(value) is int and value >= 0 else None


def publication_date(pub):
    try:
        value = date.fromisoformat(pub["publication_date"])
        return value if value.year == pub["publication_year"] else None
    except (KeyError, TypeError, ValueError):
        return None


def document_indicators(record, study, as_of):
    pub = record["publication"]
    title = pub.get("title")
    title_usable = isinstance(title, str) and bool(title.strip())
    abstract = pub.get("abstract")
    reconstructed = isinstance(abstract, str) and bool(abstract.strip())
    tokens = len(abstract.split()) if reconstructed else None
    lang = pub.get("language")
    language_match = (None if not lang else lang in study.languages) if study.languages else True
    malformed = (record.get("abstract_index_malformed") or pub.get("abstract_collisions", 0) > 0
                 or pub.get("abstract_invalid_positions", 0) > 0 or pub.get("abstract_truncated"))
    if not title_usable:
        reason = "title_missing"
    elif malformed:
        reason = "abstract_malformed"
    elif not reconstructed:
        reason = "abstract_missing_or_empty"
    elif tokens < study.min_tokens:
        reason = "abstract_short"
    elif language_match is not True:
        reason = "language_not_target" if lang else "language_unknown"
    else:
        reason = "eligible"
    ref_keys = {r.get("cited_id") for r in record.get("references") or [] if isinstance(r, dict)}
    ref_keys.discard(None)
    ref_count = len(ref_keys) if isinstance(record.get("references"), list) else (
        nonnegative_count(pub.get("n_references_present"))
    )
    citations = nonnegative_count(pub.get("cited_by_count", record.get("cited_by_count")))
    day = publication_date(pub)
    opened = mapping(record.get("open_access")).get("is_oa")
    pdf, categories = oa_indicators(record)
    indicator = {
        "title": title_usable, "abstract_reconstructed": reconstructed, "english": lang == "en" if lang else None,
        "title_abstract_english_metadata": title_usable and reconstructed and lang == "en" if lang else None,
        "semantic_validated": reason == "eligible",
        "references": ref_count > 0 if ref_count is not None else None,
        "cited_current": citations > 0 if citations is not None else None,
        "open_access": opened if type(opened) is bool else None,
        **pdf,
    }
    for h in study.horizons:
        maturity = day <= years_before(as_of, h) if day else None
        indicator[f"mature_{h}"] = maturity
        indicator[f"potential_disruption_{h}"] = maturity and ref_count > 0 if (
            maturity is not None and ref_count is not None
        ) else None
        indicator[f"direct_citations_in_horizon_{h}"] = None
    numeric = {"abstract_tokens": tokens, "abstract_characters": len(abstract) if reconstructed else None,
               "reference_count": ref_count, "citations_current": citations}
    categories["semantic_status"] = reason
    return indicator, numeric, categories


class Moments:
    """Stream an exact histogram for integers or a bounded one for fractional weights."""

    def __init__(self, resolution=None):
        self.histogram = Counter()
        self.resolution = resolution
        self.n = 0
        self.mean = 0.0
        self.squared = 0.0

    def add(self, value):
        if value is None:
            return
        self.n += 1
        diff = value - self.mean
        self.mean += diff / self.n
        self.squared += diff * (value - self.mean)
        key = round(value / self.resolution) * self.resolution if self.resolution else value
        self.histogram[key] += 1

    def record(self):
        row = {"valid": self.n, "mean": self.mean if self.n else None,
               "sd": math.sqrt(max(0, self.squared) / (self.n - 1)) if self.n > 1 else None,
               "quantile_resolution": self.resolution}
        points = [(p, math.ceil(p * self.n)) for p in (.05, .25, .5, .75, .95)]
        total = 0
        for key, count in sorted(self.histogram.items()):
            total += count
            while points and total >= points[0][1]:
                q, _ = points.pop(0)
                row[f"p{int(q * 100):02d}"] = key
        return row


def bibliography_draw(store, fields, study, seed):
    saved = store.db.execute("SELECT value FROM settings WHERE key='plan'").fetchone()
    if not saved:
        raise ValueError("The bibliography needs a saved exhaustive acquisition plan (resume it first)")
    plan = json.loads(saved[0])
    if (plan["mode"] != "exhaustive" or set(plan["types"]) != set(study.types)
            or plan["require_abstract"] or plan["languages"]
            or plan["require_references"] != study.require_references):
        raise ValueError("Bibliography must be exhaustive with matching types/reference rule and no abstract/language gate")
    strata = {(str(r["field"]), r["year"]): r for r in store.progress()["strata"]}
    draw = []
    for field, year in product(fields, year_range(study)):
        info = strata.get((field, year))
        if not info or info["reconciliation"] != "reconciled":
            raise ValueError(f"Missing reconciled bibliographic frame for {field}/{year}")
        population = info["accepted"]
        n = frame_sample_size(population, study.margin, study.confidence) if (
            study.individual_design == "sample"
        ) else population
        cell_seed = int(stable_sha256([seed, field, year])[:15], 16)
        dates = store.db.execute(
            "SELECT min(json_extract(metadata,'$.publication.collected_utc')), "
            "max(json_extract(metadata,'$.publication.collected_utc')) FROM works WHERE field=? AND year=?",
            (int(field), year),
        ).fetchone()
        draw.append({"field": field, "year": year, "population": population, "drawn": n,
                     "local_frame": population, "received": info["received"], "valid": population,
                     "duplicates": sum(n for key, n in info["reasons"].items() if key.startswith("duplicate")),
                     "invalid": sum(n for key, n in info["reasons"].items()
                                    if not key.startswith(("duplicate", "semantic", "scan"))
                                    and key not in {"replay_existing", "after_target"}),
                     "local_source_count_first": info["expected"],
                     "local_source_count_last": info["last_expected"],
                     "retrieved_from": dates[0], "retrieved_through": dates[1],
                     "seed": cell_seed, "inclusion_probability": ratio(n, population),
                     "source": "local_census" if n == population else "stratified_srswor"})
    return draw


def summarize_publications(store, draw, taxonomy, study, as_of, record_draw):
    output = defaultdict(list)
    global_weight = defaultdict(Counter)
    transfer, association, confusion = [defaultdict(Counter) for _ in range(3)]
    normalizers = defaultdict(Counter)
    possible_fields = sorted(taxonomy["tables"]["fields"])
    all_fields = len(possible_fields)
    topic_totals = Counter(
        node["field_id"] for node in taxonomy["tables"]["topics"].values() if node["valid"]
    )
    descriptive = any(row.get("source") == "openalex_api_sample_descriptive" for row in draw)
    if descriptive and any(row.get("inclusion_probability") is not None for row in draw):
        raise ValueError("Cannot combine remote descriptive draws with a probability frame")
    for frame in draw:
        field, year, n, population = (frame[k] for k in ("field", "year", "drawn", "population"))
        source = frame["source"]
        base = {"field": field, "year": year, "source": source, "frame_size": population,
                "drawn": n, "inclusion_probability": frame.get("inclusion_probability")}
        if not n:
            for metric in ("semantic_validated", "references", "potential_free_pdf",
                           *[f"potential_disruption_{h}" for h in study.horizons]):
                output["document_indicators"].append({**base, "metric": metric, "yes": 0,
                    "valid": 0, "missing": 0, "fraction": None, "estimate_yes_ht": None,
                    "estimate_valid_ht": None, "ci_low": None, "ci_high": None,
                    "ci_method": "empty_frame" if population == 0 else "no_valid_documents"})
            continue
        positions = (None if descriptive or n == population else
                     set(random.Random(frame["seed"]).sample(range(population), n)))
        weight = 1 if descriptive else population / n
        valid, positives, audit = Counter(), Counter(), Counter()
        categories = defaultdict(Counter)
        numbers = defaultdict(Moments)
        metrics = defaultdict(lambda: Moments(.001))
        assignment = defaultdict(Counter)
        observed = 0
        for offset, record in enumerate(store.iter_publications(int(field), start=year, end=year)):
            if positions is not None and offset not in positions:
                continue
            observed += 1
            pub = record["publication"]
            record_draw({"work_id": pub["work_id"], **base, "retrieved_utc": pub["collected_utc"]})
            indicator, numeric, labels = document_indicators(record, study, as_of)
            for label, value in indicator.items():
                valid[label] += int(value is not None)
                positives[label] += int(value is True)
            for label, value in numeric.items():
                numbers[label].add(value)
            for label, value in labels.items():
                categories[label][value] += 1
            primary, topics, weights, issues = field_assignment(record, taxonomy)
            audit.update(issues)
            if primary is not None and primary != field:
                audit["frozen_primary_differs_from_frame"] += 1
            primary = primary or UNKNOWN
            categories["frozen_primary"][primary] += 1
            if primary != UNKNOWN:
                first_id = identifier(mapping(record.get("primary_topic")).get("id"), "topics")
                categories["primary_topic"][first_id] += 1
                categories["primary_subfield"][taxonomy["tables"]["topics"][first_id]["subfield_id"]] += 1
            for topic, score in topics.items():
                categories["associated_topic"][topic] += 1
                if score is not None:
                    categories["topic_score_band"][f"{topic}:{min(9, int(score * 10)) / 10:.1f}"] += 1
                metrics["topic_score"].add(score)
            for method, distribution in {"primary": {primary: 1} if primary != UNKNOWN else {},
                                         **weights}.items():
                primary_match = dominant(distribution)
                normalizers[method]["frame"] += weight
                if distribution:
                    normalizers[method]["assigned"] += weight
                if method != "primary":
                    confusion[method][primary, primary_match] += weight
                    measures = diversity(distribution.values(), all_fields)
                    external = external_weight(primary, distribution)
                    metrics[f"{method}.external_weight"].add(external)
                    if distribution and external is None:
                        audit[f"{method}.primary_without_positive_weight"] += 1
                    for name, value in measures.items():
                        metrics[f"{method}.{name}"].add(value)
                    for threshold in study.external_weights:
                        key = f"{method}.external_gt_{threshold:g}"
                        valid[key] += int(external is not None)
                        positives[key] += int(external is not None and external > threshold)
                    multi = f"{method}.multiple_fields"
                    valid[multi] += int(bool(distribution))
                    positives[multi] += int(len(distribution) > 1)
                    agree = f"{method}.agrees_with_primary"
                    comparable = primary != UNKNOWN and primary_match not in {UNKNOWN, "(tie)"}
                    valid[agree] += int(comparable)
                    positives[agree] += int(comparable and primary == primary_match)
                    for a, b in product(distribution, repeat=2):
                        association[method][a, b] += weight
                    if distribution:
                        transfer[method, primary].update({k: w * weight for k, w in distribution.items()})
                for target, share in distribution.items():
                    assignment[method][target] += weight * share
                    global_weight[method][target] += weight * share
                    for k in ("semantic_validated", "references", "potential_free_pdf", "open_access"):
                        value = indicator[k]
                        if value is not None:
                            assignment[f"{method}.{k}.valid"][target] += weight * share
                        if value is True:
                            assignment[f"{method}.{k}.yes"][target] += weight * share
        if observed != n:
            raise ValueError(f"Bibliography changed while drawing {field}/{year}")
        for metric, v in valid.items():
            yes = positives[metric]
            stats = design_summary([{**base, "yes": yes, "valid": v}], study.confidence)
            output["document_indicators"].append({**base, "metric": metric, "yes": yes, "valid": v,
                "missing": n - v, "fraction": ratio(yes, v),
                "estimate_yes_ht": stats["estimate_total"],
                "estimate_valid_ht": stats["estimate_valid"], "ci_low": stats["ci_fraction_low"],
                "ci_high": stats["ci_fraction_high"], "ci_method": stats["uncertainty"]})
        for kind, values in {**numbers, **metrics}.items():
            record = values.record()
            estimate = (design_summary([{**base, **record}], study.confidence, measures=True)
                        if kind != "topic_score" else {"uncertainty": "topic_cluster_intervals_unavailable"})
            output["numeric_indicators"].append({**base, "metric": kind, **record,
                                                 "missing": n - record["valid"] if kind != "topic_score" else None,
                                                 "unit": "topic" if kind == "topic_score" else "publication",
                                                 "ci_low": estimate.get("ci_fraction_low"),
                                                 "ci_high": estimate.get("ci_fraction_high"),
                                                 "ci_method": estimate["uncertainty"]})
            if kind.endswith((".entropy", ".effective", ".external_weight", ".categories")):
                output["numeric_histograms"].extend({**base, "metric": kind, "value": k, "count": count}
                                                  for k, count in values.histogram.items())
        for family in ("primary_topic", "associated_topic"):
            counts = categories[family]
            possible = topic_totals[field] if family == "primary_topic" else sum(topic_totals.values())
            output["topic_diversity"].append({**base, "family": family, "assignments": sum(counts.values()),
                "possible_topics": possible, **diversity(counts.values(), possible)})
        for family, counts in categories.items():
            denominator = n if family == "associated_topic" else sum(counts.values())
            output["document_categories"].extend({**base, "family": family, "category": k,
                "count": count, "denominator": denominator, "share": count / denominator,
                "estimate_ht": None if descriptive else count * weight} for k, count in counts.items())
        output["assignment_audit"].extend({**base, "issue": k, "occurrences": v}
                                          for k, v in audit.items())
        for method in ("primary", "uniform", "weighted"):
            for target, contribution in assignment[method].items():
                row = {**base, "method": method, "assigned_field": target,
                       "contribution_ht": contribution}
                for metric in ("semantic_validated", "references", "potential_free_pdf", "open_access"):
                    numerator = assignment[f"{method}.{metric}.yes"][target]
                    denominator = assignment[f"{method}.{metric}.valid"][target]
                    row[f"{metric}_yes_ht"] = numerator
                    row[f"{metric}_valid_ht"] = denominator
                    row[f"{metric}_fraction"] = ratio(numerator, denominator)
                output["field_assignment"].append(row)
    for method in ("primary", "uniform", "weighted"):
        if not normalizers[method]["frame"]:
            continue
        counts = global_weight[method]
        output["assignment_summary"].extend({"method": method, "field": f,
            "estimated_weight_mass": mass, "classified_mass": normalizers[method]["assigned"],
            "frame_population": normalizers[method]["frame"],
            "share": ratio(mass, normalizers[method]["assigned"]), "source": "local_frame_ht"}
            for f in possible_fields for mass in [counts[f]])
    for method, counts in confusion.items():
        output["assignment_agreement"].extend({"method": method, "primary": a, "dominant": b,
            "estimated_count": n, "denominator": normalizers[method]["frame"],
            "share": ratio(n, normalizers[method]["frame"]), "source": "local_frame_ht"}
            for (a, b), n in counts.items())
    for method, counts in association.items():
        output["association_matrix"].extend({"method": method, "field_a": a, "field_b": b,
            "estimated_count": n, "denominator": normalizers[method]["assigned"],
            "joint_share": ratio(n, normalizers[method]["assigned"]),
            "jaccard": ratio(n, counts[a, a] + counts[b, b] - n), "source": "local_frame_ht"}
            for a, b in product(possible_fields, repeat=2) for n in [counts[a, b]])
    for (method, primary), counts in transfer.items():
        denominator = sum(counts.values())
        output["weight_transfer_matrix"].extend({"method": method, "primary": primary,
            "assigned_field": assigned, "estimated_weight_mass": n, "denominator": denominator,
            "conditional_share": ratio(n, denominator), "source": "local_frame_ht"}
            for assigned in possible_fields for n in [counts[assigned]])
    if descriptive:
        # Unweighted summaries of observed documents have distinct column names.
        renamed = {"contribution_ht": "observed_contribution",
                   "estimated_count": "observed_count",
                   "estimated_weight_mass": "observed_weight_mass",
                   "frame_population": "observed_works"}
        for name in ("association_matrix", "assignment_agreement", "weight_transfer_matrix",
                     "field_assignment", "assignment_summary"):
            for row in output[name]:
                if row["source"] == "local_frame_ht":
                    row["source"] = "openalex_api_sample_descriptive"
                for key in list(row):
                    if key in renamed:
                        row[renamed[key]] = row.pop(key)
                    elif key.endswith("_ht") and name == "field_assignment":
                        row[key.removesuffix("_ht") + "_observed"] = row.pop(key)
    return dict(output)
