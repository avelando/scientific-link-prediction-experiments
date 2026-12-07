"""Source policy and candidate discovery restricted to known OpenAlex locations."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import yaml

from slpe.manifest import stable_sha256
from slpe.pdf.document_rights import license_terms, permissions
from slpe.pdf.locations import _loc_fields

CC = re.compile(r"^cc-(?:by(?:-(?:sa|nc|nc-sa|nd|nc-nd))?|0)$")
PMC_PATH = "/api/oai/v1/mh/"
PMC_HOSTS = {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"}
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*$")
ARXIV = re.compile(
    r"/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?|[a-z.-]+/\d{7}(?:v\d+)?)(?:\.pdf)?$", re.IGNORECASE
)
SUPPORTED = {
    "europe_pmc_jats",
    "pmc_oai_jats",
    "zenodo_file",
    "direct_pdf",
    "pmc_cloud",
    "arxiv_oai_index",
    "arxiv_gcs_pdf",
    "frontiers_pdf",
}
PROCESSING_LICENSES = frozenset({"cc-0", "cc-by", "cc-by-sa"})


def normalize_license(value):
    return license_terms(value)[0]


def safe_url(url):
    """Only safe public syntax. DNS/IP validation is repeated at every request."""
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\x00-\x20\x7f\\]", url):
        return None
    try:
        parsed = urlsplit(url)
        decoded = unquote(parsed.path)
        if (
            parsed.scheme != "https"
            or not HOST.fullmatch(parsed.hostname or "")
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
            or parsed.fragment
            or re.search(r"[\x00-\x1f\x7f\\?#%]", decoded)
            or any(part in {".", ".."} for part in decoded.split("/"))
        ):
            return None
        return parsed
    except ValueError:
        return None


@dataclass(frozen=True)
class Candidate:
    url: str | None
    host: str
    source: str
    mechanism: str
    decision: str
    reason: str
    license: str | None
    version: str
    evidence: str
    type: str | None = None
    repository_id: str | None = None
    declared_available_date: str | None = None
    license_raw: str | None = None

    @property
    def identity(self):
        return stable_sha256(
            [
                self.url,
                self.host,
                self.version,
                self.repository_id,
                self.reason,
                self.license,
                self.mechanism,
            ]
        )


class SourcePolicy:
    def __init__(self, rules, license_policy=None):
        self.rules = rules
        self.license_policy = license_policy or {}
        self.hosts = {}
        for name, rule in rules.items():
            date.fromisoformat(rule["checked"])
            if (
                rule["decision"] not in {"allowed", "blocked", "pending"}
                or not safe_url(rule["policy_url"])
                or not rule["hosts"]
            ):
                raise ValueError(f"Invalid source policy: {name}")
            for host in rule["hosts"]:
                if not HOST.fullmatch(host) or host in self.hosts:
                    raise ValueError(f"Invalid or duplicate policy hostname: {host}")
                self.hosts[host] = name
            if rule["decision"] == "allowed" and (
                rule["mechanism"] not in SUPPORTED
                or not 0 < rule["minimum_interval_seconds"]
                or (
                    rule["mechanism"] == "pmc_oai_jats" and rule["minimum_interval_seconds"] < 1 / 3
                )
                or (rule["mechanism"] == "zenodo_file" and rule["minimum_interval_seconds"] < 1.8)
            ):
                raise ValueError(f"Invalid allowed route or rate: {name}")

    @classmethod
    def load(cls, path, license_policy=None):
        return cls(yaml.safe_load(path.read_text(encoding="utf-8"))["sources"], license_policy)

    @property
    def digest(self):
        return stable_sha256({"sources": self.rules, "licenses": self.license_policy})

    def source(self, host):
        return self.hosts.get(host, "unknown")

    def route(self, url, source, mechanism):
        parsed = safe_url(url)
        if parsed is None or self.source(parsed.hostname) != source:
            return False
        rule = self.rules.get(source, {})
        if rule.get("decision") != "allowed":
            return False
        if (
            rule["mechanism"] == "pmc_cloud"
            and mechanism.startswith("pmc_cloud_")
            or (
                rule["mechanism"] == mechanism
                and mechanism in {"arxiv_oai_index", "arxiv_gcs_pdf", "frontiers_pdf"}
            )
        ):
            from slpe.pdf.document_adapters import allowed_route

            return allowed_route(parsed, mechanism)
        if rule["mechanism"] == mechanism == "europe_pmc_jats":
            return (parsed.hostname == "www.ebi.ac.uk" and not parsed.query and
                    bool(re.fullmatch(r"/europepmc/webservices/rest/PMC[1-9][0-9]*/fullTextXML", parsed.path)))
        if rule["mechanism"] != mechanism or mechanism in SUPPORTED - {
            "pmc_oai_jats",
            "zenodo_file",
            "direct_pdf",
        }:
            return False
        if mechanism == "pmc_oai_jats":
            args = parse_qs(parsed.query, strict_parsing=False, keep_blank_values=True)
            identifier = args.get("identifier", [""])
            return (
                parsed.hostname == "pmc.ncbi.nlm.nih.gov"
                and parsed.path == PMC_PATH
                and len(identifier) == 1
                and bool(re.fullmatch(r"oai:pubmedcentral\.nih\.gov:[1-9][0-9]*", identifier[0]))
                and args
                == {"verb": ["GetRecord"], "identifier": identifier, "metadataPrefix": ["pmc"]}
            )
        if mechanism == "zenodo_file":
            return (
                parsed.hostname in {"zenodo.org", "www.zenodo.org"}
                and bool(
                    re.fullmatch(r"/(?:api/)?records?/\d+/files/[^/]+(?:/content)?", parsed.path)
                )
                and parsed.query in {"", "download=1"}
            )
        return (
            not parsed.query
            and isinstance(rule.get("path_prefix"), str)
            and rule["path_prefix"].startswith("/")
            and parsed.path.startswith(rule["path_prefix"])
        )


def dict_or_empty(value):
    return value if isinstance(value, dict) else {}


def pmcid(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if re.fullmatch(r"PMC[1-9][0-9]*", value, re.IGNORECASE):
        return value.upper()
    try:
        p = urlsplit(value)
    except ValueError:
        return None
    if p.scheme in {"http", "https"} and p.hostname in PMC_HOSTS:
        match = re.match(r"/(?:pmc/)?articles/(PMC[1-9][0-9]*)(?:/|$)", p.path, re.IGNORECASE)
        return match[1].upper() if match else None
    return None


def documented_candidates(record, policy, order, prefer_structured):
    from slpe.pdf.document_adapters import ARXIV_OAI, PMC, catalog_url

    locations = [
        ("best", dict_or_empty(record.get("best_oa_location"))),
        ("primary", dict_or_empty(record.get("primary_location"))),
    ]
    locations.extend(
        ("alternative", loc) for loc in record.get("locations") or [] if isinstance(loc, dict)
    )
    oa = dict_or_empty(record.get("open_access"))
    if oa.get("oa_url"):
        locations.append(("open_access", {"landing_page_url": oa["oa_url"], "is_oa": oa.get("is_oa")}))
    results = []
    identifiers = dict_or_empty(record.get("ids"))
    explicit_pmc = pmcid(identifiers.get("pmcid") or identifiers.get("pmc"))
    allowed_pmc = [explicit_pmc] if explicit_pmc else []
    saw_hosted = bool(
        dict_or_empty(record.get("has_content")).get("pdf")
        or any(dict_or_empty(record.get("content_urls")).values())
    )
    duplicate_keys = set()
    duplicates = 0
    for origin, row in locations:
        license_, version, venue = _loc_fields(row)
        version = version if version in order else "unknown"
        url = row.get("pdf_url")
        landing = row.get("landing_page_url")
        identifier = pmcid(landing) or pmcid(url)
        if identifier:
            allowed_pmc.append(identifier)
        if url is None and landing is None:
            continue
        parsed = safe_url(url or landing)
        host = parsed.hostname if parsed else "invalid"
        source = policy.source(host)
        rule = policy.rules.get(source, {})
        mechanism = rule.get("mechanism", "direct_pdf")
        arxiv = ARXIV.fullmatch(parsed.path) if parsed and source == "arxiv" else None
        decision, reason = "pending", "source_policy_unknown"
        if parsed is None:
            decision, reason = "blocked", "unsafe_url_syntax"
        elif rule.get("decision") == "blocked":
            decision, reason = "blocked", "source_policy_blocked"
        elif source == "pmc":
            decision, reason = "blocked", "pmc_requires_official_route"
        elif url is None:
            reason = "landing_page_only"
        elif rule.get("decision") == "allowed":
            if not policy.route(url, source, mechanism):
                decision, reason = "blocked", "unapproved_route"
            elif row.get("is_oa") is not True and origin != "best":
                reason = "free_access_not_attested"
            elif (
                permissions(license_, "openalex_location", "allowed", policy.license_policy)[
                    "local_scientific_processing"
                ]
                != "allowed"
            ):
                reason = "processing_rights_unknown"
            else:
                decision, reason = "allowed", "metadata_location_and_source_policy"
        # Only URLs with a public, protocol-defined query may enter the journal.
        public_url = (
            parsed.geturl()
            if parsed
            and parsed.query in {"", "download=1", "isPublishedV2=false", "isPublishedV2=true"}
            else None
        )
        key = (parsed.geturl() if parsed else str(url or landing), version)
        if key in duplicate_keys:
            duplicates += 1
            continue
        duplicate_keys.add(key)
        results.append(
            Candidate(
                public_url,
                host,
                source,
                mechanism,
                decision,
                reason,
                normalize_license(license_),
                version,
                origin,
                venue,
                arxiv[1] if arxiv else identifier,
                license_raw=license_ if normalize_license(license_) else None,
            )
        )
    for identifier in dict.fromkeys(allowed_pmc):
        europe = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{identifier}/fullTextXML"
        if policy.route(europe, "europe_pmc", "europe_pmc_jats"):
            results.append(Candidate(europe, "www.ebi.ac.uk", "europe_pmc", "europe_pmc_jats",
                                     "allowed", "openalex_pmcid_official_route", None, "unknown",
                                     "repository_identifier", "repository", identifier))
        params = urlencode(
            {
                "verb": "GetRecord",
                "identifier": "oai:pubmedcentral.nih.gov:" + identifier[3:],
                "metadataPrefix": "pmc",
            }
        )
        url = "https://pmc.ncbi.nlm.nih.gov" + PMC_PATH + "?" + params
        valid = policy.route(url, "pmc", "pmc_oai_jats")
        results.append(
            Candidate(
                url,
                "pmc.ncbi.nlm.nih.gov",
                "pmc",
                "pmc_oai_jats",
                "allowed" if valid else "blocked",
                "openalex_pmcid_official_route",
                None,
                "unknown",
                "repository_identifier",
                "repository",
                identifier,
            )
        )
    if saw_hosted:
        results.append(
            Candidate(
                None,
                "content.openalex.org",
                "openalex_content",
                "no_metered_content",
                "blocked",
                "metered_fulltext_indicator",
                None,
                "unknown",
                "openalex_hosted",
            )
        )
    catalogues = [("pmc_cloud", PMC, "pmc_cloud_index", pmc) for pmc in dict.fromkeys(allowed_pmc)]
    catalogues += [
        ("arxiv_oai", ARXIV_OAI, "arxiv_oai_index", ident)
        for ident in sorted(
            {c.repository_id for c in results if c.source == "arxiv" and c.repository_id}
        )
    ]
    for source, host, mechanism, ident in catalogues:
        url = catalog_url(ident, mechanism)
        if policy.route(url, source, mechanism):
            results.append(
                Candidate(
                    url,
                    host,
                    source,
                    mechanism,
                    "catalog_required",
                    "official_catalog_item_rights_pending",
                    None,
                    "unknown",
                    "repository_identifier",
                    "repository",
                    ident,
                )
            )
    rankings = {name: i for i, name in enumerate(order)}
    results.sort(
        key=lambda c: (
            c.decision != "allowed",
            not (prefer_structured and c.mechanism in {"pmc_oai_jats", "europe_pmc_jats"}),
            prefer_structured and c.mechanism == "europe_pmc_jats",
            c.evidence != "best",
            rankings.get(c.version, len(order)),
            c.source,
            c.url or "",
        )
    )
    return results, duplicates


def candidate_document(candidate):
    return {**asdict(candidate), "locator": candidate.identity}
