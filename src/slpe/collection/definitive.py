"""Verified scientific scope and offline planning for the definitive bibliography."""

from __future__ import annotations

import csv
import json
import re
import shutil
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import ceil

from slpe.characterization.selection_audit import read_json
from slpe.cli.domain_selection import input_config, verify
from slpe.collection.acquire import Acquisition
from slpe.config import load_config
from slpe.manifest import file_sha256, stable_sha256
from slpe.openalex.budget import FREE_ACCOUNT_MAX, Budget, BudgetStop, money

GB = 10**9
OFFICIAL_LIST_PRICE = "0.0001"
OFFICIAL_DAILY_QUOTA = "1"
DOCS_CHECKED = "2026-11-28"


def is_reference(value):
    if not isinstance(value, str):
        return False
    key = unicodedata.normalize("NFKD", value.casefold())
    key = re.sub(
        r"[^a-z0-9]+", " ", "".join(c for c in key if not unicodedata.combining(c))
    ).strip()
    return bool(
        key
        and key
        not in {
            "referencia real da aprovacao",
            "referencia da aprovacao",
            "aprovado",
            "approved",
            "n a",
            "na",
            "exemplo",
            "example",
            "todo",
            "placeholder",
            "pendente",
            "a definir",
        }
        and "placeholder" not in key.split()
    )


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
        return
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    tmp.replace(path)


@dataclass(frozen=True)
class Contract:
    paths: dict
    scope: dict
    operations: dict
    budget: Budget
    approval: dict | None
    plan: Acquisition
    characterization_manifest: dict
    selection_manifest: dict
    extensions: tuple[dict, ...] = ()

    @property
    def authorized(self):
        return self.approval is not None

    @property
    def acquisition_identity(self):
        return stable_sha256(
            {key: value for key, value in self.scope.items() if key != "legacy_reference"}
        )

    @property
    def database(self):
        return self.paths["output"] / "bibliography.sqlite"


def validate_evidence(document, source, scope):
    if (
        document.get("selection_approval_sha256") != source
        or document.get("scope_sha256") != scope
        or not is_reference(document.get("user_reference"))
        or not is_reference(document.get("advisor_reference"))
    ):
        raise ValueError(
            "Approval evidence needs the frozen selection, its exact scope and both real references"
        )
    return document


def load_contract(config_path, *, deep=True):
    cfg = load_config(config_path, env={})
    raw = dict(cfg.raw["definitive"])
    path_keys = {"selection", "characterization", "selection_config", "approval_evidence", "output"}
    operation_keys = {
        "per_page",
        "semantic_planning_goal_per_field",
        "report_interval_seconds",
        "min_free_gb",
        "storage_buffer_factor",
        "include_authorships",
        "budget",
        "extension",
    }
    if (
        set(raw) - path_keys - operation_keys
        or not path_keys <= raw.keys()
        or cfg.raw.get("acquisition")
    ):
        raise ValueError(
            "The definitive scope comes from the frozen selection; configuration overrides are unsupported"
        )
    location = config_path.resolve().parent
    paths = {key: (location / raw.pop(key)).resolve() for key in path_keys}
    original = paths["selection"]
    char = paths["characterization"]
    if any(
        paths["output"].is_relative_to(p) or p.is_relative_to(paths["output"])
        for p in (original, char)
    ):
        raise ValueError("The acquisition output must be separate from the scientific input runs")
    if paths["approval_evidence"].is_relative_to(original) or paths[
        "approval_evidence"
    ].is_relative_to(char):
        raise ValueError(
            "A provenance supplement must be separate from the original scientific inputs"
        )
    manifest_path = original / "selection.manifest.json"
    selection_config = input_config(paths["selection_config"])
    manifest = verify(char, original, selection_config) if deep else read_json(manifest_path)
    approved_path = original / "approved_domains.json"
    approved = read_json(approved_path)
    recommendation_path = original / "recommended_domains.json"
    recommendation = read_json(recommendation_path)
    char_path = char / "results.manifest.json"
    char_manifest = read_json(char_path)
    char_id = char_manifest["identifiers"]
    identities = manifest["identifiers"]
    if (
        not approved.get("approved")
        or approved["selection_manifest_sha256"] != file_sha256(manifest_path)
        or approved["criteria_sha256"] != manifest["config_sha256"]
        or approved["criteria_sha256"] != stable_sha256(selection_config)
        or approved["taxonomy_version"] != identities["taxonomy"]
        or approved["taxonomy_version"] != char_id["taxonomy"]
        or approved["characterization"] != identities["characterization_run"]
        or approved["characterization"] != char_id["study_run"]
        or char_manifest["run_id"] != identities["characterization_run_id"]
        or file_sha256(char_path) != identities["input_hashes"]["results.manifest.json"]
        or file_sha256(recommendation_path)
        != manifest["artifact_hashes"]["recommended_domains.json"]
    ):
        raise ValueError(
            "The frozen decision does not match the verified characterization and selection"
        )
    portfolio = approved["approved_portfolio"]
    fields = tuple(row["id"] for row in portfolio["domains"])
    approved_bib = approved["bibliographic_scope"]
    rules = approved["semantic_scope"]
    study = char_manifest["config"]["field_study"]
    period = approved["period"]
    if (
        portfolio not in recommendation["portfolios"]
        or len(set(fields)) != len(fields)
        or portfolio["size"] != len(fields)
        or sorted(fields) != approved_bib["primary_topic_field_ids"]
        or period != recommendation["period"]
        or period != [study["year_min"], study["year_max"]]
        or approved["cuts"] != recommendation["cuts"]
        or approved["cuts"] != selection_config["cuts"]
        or approved_bib["types"] != recommendation["bibliographic_scope"]["types"]
        or rules != recommendation["semantic_scope"]
        or rules["types"] != approved_bib["types"]
        or rules["types"] != study["types"]
        or rules["en"] != study["languages"]
        or rules["min_abstract_tokens"] != study["min_tokens"]
        or study["require_references"]
    ):
        raise ValueError(
            "The frozen decision contains incompatible areas, periods or eligibility rules"
        )
    approval_hash = file_sha256(approved_path)
    scope = {
        "selection_approval_sha256": approval_hash,
        "selection_manifest_sha256": approved["selection_manifest_sha256"],
        "characterization": approved["characterization"],
        "characterization_manifest_sha256": file_sha256(char_path),
        "taxonomy_version": approved["taxonomy_version"],
        "criteria_sha256": approved["criteria_sha256"],
        "domains": portfolio["domains"],
        "period": period,
        "cuts": approved["cuts"],
        "temporal": char_manifest["config"]["temporal"],
        "bibliographic_scope": approved_bib,
        "semantic_scope": {
            "languages": rules["en"],
            "min_abstract_tokens": rules["min_abstract_tokens"],
        },
        "legacy_reference": approved.get("approval_reference"),
        "legacy_reference_is_illustrative": not is_reference(approved.get("approval_reference")),
    }
    scope_hash = stable_sha256({k: v for k, v in scope.items() if k != "legacy_reference"})
    evidence = (
        validate_evidence(read_json(paths["approval_evidence"]), approval_hash, scope_hash)
        if paths["approval_evidence"].is_file()
        else None
    )
    extensions = []
    effective_period = period
    extension = raw.pop("extension", None)
    if extension:
        extension_path = (location / extension).resolve()
        item = read_json(extension_path)
        validate_evidence(item, approval_hash, scope_hash)
        extended = item["period"]
        if (
            not isinstance(item.get("version"), str)
            or not item["version"].strip()
            or not isinstance(extended, list)
            or len(extended) != 2
            or any(type(x) is not int for x in extended)
            or not (extended[0] <= period[0] <= period[1] <= extended[1])
            or extended == period
        ):
            raise ValueError("A versioned extension must strictly contain the approved period")
        extensions.append({**item, "sha256": file_sha256(extension_path)})
        effective_period = extended
    policy = Budget(**(cfg.openalex.budget_policy | raw.pop("budget", {})))
    if not policy.free_only or money(policy.free_tier_usd) > FREE_ACCOUNT_MAX:
        raise ValueError("Definitive acquisition requires the shared free-only policy")
    if any(
        raw.get(k, 0) <= 0
        for k in ("min_free_gb", "report_interval_seconds", "semantic_planning_goal_per_field")
    ):
        raise ValueError("Disk reserve, reporting interval and the planning goal must be positive")
    if raw["storage_buffer_factor"] < 1 or type(raw.get("include_authorships", False)) is not bool:
        raise ValueError("Invalid storage buffer or authorship configuration")
    plan = Acquisition(
        fields=fields,
        year_min=effective_period[0],
        year_max=effective_period[1],
        mode="exhaustive",
        types=tuple(rules["types"]),
        semantic_languages=tuple(rules["en"]),
        min_abstract_tokens=rules["min_abstract_tokens"],
        per_page=raw.get("per_page", 100),
        definitive_metadata=True,
        include_authorships=raw.get("include_authorships", False),
    )
    return Contract(
        paths, scope, raw, policy, evidence, plan, char_manifest, manifest, tuple(extensions)
    )


def approval_record(contract, user, advisor):
    document = {
        "selection_approval_sha256": contract.scope["selection_approval_sha256"],
        "scope_sha256": contract.acquisition_identity,
        "recorded_utc": utc(),
        "user_reference": user,
        "advisor_reference": advisor,
        "kind": "operator_recorded_references",
    }
    validate_evidence(document, document["selection_approval_sha256"], document["scope_sha256"])
    write_json(contract.paths["approval_evidence"], document, exclusive=True)


def quote_terms(quote, policy):
    tariff = money(quote.get("endpoint_costs_usd", {}).get("list"))
    daily = money(quote.get("daily_budget_usd"))
    remaining = money(quote.get("daily_remaining_usd"))
    used = money(quote.get("daily_used_usd"))
    if (
        tariff <= 0
        or daily <= 0
        or remaining > daily
        or used > daily
        or money(quote.get("prepaid_balance_usd")) != 0
        or daily > min(FREE_ACCOUNT_MAX, money(policy.free_tier_usd))
    ):
        raise BudgetStop("Live terms are not compatible with the definitive free-only policy")
    return tariff, daily, remaining


def free_space(path, reserved, *, disk_usage=shutil.disk_usage):
    ancestor = path
    while not ancestor.exists():
        ancestor = ancestor.parent
    remaining = disk_usage(ancestor).free
    return {
        "filesystem_checked": str(ancestor),
        "free_bytes": remaining,
        "minimum_reserve_bytes": int(reserved),
        "reserve_available": remaining >= reserved,
    }


def plan_acquisition(contract, max_attempts, live_quote=None):
    src = contract.paths["characterization"]
    prior_quote = read_json(src / "planned-usage.json")
    tariff, daily, balance = quote_terms(live_quote or prior_quote["quota"], contract.budget)
    cap = (
        daily if contract.budget.daily_usd is None else min(daily, money(contract.budget.daily_usd))
    )
    pages_per_day = int(cap // tariff)
    counts = {}
    with (src / "tables/field_year_statistics.csv").open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = int(row["field"]), int(row["year"])
            if key in counts:
                raise ValueError("Duplicate annual characterization stratum")
            counts[key] = row
    projections = defaultdict(list)
    with (contract.paths["selection"] / "acquisition_scenarios.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        for row in csv.DictReader(stream):
            if int(row["field"]) in contract.plan.fields:
                projections[int(row["field"])].append(
                    {
                        k: row[k]
                        for k in (
                            "scenario",
                            "semantic_conditional",
                            "potential_urls_conditional",
                            "source",
                        )
                    }
                )
    sample_bytes = (src / "api-samples.sqlite").stat().st_size
    valid = contract.characterization_manifest["stats"]["individual_drawn"]
    if type(valid) is not int or valid < 1:
        raise ValueError("The source manifest does not specify a valid sampled document count")
    observed_unit_size = sample_bytes / valid
    strata = []
    for field, year in contract.plan.ordered_strata():
        row = counts.get((field, year), {})
        scope_count = row.get("bibliographic_proxy")
        n = (
            int(scope_count)
            if scope_count
            and row["bibliographic_proxy_state"] in {"observed", "observed_zero", "structural_zero"}
            else None
        )
        strata.append(
            {
                "field": field,
                "year": year,
                "historical_population": n,
                "listing_pages_base": ceil(n / contract.plan.per_page) if n is not None else None,
                "retrieved_from": row.get("aggregate_population_retrieved_from"),
                "retrieved_through": row.get("aggregate_population_retrieved_through"),
                "filter": contract.plan.filters(field, year),
                "reference_source": "OpenAlex aggregate, Task 2",
                "state": "planning_reference" if n is not None else "reference_unavailable",
            }
        )
    known = [r for r in strata if r["historical_population"] is not None]
    base = sum(row["listing_pages_base"] for row in known)
    with_terminal = base + len(known)
    population = sum(row["historical_population"] for row in known)
    results = {
        "status": "planned_only",
        "approval_state": "recorded" if contract.authorized else "pending_confirmation",
        "scope": contract.scope,
        "effective_plan": asdict(contract.plan),
        "date_created_utc": utc(),
        "extensions": contract.extensions,
        "observed_account_quote": live_quote,
        "quote": {
            "source": "verified_live_account"
            if live_quote is not None
            else "dated_characterization_quote",
            "reference_quote_utc": prior_quote["quote_utc"],
            "official_docs_checked": DOCS_CHECKED,
            "published_tariff_usd": OFFICIAL_LIST_PRICE,
            "published_free_daily_usd": OFFICIAL_DAILY_QUOTA,
            "listing_usd": str(tariff),
            "daily_allowance_usd": str(daily),
            "available_usd_at_quote": str(balance),
            "free_only": True,
        },
        "strata": strata,
        "reference_strata_known": len(known),
        "reference_strata_total": len(strata),
        "historical_population_known_sum": population,
        "request_scenarios_known_strata": {
            "listings_base": base,
            "budget_checks_base": base,
            "initial_live_quote": 1,
            "total_base_including_live_quote": base * 2 + 1,
            "with_one_terminal_probe_per_stratum": with_terminal * 2 + 1,
            "with_terminal_probes_and_attempt_ceiling": (with_terminal * max_attempts + 1)
            * max_attempts
            + with_terminal * max_attempts,
            "listing_quota_base_usd": str(base * tariff),
            "listing_quota_with_terminal_probes_usd": str(with_terminal * tariff),
            "listing_quota_retry_ceiling_usd": str(with_terminal * max_attempts * tariff),
            "days_base_full_allowance": ceil(base / pages_per_day) if pages_per_day else None,
            "paid_disbursement_under_guard_usd": 0,
            "supplemental_metadata_requests": 0,
        },
        "conditional_storage": {
            "sample_database_bytes": sample_bytes,
            "sample_records": valid,
            "sample_bytes_per_record": observed_unit_size,
            "base_gb": population * observed_unit_size / GB,
            "expanded_metadata_1_25x_gb": population * observed_unit_size * 1.25 / GB,
            "expanded_metadata_1_5x_gb": population * observed_unit_size * 1.5 / GB,
            "suggested_free_gb_including_reserve": (
                population * observed_unit_size * contract.operations["storage_buffer_factor"] / GB
                + contract.operations["min_free_gb"]
            ),
        },
        "disk": free_space(contract.database.parent, contract.operations["min_free_gb"] * GB),
        "domains": [
            {
                "field": field,
                "name": next(d["name"] for d in contract.scope["domains"] if d["id"] == field),
                "historical_population": sum(
                    r["historical_population"] for r in known if r["field"] == field
                ),
                "projected_from_characterization": projections[field],
                "semantic_planning_goal": contract.operations["semantic_planning_goal_per_field"],
                "reference_strata_known": sum(r["field"] == field for r in known),
            }
            for field in contract.plan.fields
        ],
        "limitations": [
            "Historical counts are references, not limits or current provider totals.",
            "Recorded metadata size excludes future PDF, network and concept-processing storage.",
            "Existing sampled IDs still require the exhaustive listings; no page savings are assumed.",
            "The rate-limit check and listing are each counted; terminal probe cost depends on cursor behavior.",
        ],
    }
    return results
