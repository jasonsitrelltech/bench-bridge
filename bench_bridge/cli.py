# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The bench bridge's command line.

    bench-bridge setup      connect this bench computer to the shop's server
    bench-bridge run        stay running and take the readings staff ask for
                            with Read from Bench, and run the Power Reserve
                            Tests staff start in the back office (0.5.0)
    bench-bridge autostart on|off|status
                            start `run` when this Windows user signs in
    bench-bridge read ORDER [WATCH]
                            take one timing reading of a watch and post it
    bench-bridge resend     post any reading the server has not accepted yet, and (0.9.4)
                            send again a Power Reserve result it refused
    bench-bridge selftest   prove the chain with no microphone (a synthetic recording)
    bench-bridge clock      measure the microphone's clock once (20 minutes)
    bench-bridge stations [list|add|set|check|remove]
                            this bench's stands and their microphones (0.6.0; set
                            and check, and picking a microphone by ear, 0.6.1)
    bench-bridge status     show what this bench is set up for

Exit codes: 0 done; 1 failed; 2 wrong usage or something to choose; 3 the reading
was taken and is kept, but the server has not accepted it yet (run resend).

Everything it prints is plain ASCII, and it never prints the token.
"""

import argparse
import contextlib
import dataclasses
import getpass
import json
import logging
import os
import logging.handlers
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import (CONTRACT, LICENCE_NOTICE, __version__, backoffice, config, live, lock, outbox, reading, runs,
               timegrapher)

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_KEPT = 0, 1, 2, 3
log = logging.getLogger("bench_bridge")

# `run`: how often it asks for work when the server does not say, how long it
# waits after trouble, and how often it tries to send what the outbox still holds.
POLL_S, MIN_POLL_S, MAX_POLL_S = 2.0, 1.0, 60.0
TROUBLE_WAIT_S = (5.0, 10.0, 30.0)
RESEND_EVERY_S = 60.0
RECONCILE_RETRY_S = 60.0                # 0.8.6: a hello that did not answer is asked again this long after
REFUSED_TOKEN_TRIES = 20                # 0.9.3: a token refused while `run` runs: asked this often, 30 s apart
STATIONS_RETRY_S = 60.0                 # 0.9.4: stations the server could not take now are sent again this often
# 0.9.4: how the stations report went when `run` started (_report_stations). Whichever it is,
# the Power Reserve Tests this computer already runs are watched.
STATIONS_ON, STATIONS_LATER, STATIONS_OFF, STATIONS_SHARED = "on", "later", "off", "shared"
HANDED_FILE = "handed.json"              # 0.8.7: the tests handed to this computer, in the settings folder
HANDED_KEEP_S = 30 * 86400.0            # longer than any test is open (80 hours and 12 more)
HELD_FAILS_FILE = "unsent_fails.json"   # 0.8.6: failures the server was not told of yet, in the data folder
_REQUEST_KEY_RE = re.compile(r"\A[A-Za-z0-9_-]{8,64}\Z")
_REQUEST_ID_RE = re.compile(r"\A[0-9a-fA-F-]{8,64}\Z")
STARTUP_FILE = "bench-bridge.cmd"
_pause = time.sleep         # tests replace it, so a waiting loop takes no time


class Stop(Exception):
    """End the command with a message for the person at the bench."""

    def __init__(self, message: str, code: int = EXIT_FAILED):
        super().__init__(message)
        self.code = code


def say(text: str = "") -> None:
    print(text, flush=True)


def _interactive() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def _ask(prompt: str, *, ended=""):
    """One typed answer, or `ended` ("" unless a caller asks for None, to tell an
    empty answer from nobody there) when nobody is there to type (the input has
    ended)."""
    try:
        return input(prompt).strip()
    except EOFError:
        return ended


def _start_log() -> None:
    if log.handlers:
        return
    try:
        folder = config.data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            folder / "bridge.log", maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
    except OSError:
        log.addHandler(logging.NullHandler())
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def _version_tuple(text) -> tuple:
    parts = []
    for piece in str(text or "").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


# ─────────────────────────── The server ───────────────────────────

def _hello(client: backoffice.Client) -> dict:
    """Say hello and make sure this bridge and the server can talk."""
    hello = client.hello()
    if hello.get("contract") != CONTRACT:
        raise Stop("The shop's server speaks a different version of the bench contract "
                   f"({hello.get('contract')}; this bridge speaks {CONTRACT}). Update the bridge.")
    oldest = hello.get("min_bridge_version")
    if oldest and _version_tuple(oldest) > _version_tuple(__version__):
        raise Stop(f"This bridge ({__version__}) is older than the server accepts ({oldest}). "
                   "Update the bridge.")
    return hello


def _check_copy(client: backoffice.Client, settings: config.Settings) -> None:
    """Refuse a server that is not the copy this bench was set up for."""
    instance = client.health().get("instance")
    if settings.instance and instance != settings.instance:
        raise Stop(f"This server calls itself {instance!r}, but this bench was set up for "
                   f"{settings.instance!r}. Nothing was sent. Run setup again if the shop's "
                   "address has changed.")


def _not_the_servers_refusal(error: backoffice.ServerError) -> bool:
    """A 404 that says nothing about what was sent (0.9.3): the bench switch off, which the
    server says with a plain "Not Found", or a page with none of the server's words at
    all, as a host serves while the server behind it is down, being restored or moving.
    The server's own refusals carry its words ("No open work order has that number.").
    Before, only the plain "Not Found" was waited out: a host's own 404 page set a reading
    aside for good, gave up a finished test's result, and stopped `run` at its start."""
    return error.status == 404 and (error.detail is None or error.words() == "Not Found")


def _explain(error: backoffice.ServerError) -> str:
    if error.status == 401:
        # 0.9.5: a bench whose token was lost or leaked is given a New token in the back
        # office, which keeps its id, its stations and the tests it is running; adding it
        # again makes a new bench, so that is said only for a bench that was revoked.
        return ("The server refused the bench token. It may have been replaced or revoked in "
                "the back office. If this bench is still listed there, run setup with the New "
                "token an admin gives it there; its tests carry on. If it was revoked, add it "
                "again there and run setup.")
    if error.status == 404 and error.detail is None:
        return ("The server's address answered with a page that is not the server's own (404): "
                "the server may be down, being restored or moving.")
    if error.status == 404 and error.words() == "Not Found":
        return "The bench bridge is switched off on the shop's server."
    if error.status == 429:
        return "The server is being asked too often. Wait a minute and try again."
    return error.words()


def _post(client: backoffice.Client, payload: dict, *, kept: str = "") -> int:
    """Post one reading from the outbox. Returns an exit code. `kept` is what to
    say when the reading has to wait (`run` sends it again by itself)."""
    key = payload["reading_key"]
    kept = kept or "The reading is kept on this computer. Send it later with: bench-bridge resend"
    try:
        answer = client.post_reading(payload)
    except backoffice.Unreachable as exc:
        log.warning("post %s: unreachable", key)
        say(f"{exc}")
        say(kept)
        return EXIT_KEPT
    except backoffice.ServerError as exc:
        words = _explain(exc)
        if _temporary(exc):                  # 0.9.3: a redirect too, and a host's own 404 page
            log.warning("post %s: held, status %s", key, exc.status)
            say(words)
            say(kept)
            return EXIT_KEPT
        log.warning("post %s: refused, status %s", key, exc.status)
        if not outbox.refuse(key, f"{exc.status}: {words}"):
            log.warning("post %s: it could not be set aside this instant; tried again later", key)
        say(f"The server did not accept the reading: {words}")
        return EXIT_FAILED
    if not outbox.done(key):
        log.warning("post %s: stored, and it could not be taken out of the outbox this instant; "
                    "it goes again later and is stored once", key)
    log.info("post %s: stored, created=%s", key, answer.get("created"))
    say("Stored." if answer.get("created") else "Already stored (this reading was sent before).")
    return EXIT_OK


# ─────────────────────────── A take ───────────────────────────

def _take_folder(label: str, key: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)[:40]
    return config.data_dir() / "takes" / f"{stamp}_{safe}_{key[-8:]}"


def _prune(settings: config.Settings) -> None:
    """Remove takes (with their sound) older than keep_days. Only plain folders
    directly inside <data>/takes are ever touched."""
    root = config.data_dir() / "takes"
    if not root.is_dir() or settings.keep_days <= 0:
        return
    cutoff = time.time() - settings.keep_days * 86400
    for folder in root.iterdir():
        try:
            if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(folder)
            log.info("pruned %s", folder.name)
        except OSError:
            continue


def _measure(settings: config.Settings, cmd: list, folder: Path, *, position: str, seconds: int,
             audio_file: str = "", real_time: bool = False, live_file=None, watch=None,
             lift=None, **ids) -> dict:
    """Record one take into a fresh folder and translate Timegrapher's report.
    `watch` is called about once a second while Timegrapher works (see
    timegrapher._run); returning False stops the take. `live_file` is where
    Timegrapher keeps its latest readings meanwhile. `lift` is the movement's
    lift angle, or None for Timegrapher's default."""
    device = "" if audio_file else settings.device
    timegrapher.record(cmd, folder, position=position, seconds=seconds,
                       device=device, audio_file=audio_file,
                       real_time=real_time, live_file=live_file, watch=watch, lift=lift,
                       stand=_stand_on(settings, device))
    report = timegrapher.session(cmd, folder, watch=watch)
    return reading.from_timegrapher({}, report, position=position, seconds=seconds, **ids)


def _stand_on(settings: config.Settings, device: str) -> str:
    """The name of the stand on the microphone `device`, for words at the bench (0.9.7):
    the bench's own microphone is the first stand's. "" when no stand is on it."""
    return next((str(station.get("name") or "") for station in config.stations_of(settings)
                 if str(station.get("device") or "") == device), "")


@contextlib.contextmanager
def _bench_lock(busy: str = ""):
    """Hold the bench's one lock (lock.py), or stop with words for the person at
    the bench when another bench-bridge on this computer has it (`busy`, when the
    usual words do not fit)."""
    try:
        with lock.held():
            yield
    except lock.Busy:
        raise Stop(busy or "The bench bridge is already running on this computer, so the microphone "
                           "is in use. Use Read from Bench in the back office, or stop the "
                           "running bridge first.", EXIT_USAGE) from None


def _choose_watch(found: dict, wanted) -> dict:
    watches = found.get("watches") or []
    display_id = (found.get("order") or {}).get("display_id", "")
    if not watches:
        raise Stop(f"{display_id} has no watches on it.")

    def label(w):
        name = " ".join(str(p) for p in (w.get("brand"), w.get("model")) if p) or "Watch"
        extra = f", {w['movement']}" if w.get("movement") else ""
        done = " (intake done)" if w.get("intake_done") else ""
        return f"  {w.get('number')}. {name}{extra}{done}"

    if wanted is None and len(watches) == 1:
        return watches[0]
    if wanted is None and _interactive():
        say(f"{display_id} has {len(watches)} watches:")
        for w in watches:
            say(label(w))
        answer = _ask("Which one is on the stand? Number: ")
        if not answer.isdigit():
            raise Stop("No watch number was given, so nothing was measured.", EXIT_USAGE)
        wanted = int(answer)
    if wanted is None:
        lines = "\n".join(label(w) for w in watches)
        raise Stop(f"{display_id} has {len(watches)} watches. Say which one, by number:\n{lines}",
                   EXIT_USAGE)
    for w in watches:
        if w.get("number") == wanted:
            return w
    raise Stop(f"{display_id} has no watch number {wanted}.", EXIT_USAGE)


def _watch_words(watch: dict) -> str:
    return " ".join(str(p) for p in (watch.get("brand"), watch.get("model")) if p) or "the watch"


def _how(position: str, lift) -> str:
    """How the bench listens, for the console: "DU", or "DU, lift angle 53 deg"."""
    return position if lift is None else f"{position}, lift angle {timegrapher.lift_words(lift)} deg"


# ─────────────────────────── Commands ───────────────────────────

def cmd_setup(args) -> int:
    old = config.load_settings()
    server = args.server or (_ask("Server address (the back office shows it with the "
                                  "bench's token): ") if _interactive() else "")
    server = config.normalize_server(server)
    if args.token_file:
        try:
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise Stop(f"The token file could not be read ({exc}).", EXIT_USAGE) from None
    elif _interactive():
        token = getpass.getpass("Bench token (it will not show as you paste it): ").strip()
    else:
        raise Stop("Give the token with --token-file when setup is not run by hand.", EXIT_USAGE)
    if not config.looks_like_token(token):
        raise Stop("That is not a bench token. Copy it again from the back office. It "
                   "starts with bbk_ and is shown once.")

    client = backoffice.Client(server, token)
    instance = client.health().get("instance") or ""
    try:
        hello = _hello(client)
    except backoffice.ServerError as exc:
        raise Stop(_explain(exc)) from None

    path = args.timegrapher or old.timegrapher or timegrapher.find()
    if not path and _interactive() and not os.environ.get("BENCH_BRIDGE_TIMEGRAPHER_CMD"):
        path = _ask("Full path to timegrapher.exe (in Timegrapher's Command Line folder): ")
    cmd = timegrapher.command(path.strip('"'))
    tg_version = timegrapher.version(cmd)

    device = args.device if args.device is not None else old.device
    if args.device is None and _interactive():
        found = timegrapher.devices(cmd)
        if len(found) > 1:
            say("Microphones Timegrapher sees:")
            for index, mic in enumerate(found, start=1):
                mark = " (default)" if mic.get("is_default") else ""
                if old.device and str(mic.get("id")) == old.device:
                    mark += " (current)"
                say(f"  {index}. {mic.get('name')}{mark}")
            # 0.9.3: Enter keeps the bench's microphone, and now says so; it said "the default"
            # whatever the bench had.
            keep = "Enter to keep the current one" if old.device else "Enter for the default"
            answer = _ask(f"Which one is on the watch stand? Number, or {keep}: ")
            if answer.isdigit() and 1 <= int(answer) <= len(found):
                device = str(found[int(answer) - 1].get("id") or "")

    # Power Reserve Tests (0.5.0): the stand on this microphone is a station.
    stations = [dict(s) for s in (old.stations or [])]
    if not _interactive() and stations:
        # 0.9.3: the first station is where Read from Bench listens, so it follows the bench's
        # microphone here too. Before, a setup with --device and nobody typing moved the
        # bench's own microphone (Read from Bench, the clock) and left Stand 1 on the old one,
        # where its Power Reserve Tests went on listening.
        stations[0]["device"] = device or ""
    if _interactive():
        current = (config.stations_of(old) or [config.DEFAULT_STATION])[0]
        name = _ask(f"Name of this stand, for Power Reserve Tests [{current['name']}]: ") or current["name"]
        position = _ask(f"Which way does it hold the watch: {', '.join(config.POSITIONS)} "
                        f"[{current.get('position', old.position)}]: ").upper()
        position = position if position in config.POSITIONS else current.get("position", old.position)
        # The first station is where Read from Bench listens, so it follows the
        # bench's microphone; any others (`bench-bridge stations add`) are kept.
        stations = [{"key": current["key"], "name": " ".join(name.split())[:40], "device": device or "",
                     "position": position}] + [dict(s) for s in (old.stations or [])[1:]]

    runs_dir = old.runs_dir
    if args.runs_dir is not None:
        runs_dir = str(Path(args.runs_dir).expanduser().resolve()) if args.runs_dir else ""
        moved = config.runs_dir(dataclasses.replace(old, runs_dir=runs_dir)).resolve() != \
            config.runs_dir(old).resolve()
        if moved and any(runs.busy(run) for run in runs.active(old)):
            # 0.8.7: the next start would look for its tests in the new folder only.
            raise Stop(f"A Power Reserve Test is recording in {config.runs_dir(old)}. Let it end, or "
                       "abandon it in the shop, before the runs move to another folder.", EXIT_USAGE)
    settings = config.Settings(
        server=server, instance=instance, bench_name=str((hello.get("bench") or {}).get("name") or ""),
        shop=str(hello.get("shop") or ""), timegrapher=path.strip('"'), device=device or "",
        position=old.position, seconds=args.seconds or old.seconds, keep_days=old.keep_days,
        stations=stations, runs_dir=runs_dir,
        keep_run_days=old.keep_run_days).check()
    config.save_token(token)
    config.save_settings(settings)
    if args.token_file and not args.keep_token_file:
        try:
            Path(args.token_file).unlink()
        except OSError:
            say(f"Delete {args.token_file} yourself: it still holds the token.")
    log.info("setup: bench %r on %s", settings.bench_name, settings.instance)

    say()
    say(f"This computer is now the bench '{settings.bench_name}' of {settings.shop or 'the shop'}.")
    say(f"  Server       {settings.server} ({settings.instance or 'unnamed'})")
    say(f"  Timegrapher  {tg_version}")
    say(f"  Microphone   {settings.device or 'the default input'}")
    say(f"  Each check   {settings.seconds} seconds, {settings.position}")
    say(f"  Stations     {', '.join(s['name'] + ' (' + s['position'] + ')' for s in config.stations_of(settings))}")
    say(f"  Runs kept in {config.runs_dir(settings)}")
    say()
    if _interactive() and not args.no_clock:
        answer = _ask("Measure this microphone's clock now? It takes 20 minutes, with nothing "
                      "on the microphone. [y/N] ").lower()
        if answer in ("y", "yes"):
            # 0.9.3: under the bench's lock, as `clock` measures it. Without it the 20 minutes
            # recorded beside a running bridge's checks and tests on the same microphone.
            with _bench_lock("The bench bridge is running on this computer, so the microphone is "
                             "in use and its clock was not measured. Setup is done. Stop the "
                             "running bridge, then run: bench-bridge clock"):
                timegrapher.clock_measure(cmd, device=settings.device)
            say("The microphone's clock is measured and saved.")
            return EXIT_OK
    say("Before the first real reading, measure the microphone's clock once: bench-bridge clock")
    return EXIT_OK


def cmd_clock(args) -> int:
    settings = config.load_settings().check()
    cmd = timegrapher.command(settings.timegrapher)
    say(f"Measuring the microphone's clock for {args.minutes} minutes. Nothing need be on the "
        "microphone. This computer's own clock must be set from the internet.")
    with _bench_lock():
        timegrapher.clock_measure(cmd, device=settings.device, minutes=args.minutes)
    say("Done. Run it under the same Windows sign-in the bridge runs under: Timegrapher keeps "
        "the correction per user.")
    return EXIT_OK


def cmd_read(args) -> int:
    settings = config.load_settings().check()
    cmd = timegrapher.command(settings.timegrapher)
    client = backoffice.Client(settings.server, config.load_token())
    _check_copy(client, settings)
    try:
        found = client.watches(args.order)
    except backoffice.ServerError as exc:
        raise Stop(_explain(exc)) from None
    watch = _choose_watch(found, args.watch)
    order = found["order"]
    position = args.position or settings.position
    seconds = args.seconds or settings.seconds
    # The lift angle: typed here, else the one on the watch's record (0.4.0), else
    # none, and Timegrapher uses its default of 52 and says so.
    if args.lift is not None and not timegrapher.is_lift(args.lift):
        raise Stop(f"The lift angle must be from {config.MIN_LIFT} to {config.MAX_LIFT} degrees.",
                   EXIT_USAGE)
    recorded = watch.get("lift_deg")
    lift = args.lift if args.lift is not None else (recorded if timegrapher.is_lift(recorded) else None)
    key = "take-" + uuid.uuid4().hex
    label = f"{order['display_id']}_w{watch['number']}"
    log.info("read %s: %s, %s, %ss, lift %s", key, label, position, seconds, lift)

    say(f"{order['display_id']}, watch {watch['number']}: {_watch_words(watch)}.")
    say(f"Listening for {seconds} seconds ({_how(position, lift)}). Keep the bench quiet.")
    try:
        with _bench_lock():
            payload = _measure(
                settings, cmd, _take_folder(label, key), position=position, seconds=seconds,
                audio_file=args.file or "", real_time=bool(args.file and args.real_time),
                lift=lift, work_order_id=order["id"], watch_item_id=watch["id"],
                reading_key=key, measured_at=datetime.now(timezone.utc).isoformat())
    except reading.NoReading as exc:
        log.warning("read %s: no reading", key)
        raise Stop(f"Timegrapher gave no reading: {exc}") from None
    say(f"Reading: {reading.summary(payload)}")
    outbox.put(payload)
    code = _post(client, payload)
    _prune(settings)
    return code


def cmd_resend(args) -> int:
    """Post every reading the outbox still holds, and (0.9.4) send again the result of every
    Power Reserve Test whose result the server refused: kept on this computer since 0.9.3, with
    nothing that could send it once its cause was put right (an update of the bridge, or of the
    server). A refused result is only ever sent again by a person, here, never by `run`."""
    settings = config.load_settings().check()
    waiting = outbox.waiting()
    refused = [run for run in runs.load_all(settings) if run.result_refused]
    if not waiting and not refused:
        say("Nothing is waiting to be sent.")
        return EXIT_OK
    client = backoffice.Client(settings.server, config.load_token())
    _check_copy(client, settings)
    worst = EXIT_OK
    for key, payload in waiting:
        say(f"Sending the reading of {payload.get('measured_at', 'an earlier check')}...")
        worst = max(worst, _post(client, payload))
    for run in refused:
        worst = max(worst, _resend_result(client, run))
    return worst


def _resend_result(client: backoffice.Client, run) -> int:
    """Send again the result of a Power Reserve Test the server refused (0.9.4), read afresh
    from what the recorder printed, by this bridge's own rules. Taken (or already there: a send
    whose answer was lost), the run is a posted one from now (runs.resent). Refused again, or
    not sent at all, it stays kept as it was. Returns an exit code, as _post does."""
    label = run.label or run.id
    say(f"Sending the Power Reserve result of {label} again...")
    kept = f"It stays in {run.folder} until you delete it."
    try:
        result = runs.result(run)
    except runs.NotYet:
        say("Its result cannot be read just now: another program has the file. Try again in a moment.")
        return EXIT_KEPT
    except runs.NoResult as exc:
        log.warning("run %s: nothing to send again (%s)", run.id, exc)
        say(f"There is no result to send: {exc}. {kept}")
        return EXIT_FAILED
    try:
        answer = client.run_result(run.id, result)
    except backoffice.Unreachable as exc:
        say(f"{exc} {kept} Send it again later with: bench-bridge resend")
        return EXIT_KEPT
    except backoffice.ServerError as exc:
        if _temporary(exc):
            say(f"{_explain(exc)} {kept} Send it again later with: bench-bridge resend")
            return EXIT_KEPT
        log.warning("run %s: its result was refused again, status %s", run.id, exc.status)
        say(f"The server still did not accept it: {_explain(exc)} {kept}")
        return EXIT_FAILED
    noted = runs.resent(run)
    log.info("run %s: result posted on resend, created=%s", run.id, answer.get("created"))
    say("Stored: the test is in the back office." if answer.get("created")
        else "Already stored (it was sent before): the test is in the back office.")
    if not noted:
        say("This computer could not note it just now, so `bench-bridge status` still lists it; "
            "send it again later and the server answers that it has it.")
    return EXIT_OK


# ─────────────────────────── run: Read from Bench ───────────────────────────

def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _poll_wait(answer: dict, current: float = POLL_S) -> float:
    """How long to wait before asking again: what the server says, inside bounds."""
    value = answer.get("poll_after_s") if isinstance(answer, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return current
    return min(MAX_POLL_S, max(MIN_POLL_S, float(value)))


def _fail(client: backoffice.Client, request_id: str, reason: str) -> None:
    """Tell the server a request could not be done. Best effort: if the server
    cannot be reached, it gives the request up by itself."""
    try:
        client.fail(request_id, reason)
        log.info("request %s: failed, %s", request_id, reason)
    except (backoffice.Unreachable, backoffice.ServerError) as exc:
        log.warning("request %s: could not report %s (%s)", request_id, reason,
                    getattr(exc, "status", "unreachable"))


def _temporary(exc: backoffice.ServerError) -> bool:
    """Whether a refusal says nothing for good (0.8.7): a refused token, a rate limit, a
    server in trouble, a redirect, or a 404 that is not the server's own refusal (the
    bench switch off, and since 0.9.3 a host's own page: _not_the_servers_refusal).
    Before 0.8.7, a Power Reserve result refused with 404 while the switch was off was
    kept failed here, and its failure was then counted as told. Since 0.9.3 _post holds a
    reading by this same rule: before, it set one aside for good on a redirect."""
    return (exc.status in (401, 403, 429) or exc.status >= 500 or 300 <= exc.status < 400
            or _not_the_servers_refusal(exc))


def _fail_run(client: backoffice.Client, run_id: str, reason: str) -> bool:
    """Tell the server a Power Reserve Test failed, and say whether it was told (0.8.5).
    Unlike a timing check, which the server gives up by itself when its bench goes quiet,
    a run it is not told of stays running there for up to 92 hours, and the bench takes no
    other job meanwhile: before 0.8.5 it was told once, and never again if that call
    failed. Told means answered: a refusal other than 401, 429 or a server error is an
    answer too, since sending it again would change nothing. One that was not told is
    held and sent again on every round (_supervise) until it is: in memory and, since
    0.8.6, in a small file in the data folder too (_keep_held), so a bridge stopped or a
    computer restarted before the server answered still tells it. A run whose start
    failed has no state file of its own, and its failure was lost that way."""
    try:
        client.fail(run_id, reason)
        told = True
    except backoffice.Unreachable:
        told = False
    except backoffice.ServerError as exc:
        told = not _temporary(exc)
    if told:
        if _unsent_fails.pop(run_id, None) is not None:
            _keep_held()
        _fail_said.discard(run_id)
        log.info("request %s: failed, %s", run_id, reason)
        return True
    if _unsent_fails.get(run_id) != reason:
        _unsent_fails[run_id] = reason
        _keep_held()
    if run_id not in _fail_said:
        _fail_said.add(run_id)
        log.warning("run %s: could not report %s yet; it is tried again", run_id, reason)
    return False


_held_state = {}       # 0.8.6: "loaded" once the file was read (or found absent); "unkept" while it could not be written


def _held_path() -> Path:
    return config.data_dir() / HELD_FAILS_FILE


def _keep_held() -> bool:
    """Write the failures the server was not told of yet to the data folder, or remove the
    file when there are none (0.8.6). Never raises: a file that cannot be written at this
    instant is written on a later round, and memory still holds them. Nothing is written
    before the file of the bridge before this one was read, so none of its are lost."""
    if not _held_state.get("loaded"):
        _held_state["unkept"] = True
        return False
    path = _held_path()
    try:
        if _unsent_fails:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(_unsent_fails, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        if not _held_state.get("unkept"):
            log.warning("run: the failures not told yet could not be written (%s); tried again",
                        type(exc).__name__)
        _held_state["unkept"] = True
        return False
    _held_state["unkept"] = False
    return True


def _load_held() -> None:
    """The failures a bridge before this one held and had not told yet (0.8.6), back into
    memory, to be sent on the next round. A file that cannot be read at this instant is
    read again on a later round (and nothing is written over it meanwhile); one that does
    not say what is expected is taken for none."""
    try:
        raw = json.loads(_held_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except OSError as exc:
        log.warning("run: the failures not told yet could not be read (%s); tried again",
                    type(exc).__name__)
        return
    except ValueError:
        raw = {}
    for rid, reason in (raw.items() if isinstance(raw, dict) else ()):
        if (isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid) and isinstance(reason, str)
                and re.fullmatch(r"[a-z_]{1,40}", reason)):
            _unsent_fails.setdefault(rid, reason)
    _held_state["loaded"] = True
    if _held_state.get("unkept"):
        _keep_held()


_handed = {}          # 0.8.7: run id -> when a claim's answer handed it to this computer
_handed_state = {}    # "loaded" once handed.json was read (or seeded); "unkept" while it cannot be written
_checked_failed = set()   # the runs this computer's own check failed (0.8.7, for the log)
_check_said = set()   # the runs the log has said were left for a person


def _handed_path() -> Path:
    return config.home() / HANDED_FILE


def _keep_handed() -> bool:
    """Write the tests handed to this computer to the settings folder (0.8.7), the ones of
    the last 30 days. Never raises, and never before the file was read."""
    if not _handed_state.get("loaded"):
        _handed_state["unkept"] = True
        return False
    cut = time.time() - HANDED_KEEP_S
    for rid in [rid for rid, at in _handed.items() if at < cut]:
        del _handed[rid]
    path = _handed_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(_handed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        if not _handed_state.get("unkept"):
            log.warning("run: the tests handed to this computer could not be written (%s); tried again",
                        type(exc).__name__)
        _handed_state["unkept"] = True
        return False
    _handed_state["unkept"] = False
    return True


def _load_handed(settings: config.Settings) -> None:
    """The tests handed to this computer before (0.8.7). The first time there is no such
    file, it is made from the state files there are (the tests a bridge before 0.8.7 was
    handed). A file that cannot be read at this instant is read again later, and the
    question waits for it; a damaged one is made again the same way."""
    try:
        raw = json.loads(_handed_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = None
    except OSError as exc:
        log.warning("run: the tests handed to this computer could not be read (%s); tried again",
                    type(exc).__name__)
        return
    except ValueError:
        log.warning("run: the file of the tests handed to this computer is damaged; made again "
                    "from the state files")
        raw = None
    if isinstance(raw, dict):
        for rid, at in raw.items():
            if isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid) and isinstance(at, (int, float)):
                _handed.setdefault(rid, float(at))
    else:
        for run in runs.load_all(settings):
            _handed.setdefault(run.id, time.time())
    _handed_state["loaded"] = True
    if raw is None or _handed_state.get("unkept"):
        _keep_handed()


def _note_handed(request: dict) -> None:
    """A claim's answer handed this computer a Power Reserve Test: remember it before
    anything is started (0.8.7), so this computer's own check never fails it."""
    rid = request.get("id")
    if request.get("kind") == "power_reserve" and isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid):
        _handed[rid] = time.time()
        _keep_handed()


def _reconcile(client: backoffice.Client, settings: config.Settings) -> bool:
    """Fail every Power Reserve Test the server has open on this bench that this computer
    has no record of (0.8.6), and say whether
    the server answered. Such a test was handed over in a claim whose answer was cut short
    on the way, or to a bridge stopped before it kept the test's state: nothing ran it, and
    the server kept it running for up to 92 hours while a bench that takes one job at a
    time took no other. Asked after a start and after every time the server could not be
    reached (_serve), once the round's own claim is done, so a test that claim handed
    over is already this computer's. A server from before this lists none: nothing is
    failed. Nor is anything while one of this computer's state files cannot be read
    (runs.load_all_known): the question is asked again later.

    Since 0.8.7 it never fails a test handed to this computer (_handed, kept in the
    settings folder from the moment a claim's answer is read): one with no state file is
    said in the log and left for a person, since a runs folder moved or changed (setup
    --runs-dir, another data folder) would otherwise turn every running test into one
    with no record. It waits until the failures not told yet and the handed tests are
    read, and the server lists only the tests this install took (its install id)."""
    if not _held_state.get("loaded"):
        return False                     # a held failure would be sent as no_record
    if not _handed_state.get("loaded"):
        _load_handed(settings)
        if not _handed_state.get("loaded"):
            return False
    rows = runs.load_all_known(settings)
    if rows is None:
        # A state file that cannot be read right now: asked again later, never answered
        # from part of them (a running test would be taken for a lost one).
        if not _held_state.get("partial_said"):
            _held_state["partial_said"] = True
            log.warning("run: a run's state file could not be read; the server's open tests "
                        "are checked later")
        return False
    try:
        hello = client.hello()
    except (backoffice.Unreachable, backoffice.ServerError):
        return False
    listed = hello.get("open_runs") if isinstance(hello, dict) else None
    if not isinstance(listed, list):
        return True
    # Any state file counts, an ended run's too: one ended here and open there (the server
    # restored to before its result, say) is left for a person, never failed from here.
    _held_state.pop("partial_said", None)
    known = {run.id for run in rows} | set(_unsent_fails)
    root = config.runs_dir(settings)
    for rid in listed:
        if not isinstance(rid, str) or not _REQUEST_ID_RE.fullmatch(rid) or rid in known:
            continue
        if rid in _handed:
            if rid not in _check_said:
                _check_said.add(rid)
                log.warning("run %s: handed to this computer, and no state file for it in %s "
                            "(%d read): left for a person", rid, root, len(rows))
                say(f"{_stamp()} The shop's server has a Power Reserve Test open on this bench "
                    f"({rid[:8]}) that was handed to this computer, and there is no state file for it "
                    f"in {root}. Nothing is done about it here: if it is not recording, abandon it "
                    "in the back office.")
            continue
        log.warning("run %s: open on the server, never handed to this computer, and no state file "
                    "for it in %s (%d read): failed as no_record", rid, root, len(rows))
        say(f"{_stamp()} The shop's server has a Power Reserve Test open on this bench ({rid[:8]}) "
            f"that this computer was never handed, with no state file for it in {root}. It is marked "
            "failed so the stand is free: start it again in the back office if it should run.")
        _checked_failed.add(rid)
        _fail_run(client, rid, "no_record")
    return True


def _checked_request(request: dict):
    """A request as the bridge will use it, or None when it is not one. The
    server sends a position, a number of seconds and a lift angle (or none); each
    is checked here against the bridge's own list and bounds before anything is
    run, and nothing else in a request ever reaches a command line."""
    position, seconds = request.get("position"), request.get("seconds")
    lift = request.get("lift_deg")
    if lift is not None and not timegrapher.is_lift(lift):
        return None
    ids = [request.get(name) for name in ("id", "work_order_id", "watch_item_id")]
    if position not in config.POSITIONS:
        return None
    if isinstance(seconds, bool) or not isinstance(seconds, int) \
            or not config.MIN_SECONDS <= seconds <= config.MAX_SECONDS:
        return None
    if not all(isinstance(v, str) and _REQUEST_ID_RE.fullmatch(v) for v in ids):
        return None
    key = request.get("reading_key")
    if not isinstance(key, str) or not _REQUEST_KEY_RE.fullmatch(key):
        return None
    order = request.get("order") if isinstance(request.get("order"), dict) else {}
    watch = request.get("watch") if isinstance(request.get("watch"), dict) else {}
    return {"id": ids[0], "work_order_id": ids[1], "watch_item_id": ids[2], "reading_key": key,
            "position": position, "seconds": seconds, "lift": lift,
            "display_id": str(order.get("display_id") or "the work order"),
            "number": watch.get("number") if isinstance(watch.get("number"), int) else None,
            "words": _watch_words(watch)}


def _do_request(client: backoffice.Client, settings: config.Settings, cmd: list, request: dict,
                *, audio_file: str = "", real_time: bool = False, send_live: bool = False) -> None:
    """Take the reading one request asks for and post it under the request's key.
    While Timegrapher listens, the server is told about once a second that the
    bench is still there, and a check staff cancelled is stopped. With send_live
    (the server said it takes the live view) each of those calls carries what
    Timegrapher's live file holds at that moment: the paper strip's beats and
    the running figures."""
    asked = _checked_request(request)
    if asked is None:
        rid = request.get("id")
        log.warning("request refused: not a request this bridge can do")
        say(f"{_stamp()} A request arrived that this bridge cannot do. Nothing was measured.")
        if isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid):
            _fail(client, rid, "bad_request")
        return
    rid, key = asked["id"], asked["reading_key"]
    which = f", watch {asked['number']}" if asked["number"] else ""
    say(f"{_stamp()} {asked['display_id']}{which}: {asked['words']}. Listening for "
        f"{asked['seconds']} seconds ({_how(asked['position'], asked['lift'])}). Keep the bench quiet.")
    log.info("request %s: %s%s, %s, %ss, lift %s", rid, asked["display_id"], which, asked["position"],
             asked["seconds"], asked["lift"])
    label = f"{asked['display_id']}_w{asked['number'] or 0}"
    folder = _take_folder(label, key)
    live_file = folder / "live.json" if send_live else None
    sent = {"live": None, "refused": False}

    def still_listening() -> bool:
        # The live view rides the same call. It is a view: a file that is not there
        # yet, or a server that will not take it, never stops the take.
        view = live.read(live_file) if live_file is not None and not sent["refused"] else None
        if view is not None and view == sent["live"]:
            view = None          # nothing new since the last call
        try:
            answer = client.progress(rid, view)
        except (backoffice.Unreachable, backoffice.ServerError):
            return True          # keep listening: the reading is kept whatever happens
        if view is not None:
            sent["live"] = view
            if answer.get("live") is False:
                sent["refused"] = True
                log.warning("request %s: the server did not take the live view", rid)
        return answer.get("status") != "cancelled"

    try:
        payload = _measure(
            settings, cmd, folder, position=asked["position"], seconds=asked["seconds"],
            audio_file=audio_file, real_time=real_time, live_file=live_file,
            watch=still_listening, lift=asked["lift"],
            work_order_id=asked["work_order_id"], watch_item_id=asked["watch_item_id"],
            reading_key=key, measured_at=datetime.now(timezone.utc).isoformat())
    except timegrapher.Stopped:
        shutil.rmtree(folder, ignore_errors=True)
        log.info("request %s: cancelled", rid)
        say("         Cancelled from the shop's server. Nothing was read.")
        return
    except reading.NoReading as exc:
        log.warning("request %s: no reading", rid)
        say(f"         Timegrapher gave no reading: {exc}")
        _fail(client, rid, "no_reading")
        return
    except timegrapher.TimegrapherError as exc:
        log.warning("request %s: %s", rid, exc.code)
        say(f"         {exc}")
        _fail(client, rid, exc.code)
        return
    except KeyboardInterrupt:
        _fail(client, rid, "bridge_stopped")
        raise
    say(f"         Reading: {reading.summary(payload)}")
    kept = "The reading is kept and will be sent when the server answers again."
    try:
        outbox.put(payload)
    except OSError as exc:
        # 0.9.3: an outbox that cannot be written this instant (another program has the
        # file, a full disk) ended `run`. The reading is posted all the same: only a post
        # that does not reach the server now loses it, and the take's folder still holds
        # Timegrapher's report.
        log.warning("request %s: the reading could not be written to the outbox (%s)", rid,
                    type(exc).__name__)
        kept = ("It could not be written to the outbox, so it is not sent again by itself. "
                f"Timegrapher's report of the take is in {folder}.")
    code = _post(client, payload, kept=kept)
    if code == EXIT_FAILED:
        _fail(client, rid, "reading_refused")


def _send_waiting(client: backoffice.Client) -> None:
    """Post whatever the outbox still holds (readings taken while the server was
    out of reach). Quiet when there is nothing."""
    for _key, payload in outbox.waiting():
        say(f"{_stamp()} Sending the reading of {payload.get('measured_at', 'an earlier check')}...")
        if _post(client, payload,
                 kept="It is still kept and will be tried again.") == EXIT_KEPT:
            return          # the server is still out of reach: try again later


# ─────────────────────────── run: Power Reserve Tests (0.5.0) ───────────────────────────

_STATION_KEY_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,23}\Z")


def _checked_run(request: dict):
    """A Power Reserve request as the bridge will use it, or None when it is not
    one: ids, the key to post the result under, a position from the bridge's own
    list, a station key and a lift angle (or none), each checked here before
    anything is run. The microphone is the one this computer's station names."""
    ids = [request.get(name) for name in ("id", "work_order_id", "watch_item_id")]
    if not all(isinstance(v, str) and _REQUEST_ID_RE.fullmatch(v) for v in ids):
        return None
    key, station = request.get("reading_key"), request.get("station")
    if not isinstance(key, str) or not _REQUEST_KEY_RE.fullmatch(key):
        return None
    if request.get("position") not in config.POSITIONS:
        return None
    if not isinstance(station, str) or not _STATION_KEY_RE.fullmatch(station):
        return None
    lift = request.get("lift_deg")
    if lift is not None and not timegrapher.is_lift(lift):
        return None
    order = request.get("order") if isinstance(request.get("order"), dict) else {}
    watch = request.get("watch") if isinstance(request.get("watch"), dict) else {}
    number = watch.get("number") if isinstance(watch.get("number"), int) else None
    display_id = str(order.get("display_id") or "the work order")
    return {"id": ids[0], "reading_key": key, "position": request["position"], "station": station,
            "lift": lift, "display_id": display_id, "number": number, "words": _watch_words(watch),
            "label": f"{display_id}_w{number or 0}"}


def _start_run(client: backoffice.Client, settings: config.Settings, cmd: list, request: dict,
               *, audio_file: str = "") -> None:
    """Start a Power Reserve Test and return at once: since 0.9.0 its first read,
    which finds the beat rate its recorder then holds. The run is watched on every
    round of `run` (_supervise), which starts the recorder once the first read
    ends, so the bench keeps answering while the watch runs down."""
    asked = _checked_run(request)
    if asked is None:
        rid = request.get("id")
        log.warning("run request refused: not one this bridge can do")
        say(f"{_stamp()} A Power Reserve Test arrived that this bridge cannot do. Nothing was started.")
        if isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid):
            _fail_run(client, rid, "bad_request")
        return
    which = f", watch {asked['number']}" if asked["number"] else ""
    try:
        run = runs.start(settings, cmd, asked, audio_file=audio_file)
    except runs.RunError as exc:
        log.warning("run %s: not started, %s", asked["id"], exc.code)
        say(f"{_stamp()} {asked['display_id']}{which}: the Power Reserve Test could not start. {exc}")
        _fail_run(client, asked["id"], exc.code)
        return
    except (timegrapher.TimegrapherError, OSError) as exc:
        log.warning("run %s: the recorder could not start", asked["id"])
        say(f"{_stamp()} The recorder could not be started ({exc}).")
        _fail_run(client, asked["id"], "timegrapher_missing")
        return
    station = runs.station_for(settings, run.station) or {}
    log.info("run %s: started, %s%s, station %s, %s, lift %s", run.id, asked["display_id"], which,
             run.station, run.position, run.lift)
    say(f"{_stamp()} {asked['display_id']}{which}: {asked['words']}. Power Reserve Test started on "
        f"{station.get('name', run.station)} ({_how(run.position, run.lift)}): {runs.FIRST_READ_S} "
        "seconds to find the watch's beat rate, then it records at that rate until the watch stops, "
        "up to 80 hours. Leave the watch on the stand and keep the bench quiet.")
    runs.awake(True)


def _begin_recording(client: backoffice.Client, settings: config.Settings, cmd, run) -> bool:
    """A run whose first read has ended (0.9.0): start its recorder at the rate the read
    found, or, when the read found none, tell the server the test failed. Returns
    whether a recorder now runs. A failure decided once and not told yet is only told
    again on later rounds (_unsent_fails, kept across a restart): never decided twice,
    so a recorder ended because its state could not be written is never started again."""
    reason = _unsent_fails.get(run.id)
    if reason is None:
        if cmd is None:
            return False                 # nothing to start it with (never in `run`)
        try:
            rate = runs.begin_recording(settings, cmd, run)
        except runs.NotYet:
            return False                 # its document cannot be read this instant: next round
        except runs.RunError as exc:
            reason = exc.code
            log.warning("run %s: no recording after the first read, %s", run.id, exc.code)
            advice = {"no_rate": " Check that the watch is wound and on the stand, and start the "
                                 "test again.",
                      # 0.9.7: the station's microphone is not there (runs.begin_recording).
                      "microphone_missing": " Check that it is plugged in, in the USB port it "
                                            "was set up on, and start the test again. In another "
                                            "port it can count as a new microphone: set the stand "
                                            "on it again (`bench-bridge stations set`)."}.get(exc.code, "")
            say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: {exc} Nothing is recording.{advice}")
        except (timegrapher.TimegrapherError, OSError) as exc:
            reason = "timegrapher_missing"
            log.warning("run %s: the recorder could not start after the first read", run.id)
            say(f"{_stamp()} The recorder could not be started ({exc}).")
        else:
            log.info("run %s: the first read found %s bph; recording at that rate", run.id, rate)
            say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: {rate:,} bph found in the first "
                f"{runs.FIRST_READ_S} seconds. Recording at that rate until the watch stops.")
            return True
    if _fail_run(client, run.id, reason):
        runs.finish(run, "failed")
    return False


def _end_run(run, state: str, words: str) -> None:
    runs.end(run)
    runs.finish(run, state)
    log.info("run %s: %s", run.id, state)
    say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: {words}")


_summary_sent = {}      # run id -> when its last summary was due, by this process
_refused_said = {}      # run id -> the status the log last said a summary was refused with
_unsent_fails = {}      # run id -> a failure the server has not been told of yet (0.8.5)
_fail_said = set()      # the runs the log has said so of
TURN_SLACK_S = 2.5      # about one turn of the loop: a claim and the server's two second wait


def _next_due(due: float, now: float, every: float) -> float:
    """When a run's next summary is due, once the one due at `due` has gone at `now`:
    `every` after it was DUE, not after it went (0.8.4). The round that sends it turns
    about every two seconds (a claim and the server's two second wait), so a summary
    goes up to that much after it is due; counted from when it went, the server's 15
    seconds came out as 16 or 17 (and its 30 as 31 or 32), and the page, asking just
    after each report is due, often asked too early. Kept to its schedule, the pace is
    the server's on average. A summary far behind its schedule (the server away, the
    bridge just started, a new job that called for one at once) starts it again from
    now, so nothing is sent in a burst to catch up. One sent later than a turn of the loop
    (a slow answer before it) is followed by the next no sooner than `every` less that
    turn (0.8.5): kept strictly to the schedule, a summary sent 12 s late was followed
    3.6 s later by the next."""
    if 0 <= now - due < every:
        return max(due + every, now + every - TURN_SLACK_S)
    return now + every


def _waits(due: float, now: float, every: float) -> bool:
    """Whether a run's summary, due at `due`, is still to wait at `now` (0.9.3). A summary is
    never due more than `every` after the one before went (_next_due), so one due further
    off than that was scheduled before this computer's clock stepped back (a correction
    from the internet, a person setting it): it goes now, and the schedule starts again
    from here. Waited for, it held every summary, and with them the shop's Stop and
    Abandon, which come in their answers, for as long as the step."""
    return now < due <= now + every


def _supervise(client: backoffice.Client, settings: config.Settings, *, every: float,
               force: bool = False, takes: dict | None = None, cmd: list | None = None,
               start_recorders: bool = True) -> bool:
    """Watch every Power Reserve Test this computer is running, once: send the
    summary of each one recording (every `every` seconds, or now with force),
    end a recorder the shop abandoned and (0.7.0) stop one the shop stopped by
    hand, keeping its hours; post the result of each one that has ended, or say
    it ended with none. A server that cannot be reached changes nothing: the
    recorder carries on, and the result is posted when it answers. `takes` is
    what the server takes: with its own_trend (0.8.1: the server said it draws
    it) a summary carries the run's own trend; else Timegrapher's list, as an
    older back office expects. The server's word is followed from every
    summary's answer too (0.8.2: `run_trend`), so a bench updated BEFORE its back
    office starts sending the trend with no restart: before that only the hello
    at start was read. A summary is built before its answer is read, so the trend
    goes with the SECOND summary after the release, a minute at most. The word is
    followed down as well as up (0.8.3): an answer that does not say `run_trend`
    is a back office that does not draw the trend, as after a rollback, and it is
    sent Timegrapher's list again (0.8.2 changed its mind only on a plain false,
    which no back office answers).

    A file of a run that cannot be read or replaced at this instant is that
    round's trouble and never the bridge's (0.8.3: runs.keep, runs.NotYet).

    Since 0.9.0 a run starts with its first read: while it listens, it is watched as
    a recorder is (its summary at the pace, Abandon), and once it has ended the
    run's recorder is started at the rate it found (`cmd` is Timegrapher's command
    line), or the test is failed as no_rate (_begin_recording).

    Since 0.9.4 `run` watches the tests on this computer whatever became of its stations
    report (_rounds). With start_recorders off (two stations on one microphone now), no
    recorder is started after a first read: one on the default input could record another
    stand's watch. Everything else goes on, and a failure decided before is still told.
    Returns whether any recorder still runs (the computer is then kept awake)."""
    takes = takes if takes is not None else {}
    recording = False
    if not _held_state.get("loaded"):
        _load_held()
    elif _held_state.get("unkept"):
        _keep_held()
    active = runs.active(settings)
    mine = {run.id for run in active}
    # 0.9.1: the tests recording now are the ones runs.Sampler reads between rounds.
    runs.sample_these([run for run in active if not run.first_reading and runs.running(run)])
    for rid, reason in list(_unsent_fails.items()):
        # A failure the server was not told of yet (0.8.5). One of a run with a state file
        # is told from that run's own branch below: told from here as well, it went twice
        # a round, a log line each time (0.8.6).
        if rid not in mine:
            _fail_run(client, rid, reason)
    for run in active:
        if runs.retry_ending(run):
            continue                            # its ending is known; only keeping it is left (0.8.5)
        if runs.running(run):
            recording = True
            # The pace is the state file's, and this process's own memory of it: a state
            # that could not be kept must not turn every round into a summary. Since 0.8.4
            # what is kept is when the NEXT summary is due (_next_due); a run kept by 0.8.3 or
            # older holds when its last one went, which is the same moment less `every`.
            due = max(run.sent_summary_at, _summary_sent.get(run.id, 0.0))
            if not force and _waits(due, time.time(), every):
                continue
            try:
                answer = client.run_summary(run.id, runs.summary(run, own_trend=takes.get("own_trend") is True),
                                            stoppable=runs.stoppable(run, cmd))
            except backoffice.Unreachable:
                continue
            except backoffice.ServerError as exc:
                # Refused (a rate limit's 429, a server in trouble): the summary goes again at
                # its next due time (0.8.5). Sent again on every round instead, as before, a
                # refused summary kept a full rate window full, and nothing was logged.
                run.sent_summary_at = _summary_sent[run.id] = (
                    time.time() + every if force else _next_due(due, time.time(), every))
                runs.keep(run)
                if _refused_said.get(run.id) != exc.status:
                    _refused_said[run.id] = exc.status
                    log.warning("run %s: the server refused a summary (status %s); the next goes "
                                "at the usual pace", run.id, exc.status)
                continue
            if _refused_said.pop(run.id, None) is not None:
                log.info("run %s: the server takes its summaries again", run.id)
            draws = answer.get("run_trend") is True
            if draws != (takes.get("own_trend") is True):
                log.info("run: the server %s a run's own trend", "now draws" if draws else "does not draw")
            takes["own_trend"] = draws
            run.sent_summary_at = _summary_sent[run.id] = (
                time.time() + every if force else _next_due(due, time.time(), every))
            runs.keep(run)           # not kept: kept on a later round, the pace held from memory
            status = answer.get("status")
            if status not in ("running", "checking"):
                why = "abandoned" if status == "abandoned" else "failed"
                if run.id in _checked_failed:
                    log.warning("run %s: its recorder is ended by a failure that began with this "
                                "computer's own check (no state file for it then)", run.id)
                _end_run(run, why, "ended from the shop's server. The sound stays on this computer.")
                recording = any(runs.running(r) for r in runs.active(settings))
            elif answer.get("stop") is True and run.stop_file and not run.stop_asked_at:
                # 0.9.8: not before the recorder records (runs.recording_begun). Timegrapher
                # refuses a stop file that is already there when it starts, so one made in the
                # moment after the recorder was started (a stop asked while the first read
                # listened, on a busy computer) ended the test with no recording and no result.
                # The server asks again with the next summary.
                if not runs.recording_begun(run):
                    continue
                if runs.stop(run):
                    log.info("run %s: stopping by hand, as asked in the shop", run.id)
                    say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: stopping, as asked in the "
                        "shop. Timegrapher ends the recording and reads the hours so far; the result "
                        "follows.")
                else:
                    log.warning("run %s: the stop file could not be made", run.id)
            continue
        if run.first_reading:
            # Its first read has ended (0.9.0): the recorder starts at the rate it found,
            # and its summaries keep the pace the first read's kept. Not while two stations
            # share a microphone (0.9.4: start_recorders), unless only a failure decided
            # before is left to tell.
            if not start_recorders and run.id not in _unsent_fails:
                continue
            if _begin_recording(client, settings, cmd, run):
                recording = True
            continue
        try:
            result = runs.result(run)
        except runs.NotYet:
            continue                     # its file cannot be read this instant: next round
        except runs.NoResult as exc:
            if run.id not in _fail_said:
                log.warning("run %s: no result (%s)", run.id, exc)
            if not _fail_run(client, run.id, "recorder_ended"):
                continue                     # told on a later round; until then it is not finished here
            runs.finish(run, "failed")
            say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: the recorder ended without a result.")
            continue
        try:
            answer = client.run_result(run.id, result)
        except backoffice.Unreachable:
            continue                     # kept: posted when the server answers again
        except backoffice.ServerError as exc:
            if exc.status == 409 and "abandoned" in exc.words():
                _end_run(run, "abandoned", "was abandoned in the shop; its result was not kept.")
            elif _temporary(exc):
                continue                 # try again on a later round
            else:
                # Refused for good (its content): nothing more will come from this computer,
                # so the server is told the test failed (0.8.6). Before, it kept the test
                # running for up to 92 hours while the bench took no other job. Since 0.9.1
                # it is told why, so the card says the result was not accepted and where the
                # recording still is (before, "failed": "The check failed on the bench computer.").
                # Since 0.9.3 its folders are kept until a person deletes them (runs.prune), and
                # since 0.9.4 `bench-bridge resend` sends the result again once the cause is put
                # right.
                log.warning("run %s: result refused, status %s; its folders are %s and %s",
                            run.id, exc.status, run.folder, run.bridge_dir)
                _fail_run(client, run.id, "result_refused")
                runs.finish(run, "failed", result_refused=True)
                say(f"{_stamp()} The server did not accept the Power Reserve result: {_explain(exc)} "
                    f"The recording and Timegrapher's result stay in {run.folder} until you delete "
                    "it; bench-bridge status lists it. Once the cause is put right, send the result "
                    "again with: bench-bridge resend")
            continue
        runs.finish(run, "posted")
        log.info("run %s: result posted, created=%s", run.id, answer.get("created"))
        ran = number_text(result.get("run_s"))
        say(f"{_stamp()} {run.label or 'A Power Reserve Test'}: finished ({ending_words(result.get('ending'))}, "
            f"ran {ran}). The result is in the back office.")
    runs.awake(recording)
    return recording


def number_text(seconds) -> str:
    """148320 -> "41 h 12 min", for the console."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds < 0:
        return "an unknown time"
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


# How a test ended, for the console (0.9.1): Timegrapher's code stays in the log and the result.
ENDING_WORDS = {
    "stopped": "the watch stopped",
    "by_hand": "stopped by hand while the watch still ran",
    "limit": "reached the 80 hour limit while the watch still ran",
    "stop_not_confirmed": "ended early while the watch still ran; its run time is at least that",
    "recording_failed": "the recording failed while the watch still ran; its run time is at least that",
    "input_failed": "the sound input failed while the watch still ran; its run time is at least that",
}


def ending_words(ending) -> str:
    """A test's ending for the console: Timegrapher's code said plainly, or the code itself
    for one this bridge has no words for."""
    if isinstance(ending, str) and ending in ENDING_WORDS:
        return ENDING_WORDS[ending]
    return f"ended: {ending}" if isinstance(ending, str) and ending else "ended"


def _summary_every(hello: dict) -> float:
    value = hello.get("summary_every_s") if isinstance(hello, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return runs.SUMMARY_EVERY_S
    return min(300.0, max(10.0, float(value)))


def _serve(client: backoffice.Client, settings: config.Settings, cmd: list, *, wait: float,
           polls=None, audio_file: str = "", real_time: bool = False,
           send_live: bool = False, takes_runs: bool = False,
           summary_every: float = runs.SUMMARY_EVERY_S, own_trend: bool = False,
           sample_every: float | None = None, supervise: bool | None = None,
           stations_later: bool = False, hold_starts: bool = False) -> int:
    """Ask for work until stopped (_rounds). With supervise (by default, takes_runs) and
    sample_every (0.9.1; `run` gives runs.SAMPLE_EVERY_S) a thread of its own reads each
    recording test's live file that often for the test's own trend (runs.Sampler), for as
    long as this runs, so a round held up never costs the trend its readings."""
    supervise = takes_runs if supervise is None else supervise
    sampler = runs.Sampler(sample_every).start() if supervise and sample_every else None
    try:
        return _rounds(client, settings, cmd, wait=wait, polls=polls, audio_file=audio_file,
                       real_time=real_time, send_live=send_live, takes_runs=takes_runs,
                       summary_every=summary_every, own_trend=own_trend, supervise=supervise,
                       stations_later=stations_later, hold_starts=hold_starts)
    finally:
        if sampler is not None:
            sampler.stop()


def _rounds(client: backoffice.Client, settings: config.Settings, cmd: list, *, wait: float,
            polls=None, audio_file: str = "", real_time: bool = False,
            send_live: bool = False, takes_runs: bool = False,
            summary_every: float = runs.SUMMARY_EVERY_S, own_trend: bool = False,
            supervise: bool | None = None, stations_later: bool = False,
            hold_starts: bool = False) -> int:
    """Ask for work until stopped. `polls` bounds how often it asks (tests). With
    takes_runs (the server took this bench's stations) it says in each claim that it runs
    Power Reserve Tests, and starts a run without waiting for it. With supervise (by
    default, takes_runs; `run` gives the server's hello) it watches every run on this
    computer on each round, including those a stopped bridge left running.

    Since 0.9.4 the two are apart. Before, a stations report that failed once at the start
    (a server in trouble for a moment, two stands on one microphone, a station the server
    would not take) turned the tests off AND the watching of the ones already recording for
    the whole session: no summaries, no Stop or Abandon, no result posted, and the computer
    no longer kept awake, until a person started the bridge again. Now the tests here are
    watched whatever became of the report; with stations_later (the server could not take
    them now) they are sent again every STATIONS_RETRY_S on a round the server answers, and
    the tests come on once it takes them; with hold_starts (two stations on one microphone
    now) no recorder is started after a first read (_supervise)."""
    supervise = takes_runs if supervise is None else supervise
    takes = {"own_trend": own_trend}     # the server's word, kept up to date by _supervise
    asked, troubles, resend_at, refused_token = 0, 0, 0.0, 0
    # 0.8.6: what a bridge before this one held, and the question to the server of which
    # tests it has open on this bench, asked at the start and after every trouble.
    reconcile_due, reconcile_at = supervise, 0.0
    stations_at = time.monotonic() + STATIONS_RETRY_S if stations_later else None
    if supervise:
        _load_held()
        _load_handed(settings)
    while polls is None or asked < polls:
        asked += 1
        try:
            if time.monotonic() >= resend_at:
                resend_at = time.monotonic() + RESEND_EVERY_S
                _send_waiting(client)
            if supervise:
                _supervise(client, settings, every=summary_every, takes=takes, cmd=cmd,
                           start_recorders=not hold_starts)
            answer = client.claim(position=settings.position, seconds=settings.seconds,
                                  runs=takes_runs)
        except backoffice.Unreachable as exc:
            reconcile_due = supervise
            if troubles == 0:
                say(f"{_stamp()} {exc} Still trying.")
                log.warning("run: server unreachable")
            _pause(TROUBLE_WAIT_S[min(troubles, len(TROUBLE_WAIT_S) - 1)])
            troubles += 1
            continue
        except backoffice.ServerError as exc:
            reconcile_due = supervise
            still = " Still trying."
            if exc.status == 401:
                # A revoked token stays refused, and then waiting changes nothing. But a server
                # whose database is being restored refuses it for a moment too, and stopping at
                # once left every test this bench records unwatched (no Stop, no Abandon, no
                # result) until a person came. So since 0.9.3 it is asked again for about ten
                # minutes first; a token refused when `run` starts still stops at once.
                refused_token += 1
                if refused_token >= REFUSED_TOKEN_TRIES:
                    raise Stop(_explain(exc)) from None
                still = " Still trying for about ten minutes, in case the server is being restored."
            if troubles == 0:
                say(f"{_stamp()} {_explain(exc)}{still}")
                log.warning("run: server answered %s", exc.status)
            _pause(TROUBLE_WAIT_S[-1])
            troubles += 1
            continue
        refused_token = 0
        if troubles:
            say(f"{_stamp()} Connected again.")
            log.info("run: connected again")
            troubles = 0
        wait = _poll_wait(answer, wait)
        request = answer.get("request")
        if isinstance(request, dict):
            if supervise:
                # Learn first how every run this computer records stands: with one
                # job at a time a new one means the shop ended them; with several at
                # once (0.6.0, the shop's setting) they go on beside the new one.
                _supervise(client, settings, every=summary_every, force=True, takes=takes, cmd=cmd,
                           start_recorders=not hold_starts)
            if request.get("kind") == "power_reserve":
                _note_handed(request)
                _start_run(client, settings, cmd, request, audio_file=audio_file)
            else:
                _do_request(client, settings, cmd, request, audio_file=audio_file,
                            real_time=real_time, send_live=send_live)
            _prune(settings)
            if supervise:
                runs.prune(settings)
        if reconcile_due and time.monotonic() >= reconcile_at:
            reconcile_due = not _reconcile(client, settings)
            if reconcile_due:       # the hello did not answer: asked again, not every round
                reconcile_at = time.monotonic() + RECONCILE_RETRY_S
        if stations_at is not None and time.monotonic() >= stations_at:
            # 0.9.4: the stations the server could not take when `run` started, sent again on a
            # round it answered. Taken, the tests come on from the next claim; refused for good,
            # they stay off for this session; not taken now, they go again later.
            sent = _send_stations(client, settings, again=True)
            if sent == STATIONS_LATER:
                stations_at = time.monotonic() + STATIONS_RETRY_S
            else:
                stations_at = None
                takes_runs = sent == STATIONS_ON
        if isinstance(request, dict):
            continue             # ask again at once: the next request may be waiting
        _pause(wait)
    return EXIT_OK


def _connect(client: backoffice.Client, settings: config.Settings, *, tries=None) -> dict:
    """Check the copy and say hello, waiting while the server cannot be reached or
    is not answering properly. A bench computer that has just been switched on
    is often not online yet, and `run` is started at sign-in: giving up there
    would leave the bench offline until someone noticed. Since 0.9.3 that includes
    a host's own 404 page (_not_the_servers_refusal). A wrong copy, a refused token
    or an out-of-date bridge still stops at once. `tries` bounds the wait (tests)."""
    troubles = 0
    while True:
        try:
            _check_copy(client, settings)
            hello = _hello(client)
        except backoffice.Unreachable as exc:
            words, wait = str(exc), TROUBLE_WAIT_S[min(troubles, len(TROUBLE_WAIT_S) - 1)]
        except backoffice.ServerError as exc:
            if not (exc.status == 429 or exc.status >= 500 or _not_the_servers_refusal(exc)):
                raise Stop(_explain(exc)) from None
            words, wait = _explain(exc), TROUBLE_WAIT_S[-1]
        else:
            if troubles:
                say(f"{_stamp()} Connected.")
            return hello
        if troubles == 0:
            say(f"{_stamp()} {words} Still trying.")
            log.warning("run: waiting for the server")
        troubles += 1
        if tries is not None and troubles >= tries:
            raise Stop(words)
        _pause(wait)


def cmd_run(args) -> int:
    settings = config.load_settings().check()
    cmd = timegrapher.command(settings.timegrapher)
    client = backoffice.Client(settings.server, config.load_token(), install=config.install_id())
    with _bench_lock():
        hello = _connect(client, settings, tries=args.polls)
        if config.runs_dir(settings).is_dir():
            config.mark_runs_folder(config.runs_dir(settings))
        if not hello.get("requests"):
            raise Stop("The shop's server does not take Read from Bench requests yet. "
                       "A single reading still works: bench-bridge read ORDER")
        log.info("run: started, bench %r", settings.bench_name)
        say(f"bench-bridge {__version__}: '{settings.bench_name}' is ready for Read from Bench "
            f"({settings.seconds} seconds, {settings.position}).")
        # 0.9.4: the tests on this computer are watched whenever the server takes tests, whatever
        # became of the stations report; before, a report that failed once left them unwatched.
        supervise = hello.get("power_reserve") is True
        stations = _report_stations(client, settings, cmd) if supervise else STATIONS_OFF
        if supervise:
            left = runs.active(settings)
            if left:
                say(f"Watching {len(left)} Power Reserve Test(s) started before; their results are sent "
                    "when each one ends.")
            runs.prune(settings)
        say("Leave this window open. Close it, or press Ctrl+C, to stop.")
        try:
            return _serve(client, settings, cmd, wait=_poll_wait(hello), polls=args.polls,
                          audio_file=args.file or "", real_time=bool(args.file and args.real_time),
                          send_live=hello.get("live") is True, takes_runs=stations == STATIONS_ON,
                          summary_every=_summary_every(hello),
                          own_trend=hello.get("run_trend") is True,
                          sample_every=runs.SAMPLE_EVERY_S, supervise=supervise,
                          stations_later=stations == STATIONS_LATER,
                          hold_starts=stations == STATIONS_SHARED)
        finally:
            log.info("run: stopped")


def _report_stations(client: backoffice.Client, settings: config.Settings, cmd=None) -> str:
    """Tell the server this bench's stations when `run` starts, so staff can start a Power
    Reserve Test on one, and say how that went: STATIONS_ON, the tests are on; STATIONS_SHARED,
    two stations are on one microphone now (0.6.1, microphone_trouble), which are not reported
    at all; STATIONS_OFF, the server refused them for good, which leaves this bench to Read
    from Bench alone; or (0.9.4) STATIONS_LATER, the server could not take them now (no
    answer, a server in trouble, a rate limit), so they are sent again every STATIONS_RETRY_S
    and the tests come on once it does. Before 0.9.4 that one was off for the whole session
    too. Whichever it is, the tests this computer already runs are watched (_rounds)."""
    stations = config.stations_of(settings)
    trouble = microphone_trouble(cmd, stations) if cmd is not None else ""
    if trouble:
        log.warning("run: two stations on one microphone; stations not reported")
        say(f"Power Reserve Tests are off for now: {trouble} Tests already recording on this "
            "computer are still watched; one whose first read has ended starts recording once each "
            "stand has its own microphone and the bridge is started again.")
        return STATIONS_SHARED
    return _send_stations(client, settings)


def _send_stations(client: backoffice.Client, settings: config.Settings, *, again: bool = False) -> str:
    """Send the stations (each a key, a name and a position; the microphone stays on this
    computer) and say what became of it: STATIONS_ON, STATIONS_LATER or STATIONS_OFF, as for
    _report_stations. `again` (0.9.4): sent again on a later round, which says nothing more
    while the server still cannot take them, and says when they are on."""
    stations = config.stations_of(settings)
    try:
        client.stations(stations, runs_at_once=True)
    except (backoffice.Unreachable, backoffice.ServerError) as exc:
        words = _explain(exc) if isinstance(exc, backoffice.ServerError) else str(exc)
        if isinstance(exc, backoffice.Unreachable) or _temporary(exc):
            if not again:
                log.warning("run: stations not reported; sent again every %d s", int(STATIONS_RETRY_S))
                say(f"Power Reserve Tests are off for now: the stations could not be reported ({words}). "
                    f"They are sent again every {_every_words(STATIONS_RETRY_S)}, and tests already "
                    "recording on this computer are still watched.")
            return STATIONS_LATER
        log.warning("run: stations refused, status %s", exc.status)
        say(f"{_stamp() + ' ' if again else ''}Power Reserve Tests are off for now: the stations "
            f"could not be reported ({words}). Tests already recording on this computer are still "
            "watched.")
        return STATIONS_OFF
    names = ", ".join(f"{s['name']} ({s['position']})" for s in stations)
    if again:
        log.info("run: stations reported again; tests on")
    say(f"{_stamp() + ' ' if again else ''}Power Reserve Tests on: {names}. Runs are kept in "
        f"{config.runs_dir(settings)}.")
    if len(stations) > 1:
        say("More than one job at a time on this bench is the shop's setting, in the back "
            "office; until it is on, the bench takes one job at a time.")
    return STATIONS_ON


def _every_words(seconds: float) -> str:
    """60 -> "minute", 120 -> "2 minutes", 30 -> "30 seconds", for the console."""
    if seconds >= 60 and seconds % 60 == 0:
        minutes = int(seconds // 60)
        return "minute" if minutes == 1 else f"{minutes} minutes"
    return f"{seconds:g} seconds"


def _startup_dir() -> Path:
    override = os.environ.get("BENCH_BRIDGE_STARTUP_DIR")
    if override:
        return Path(override)
    if sys.platform != "win32":
        raise Stop("autostart is for Windows. Elsewhere, start `bench-bridge run` yourself.")
    roaming = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(roaming) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def cmd_autostart(args) -> int:
    """Start `bench-bridge run` when this Windows user signs in: one small file in
    the user's own Startup folder, which opens a minimized window. No service,
    nothing installed, no administrator rights."""
    target = _startup_dir() / STARTUP_FILE
    if args.state == "status":
        say(f"Starts at sign-in: {'yes' if target.is_file() else 'no'} ({target})")
        return EXIT_OK
    if args.state == "off":
        try:
            target.unlink()
            say("The bridge no longer starts at sign-in.")
        except FileNotFoundError:
            say("The bridge was not set to start at sign-in.")
        return EXIT_OK
    config.load_settings().check()               # set up first
    launcher = Path(__file__).resolve().parent.parent / "bench-bridge.cmd"
    if not launcher.is_file():
        raise Stop(f"{launcher} was not found, so there is nothing to start at sign-in.")
    if '"' in str(launcher) or "%" in str(launcher):
        raise Stop("The bridge's folder name holds a quote or a percent sign. Move it to a "
                   "plainer folder first.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "@echo off\r\n"
        "rem Starts the bench bridge at sign-in. Written by: bench-bridge autostart on\r\n"
        f'start "Bench bridge" /min "{launcher}" run\r\n', encoding="utf-8", newline="")
    log.info("autostart: on")
    say("The bridge will start in a minimized window each time this Windows user signs in.")
    say("Start it now with: bench-bridge run")
    return EXIT_OK


def cmd_selftest(args) -> int:
    settings = config.load_settings()
    cmd = timegrapher.command(args.timegrapher or settings.timegrapher or timegrapher.find())
    seconds = args.seconds or settings.seconds or config.DEFAULT_SECONDS
    key = "take-" + uuid.uuid4().hex
    folder = config.data_dir() / "selftest" / key[-12:]
    wav = folder / "synthetic.wav"
    say(f"Timegrapher: {timegrapher.version(cmd)}")
    say(f"Writing a synthetic recording of {seconds} seconds and reading it back. No microphone "
        "is used.")
    timegrapher.synth(cmd, wav, seconds=seconds)
    try:
        payload = _measure(settings, cmd, folder / "take", position="DU", seconds=seconds,
                           audio_file=str(wav), work_order_id="-", watch_item_id="-",
                           reading_key=key, measured_at=datetime.now(timezone.utc).isoformat())
    except reading.NoReading as exc:
        raise Stop(f"Timegrapher gave no reading: {exc}") from None
    finally:
        try:
            wav.unlink()
        except OSError:
            pass
    say(f"Reading: {reading.summary(payload)}")
    shutil.rmtree(folder, ignore_errors=True)
    say("The chain works on this computer. Nothing was sent to the server.")
    return EXIT_OK


def cmd_timegrapher(args) -> int:
    """Which Timegrapher this bench runs, or (0.7.1) another one: the full path to its
    timegrapher.exe, checked by running it before it is saved. Everything else stays as
    it is, the bench's token too, so moving to a newer Timegrapher needs no new token.
    A bridge that is running keeps the one it started with until it starts again."""
    settings = config.load_settings()
    if not settings.server:
        raise Stop("Not set up yet. Run: bench-bridge setup", EXIT_USAGE)
    if not args.path:
        say(f"Timegrapher  {settings.timegrapher or '-'}")
        try:
            cmd = timegrapher.command(settings.timegrapher)
            say(f"             {timegrapher.version(cmd)}")
        except timegrapher.TimegrapherError as exc:
            say(f"             {exc}")
            return EXIT_OK
        say("             " + ("can stop a Power Reserve Test early (Stop test)"
                               if timegrapher.can_stop(cmd) else
                               "cannot stop a Power Reserve Test early: Timegrapher 1.1.0 can"))
        return EXIT_OK
    path = args.path.strip().strip('"')
    try:
        cmd = timegrapher.command(path)
        version = timegrapher.version(cmd)
    except timegrapher.TimegrapherError as exc:
        raise Stop(f"That Timegrapher cannot be used: {exc} Nothing was changed.", EXIT_USAGE) from None
    if not version.lower().startswith("timegrapher"):
        raise Stop(f"{path} does not say it is Timegrapher. Nothing was changed.", EXIT_USAGE)
    settings.timegrapher = path
    config.save_settings(settings.check())
    say(f"This bench now runs {version}, from {path}.")
    say("It " + ("can stop a Power Reserve Test early (Stop test)." if timegrapher.can_stop(cmd)
                 else "cannot stop a Power Reserve Test early: Timegrapher 1.1.0 can."))
    say("If the bridge is running, close its window and start it again to use it. A test "
        "already recording carries on with the Timegrapher it started with.")
    return EXIT_OK


def cmd_status(args) -> int:
    settings = config.load_settings()
    say(f"bench-bridge {__version__} (contract {CONTRACT})")
    if not settings.server:
        say("Not set up yet. Run: bench-bridge setup")
        return EXIT_OK
    say(f"  Bench        {settings.bench_name or '-'} of {settings.shop or '-'}")
    say(f"  Server       {settings.server} ({settings.instance or 'unnamed'})")
    say(f"  Timegrapher  {settings.timegrapher or '-'}")
    say(f"  Microphone   {settings.device or 'the default input'}")
    say(f"  Each check   {settings.seconds} seconds, {settings.position}")
    say(f"  Token        {'saved' if config.token_path().is_file() else 'NOT saved: run setup'}")
    say(f"  Waiting      {len(outbox.waiting())} reading(s) not yet accepted by the server")
    stations = ", ".join(f"{s['name']} ({s['position']}, {s.get('device') or 'default input'})"
                         for s in config.stations_of(settings))
    say(f"  Stations     {stations}")
    say(f"  Runs kept in {config.runs_dir(settings)} ({settings.keep_run_days} days after each result)")
    for run in runs.active(settings):
        state = "recording" if runs.running(run) else "ended, result not sent yet"
        if run.first_reading:
            state = (f"finding the beat rate (its first {runs.FIRST_READ_S} seconds)" if runs.running(run)
                     else "first read ended, recorder not started yet")
        elif run.stop_asked_at and runs.running(run):
            state = "stopping by hand, as asked in the shop"
        rate = f", at {run.bph:,} bph held" if run.bph else ""
        stop = "" if run.stop_file or run.first_reading else " (its Timegrapher cannot stop it early)"
        say(f"  Running      {run.label or run.id}: since {run.started_at[:16]} UTC, {state}{rate}{stop}")
    for run in runs.load_all(settings):
        # 0.9.3: a test whose result the server refused is kept until a person deletes it;
        # 0.9.4: and `bench-bridge resend` sends its result again.
        if run.result_refused:
            say(f"  Kept         {run.label or run.id}: its result was not accepted by the server. "
                f"The recording stays until you delete {run.folder} and {run.bridge_dir}. Once "
                "the cause is put right, send the result again with: bench-bridge resend")
    if args.check:
        client = backoffice.Client(settings.server, config.load_token())
        _check_copy(client, settings)
        try:
            hello = _hello(client)
        except backoffice.ServerError as exc:
            raise Stop(_explain(exc)) from None
        say(f"  Server says  bench '{(hello.get('bench') or {}).get('name')}', token accepted")
        say(f"  Timegrapher  {timegrapher.version(timegrapher.command(settings.timegrapher))}")
    return EXIT_OK


# ─────────────────────────── stations (0.6.0) ───────────────────────────

def _next_key(stations: list) -> str:
    taken = {s.get("key") for s in stations}
    return next(f"stand-{n}" for n in range(1, config.MAX_STATIONS + 2) if f"stand-{n}" not in taken)


def _microphones(cmd) -> list:
    """The microphones Timegrapher sees, or [] when it cannot say (or is not found)."""
    if cmd is None:
        return []
    try:
        return timegrapher.devices(cmd)
    except timegrapher.TimegrapherError:
        return []


def _default_id(found: list) -> str:
    """The id of the default input among `found`, or "" when none is marked."""
    return next((str(mic.get("id")) for mic in found if mic.get("is_default")), "")


def _mic_name(found: list, device: str) -> str:
    """A microphone as a person knows it: its name when Timegrapher sees it."""
    for mic in found:
        if str(mic.get("id")) == device:
            return str(mic.get("name") or device)
    return device or "the default input"


def _show_stations(settings: config.Settings, found: list, *, list_found: bool = True) -> None:
    default = _default_id(found)
    for index, station in enumerate(config.stations_of(settings)):
        where = " (Read from Bench listens here)" if index == 0 else ""
        device = station.get("device") or ""
        if device:
            mic = _mic_name(found, device)
        elif default:
            mic = f"the default input, now {_mic_name(found, default)}"
        else:
            mic = "the default input"
        say(f"  {station['key']:<10} {station['name']:<20} {station['position']}  "
            f"microphone {mic}{where}")
    if found and list_found:
        say("Microphones Timegrapher sees:")
        for mic in found:
            mark = " (default)" if mic.get("is_default") else ""
            say(f"  {mic.get('id')}  {mic.get('name')}{mark}")


# Listening (0.6.1): a short take on each microphone at once says which one hears
# a watch, so two microphones of one make, which Windows names alike, are told
# apart by putting the watch on one stand. Each take is deleted after.
LISTEN_SECONDS = config.MIN_SECONDS


def _listen(cmd: list, devices: list) -> dict:
    """Listen to every microphone in `devices` (ids; "" is the default input) at
    once for LISTEN_SECONDS and return what each heard, by id: {"heard": bool,
    "bph", "amplitude", "peak_dbfs"} or {"error": words}. Nothing is sent; each take
    is recorded into a folder of its own under the data folder and deleted after."""
    root = config.data_dir() / "listen" / uuid.uuid4().hex[:12]
    heard = {}

    def one(index: int, device: str) -> None:
        try:
            document = timegrapher.record(cmd, root / f"mic-{index}", position="DU",
                                          seconds=LISTEN_SECONDS, device=device, quiet=True)
        except timegrapher.TimegrapherError as exc:
            heard[device] = {"error": str(exc)}
            return
        check = document.get("check") if isinstance(document.get("check"), dict) else {}
        clipping = check.get("clipping") if isinstance(check.get("clipping"), dict) else {}
        heard[device] = {"heard": check.get("watch_heard") is True, "bph": reading.number(check.get("bph")),
                         "amplitude": reading.number(check.get("amplitude_deg")),
                         "peak_dbfs": reading.number(clipping.get("peak_dbfs"))}

    threads = [threading.Thread(target=one, args=(index, device), daemon=True)
               for index, device in enumerate(dict.fromkeys(devices))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return heard


def _heard_words(result) -> str:
    """What one microphone heard, for the console."""
    if not result:
        return "not heard from"
    if result.get("error"):
        return "could not listen (Timegrapher stopped with an error)"
    if not result.get("heard"):
        return "no watch"
    words = "a watch"
    if result.get("bph"):
        words += f", {int(result['bph']):,} bph"
    if result.get("amplitude") is not None:
        words += f", {result['amplitude']:.0f} degrees"
    return words


def _pick_microphone(cmd: list, found: list, taken: set, stand: str) -> str:
    """By hand (0.6.1): the microphones no other stand has, each with what it hears
    over LISTEN_SECONDS, and the one the person picks by number. Since 0.6.2 it
    listens when the person says the watch is on, and Enter listens again: a listen
    that runs while the watch is still being put on its stand hears no watch on a
    microphone that works."""
    choices = [mic for mic in found if str(mic.get("id")) not in taken]
    if not choices:
        raise Stop("Every microphone Timegrapher sees is already a stand's.", EXIT_USAGE)
    with _bench_lock():     # before any question: the running bridge has the microphones
        pass
    say("Microphones no stand has yet:")
    for number, mic in enumerate(choices, start=1):
        mark = " (default)" if mic.get("is_default") else ""
        say(f"  {number}. {mic.get('name')}{mark}")
    others = ", and none on the others" if len(choices) > 1 else ""
    if _ask(f"Put the watch on {stand}'s microphone{others}, keep it still, and press Enter "
            f"to listen for {LISTEN_SECONDS} seconds: ", ended=None) is None:
        raise Stop("No microphone was chosen, so nothing changed.", EXIT_USAGE)
    while True:
        say(f"Listening for {LISTEN_SECONDS} seconds...")
        with _bench_lock():
            heard = _listen(cmd, [str(mic.get("id")) for mic in choices])
        for number, mic in enumerate(choices, start=1):
            mark = " (default)" if mic.get("is_default") else ""
            say(f"  {number}. {mic.get('name')}{mark}: {_heard_words(heard.get(str(mic.get('id'))))}")
        if not any(result.get("heard") for result in heard.values()):
            say(f"None of them heard a watch: check that the watch is ticking and sits still on "
                f"{stand}'s microphone.")
        answer = _ask(f"Which microphone is {stand}'s? Number, or Enter to listen again: ", ended=None)
        if answer == "":
            continue
        if answer and answer.isdigit() and 1 <= int(answer) <= len(choices):
            return str(choices[int(answer) - 1].get("id"))
        raise Stop("No microphone was chosen, so nothing changed.", EXIT_USAGE)


def _check_microphone(found: list, stations: list, index, device: str) -> None:
    """Refuse a microphone Timegrapher does not see, or one another stand has (a
    stand left on the default input is on the default microphone, by its id)."""
    if found and device and not timegrapher.listed(device, found):
        raise Stop(f"Timegrapher sees no microphone {device!r}. "
                   "`bench-bridge stations` lists the ones it sees.", EXIT_USAGE)
    default = _default_id(found)
    for other, station in enumerate(stations):
        if other != index and (station.get("device") or default) == (device or default):
            raise Stop(f"That microphone is already {station['name']}'s: two stands on one "
                       "microphone would hear one watch.", EXIT_USAGE)


def _station_index(stations: list, target, example: str = "set stand-1") -> int:
    """Where the station named by its key (or its name, any case) is in the list."""
    if not target:
        raise Stop(f"Name the station, by its key or its name: bench-bridge stations {example}",
                   EXIT_USAGE)
    for index, station in enumerate(stations):
        if target and (station["key"] == target or station["name"].lower() == str(target).lower()):
            return index
    raise Stop(f"This bench has no station {target!r}.", EXIT_USAGE)


def _refuse_if_running(settings: config.Settings, key: str) -> None:
    if any(run.station == key and runs.busy(run) for run in runs.active(settings)):
        raise Stop("A Power Reserve Test is running on that station. Let it end, or abandon "
                   "it in the shop, first.", EXIT_USAGE)


def microphone_trouble(cmd, stations: list) -> str:
    """When the bridge starts (0.6.1): words when two stations are on one microphone
    now, else "". A station left on the default input follows Windows' choice of
    default, which can change (a microphone plugged in can become it), so the check
    at `stations add` alone is not enough. A station whose microphone is not
    connected is said, not refused: a test started there fails until it is."""
    found = _microphones(cmd)
    if not found or len(stations) < 2:
        return ""
    default, seen = _default_id(found), {}
    for station in stations:
        device = station.get("device") or default
        if device and not timegrapher.listed(device, found):
            say(f"{station['name']}'s microphone is not connected; a test started there fails "
                "until it is.")
        if device and device in seen:
            return (f"{seen[device]} and {station['name']} are both on {_mic_name(found, device)}. "
                    "Give each stand its own microphone (bench-bridge stations set), then start "
                    "the bridge again.")
        seen[device] = station["name"]
    return ""


def cmd_stations(args) -> int:
    """List, add, change or remove this bench's stations (0.6.0; set and check
    since 0.6.1). A station is one stand and its microphone, where a Power Reserve
    Test runs; the first is also where Read from Bench listens, so it is never
    removed, and its microphone is the bench's own. Two stations never share a
    microphone. Run by hand without --device, add and set listen to the free
    microphones and ask which. The running bridge reports its stations when it
    starts, so start it again after a change."""
    settings = config.load_settings().check()
    try:
        cmd = timegrapher.command(settings.timegrapher)
    except timegrapher.TimegrapherError:
        cmd = None                      # listed without the microphones; add checks less
    stations = config.stations_of(settings)
    if args.action in (None, "list"):
        say(f"Stations of the bench '{settings.bench_name or 'this bench'}':")
        _show_stations(settings, _microphones(cmd))
        return EXIT_OK
    if args.action == "check":
        if cmd is None:
            raise Stop("Timegrapher was not found, so the stands cannot be heard. Run setup again.")
        found = _microphones(cmd)
        default = _default_id(found)
        said = [(station, station.get("device") or default) for station in stations]
        say(f"Listening to each stand's microphone for {LISTEN_SECONDS} seconds...")
        with _bench_lock():
            heard = _listen(cmd, [device for _, device in said])
        for station, device in said:
            mic = _mic_name(found, device) if found else (device or "the default input")
            say(f"  {station['name']} ({station['position']}, {mic}): {_heard_words(heard.get(device))}")
        trouble = microphone_trouble(cmd, stations)
        if trouble:
            raise Stop(trouble, EXIT_USAGE)
        return EXIT_OK
    found = _microphones(cmd)
    if args.action == "add":
        if len(stations) >= config.MAX_STATIONS:
            raise Stop(f"A bench has at most {config.MAX_STATIONS} stations.", EXIT_USAGE)
        device = args.device
        if not device:
            if not (_interactive() and found):
                raise Stop("Name the stand's microphone with --device, its id from "
                           "`bench-bridge stations` (Microphones Timegrapher sees).", EXIT_USAGE)
            taken = {station.get("device") or _default_id(found) for station in stations}
            device = _pick_microphone(cmd, found, taken, "the new stand")
        _check_microphone(found, stations, None, device)
        key = args.key or _next_key(stations)
        new = {"key": key, "name": " ".join((args.name or "").split())[:40] or key,
               "device": device, "position": args.position or settings.position}
        settings.stations = stations + [new]
    elif args.action == "set":
        index = _station_index(stations, args.key or args.name)
        station = stations[index]
        _refuse_if_running(settings, station["key"])
        device = args.device
        if device is None and not args.position:
            if not (_interactive() and found):
                raise Stop("Give the stand's microphone with --device (its id from `bench-bridge "
                           "stations`), or its position with --position.", EXIT_USAGE)
            taken = {other.get("device") or _default_id(found)
                     for n, other in enumerate(stations) if n != index}
            device = _pick_microphone(cmd, found, taken, station["name"])
        if device is not None:
            _check_microphone(found, stations, index, device)
            station["device"] = device
            if index == 0:
                settings.device = device    # the bench's own: Read from Bench and `clock` use it
        if args.position:
            station["position"] = args.position
        settings.stations = stations
    else:   # remove
        # By its key or its name, as `set` and the help say (0.9.3: it took only the key).
        index = _station_index(stations, args.key or args.name, example="remove stand-2")
        target = stations[index]["key"]
        if index == 0:
            raise Stop(f"{stations[0]['name']} is where Read from Bench listens; it stays. "
                       "Change its microphone with `bench-bridge stations set`.", EXIT_USAGE)
        _refuse_if_running(settings, target)
        settings.stations = [s for s in stations if s["key"] != target]
    config.save_settings(settings.check())
    log.info("stations: %s", args.action)
    say(f"Stations of the bench '{settings.bench_name or 'this bench'}' now:")
    _show_stations(settings, found, list_found=False)
    say("Start the bridge again (close its window, then start it) so the shop sees the change.")
    return EXIT_OK


# ─────────────────────────── Entry ───────────────────────────

class _Version(argparse.Action):
    """`--version`: the version on the first line, as it always was, then the copyright
    line and the licence's short notice (0.9.2). argparse's own version action runs its
    text together into one paragraph, so this one prints the lines as they are."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS,
                 help="show the version and the licence notice, and exit"):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        say(f"bench-bridge {__version__}")
        say(LICENCE_NOTICE)
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bench-bridge",
        description="Posts Timegrapher timing readings from this bench computer to the shop's server.")
    parser.add_argument("--version", action=_Version)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="connect this bench computer to the shop's server")
    p.add_argument("--server", help="the address for the bridge that the back office shows")
    p.add_argument("--token-file", help="read the bench token from this file, then delete the file")
    p.add_argument("--keep-token-file", action="store_true", help="do not delete --token-file")
    p.add_argument("--timegrapher", help="full path to timegrapher.exe")
    p.add_argument("--device", help="the microphone's id from `timegrapher devices`")
    p.add_argument("--seconds", type=int, help=f"length of a check (default {config.DEFAULT_SECONDS})")
    p.add_argument("--runs-dir", help="where Power Reserve runs and their sound are kept "
                                      "(default: the bridge's data folder); a run can write 27.6 GB")
    p.add_argument("--no-clock", action="store_true", help="do not offer the clock measurement")
    p.set_defaults(run=cmd_setup)

    p = sub.add_parser("run", help="stay running and take the readings staff ask for with "
                                   "Read from Bench")
    p.add_argument("--file", help="read this recording in place of the microphone (testing)")
    p.add_argument("--real-time", action="store_true",
                   help="with --file, play the recording back at its real speed (testing)")
    p.add_argument("--polls", type=int, help=argparse.SUPPRESS)       # tests: ask this often, then stop
    p.set_defaults(run=cmd_run)

    p = sub.add_parser("autostart", help="start `run` when this Windows user signs in")
    p.add_argument("state", choices=("on", "off", "status"))
    p.set_defaults(run=cmd_autostart)

    p = sub.add_parser("read", help="take one timing reading of a watch and post it")
    p.add_argument("order", help="the work order's number, e.g. 1234")
    p.add_argument("watch", nargs="?", type=int, help="which watch on the order, by number")
    p.add_argument("--position", choices=config.POSITIONS)
    p.add_argument("--seconds", type=int)
    p.add_argument("--lift", type=float,
                   help="the movement's lift angle in degrees, 10 to 90 (default: the one on the "
                        "watch's record, else Timegrapher's 52)")
    p.add_argument("--file", help="read this recording in place of the microphone (testing)")
    p.add_argument("--real-time", action="store_true",
                   help="with --file, play the recording back at its real speed (testing)")
    p.set_defaults(run=cmd_read)

    p = sub.add_parser("resend", help="post any reading the server has not accepted yet, and send "
                                      "again a Power Reserve result it refused")
    p.set_defaults(run=cmd_resend)

    p = sub.add_parser("selftest", help="prove the chain with a synthetic recording; posts nothing")
    p.add_argument("--timegrapher", help="full path to timegrapher.exe (before setup)")
    p.add_argument("--seconds", type=int)
    p.set_defaults(run=cmd_selftest)

    p = sub.add_parser("clock", help="measure the microphone's clock once")
    p.add_argument("--minutes", type=int, default=20)
    p.set_defaults(run=cmd_clock)

    p = sub.add_parser("stations", help="list, add, change, check or remove this bench's stations "
                                        "(a stand and its microphone)")
    p.add_argument("action", nargs="?", choices=("list", "add", "set", "check", "remove"))
    p.add_argument("name", nargs="?", help="add: the stand's name, e.g. \"Stand 2\"; set and "
                                           "remove: the station, by its key or its name")
    p.add_argument("--device", help="add, set: the stand's microphone, its id from `bench-bridge "
                                    "stations` (left out by hand: the bridge listens and asks)")
    p.add_argument("--position", choices=config.POSITIONS,
                   help="add, set: the way the stand holds the watch (add's default: the bench's)")
    p.add_argument("--key", help="add: the station's key (default stand-N); set, remove: the station's "
                                 "key (or give it in place of the name)")
    p.set_defaults(run=cmd_stations)

    p = sub.add_parser("status", help="show what this bench is set up for")
    p.add_argument("--check", action="store_true", help="also ask the server and Timegrapher")
    p.set_defaults(run=cmd_status)

    p = sub.add_parser("timegrapher", help="show which Timegrapher this bench runs, or use another "
                                           "(the token is kept)")
    p.add_argument("path", nargs="?", help="full path to the timegrapher.exe to use from now on")
    p.set_defaults(run=cmd_timegrapher)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    _start_log()
    try:
        return args.run(args)
    except Stop as exc:
        say(str(exc))
        return exc.code
    except (config.ConfigError, timegrapher.TimegrapherError) as exc:
        say(str(exc))
        return EXIT_FAILED
    except backoffice.Unreachable as exc:
        say(str(exc))
        return EXIT_FAILED
    except backoffice.ServerError as exc:
        say(_explain(exc))
        return EXIT_FAILED
    except KeyboardInterrupt:
        say("Stopped.")
        return 130
