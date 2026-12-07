"""Official, identifier-scoped catalog and object adapters."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

from slpe.pdf.document_rights import permissions
from slpe.pdf.document_transfer import DocumentFailure

PMC = "pmc-oa-opendata.s3.amazonaws.com"
ARXIV_OAI = "oaipmh.arxiv.org"
GCS = "storage.googleapis.com"
PMC_ID = r"PMC[1-9][0-9]*"
ARX_ID = r"(?:\d{4}\.\d{4,5}|[a-z][a-z.-]+/\d{7})"
CATALOGS = {"pmc_cloud_index", "arxiv_oai_index"}
XML = {"arxiv_oai_index", "pmc_cloud_index", "pmc_cloud_jats", "pmc_oai_jats", "europe_pmc_jats"}


def allowed_route(p, mechanism):
    query = parse_qs(p.query, keep_blank_values=True)
    if mechanism == "pmc_cloud_index":
        prefix = query.get("prefix", [""])
        return (
            p.hostname == PMC
            and p.path == "/"
            and len(prefix) == 1
            and re.fullmatch(PMC_ID + r"\.", prefix[0]) is not None
            and query
            == {"list-type": ["2"], "prefix": prefix, "delimiter": ["/"], "max-keys": ["100"]}
        )
    if mechanism == "pmc_cloud_metadata":
        return (
            p.hostname == PMC
            and not query
            and bool(re.fullmatch(r"/metadata/" + PMC_ID + r"\.[1-9]\d*\.json", p.path))
        )
    if mechanism in {"pmc_cloud_pdf", "pmc_cloud_jats"}:
        extension = "pdf" if mechanism.endswith("pdf") else "xml"
        matched = re.fullmatch(r"/(" + PMC_ID + r"\.[1-9]\d*)/\1\." + extension, p.path)
        md5 = query.get("md5", [""])
        return (
            p.hostname == PMC
            and matched is not None
            and query == {"md5": md5}
            and len(md5) == 1
            and re.fullmatch(r"[a-f0-9]{32}", md5[0]) is not None
        )
    if mechanism == "arxiv_oai_index":
        item = query.get("identifier", [""])
        return (
            p.hostname == ARXIV_OAI
            and p.path == "/oai"
            and len(item) == 1
            and re.fullmatch("oai:arXiv.org:" + ARX_ID, item[0]) is not None
            and query == {"verb": ["GetRecord"], "identifier": item, "metadataPrefix": ["arXivRaw"]}
        )
    if mechanism == "arxiv_gcs_pdf":
        return (
            p.hostname == GCS
            and not p.query
            and bool(
                re.fullmatch(
                    r"/arxiv-dataset/arxiv/(?:[a-z][a-z.-]+/)?pdf/\d{4}/(?:\d{4}\.\d{4,5}|\d{7})v[1-9]\d*\.pdf",
                    p.path,
                )
            )
        )
    if mechanism == "frontiers_pdf":
        return frontiers_doi(p.path) is not None and p.query in {
            "",
            "isPublishedV2=false",
            "isPublishedV2=true",
        }
    return False


def frontiers_doi(path):
    match = re.fullmatch(
        r"/(?:journals/[a-z0-9-]+/)?articles/(10\.3389/[a-z0-9._-]+)/pdf/?", path, re.IGNORECASE
    )
    return match[1].casefold() if match else None


def catalog_url(repository_id, mechanism):
    if mechanism == "pmc_cloud_index":
        return (
            "https://"
            + PMC
            + "/?"
            + urlencode(
                {"list-type": 2, "prefix": repository_id + ".", "delimiter": "/", "max-keys": 100}
            )
        )
    return (
        "https://"
        + ARXIV_OAI
        + "/oai?"
        + urlencode(
            {
                "verb": "GetRecord",
                "identifier": "oai:arXiv.org:" + re.sub(r"v\d+$", "", repository_id),
                "metadataPrefix": "arXivRaw",
            }
        )
    )


def xml_catalog(path):
    raw = path.read_bytes()
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)|\x00", raw, re.IGNORECASE):
        raise DocumentFailure("invalid_official_catalog_xml")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise DocumentFailure("invalid_official_catalog_xml") from None
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return root


def pmc_versions(path, identifier):
    root = xml_catalog(path)
    if root.tag != "ListBucketResult" or root.findtext("IsTruncated") != "false":
        raise DocumentFailure("incomplete_pmc_catalog")
    return sorted(
        {
            p[:-1]
            for node in root.findall("./CommonPrefixes")
            if (p := node.findtext("Prefix", ""))
            and re.fullmatch(re.escape(identifier) + r"\.[1-9]\d*/", p)
        },
        key=lambda value: int(value.split(".")[-1]),
    )


def pmc_files(path, version, policy):
    try:
        item = json.loads(path.read_bytes())
    except (UnicodeError, ValueError):
        raise DocumentFailure("invalid_pmc_version_metadata") from None
    accession, revision = version.split(".")
    if (
        not isinstance(item, dict)
        or item.get("pmcid") not in {accession, version}
        or str(item.get("version")) != revision
        or str(item.get("is_retracted", "")).lower() not in {"false", "no", "0"}
    ):
        return []
    # Manuscript-specific TDM terms require a separate jurisdiction and use review.
    license_ = item.get("license_code")
    if (
        permissions(license_, "pmc_cloud_version_json", "allowed", policy.license_policy)[
            "local_storage"
        ]
        != "allowed"
    ):
        return []
    root = "https://" + PMC + "/" + version + "/" + version
    docs = []
    for kind, key in (("jats", "xml_url"), ("pdf", "pdf_url")):
        raw = item.get(key)
        if not isinstance(raw, str):
            continue
        if raw.startswith("s3://pmc-oa-opendata/"):
            raw = "https://" + PMC + "/" + raw.removeprefix("s3://pmc-oa-opendata/")
        extension = "xml" if kind == "jats" else "pdf"
        mechanism = "pmc_cloud_" + kind
        if raw.startswith(root + "." + extension + "?") and policy.route(
            raw, "pmc_cloud", mechanism
        ):
            docs.append(
                {
                    "url": raw,
                    "mechanism": mechanism,
                    "license_raw": license_,
                    "repository_version": version,
                    "repository_id": accession,
                    "official_title": item.get("title"),
                    "official_doi": item.get("doi"),
                    "version": "acceptedVersion"
                    if str(item.get("is_manuscript")).lower() in {"yes", "true", "1"}
                    else "unknown",
                    "catalog_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
    return docs


def arxiv_file(path, requested, policy):
    root = xml_catalog(path)
    info = root.find("./GetRecord/record/metadata/arXivRaw")
    if info is None:
        return []
    base = re.sub(r"v\d+$", "", requested)
    if info.findtext("id") != base:
        raise DocumentFailure("arxiv_catalog_identity_mismatch")
    history = []
    for v in info.findall("./version"):
        number = v.get("version", "")
        if not re.fullmatch(r"v[1-9]\d*", number):
            continue
        stamp = v.findtext("date")
        try:
            submitted = date.fromisoformat(stamp[:10]).isoformat()
        except (ValueError, TypeError):
            try:
                submitted = parsedate_to_datetime(stamp).date().isoformat()
            except (ValueError, TypeError, OverflowError):
                submitted = None
        history.append((int(number[1:]), submitted, v.findtext("license")))
    if not history:
        return []
    latest = max(no for no, _, _ in history)
    out = []
    for revision, submitted, own_license in sorted(history, reverse=True):
        exact = f"{base}v{revision}"
        if base != requested and exact != requested:
            continue
        license_ = own_license or (info.findtext("license") if revision == latest else None)
        if (
            permissions(license_, "arxiv_oai_exact_version", "allowed", policy.license_policy)[
                "local_storage"
            ]
            != "allowed"
        ):
            continue
        if "/" in base:
            collection, number = base.split("/")
            key = f"{collection}/pdf/{number[:4]}/{number}v{revision}.pdf"
        else:
            key = f"pdf/{base[:4]}/{exact}.pdf"
        url = "https://" + GCS + "/arxiv-dataset/arxiv/" + key
        if policy.route(url, "arxiv_gcs", "arxiv_gcs_pdf"):
            out.append(
                {
                    "url": url,
                    "mechanism": "arxiv_gcs_pdf",
                    "license_raw": license_,
                    "repository_id": base,
                    "repository_version": exact,
                    "official_version_date": submitted,
                    "official_doi": info.findtext("doi"),
                    "official_title": info.findtext("title"),
                    "version": "submittedVersion",
                    "catalog_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
    return out


def verify_provider_digest(path, location):
    if location["mechanism"] not in {"pmc_cloud_pdf", "pmc_cloud_jats"}:
        return
    expected = parse_qs(urlsplit(location["url"]).query)["md5"][0]
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(65536), b""):
            digest.update(part)
    if digest.hexdigest() != expected:
        raise DocumentFailure("pmc_cloud_object_changed_or_corrupt")
