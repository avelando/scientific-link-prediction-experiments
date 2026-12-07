"""Preflight for the optional local Tesseract engine."""

import os
import re
import shutil
import subprocess
from pathlib import Path


def ocr_status(options, *, which=shutil.which, run=subprocess.run):
    languages = options.get("ocr_languages", ["eng"])
    if (
        not isinstance(languages, list)
        or not languages
        or any(not isinstance(x, str) or not re.fullmatch(r"[a-z_]{2,20}", x) for x in languages)
    ):
        raise ValueError("Invalid OCR language list")
    path = which("tesseract")
    result = {"enabled": options.get("ocr", False), "ready": False, "languages": languages}
    if not path:
        return {**result, "diagnostic": "tesseract_not_found_in_path"}
    directory = options.get("ocr_tessdata") or os.environ.get("TESSDATA_PREFIX")
    if directory and (
        not Path(directory).is_dir()
        or any(not (Path(directory) / (item + ".traineddata")).is_file() for item in languages)
    ):
        return {**result, "diagnostic": "configured_tessdata_or_languages_missing"}
    args = ["--tessdata-dir", str(directory)] if directory else []
    try:
        version = run([path, "--version"], check=True, capture_output=True, text=True, timeout=10)
        listed = run(
            [path, "--list-langs", *args], check=True, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return {**result, "diagnostic": "tesseract_probe_failed"}
    version_line = version.stdout.splitlines()[0] if version.stdout else ""
    if not re.search(r"tesseract\s+v?\d", version_line, re.IGNORECASE):
        return {**result, "diagnostic": "tesseract_version_unrecognized"}
    found = {line.strip() for line in listed.stdout.splitlines()}
    # Tesseract reports the effective directory even when no flag was passed.
    match = re.search(r'List of available languages in "([^"]+)"', listed.stdout)
    directory = directory or (match[1] if match else None)
    if not set(languages) <= found or not directory:
        return {**result, "diagnostic": "tessdata_or_languages_missing"}
    return {
        **result,
        "ready": True,
        "version": version_line,
        "tessdata": str(directory),
        "diagnostic": "tesseract_and_languages_available",
    }
