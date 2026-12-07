"""Local, noncommercial research policy for item-specific licence evidence."""

import re

FAMILIES = {"cc-0", "cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd"}
UNRESTRICTED = {"cc-0", "cc-by", "cc-by-sa"}
CC = "https://creativecommons.org/faq/"


def license_terms(value):
    if not isinstance(value, str):
        return None, None
    s = value.strip().lower()
    matched = re.fullmatch(
        r"https?://creativecommons\.org/(?:licenses/([a-z-]+)|publicdomain/(zero))/(\d\.\d)/?(?:deed\.[a-z-]+)?",
        s,
    )
    if matched:
        family = "cc-0" if matched[2] else "cc-" + matched[1]
        return (family, matched[3]) if family in FAMILIES else (None, None)
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"^cc0(?=-|$)", "cc-0", s)
    version = re.search(r"-(\d\.\d)$", s)
    name = s[: version.start()] if version else s
    return (name, version[1] if version else None) if name in FAMILIES else (None, None)


def permissions(value, source, acquisition, policy=None):
    name, version = license_terms(value)
    settings = policy or {}
    nc = bool(name and "-nc" in name)
    nd = bool(name and name.endswith("-nd"))
    sa = bool(name and name.endswith("-sa"))
    local = (
        name in UNRESTRICTED
        or name in FAMILIES
        and version == "4.0"
        and (not nc or settings.get("noncommercial_research") is True)
        and (not nd or settings.get("private_adaptation") is True)
    )
    return {
        "identifier": name,
        "version": version,
        "basis": source,
        "official_terms": CC if name else None,
        "automated_acquisition": acquisition,
        "local_storage": "allowed" if local else "review",
        "local_scientific_processing": "allowed" if local else "review",
        "private_derivatives": "allowed" if local and (not nd or version == "4.0") else "review",
        "share_unmodified_under_conditions": "permitted_by_license" if name else "review",
        "share_adaptations_under_conditions": "forbidden_by_license"
        if nd
        else "permitted_by_license"
        if name
        else "review",
        "pipeline_redistribution": "disabled",
        "noncommercial_only": nc,
        "attribution_required": bool(name and name != "cc-0"),
        "share_alike": sa,
        "no_public_derivatives": nd,
    }
