# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Run Timegrapher's command line and read what it prints.

Timegrapher is a separate program by another developer. The bridge starts its
released command line as its own process, with a list of arguments and never
through a shell, and reads the one JSON document each command prints on
standard output. Progress and warnings go to standard error, which is passed
straight through to the console.

Commands used (Timegrapher v1.0.1, docs/reference/agent-interface.md; each the same in
Open Timegrapher 1.2.0, whose command is still `timegrapher` and whose `--version`
still starts with it):

    timegrapher --version
    timegrapher devices --json                      (also after a take fails: 0.9.7)
    timegrapher record FOLDER --position P --seconds N --json [--device ID] [--file AUDIO]
                                                              [--live FILE] [--lift DEG]
    timegrapher session FOLDER --json        (the same FOLDER: see reading.py for why)
    timegrapher synth OUT.wav --duration S          (the selftest's recording)
    timegrapher clock measure --device ID --minutes 20 --save   (setup, once)
    timegrapher record --help                       (0.7.0: does it take --stop-file?)

Nothing the server sends ever becomes part of a command line except a position
from a fixed list, a number of seconds inside fixed bounds and a lift angle
inside Timegrapher's own range (10 to 90 degrees); each is checked again here.

A command can be WATCHED while it runs (`watch`): the bridge calls it about
once a second, which is how a listening bench tells the server it is still
there (and sends the live view along), and how a check that staff cancelled is
stopped. Stopping a check means ending the process: the take is lost, which is
what a cancel asks for. Since Timegrapher 1.1.0 `record --stop-file FILE` ends a
recording early and keeps it, as the app's Stop does (asked for by the shop,
Timegrapher issue #1570); the bridge uses it for a Power Reserve Test staff stop
by hand (runs.py, 0.7.0), and only when this Timegrapher's `record --help` lists
it (can_stop).
"""

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

from .config import MAX_LIFT, MAX_SECONDS, MIN_LIFT, MIN_SECONDS, POSITIONS

EXE_NAMES = ("timegrapher.exe", "timegrapher")
WATCH_EVERY_S = 1.0         # Timegrapher replaces its live file about once a second


class TimegrapherError(Exception):
    """Timegrapher could not be run, stopped with an error, or printed something
    that is not the document the bridge expects. The message is for the person
    at the bench; `code` is the short reason the server is told when the take
    was one it asked for."""

    def __init__(self, message: str, code: str = "timegrapher_failed"):
        super().__init__(message)
        self.code = code


class Stopped(Exception):
    """The watcher asked for the command to be stopped (staff cancelled the check)."""


def is_lift(value) -> bool:
    """A lift angle Timegrapher takes: a number (never true or false) from 10 to 90."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and MIN_LIFT <= value <= MAX_LIFT)


def lift_words(value) -> str:
    """A lift angle as it goes on a command line and on the console: 53 -> "53",
    52.5 -> "52.5" (one decimal, as the server keeps it)."""
    return f"{round(float(value), 1):g}"


def find() -> str:
    """The first timegrapher on the PATH, or "" when there is none."""
    for name in EXE_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return ""


def command(path: str) -> list:
    """The start of every Timegrapher command line: the program's full path.
    BENCH_BRIDGE_TIMEGRAPHER_CMD (a JSON list) replaces it in tests, so a
    stand-in can be run through the Python interpreter."""
    override = os.environ.get("BENCH_BRIDGE_TIMEGRAPHER_CMD")
    if override:
        value = json.loads(override)
        if not (isinstance(value, list) and value and all(isinstance(v, str) for v in value)):
            raise TimegrapherError("BENCH_BRIDGE_TIMEGRAPHER_CMD must be a JSON list of strings")
        return value
    if not path:
        raise TimegrapherError("Timegrapher's location is not set. Run: bench-bridge setup")
    if not Path(path).is_file():
        raise TimegrapherError(f"Timegrapher was not found at {path}. Run setup again.")
    return [path]


def _end(process) -> None:
    """End a running command and wait until it is gone."""
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.communicate(timeout=15)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def _run(cmd: list, args: list, *, timeout: float, want_json: bool = True, quiet: bool = False,
         watch=None):
    """Run one command. Standard output is captured; standard error goes to the
    console unless quiet (BENCH_BRIDGE_QUIET=1 quiets every command, for tests).
    Returns the parsed document, or the text.

    `watch`, when given, is called about every WATCH_EVERY_S seconds while the
    command runs. If it returns False the command is ended and Stopped is
    raised. Whatever else it does, it must not raise."""
    quiet = quiet or os.environ.get("BENCH_BRIDGE_QUIET") == "1"
    try:
        process = subprocess.Popen(
            [*cmd, *args], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL if quiet else None,
            stdin=subprocess.DEVNULL, shell=False)
    except FileNotFoundError:
        raise TimegrapherError(f"Timegrapher could not be started ({cmd[0]}).",
                               "timegrapher_missing") from None
    except OSError as exc:
        raise TimegrapherError(f"Timegrapher could not be started ({exc}).",
                               "timegrapher_missing") from None
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                _end(process)
                raise TimegrapherError(f"Timegrapher did not finish within {int(timeout)} seconds "
                                       f"({args[0]}).", "timed_out")
            try:
                out, _ = process.communicate(timeout=min(left, WATCH_EVERY_S) if watch else left)
                break
            except subprocess.TimeoutExpired:
                if watch is not None and watch() is False:
                    _end(process)
                    raise Stopped() from None
    except BaseException:
        # Ctrl+C, or anything unexpected: never leave a recorder running behind.
        if process.poll() is None:
            _end(process)
        raise
    text = out.decode("utf-8", errors="replace")
    if process.returncode != 0:
        raise TimegrapherError(
            f"Timegrapher stopped with an error ({args[0]}, exit {process.returncode}). "
            "Its own message is above.")
    if not want_json:
        return text.strip()
    try:
        document = json.loads(text)
    except ValueError:
        raise TimegrapherError(f"Timegrapher did not print a JSON document ({args[0]}).") from None
    if not isinstance(document, dict):
        raise TimegrapherError(f"Timegrapher printed something unexpected ({args[0]}).")
    return document


def version(cmd: list) -> str:
    """`timegrapher --version`, e.g. "timegrapher 1.0.1 (abc1234, built 2026-11-01)"."""
    return _run(cmd, ["--version"], timeout=30, want_json=False, quiet=True)


_CAN_STOP = {}      # the program's command -> whether its record takes --stop-file


def can_stop(cmd: list) -> bool:
    """Can this Timegrapher end a recording early and keep it, when another
    program asks (`record --stop-file FILE`, Timegrapher 1.1.0)? Read from its
    own `record --help` once for each program, so an older Timegrapher simply
    gets no stop file and its runs end by themselves, as before 0.7.0. A help
    that cannot be read counts as no, and is asked again next time."""
    key = tuple(cmd)
    if key not in _CAN_STOP:
        try:
            text = _run(cmd, ["record", "--help"], timeout=30, want_json=False, quiet=True)
        except TimegrapherError:
            return False
        _CAN_STOP[key] = "--stop-file" in text
    return _CAN_STOP[key]


def devices(cmd: list) -> list:
    """The microphones Timegrapher sees: a list of {id, name, is_default, ...}."""
    document = _run(cmd, ["devices", "--json"], timeout=60)
    found = document.get("devices")
    return [d for d in found if isinstance(d, dict)] if isinstance(found, list) else []


MISSING_LOOK_S = 15     # a list of microphones comes back at once; a server fails a quiet check at 20 s


def listed(device: str, found: list) -> bool:
    """Whether the microphone `device` (its id from `timegrapher devices`) is among `found`,
    the microphones Timegrapher sees now. The one rule (0.9.7) for `stations add` and
    `set`, the stations check when `run` starts, and a take whose microphone has gone."""
    return any(isinstance(mic, dict) and str(mic.get("id")) == device for mic in found)


def microphone_missing(cmd: list, device: str = "") -> bool:
    """Whether Timegrapher no longer sees the microphone a take listens to (0.9.7). Asked
    only after a take has failed, so a stand whose microphone is gone is reported as such
    (`microphone_missing`), not as Timegrapher stopping with an error: Open Timegrapher
    1.2.0 stops at once with "no sound input matches" and leaves the microphone out of its
    list. Missing when the list came back without the stand's microphone, an empty list
    included (the bench's only microphone unplugged); a station on the default input
    (`device` "") has no id to look for, so it is missing only when the list holds no
    input at all. A USB microphone plugged into another port can be a new microphone to
    Windows, with a new id, so it is missing too until it goes back or the stand is set on
    it again. False when the list cannot be read: then nobody can tell, and the failure
    stays as it was."""
    try:
        document = _run(cmd, ["devices", "--json"], timeout=MISSING_LOOK_S, quiet=True)
    except TimegrapherError:
        return False
    found = document.get("devices")
    if not isinstance(found, list):
        return False
    mics = [mic for mic in found if isinstance(mic, dict)]
    return not listed(device, mics) if device else not mics


def missing_words(device: str = "", stand: str = "") -> str:
    """What the person at the bench is told when a take's microphone is missing: what was
    seen, then what to do. The stand by its name where the caller knows it, since a Windows
    id means nothing at the bench, else the microphone's id; a stand on the default input is
    missing only when no input is listed at all, so it says that."""
    if not device:
        which = "any microphone"
    elif stand:
        which = f"{stand}'s microphone"
    else:
        which = f"the microphone {device}"
    return (f"Timegrapher does not see {which} on this computer. Check that it is plugged in, "
            "in the USB port it was set up on, then try again. In another port it can count as "
            "a new microphone: set the stand on it again (`bench-bridge stations set`).")


def record(cmd: list, folder: Path, *, position: str, seconds: int, device: str = "",
           audio_file: str = "", real_time: bool = False, live_file=None, watch=None,
           lift=None, quiet: bool = False, stand: str = "") -> dict:
    """Record one take into `folder` and return the recorder's document. With
    audio_file the recorder reads a recording in place of the microphone; with
    real_time as well it plays that recording back at its real speed (Timegrapher
    does so whenever it keeps a live file), which is how a check is tried out
    end to end with no microphone. With live_file Timegrapher keeps its latest
    readings there while it records (live.py reads them); the take, the session
    file and the document returned are the same with or without it. With lift
    (the movement's lift angle, 0.4.0) Timegrapher computes the amplitude with
    it and its report says so; without, it uses its default of 52 and says that
    instead (the lift_unknown condition). With quiet, Timegrapher's progress is
    not shown (0.6.1: `bench-bridge stations` listens to several microphones at
    once, and their progress lines would only tangle). A take that stops with an error
    while Timegrapher no longer lists its microphone raises `microphone_missing` (0.9.7),
    naming `stand`, the stand's name, where the caller gives it. Only an error asks: a
    microphone that is not there stops Timegrapher at once, never by the clock, so a take
    that ran out of time stays `timed_out`."""
    if position not in POSITIONS:
        raise TimegrapherError(f"position must be one of {', '.join(POSITIONS)}", "bad_request")
    if isinstance(seconds, bool) or not isinstance(seconds, int) \
            or not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise TimegrapherError(
            f"seconds must be a whole number from {MIN_SECONDS} to {MAX_SECONDS}", "bad_request")
    if lift is not None and not is_lift(lift):
        raise TimegrapherError(
            f"the lift angle must be from {MIN_LIFT} to {MAX_LIFT} degrees", "bad_request")
    folder.mkdir(parents=True, exist_ok=True)
    args = ["record", str(folder), "--position", position, "--seconds", str(seconds), "--json"]
    if device:
        args += ["--device", device]
    if audio_file:
        args += ["--file", audio_file]
    if live_file is not None:
        args += ["--live", str(live_file)]
    elif audio_file and real_time:
        args += ["--live", str(folder / "live.json")]
    if lift is not None:
        args += ["--lift", lift_words(lift)]
    try:
        return _run(cmd, args, timeout=seconds + 180, watch=watch, quiet=quiet)
    except TimegrapherError as exc:
        # 0.9.7: stopped with an error because its microphone is not there, it says so.
        if exc.code == "timegrapher_failed" and not audio_file and microphone_missing(cmd, device):
            raise TimegrapherError(missing_words(device, stand), "microphone_missing") from None
        raise


def session(cmd: list, folder: Path, *, watch=None) -> dict:
    """The session report for the folder a take was recorded into: its reading,
    with each plus-or-minus and the conditions. It must be the folder that was
    given to `record`, not the take inside it: only then does Timegrapher apply
    the microphone's stored clock correction (reading.py says why)."""
    return _run(cmd, ["session", str(folder), "--json"], timeout=300, watch=watch)


def synth(cmd: list, out_wav: Path, *, seconds: int) -> None:
    """Write a synthetic recording of a watch (the selftest's sound)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    _run(cmd, ["synth", str(out_wav), "--duration", str(int(seconds))], timeout=300,
         want_json=False)
    if not out_wav.is_file():
        raise TimegrapherError("Timegrapher did not write the synthetic recording.")


def clock_measure(cmd: list, *, device: str = "", minutes: int = 20) -> None:
    """Measure the microphone's clock and save the correction in Timegrapher's own
    settings (per Windows user). It listens for `minutes`; nothing need be on
    the microphone. Timegrapher's progress shows on the console."""
    args = ["clock", "measure", "--minutes", str(int(minutes)), "--save"]
    if device:
        args += ["--device", device]
    _run(cmd, args, timeout=int(minutes) * 60 + 300, want_json=False)
