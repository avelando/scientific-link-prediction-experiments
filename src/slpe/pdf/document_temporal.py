"""Temporal decisions use version-level availability evidence, separately from work dates."""

from datetime import date


def iso_day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def version_evidence(
    version, source, *, observed_on=None, version_date=None, released_on=None, basis=None
):
    observed, dated, released = map(iso_day, (observed_on, version_date, released_on))
    confirmed_release = released if basis == "official_exact_version_public_release" else None
    earliest = min([d for d in (confirmed_release, observed) if d], default=None)
    return {
        "version_id": version,
        "source": source,
        "basis": basis,
        "observed_public_on": observed,
        "official_version_date": dated,
        "official_public_release": confirmed_release,
        "proved_version_access_date": earliest,
        "date_is_distinct_from_bibliographic_publication": True,
    }


def temporal_state(evidence, cutoff):
    day = f"{cutoff:04d}-12-31"
    release = evidence.get("official_public_release")
    proof = evidence.get("proved_version_access_date")
    if release and release > day:
        return "incompatible"
    if proof and proof <= day:
        return "confirmed"
    if evidence.get("official_version_date"):
        if evidence["official_version_date"] > day:
            return "incompatible"
        return "partial"
    return "unknown"
