# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The outbox: readings the server has not accepted yet.

A reading is written here BEFORE it is posted and removed only when the server
says it is stored. So a lost connection, a restart or a crash between the
recording and the post loses nothing: `bench-bridge resend` posts what is left,
with the same key each time, and the server stores a reading once however often
it is sent.

One JSON file per reading, named by its key, in <data>/outbox. A reading the
server refused for its content (it will never be accepted as it is) moves to
<data>/refused, so it is kept for a look and never sent again.
"""

import json
import os
import re
from pathlib import Path

from .config import data_dir

_KEY_RE = re.compile(r"\A[A-Za-z0-9_-]{8,64}\Z")


def _folder(name: str) -> Path:
    return data_dir() / name


def _path(folder: str, key: str) -> Path:
    if not _KEY_RE.fullmatch(key or ""):
        raise ValueError("not a reading key")
    return _folder(folder) / f"{key}.json"


def put(reading: dict) -> Path:
    path = _path("outbox", reading["reading_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(reading, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def done(key: str) -> None:
    try:
        _path("outbox", key).unlink()
    except FileNotFoundError:
        pass


def refuse(key: str, why: str) -> None:
    """Move a reading the server will never accept out of the way, with the reason."""
    source = _path("outbox", key)
    if not source.is_file():
        return
    target = _path("refused", key)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        reading = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        reading = {}
    target.write_text(json.dumps({"refused": why, "reading": reading}, indent=2) + "\n",
                      encoding="utf-8")
    source.unlink()


def waiting() -> list:
    """Every reading still to be sent, oldest first: [(key, reading)]."""
    folder = _folder("outbox")
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            reading = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(reading, dict) and reading.get("reading_key") == path.stem:
            found.append((path.stem, reading))
    return found
