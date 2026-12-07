"""Publish a freshly built SQLite file over an existing one, safely on Windows.

Windows refuses to replace a database that another process holds open, which left
``*.tmp`` files behind and aborted reruns. Here a rebuild with the same rows keeps
the published file untouched (so recorded hashes stay valid), a different one is
retried for a while, and a persistent lock is reported without damaging the target.
The newly built file is then kept, so the work is not lost.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path


class DatabaseInUse(RuntimeError):
    pass


def temporary_database(target):
    """A new empty file next to ``target``, unique to this process."""
    target = Path(target)
    handle, name = tempfile.mkstemp(prefix=f"{target.stem}.", suffix=".tmp", dir=target.parent)
    os.close(handle)
    return Path(name)


def content_digest(path):
    """Hash of schema and rows, independent of page layout."""
    digest = hashlib.sha256()
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        objects = db.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL "
                             "ORDER BY type,name").fetchall()
        for kind, name, sql in objects:
            digest.update(repr((kind, name, sql)).encode())
            if kind != "table":
                continue
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{name}")')]
            order = ",".join(f'"{c}"' for c in columns)
            for row in db.execute(f'SELECT * FROM "{name}" ORDER BY {order}'):
                digest.update(repr(row).encode())
    return digest.hexdigest()


def publish_database(temporary, target, *, attempts=6, wait=2.0):
    """Move ``temporary`` to ``target``; return ``"created"``, ``"unchanged"`` or ``"replaced"``."""
    temporary, target = Path(temporary), Path(target)
    existed = target.exists()
    if existed and content_digest(temporary) == content_digest(target):
        temporary.unlink()
        return "unchanged"
    for attempt in range(attempts):
        try:
            os.replace(temporary, target)
            return "replaced" if existed else "created"
        except PermissionError:
            if attempt + 1 < attempts:
                time.sleep(wait)
    raise DatabaseInUse(
        f"{target} is open in another process (a running experiment or a database viewer). "
        f"It was left unchanged and the new database was kept at {temporary}; close that "
        "process and run again.")
