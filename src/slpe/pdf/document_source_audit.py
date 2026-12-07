"""Offline comparison of document routes in the hash-verified T2.1 sample."""

import csv
import json
import sqlite3
from collections import Counter
from contextlib import closing
from urllib.parse import urlsplit

from slpe.collection.definitive import write_json
from slpe.manifest import file_sha256
from slpe.pdf.document_policy import SourcePolicy, documented_candidates
from slpe.pdf.document_rights import FAMILIES, license_terms, permissions


def csv_rows(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def location_groups(record):
    distinct = {}
    for relation, location in [
        ("best", record.get("best_oa_location")),
        ("primary", record.get("primary_location")),
        *(("alternative", x) for x in record.get("locations") or []),
    ]:
        if not isinstance(location, dict):
            continue
        for kind in ("pdf_url", "landing_page_url"):
            raw = location.get(kind)
            if not isinstance(raw, str):
                continue
            version = location.get("version") or "unknown"
            license_ = location.get("license") or "unknown"
            key = (raw, kind, version, license_)
            if key in distinct:
                continue
            try:
                host = urlsplit(raw).hostname or "invalid"
            except ValueError:
                host = "invalid"
            provider = location.get("source") or {}
            distinct[key] = (
                host,
                provider.get("display_name") or "unknown",
                provider.get("type") or "unknown",
                relation,
                kind,
                version,
                license_,
            )
    return distinct.values()


def audit_sources(config, contract, before_policy):
    baseline = SourcePolicy.load(before_policy)
    after = config.policy
    out = config.paths["output"] / "source-audit"
    sample = contract.paths["characterization"] / "api-samples.sqlite"
    expected = contract.characterization_manifest["identifiers"]["remote_sample_sha256"]
    digest = file_sha256(sample)
    if digest != expected or sample.with_name(sample.name + "-wal").exists():
        raise ValueError("The characterization sample must match its frozen manifest")
    totals = Counter()
    hosts = Counter()
    host_works = Counter()
    counts = [Counter(), Counter()]
    source_counts = [Counter(), Counter()]
    option = config.options
    with closing(sqlite3.connect(sample.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        for field in contract.plan.fields:
            for year, raw in db.execute(
                "SELECT year,metadata FROM works WHERE field=? AND year BETWEEN ? AND ?",
                (field, *contract.scope["period"]),
            ):
                key = field, year
                totals[key] += 1
                record = json.loads(raw)
                groups = list(location_groups(record))
                hosts.update((*key, *group) for group in groups)
                host_works.update({(*key, *group) for group in groups})
                for i, policy in enumerate((baseline, after)):
                    choices, _ = documented_candidates(
                        record, policy, option["version_order"], option["prefer_structured"]
                    )
                    route = [c for c in choices if c.decision == "allowed"]
                    pending_catalogue = any(c.decision == "catalog_required" for c in choices)
                    bucket = (
                        "allowed_route"
                        if route
                        else "catalog_rights_pending"
                        if pending_catalogue
                        else "pending_policy_or_rights"
                        if any(c.decision == "pending" for c in choices)
                        else "blocked_only"
                        if choices
                        else "no_location"
                    )
                    counts[i][(*key, bucket)] += 1
                    if any(license_terms(group[-1])[0] is None for group in groups):
                        counts[i][(*key, "at_least_one_unknown_licence")] += 1
                    if len({(loc.source, loc.url) for loc in route}) >= 2:
                        counts[i][(*key, "multiple_allowed_routes")] += 1
                    if not route:
                        counts[i][(*key, "without_current_allowed_route")] += 1
                    source_counts[i].update(
                        {
                            (*key, c.host, c.source, c.decision, c.license or "unknown")
                            for c in choices
                        }
                    )
    csv_rows(
        out / "host_distribution.csv",
        [
            "field",
            "year",
            "hostname",
            "document_source",
            "host_type",
            "role",
            "location_kind",
            "version",
            "license",
            "locations",
            "unique_publications",
            "stratum_publications",
        ],
        ((*k, n, host_works[k], totals[k[:2]]) for k, n in sorted(hosts.items())),
    )
    aggregate = {}
    for position, name in enumerate(("before", "after")):
        values = counts[position]
        csv_rows(
            out / f"source_coverage_{name}.csv",
            [
                "field",
                "year",
                "category",
                "publications",
                "stratum_publications",
                "descriptive_share",
            ],
            ((*key, n, totals[key[:2]], n / totals[key[:2]]) for key, n in sorted(values.items())),
        )
        csv_rows(
            out / f"source_licences_{name}.csv",
            ["field", "year", "hostname", "source", "decision", "license", "unique_publications"],
            ((*key, n) for key, n in sorted(source_counts[position].items())),
        )
        group = Counter()
        for (field, year, category), n in values.items():
            group[category] += n
        aggregate[name] = dict(group)
    csv_rows(
        out / "source_policy_audit.csv",
        ["source", "hosts", "decision", "mechanism", "official_url", "date", "basis"],
        (
            (
                k,
                "|".join(v["hosts"]),
                v["decision"],
                v["mechanism"],
                v["policy_url"],
                v["checked"],
                v["rights"],
            )
            for k, v in sorted(after.rules.items())
        ),
    )
    write_json(
        out / "license_permissions.json",
        {
            "policy": after.license_policy,
            "families_v4_examples": {
                key: permissions(
                    key + "-4.0", "example", "source_policy_required", after.license_policy
                )
                for key in sorted(FAMILIES)
            },
        },
    )
    write_json(
        out / "temporal_provenance_capabilities.json",
        {
            "arxiv_oai": "exact version submission date, lower bound, not public release alone",
            "pmc_cloud": "public capture of the exact catalogue version and MD5-verified representation; mutable prefix",
            "strict_selection": "public capture or independently verified exact public release no later than cutoff",
            "current_publications_with_proved_historical_version": None,
        },
    )
    write_json(
        out / "source_adapter_capabilities.json",
        {
            "pmc_cloud": {
                "financial": "sponsored_anonymous_https",
                "formats": ["pdf", "jats"],
                "version_catalogue": "PMCID-scoped S3 ListObjectsV2 and version JSON",
                "authentication": "none",
                "per_item_rights": True,
            },
            "arxiv_gcs": {
                "financial": "anonymous public object without billing project",
                "formats": ["pdf"],
                "version_catalogue": "arXivRaw GetRecord",
                "per_item_rights": True,
                "historical_storage_complete": None,
            },
            "frontiers": {
                "formats": ["pdf"],
                "status": "approved_metadata_location_and_same_doi_redirect",
            },
            "pmc_oai": {"formats": ["jats"], "status": "existing_fallback"},
            "plos": {"status": "publisher_bulk_archive_available_individual_bulk_discouraged"},
        },
    )
    result = {
        "sample": str(sample),
        "sample_sha256": digest,
        "source": "descriptive OpenAlex sample",
        "scope_source": "frozen T3 selection",
        "strata": len(totals),
        "publications": sum(totals.values()),
        "by_field": {
            f: sum(n for k, n in totals.items() if k[0] == f) for f in contract.plan.fields
        },
        "coverage": aggregate,
        "before_sha256": baseline.digest,
        "after_sha256": after.digest,
        "observed_downloads": None,
        "limitations": [
            "An allowed route is not a verified file or a population estimate.",
            "Catalog-only works require version-specific licence and object verification.",
            "Source breakdown can overlap within a publication.",
        ],
    }
    write_json(out / "summary.json", result)
    return result
