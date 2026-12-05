# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""One bridge at a time on this bench computer.

`bench-bridge run` holds this lock for as long as it runs, and `read`, `clock`
(and since 0.9.3 setup, when it measures the clock) and `stations`, when it
listens, hold it while they use the microphone. So a second `run` refuses to
start, and nothing records while something else is recording: two recorders on
one microphone would spoil both takes.

The lock is an operating-system lock on one file in the data folder
(`bridge.lock`), taken without waiting. The system lets go of it when the
process ends, however it ends, so a crash never leaves the bench locked.
"""

import contextlib

from .config import data_dir

try:                                    # Windows
    import msvcrt

    def _take(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _release(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
except ImportError:                     # everywhere else
    import fcntl

    def _take(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class Busy(Exception):
    """Another bench-bridge on this computer holds the lock."""


@contextlib.contextmanager
def held():
    """Hold the bench's one lock for the length of the `with` block. Raises Busy
    at once when another bench-bridge has it."""
    path = data_dir() / "bridge.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        try:
            _take(handle)
        except OSError:
            raise Busy() from None
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                _release(handle)
    finally:
        handle.close()
