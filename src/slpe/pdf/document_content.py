"""Validate and extract bounded PDF and official JATS representations."""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from xml.etree import ElementTree

import pymupdf

from slpe.pdf.document_policy import normalize_license
from slpe.pdf.document_rights import license_terms, permissions
from slpe.pdf.document_transfer import DocumentFailure
from slpe.pdf.extract import _COMPILED

DOI = re.compile(r"10\.\d{4,9}/[-._;()/:\w%+]+", re.IGNORECASE)
STRONG_TITLE_MIN = 4
SUPPLEMENT = re.compile(
    r"^(supplement(?:al|ary)?|supporting)\s+(material|information|data|appendix)\b", re.IGNORECASE
)
XML_FORBIDDEN = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)


def normalize_text(text):
    return "\n".join(
        re.sub(r"[^\S\n]+", " ", ln).strip()
        for ln in unicodedata.normalize("NFC", text).splitlines()
    ).strip()


def fold_title(value):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def identity(publication, signals, minimum):
    desired = fold_title(publication.get("title") or "")
    titles = [fold_title(v) for v in signals.get("titles", []) if isinstance(v, str) and v.strip()][
        :32
    ]
    title_score = (
        max(
            (
                SequenceMatcher(None, desired, seen[: len(desired) + 80], autojunk=False).ratio()
                for seen in titles
            ),
            default=0.0,
        )
        if desired
        else 0.0
    )
    strict_title = title_score >= minimum and len(desired.split()) >= STRONG_TITLE_MIN
    raw_doi = publication.get("doi") or ""
    expected_doi = raw_doi.casefold().removeprefix("https://doi.org/").removeprefix("doi:")
    explicit = {d.casefold().rstrip(".,;") for d in signals.get("doi_primary", [])}
    expected_repository = publication.get("repository_id")
    document_repository = signals.get("repository_id")
    doi_match = bool(expected_doi and expected_doi in explicit)
    repo_match = bool(expected_repository and expected_repository == document_repository)
    differences = {
        "repository_identifier": bool(
            expected_repository
            and document_repository
            and expected_repository != document_repository
        ),
        "explicit_doi": bool(expected_doi and explicit and expected_doi not in explicit),
        "supplement": any(SUPPLEMENT.match(value) for value in signals.get("headings", [])[:3]),
        "non_article_type": signals.get("article_type")
        in {"correction", "retraction", "editorial", "addendum"},
    }
    if any(differences.values()) or (titles and title_score < 0.35 and (doi_match or repo_match)):
        decision = "incompatible"
    elif (doi_match or repo_match) and (title_score >= 0.60 or not titles):
        decision = "confirmed"
    elif strict_title and signals.get("title_evidence") in {
        "jats_front",
        "internal_metadata",
        "front_heading",
    }:
        decision = "compatible"
    else:
        decision = "inconclusive"
    return {
        "state": decision,
        "title_similarity": title_score,
        "doi_match": doi_match,
        "repository_match": repo_match,
        "conflicts": differences,
        "title_evidence": signals.get("title_evidence"),
        "primary_identifiers_observed": sorted(explicit),
    }


def digest_file_shape(path):
    with path.open("rb") as stream:
        head = stream.read(1024).lstrip()
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 2048))
        tail = stream.read()
    if not head.startswith(b"%PDF-"):
        raise DocumentFailure(
            "html_not_pdf" if head.lower().startswith((b"<", b"<!")) else "bad_pdf_signature"
        )
    if not re.search(rb"%%EOF[\x00\x09\x0a\x0c\x0d\x20]*\Z", tail):
        raise DocumentFailure("pdf_missing_eof")


def open_pdf(path, options):
    digest_file_shape(path)
    try:
        doc = pymupdf.open(path)
    except (pymupdf.FileDataError, RuntimeError, ValueError):
        raise DocumentFailure("pdf_open_failed") from None
    if doc.needs_pass or doc.is_encrypted or doc.metadata.get("encryption"):
        doc.close()
        raise DocumentFailure("pdf_encrypted")
    if not doc.is_pdf or doc.is_repaired or not 0 < doc.page_count <= options["max_pages"]:
        doc.close()
        raise DocumentFailure("pdf_structure_repaired_or_page_limit")
    return doc


def pdf_payload(path, options):
    with open_pdf(path, options) as doc:
        first = doc[0]
        blocks = first.get_text("blocks", sort=False)
        lines = [normalize_text(b[4]) for b in blocks[:10] if b[6] == 0][:8]
        lines = [line for line in lines if line]
        title = (doc.metadata.get("title") or "").strip()
        claims = []
        for line in lines:
            match = re.match(r"^\s*(?:doi\s*:|https?://doi\.org/)\s*(.*)$", line, re.IGNORECASE)
            if match:
                claims.extend(DOI.findall(match[1]))
        titles = [title] if title else []
        titles += lines[:3] + [" ".join(lines[:2])]
        signals = {
            "titles": titles,
            "headings": ([title] if title else []) + lines[:2],
            "doi_primary": claims,
            "title_evidence": "internal_metadata" if title else "front_heading",
        }
        return {
            "pages": doc.page_count,
            "signals": signals,
            "method": "pymupdf",
            "version_observed": None,
            "license_in_document": None,
            "date_evidence": [],
        }


def xml_payload(path):
    with path.open("rb") as stream:
        remainder = b""
        first = True
        for chunk in iter(lambda: stream.read(65536), b""):
            if first:
                first = False
                if b"\x00" in chunk or chunk.startswith((b"\xff\xfe", b"\xfe\xff")):
                    raise DocumentFailure("xml_encoding_not_supported")
            if XML_FORBIDDEN.search(remainder + chunk):
                raise DocumentFailure("xml_dtd_or_entity_refused")
            remainder = chunk[-32:]
    try:
        root = ElementTree.parse(path).getroot()
    except ElementTree.ParseError:
        raise DocumentFailure("xml_parse_failed") from None
    stack = [(root, 0)]
    while stack:
        elem, depth = stack.pop()
        if depth > 64:
            raise DocumentFailure("xml_nesting_limit")
        elem.tag = elem.tag.rsplit("}", 1)[-1]
        stack.extend((child, depth + 1) for child in reversed(elem))
    article = root if root.tag == "article" else root.find("./GetRecord/record/metadata/article")
    if article is None or article.find("./front/article-meta") is None:
        raise DocumentFailure("jats_full_text_unavailable")
    meta = article.find("./front/article-meta")
    if article.find("./body") is None:
        raise DocumentFailure("jats_full_text_unavailable")
    identifiers = {
        el.get("pub-id-type"): (el.text or "").strip() for el in meta.findall("./article-id")
    }
    expected = identifiers.get("pmc") or identifiers.get("pmcid")
    if expected and expected.isdigit():
        expected = "PMC" + expected
    titles = ["".join(e.itertext()) for e in meta.findall("./title-group/article-title")]
    found_licenses = set()
    for node in meta.findall(".//license"):
        for attr in (node.get("{http://www.w3.org/1999/xlink}href"), node.get("href")):
            license_ = attr if normalize_license(attr) else None
            if license_:
                found_licenses.add(license_)
    dates = [
        {
            "date": "/".join(
                (node.findtext("year", ""), node.findtext("month", ""), node.findtext("day", ""))
            ),
            "kind": node.get("date-type") or node.get("pub-type") or "unspecified",
            "evidence": "jats_pub_date_not_version_availability",
        }
        for node in meta.findall("./pub-date")
    ]
    version = meta.find("./article-version")
    return {
        "pages": None,
        "signals": {
            "titles": titles,
            "headings": titles,
            "title_evidence": "jats_front",
            "repository_id": expected.upper() if expected else None,
            "doi_primary": [identifiers["doi"]] if identifiers.get("doi") else [],
            "article_type": article.get("article-type"),
        },
        "date_evidence": dates,
        "license_in_document": next(iter(found_licenses)) if len(found_licenses) == 1 else None,
        "method": "jats",
        "version_observed": version.text if version is not None else None,
        "article": article,
    }


def inspect_document(path, location, publication, options):
    try:
        payload = (
            xml_payload(path)
            if location["mechanism"] in {"pmc_oai_jats", "pmc_cloud_jats", "europe_pmc_jats"}
            else pdf_payload(path, options)
        )
    except (pymupdf.FileDataError, RuntimeError, ValueError, IndexError):
        raise DocumentFailure("document_structure_unreadable") from None
    signals = payload["signals"]
    exact_source = location.get("repository_version") and (
        location["mechanism"].startswith("pmc_cloud_") or location["mechanism"] == "arxiv_gcs_pdf"
    )
    crosswalk = (
        publication.get("doi")
        and location.get("official_doi")
        and publication["doi"].casefold() == location["official_doi"].casefold()
    )
    observed_dois = list(signals.get("doi_primary", []))
    if exact_source and (
        not signals.get("repository_id") or signals["repository_id"] == location["repository_id"]
    ):
        signals = {**signals, "repository_id": location["repository_id"]}
        if location["mechanism"] == "arxiv_gcs_pdf":
            marker = re.search(
                r"\barXiv:\s*([\w./-]+v\d+)", " ".join(signals.get("headings", [])), re.IGNORECASE
            )
            if marker and marker[1].lower() != location["repository_version"].lower():
                signals["repository_id"] = "mismatched_pdf_version_marker"
            elif crosswalk:
                signals["doi_primary"] = [publication["doi"]]
    result = identity(
        {**publication, "repository_id": location["repository_id"]},
        signals,
        options["title_similarity"],
    )
    catalog_license = location.get("license_raw") or location.get("license")
    embedded_license = payload["license_in_document"]
    license_value = (
        embedded_license or catalog_license
        if exact_source
        else embedded_license
        if payload["method"] == "jats"
        else catalog_license
    )
    if (
        embedded_license
        and catalog_license
        and exact_source
        and license_terms(embedded_license)[0] != license_terms(catalog_license)[0]
    ):
        license_value = None
    result["license_permissions"] = permissions(
        license_value,
        "embedded_licence"
        if embedded_license
        else "official_version_catalog"
        if exact_source
        else "openalex_location",
        "allowed",
        options.get("license_policy"),
    )
    result["recognized_license"] = result["license_permissions"]["identifier"]
    result["rights"] = (
        result["recognized_license"]
        if result["license_permissions"]["local_scientific_processing"] == "allowed"
        else None
    )
    result["repository_version_id"] = location.get("repository_version")
    result["publisher_doi_crosswalk"] = bool(crosswalk)
    result["content_dois_before_crosswalk"] = observed_dois
    result["structure"] = "valid"
    result["temporal_availability"] = "retrospective_only_unverified_version_date"
    result["document_version"] = payload["version_observed"] or location["version"]
    result["version_basis"] = (
        "representation_metadata" if payload["version_observed"] else "openalex_or_unknown"
    )
    result["origin_publication_date"] = publication.get("publication_date")
    result["declared_location_available_date"] = location.get("declared_available_date")
    result["date_evidence"] = payload["date_evidence"]

    return payload, result


def pdf_units(path, options, info):
    with open_pdf(path, options) as doc:
        for i, page in enumerate(doc, 1):
            flags = []
            blocks = page.get_text("blocks", sort=False)
            text_characters = sum(len(b[4].strip()) for b in blocks if b[6] == 0)
            has_images = bool(page.get_images())
            if text_characters < 10 and has_images:
                flags.append("image_dominant_or_scan")
                if options["ocr"]:
                    if page.rect.width * page.rect.height > 2_000_000:
                        flags.append("ocr_page_area_limit")
                    else:
                        try:
                            tp = page.get_textpage_ocr(
                                language="+".join(options.get("ocr_languages", ["eng"])),
                                dpi=150,
                                full=True,
                                tessdata=options.get("ocr_tessdata"),
                            )
                            blocks = page.get_text("blocks", textpage=tp, sort=False)
                            info["ocr_pages"].append(i)
                            info["ocr_engine_version"] = options.get("ocr_engine_version")
                            flags.append("ocr_transcription_unverified")
                        except (RuntimeError, ValueError, TypeError):
                            flags.append("local_ocr_unavailable_or_failed")
            if any(b[6] == 0 and len(b[4]) > 30 and b[0] > page.rect.width / 2 for b in blocks):
                flags.append("possible_multiple_columns")
            yield {
                "type": "page",
                "page": i,
                "order": "pdf_source_order",
                "flags": flags,
                "blocks": [
                    {
                        "index": j,
                        "bbox": [round(v, 3) for v in b[:4]],
                        "raw": b[4],
                        "normalized": normalize_text(b[4]),
                    }
                    for j, b in enumerate(blocks)
                    if b[6] == 0
                ],
            }


def xml_units(article):
    for root in [
        *article.findall("./front/article-meta/abstract"),
        *article.findall("./body"),
        *article.findall("./back"),
    ]:
        ordinal = 0

        def walk(node, sections, source_tag=root.tag):
            nonlocal ordinal
            title = node.find("./title")
            if title is not None:
                sections = [*sections, "".join(title.itertext())]
            if node.tag in {"p", "disp-formula", "table-wrap", "fig", "ref", "list-item", "title"}:
                ordinal += 1
                raw = "".join(node.itertext())
                yield {
                    "type": "jats_unit",
                    "scope": source_tag,
                    "tag": node.tag,
                    "section": sections,
                    "ordinal": ordinal,
                    "raw": raw,
                    "normalized": normalize_text(raw),
                }
            else:
                for child in node:
                    yield from walk(child, sections, source_tag)

        yield from walk(root, [])


def extract_representation(
    path, text_target, payload, options, provenance, *, check_space=lambda size: None
):
    info = {
        "method": payload["method"],
        "characters": 0,
        "units": 0,
        "flags": [],
        "ocr_pages": [],
        "quality": "insufficient",
        "engine_version": pymupdf.VersionBind,
    }
    flags = set()
    headings = Counter()
    edges = Counter()
    signals = Counter()
    units = (
        pdf_units(path, options, info)
        if payload["method"] == "pymupdf"
        else xml_units(payload["article"])
    )
    with gzip.open(text_target, "xt", encoding="utf-8", compresslevel=5) as out:
        out.write(json.dumps({"type": "provenance", **provenance}, ensure_ascii=False) + "\n")
        for unit in units:
            check_space(text_target.stat().st_size)
            blocks = unit.get("blocks", [unit])
            texts = [b["normalized"] for b in blocks if b.get("normalized")]
            for i, block in enumerate(blocks):
                block["headings_heuristic"] = [
                    key
                    for key, pattern in _COMPILED.items()
                    if pattern.search(block["normalized"][:120])
                ]
                headings.update(block["headings_heuristic"])
            flags.update(unit.get("flags", ()))
            if texts and unit["type"] == "page":
                edges.update([texts[0].splitlines()[0], texts[-1].splitlines()[-1]])
            for value in texts:
                signals["invalid_characters"] += value.count("\ufffd")
                signals["hyphenated_line_endings"] += len(re.findall(r"\w-\n\w", value))
                signals["formula_like_characters"] += len(re.findall(r"[∫∑√∂≈≤≥]", value))
            info["characters"] += sum(len(v) for v in texts)
            if info["characters"] > options["max_text_chars"] or info["units"] >= 100000:
                raise DocumentFailure("text_extraction_limit")
            info["units"] += 1
            out.write(json.dumps(unit, ensure_ascii=False) + "\n")
    if any(count > 2 and value for value, count in edges.items()):
        flags.add("possible_repeated_headers_or_footers")
    if info["characters"] >= options["min_text_chars"]:
        info["quality"] = "ocr_review" if info["ocr_pages"] else "usable"
    elif "image_dominant_or_scan" in flags:
        info["quality"] = "scanned_insufficient_text"
    info["flags"] = sorted(flags)
    info["sections_detected"] = dict(headings)
    info["text_signals"] = dict(signals)
    return info
