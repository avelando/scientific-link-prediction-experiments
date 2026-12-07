"""Check that a finished run can really be reused: state, input identity and artifacts."""

from __future__ import annotations

import json
from pathlib import Path

from slpe.manifest import file_sha256


def run_problems(manifest_path, *, identifiers=None, config=None, require=()):
    """Reasons not to reuse a run; an empty list means it is intact.

    ``identifiers`` and ``config`` give expected values of manifest entries;
    ``require`` names artifacts that must be listed. Every listed artifact is hashed.
    """
    path = Path(manifest_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"unreadable manifest: {exc}"]
    problems = []
    if data.get("status") != "completed":
        problems.append(f"status is {data.get('status')!r}")
    for section, expected in (("identifiers", identifiers), ("config", config)):
        for key, value in (expected or {}).items():
            if (data.get(section) or {}).get(key) != value:
                problems.append(f"{section}.{key} differs")
    hashes = data.get("artifact_hashes") or {}
    problems += [f"artifact {name} is not recorded" for name in require if name not in hashes]
    if not hashes:
        problems.append("no artifact hashes")
    for name, digest in hashes.items():
        if file_sha256(path.parent / name) != digest:
            problems.append(f"artifact {name} is missing or changed")
    return problems
