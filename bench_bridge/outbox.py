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

A file another program holds for an instant (a virus scanner, a backup), or one
that went meanwhile, is that round's trouble only (0.9.3): done(), refuse() and
waiting() say what they could not do and never raise, and what is left is done
on a later round. Before, such a file ended `bench-bridge run` with a traceback.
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


def done(key: str) -> bool:
    """Take a reading the server has stored out of the outbox, and say whether it is out.
    One that cannot be removed this instant stays, and goes again on a later round, which
    the server answers as already stored (0.9.3: before, only a file already gone was
    taken in its stride)."""
    try:
        _path("outbox", key).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def refuse(key: str, why: str) -> bool:
    """Move a reading the server will never accept out of the way, with the reason, and
    say whether it is out of the outbox. One that cannot be read or moved this instant
    stays there and is moved on a later round (0.9.3). Before, a refused copy that could
    not be written, or a reading that could not be taken out, ended `run`; and a reading
    that could not be read this instant was set aside empty, and deleted."""
    source = _path("outbox", key)
    if not source.is_file():
        return True
    try:
        reading = json.loads(source.read_text(encoding="utf-8"))
    except OSError:
        return False
    except ValueError:
        reading = {}
    target = _path("refused", key)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"refused": why, "reading": reading}, indent=2) + "\n",
                          encoding="utf-8")
        source.unlink()
    except OSError:
        return False
    return True


def waiting() -> list:
    """Every reading still to be sent, oldest first: [(key, reading)]. A file that
    cannot be looked at this instant (another program has it, or it went after the
    folder was listed) is left for a later round, and one whose name is not a
    reading's key is never sent (0.9.3: either ended `run`)."""
    folder = _folder("outbox")
    if not folder.is_dir():
        return []
    dated = []
    for path in folder.glob("*.json"):
        try:
            dated.append((path.stat().st_mtime, path))
        except OSError:
            continue
    found = []
    for _modified, path in sorted(dated, key=lambda item: item[0]):
        try:
            reading = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (_KEY_RE.fullmatch(path.stem) and isinstance(reading, dict)
                and reading.get("reading_key") == path.stem):
            found.append((path.stem, reading))
    return found
