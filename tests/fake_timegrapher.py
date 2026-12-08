# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""A stand-in for Timegrapher's command line, for the bridge's own tests.

It prints documents written from Timegrapher's PUBLISHED contract (v1.0.1,
docs/reference/agent-interface.md and sessions.md, and the same pages at v1.1.0
and v1.2.0): the field names and shapes a bridge may rely on, with made-up
figures. It contains no Timegrapher code and measures nothing.

Run as:  python fake_timegrapher.py <the same arguments timegrapher takes>

FAKE_TG_SCENARIO picks what the "watch" does:
    ok        a running watch, 80 seconds, corrected rate (the default)
    short     a 40 second take: the rate has no standard error
    drop      the beat error comes from the drop
    no_beat   no regular beat heard: no figures at all
    left_out  the report holds no reading
    nan       a figure that is not a number
    fail      the recorder stops with an error
    garbage   the recorder prints something that is not JSON
    slow      a running watch, but the recorder takes FAKE_TG_SLOW_S seconds
              (default 3) of real time, as a real take does
    gaps      a running watch whose readings have no figures for stretches mid-take,
              as Open Timegrapher 1.2 gives them (each minute from its 30th second: ten
              seconds of a watch heard whose beats span too little for figures, #2731,
              then ten of no regular beat, #2566 and #2738); the trend's points there
              have none either. A take (played over FAKE_TG_SLOW_S, as slow is), or a
              Power Reserve run, whose third hour has no figures
    wrong_rate  a Power Reserve run held at a beat rate the watch does not beat at, as
              1.2 reads it (#2338, #2656, #2843): no regular beat at the rate held, no
              figures, and the rate heard (FAKE_TG_HEARD_BPH, default 21600) named by
              the caveat `set_rate_disagrees`; each hour has no figures and names it by
              `other_rate_heard`, and the run ends `stopped`

A Power Reserve run (`record ... --power-reserve`) takes these too: pr_none ends
with no document (as a recorder stopped early does); pr_fail stops with an error.
FAKE_TG_PR_ENDING, when set, is the ending its power-reserve document says, whatever
it would say otherwise (stopped, by_hand, limit, stop_not_confirmed,
recording_failed, input_failed, or any other code).

FAKE_TG_ARGV_LOG, when set, names a file each run appends its arguments to (one
JSON list per line), so a test can see exactly what Timegrapher was started with.
Runs take turns at it (0.9.8), as two can start at once.

FAKE_TG_DEVICES (0.9.7) is what `devices` answers: unset, its two microphones
(mic-default, the default, and mic-two); "none", a list with no input at all, as
when a bench's only microphone is unplugged; "fail", an error and no list; "odd", a
document whose devices are not a list. A take that stops with an error (fail) whose
microphone is then not listed is missing.

FAKE_TG_BPH (0.9.0, default 28800) is the beat rate a take that hears the watch
reports in its `check`, as Auto finds it. A Power Reserve run given `--bph N` holds
N: its live reading, its settings and its check say N, as Timegrapher's do.

FAKE_TG_VERSION (default 1.0.1) is the version it says it is. From 1.1.0 its
`record --help` lists `--stop-file FILE`, and a Power Reserve run given one ends
"by hand" with its hours once that file exists, as Timegrapher 1.1.0's does
(`stopped_early` true); a stop file already there when it starts is refused.
From 1.2.0 (Open Timegrapher 1.2.0) it prints 1.2's shapes: `record/3` and
`session/5`, where no watch is heard the check's `bph` is the rate set (null with
none set), its `beats_found` 0 and its `beats_expected` null (#2738), a session
reading's `bph` null on Auto (#2566) and its `beats` and `clean_fraction` 0 (#2738);
a live reading gives `bph_measured`
beside a rate, `finding_beat` and `fit_waiting`, its strip a `generation`; an hour
of a run its `bph` and each figure's plus-or-minus; `--bph` takes 12,000 to 72,000
only, and a stop file already there is a usage error (exit 2). Before 1.2.0 the
check names the rate read at even where no watch is heard, and counts the beats
found in the noise, as 1.0.1 and 1.1.0 do.

With `--live PATH` the recorder keeps a `timegrapher.live/1` document in PATH,
replaced whole through a `.tmp` file and a rename as the real program does: the
slow scenario replaces it several times a second with more beats each time, and
every scenario leaves a last one that says `done: true`.

Like the real program it prints one pretty-printed JSON document on standard
output and its progress on standard error. Like the real program, the report on
the TAKE inside the folder is uncorrected (the take's own session file names its
short clock log), and only the report on the FOLDER given to `record` applies
the stored correction.
"""

import json
import os
import sys
import time
from pathlib import Path

VERSION = os.environ.get("FAKE_TG_VERSION", "1.0.1")
_AT = tuple(int(p) for p in VERSION.split(".")[:3])
CAN_STOP = _AT >= (1, 1, 0)
SHAPES_1_2 = _AT >= (1, 2, 0)          # Open Timegrapher 1.2.0: record/3, session/5
RECORD_SCHEMA = "timegrapher.record/3" if SHAPES_1_2 else "timegrapher.record/2"
SESSION_SCHEMA = ("timegrapher.session/5" if SHAPES_1_2 else
                  "timegrapher.session/3" if CAN_STOP else "timegrapher.session/2")
SOFTWARE = {"name": "timegrapher", "version": VERSION, "git_hash": "fake000", "git_dirty": False,
            "build_date": "2026-11-01", "os": "test", "arch": "test"}
WITSCHI = {"DU": "CH", "DD": "CB", "CU": "3H", "CD": "9H", "CL": "6H", "CR": "12H"}
HEARD_BPH = int(os.environ.get("FAKE_TG_HEARD_BPH", "21600"))


def _option(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def _print(document):
    sys.stdout.write(json.dumps(document, indent=2) + "\n")


def _gap(scenario: str, t: float):
    """What second `t` of a take holds in the scenarios of 1.2 (None: the watch, read as
    usual): "waiting", a watch heard whose beats span too little for figures yet; "none",
    no regular beat; "other", a watch beating at another rate than the one held."""
    if scenario == "wrong_rate":
        return "other"
    if scenario == "gaps":
        phase = t % 60.0
        if 30.0 <= phase < 40.0:
            return "waiting"
        if 40.0 <= phase < 50.0:
            return "none"
    return None


def _measured(bph, rate):
    """1.2's beat rate heard beside a rate (`bph_measured`, #2223), left out with none."""
    if not SHAPES_1_2 or bph is None or rate is None:
        return {}
    return {"bph_measured": round(bph * (1.0 + rate / 86400.0), 1), "bph_measured_se": None}


def _live_document(position: str, seconds: int, recorded: float, done: bool, scenario: str,
                   bph: int = 28800, bph_set=None) -> dict:
    """A live document as the published contract describes it: the running reading
    (an average over the last 10 s), the strip's beats for the last 30 s as
    [time_s, lead_ms, side], and the trend. Made-up figures: a watch losing about
    7 s/d with a 0.8 ms beat error at 28,800 bph."""
    period = 0.125
    count = int(recorded / period)
    beats = []
    for n in range(count):
        at = 0.3 + n * period
        if at < recorded - 30.0:
            continue
        side = n % 2
        beats.append([at, -0.081 * at + (0.4 if side else -0.4), float(side)])
    no_beat = scenario == "no_beat"
    gap = _gap(scenario, recorded)
    enough = recorded >= 4 and not no_beat and gap is None
    if no_beat or gap == "none":
        caveats = [{"code": "no_watch", "reason": "scatter"}]
    elif gap == "other":
        caveats = [{"code": "no_watch", "reason": "skips_places"},
                   {"code": "set_rate_disagrees", "heard": HEARD_BPH}]
    else:
        caveats = [{"code": "lift_unknown"}, {"code": "clock_unknown"}]
    reading = {
        "watch_heard": not no_beat and gap in (None, "waiting"),
        "rate_s_per_day": -6.95 if enough else None,
        "amplitude_deg": 261.5673 if enough else None, "amplitude_error_deg": 0.18 if enough else None,
        "beat_error_unlock_ms": 0.7928 if enough else None, "beat_error_ms": 0.7996 if enough else None,
        "beat_error_source": "unlock" if enough else None,
        "beat_error_unlock_error_ms": 0.0056 if enough else None,
        "rate_error_s_per_day": None, "bph": bph, "bph_set": bph_set, "beats_used": min(count, 80),
        "span_s": min(recorded, 10.0), "jitter_us": 8.9, "timing_scatter_fraction": 0.00007,
        "snr": 17.9, "clipped_beats": 0, "clipped_fraction": 0.0, "time_s": recorded, "whole": True,
        "caveats": caveats,
    }
    if CAN_STOP:
        reading["finding_beat"] = False
    if SHAPES_1_2:
        reading["fit_waiting"] = gap == "waiting"
        reading.update(_measured(bph, reading["rate_s_per_day"]))
    strip = {"span_s": 30.0, "period_s": period, "beats": beats}
    if SHAPES_1_2:
        strip["generation"] = 0
    points = [float(t) for t in range(4, int(recorded) + 1)]
    read = [not no_beat and _gap(scenario, t) is None for t in points]
    return {
        "schema": "timegrapher.live/1", "position": position, "seconds": float(seconds),
        "recorded_s": float(recorded), "done": done, "average_s": 10.0, "beats_heard": count,
        "reading": reading,
        "strip": strip,
        "trend": {"t_s": points, "rate": [-6.95 if r else None for r in read],
                  "amplitude": [261.5 if r else None for r in read],
                  "beat_error": [0.79 if r else None for r in read],
                  "beat_error_source": ["unlock" if r else None for r in read]},
    }


def _write_live(path, document) -> None:
    """Replace the live file whole. Like the real program, a swap that Windows
    refuses (a reader has the file open at that instant) is tried again briefly
    and then skipped: that second's view is lost, the recording never is."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(document), encoding="utf-8")
    for attempt in range(5):
        if attempt:
            time.sleep(0.02)
        try:
            os.replace(tmp, target)
            return
        except OSError:
            continue


def _measurement(scenario: str, seconds: float, corrected: bool, lift_given: bool = False) -> dict:
    measurement = {
        "watch_heard": True,
        "rate_s_per_day": 4.2 if corrected else 5.9,
        "rate_window_median_s_per_day": 4.4,
        "amplitude_deg": 271.3, "amplitude_even_deg": 272.0, "amplitude_odd_deg": 270.6,
        "beat_error_ms": 0.28, "beat_error_unlock_ms": -0.31, "beat_error_source": "unlock",
        "start_s": 20.0, "end_s": float(seconds), "jitter_us": 35.0,
        "beats": 480, "clean_fraction": 0.99, "clipped_beats": 0, "clipped_fraction": 0.0,
        "unlock_coverage": 0.97, "amplitude_windows": 30,
        "calibrated": corrected,
        "confidence": {"rate": {"se": 0.8}, "amplitude": {"se": 3.1}, "beat_error": {"se": 0.05}},
        "coverage": {"rate": {"windows_used": 11, "windows_in_span": 11},
                     "amplitude": {"windows_used": 30, "windows_in_span": 30},
                     "beat_error": {"windows_used": 30, "windows_in_span": 30}},
        "caveats": [] if lift_given else [{"code": "lift_unknown"}],
    }
    if corrected:
        measurement["clock_ppm"] = -19.3
        measurement["clock_source"] = "a stored  correction for this input"
    else:
        measurement["caveats"].append({"code": "clock_unknown"})
    if scenario == "short":
        measurement["confidence"]["rate"]["se"] = None
        measurement["caveats"].append({"code": "short_span", "span_s": 20.0})
    elif scenario == "drop":
        measurement.update(beat_error_unlock_ms=None, beat_error_ms=0.4, beat_error_source="drop")
        measurement["caveats"].append({"code": "beat_error_from_drop"})
    elif scenario == "no_beat":
        measurement.update(
            watch_heard=False, rate_s_per_day=None, amplitude_deg=None, amplitude_even_deg=None,
            amplitude_odd_deg=None, beat_error_ms=None, beat_error_unlock_ms=None,
            beat_error_source=None, confidence=None,
            # 1.2 counts no beats of a watch where none is heard (#2738); before, the peaks found
            beats=0 if SHAPES_1_2 else 37, clean_fraction=0.0 if SHAPES_1_2 else 0.99,
            caveats=[{"code": "no_watch", "reason": "scatter"}])
    elif scenario == "nan":
        measurement["rate_s_per_day"] = float("nan")
    return measurement


def _check(heard: bool, found: int, held, seconds: float) -> dict:
    """The recorder's own check of a take: whether a regular beat was heard, and the beat
    rate, as each version gives them where none was."""
    expected = int(found * (float(seconds) - min(20.0, float(seconds) / 2)) / 3600.0)
    check = {"from_s": min(20.0, float(seconds) / 2), "to_s": float(seconds), "watch_heard": heard,
             "bph_set": held}
    if SHAPES_1_2:
        # Where no watch is heard, the rate set or none (#2738); no beats of a watch
        # counted, and none expected.
        check.update(bph=found if heard else held, beats_found=expected if heard else 0,
                     beats_expected=expected if heard else None)
        if held is not None:
            check["bph_set_from"] = "standard"
    else:
        # The rate read at, a guess where no watch is heard, and the peaks found in the noise.
        check.update(bph=found, beats_found=expected if heard else 37, beats_expected=expected)
    return check


def _hold(args):
    """The beat rate `--bph` gives (None: Auto), or the exit code of a refusal: 1.2 takes
    12,000 to 72,000 only, and says so as a usage error."""
    held = _option(args, "--bph")
    if held is None:
        return None, None
    if SHAPES_1_2 and not 12000 <= int(held) <= 72000:
        sys.stderr.write("error: invalid value for '--bph <BPH>': beat rate must be a whole number "
                         "from 12000 to 72000 bph\n")
        return None, 2
    return int(held), None


def _hours(scenario: str, recorded: float, bph: int) -> list:
    """The run's hours, as each version writes them."""
    if scenario == "wrong_rate":
        hours = [{"hour": 0, "span_s": recorded - 0.3, "rate_s_per_day": None, "amplitude_deg": None,
                  "beat_error_ms": None, "beat_error_source": None, "read_s": 0.0,
                  "caveats": [{"code": "no_watch", "reason": "skips_places"},
                              {"code": "other_rate_heard", "heard": HEARD_BPH}]}]
    else:
        hours = [
            {"hour": 0, "span_s": recorded - 0.3, "rate_s_per_day": -6.9, "amplitude_deg": 261.5,
             "beat_error_ms": 0.79, "beat_error_source": "unlock", "caveats": [], "read_s": recorded - 10.0},
            {"hour": 1, "span_s": 12.5, "rate_s_per_day": None, "amplitude_deg": None,
             "beat_error_ms": 0.4, "beat_error_source": "drop",
             "caveats": [{"code": "beat_error_from_drop"}], "read_s": 0.0},
        ]
        if scenario == "gaps":
            hours.append({"hour": 2, "span_s": 3600.0, "rate_s_per_day": None, "amplitude_deg": None,
                          "beat_error_ms": None, "beat_error_source": None, "read_s": 0.0,
                          "caveats": [{"code": "no_watch", "reason": "scatter"}]})
    if SHAPES_1_2:
        for hour in hours:
            hour["bph"] = bph
            if hour["rate_s_per_day"] is not None:
                hour.update(rate_se=0.4, amplitude_se=1.2, beat_error_se=0.02)
    return hours


def _power_reserve(folder: Path, args, scenario: str) -> int:
    """`record FOLDER ... --power-reserve`: keeps the live file while it "records"
    for FAKE_TG_PR_S seconds of real time (default 1; a hundred times faster than
    the clock), then, like the real program, writes power-reserve.json in FOLDER
    and prints the record document with `power_reserve`, in the shape Timegrapher
    1.0.1 printed it (record/3 from 1.2.0). Scenarios: pr_none ends with no document
    (as a recorder stopped early does); pr_fail stops with an error; gaps and
    wrong_rate, as above. From 1.1.0, with --stop-file FILE it ends as soon as FILE
    exists, "by hand" with its hours."""
    from datetime import datetime, timezone
    position, live_path = _option(args, "--position"), _option(args, "--live")
    lift = _option(args, "--lift")
    stop_file = _option(args, "--stop-file")
    held, refused = _hold(args)
    if refused is not None:
        return refused
    bph = held if held is not None else 28800
    if stop_file is not None and not CAN_STOP:
        sys.stderr.write("error: unexpected argument '--stop-file' found\n")
        return 2
    # FAKE_TG_PR_START_S (0.9.8): how long the recorder takes before its own checks, as a
    # busy computer's can; a stop file made meanwhile is there when it looks.
    time.sleep(float(os.environ.get("FAKE_TG_PR_START_S", "0")))
    if stop_file is not None and Path(stop_file).exists():
        sys.stderr.write(f"error: the stop file {stop_file} is already there\n")
        return 2 if SHAPES_1_2 else 1
    if scenario == "pr_fail":
        sys.stderr.write("error: no input device found\n")
        return 1
    sys.stderr.write(f"Power Reserve Test in {position} until the watch stops (stand-in)\n")
    shown = scenario if scenario in ("gaps", "wrong_rate") else "ok"
    length = float(os.environ.get("FAKE_TG_PR_S", "1"))
    started, last, stopped = time.monotonic(), -10.0, False
    while time.monotonic() - started < length:
        recorded = (time.monotonic() - started) * 100.0
        if stop_file is not None and Path(stop_file).exists():
            sys.stderr.write(f"stopped: {stop_file} appeared\n")
            stopped = True
            break
        if live_path and recorded - last >= 10.0:
            _write_live(live_path, _live_document(position, 288000, recorded, False, shown, bph, held))
            last = recorded
        time.sleep(0.05)
    recorded = round((time.monotonic() - started) * 100.0 if stopped else length * 100.0, 1)
    if live_path:
        _write_live(live_path, _live_document(position, 288000, recorded, True, shown, bph, held))
    if scenario == "pr_none":
        return 0
    take = folder / f"2026-11-13T15-00-00_{position}"
    take.mkdir(parents=True, exist_ok=True)
    ending = "by_hand" if stopped or _option(args, "--file") else "stopped"
    if scenario == "wrong_rate" and not stopped:
        ending = "stopped"
    reserve = {
        "schema": "power-reserve/1",
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "position": position, "sound_kept": True,
        "ending": os.environ.get("FAKE_TG_PR_ENDING") or ending,
        "first_beat_s": 0.2, "last_beat_s": recorded - 0.1, "run_s": recorded - 0.3,
        "pauses": [{"from_s": 40.0, "to_s": 75.5}],
        "hours": _hours(scenario, recorded, bph),
    }
    (folder / "power-reserve.json").write_text(json.dumps(reserve), encoding="utf-8")
    heard = scenario != "wrong_rate"
    check = {"watch_heard": True, "bph": bph}
    if SHAPES_1_2:
        check = _check(heard, bph, held, recorded)
    document = {"schema": RECORD_SCHEMA, "software": SOFTWARE,
                "input": {"files": [], "settings": {"bph": held, "calibre": None,
                                                    "device": _option(args, "--device"),
                                                    "lift_deg": float(lift) if lift else 52.0,
                                                    "seconds": 288000.0}},
                "take": str(take), "library_watch": None, "session_file": str(folder / "session.toml"),
                "position": position, "wind_h": None, "seconds": 288000.0,
                "source": _option(args, "--file") or "Stand-in Microphone", "sample_rate": 48000,
                "check": check, "power_reserve": reserve}
    if CAN_STOP:
        document["stopped_early"] = stopped
    _print(document)
    return 0


def _log_run(path: str, argv) -> None:
    """Append this run's arguments to the run log, one run at a time (0.9.8). Two runs can
    start at once (a detached first read beside the bridge's own --version), and on Windows
    an append is a seek and then a write, so two at once could write over each other: a
    line lost, or part of one left that json.loads refuses. A lock file beside the log lets
    one run in at a time, and the system frees it if a run is killed."""
    with open(path + ".lock", "a+b") as lock:
        lock.seek(0)                                  # every run locks the same first byte
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except PermissionError:               # another run holds it
                    time.sleep(0.001)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            with open(path, "a", encoding="utf-8") as log:
                log.write(json.dumps(argv) + "\n")
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main(argv) -> int:
    scenario = os.environ.get("FAKE_TG_SCENARIO", "ok")
    if os.environ.get("FAKE_TG_ARGV_LOG"):
        _log_run(os.environ["FAKE_TG_ARGV_LOG"], argv)
    if argv[:1] == ["--version"]:
        print(f"timegrapher {VERSION} (fake000, built 2026-11-01)")
        return 0
    command, args = argv[0], argv[1:]

    if command == "record" and "--help" in args:
        lines = ["Record one position of a test into a session folder (stand-in)", "",
                 "Options:", "      --position <POSITION>", "      --power-reserve",
                 "      --live <LIVE>"]
        if CAN_STOP:
            lines.append("      --stop-file <STOP_FILE>  End the recording early once this file exists")
        print("\n".join(lines))
        return 0

    if command == "devices":
        # FAKE_TG_DEVICES (0.9.7): "none", a list with no input at all (the only microphone
        # unplugged); "fail", the list cannot be had; "odd", devices that are not a list.
        # Unset, the two stand-ins.
        devices = os.environ.get("FAKE_TG_DEVICES", "")
        if devices == "fail":
            sys.stderr.write("error: the sound system could not be asked (stand-in)\n")
            return 1
        if devices == "odd":
            _print({"schema": "timegrapher.devices/1", "software": SOFTWARE, "devices": "stand-in: not a list"})
            return 0
        _print({"schema": "timegrapher.devices/1", "software": SOFTWARE, "devices": [] if devices == "none" else [
            {"id": "mic-default", "name": "Stand-in Microphone", "is_default": True},
            {"id": "mic-two", "name": "Stand-in Microphone", "is_default": False}]})
        return 0

    if command == "synth":
        out = Path(args[0])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF....WAVEfmt stand-in")
        return 0

    if command == "clock":
        sys.stderr.write("measuring the clock (stand-in)\n")
        return 0

    if command == "record" and "--power-reserve" in args:
        return _power_reserve(Path(args[0]), args, scenario)

    if command == "record":
        folder = Path(args[0])
        position, seconds = _option(args, "--position"), int(_option(args, "--seconds", "120"))
        held, refused = _hold(args)
        if refused is not None:
            return refused
        sys.stderr.write(f"recording {position} for {seconds} s (stand-in)\n")
        if scenario == "fail":
            sys.stderr.write("error: no input device found\n")
            return 1
        if scenario == "garbage":
            sys.stdout.write("this is not json\n")
            return 0
        live_path = _option(args, "--live")
        # A take on Auto hears the watch at the rate it beats at: wrong_rate is a Power
        # Reserve run's, held at another rate (a test's first read is such a take).
        scenario = "ok" if scenario == "wrong_rate" else scenario
        if scenario in ("slow", "gaps"):
            started = time.monotonic()
            length = float(os.environ.get("FAKE_TG_SLOW_S", "3"))
            last = -1.0
            while time.monotonic() - started < length:
                # The stand-in "records" ten times faster than the clock, so a short
                # test still sees the strip grow.
                recorded = min(float(seconds), (time.monotonic() - started) * 10.0)
                if live_path and recorded - last >= 1.0:
                    _write_live(live_path, _live_document(position, seconds, recorded, False, scenario,
                                                          int(os.environ.get("FAKE_TG_BPH", "28800")), held))
                    last = recorded
                time.sleep(0.05)
        if live_path:
            _write_live(live_path, _live_document(position, seconds, float(seconds), True, scenario,
                                                  int(os.environ.get("FAKE_TG_BPH", "28800")), held))
        take = folder / f"2026-11-13T15-00-00_{position}"
        take.mkdir(parents=True, exist_ok=True)
        (take / "session.toml").write_text('clock = "clock.csv"\n', encoding="utf-8")
        lift = _option(args, "--lift")
        state = {"position": position, "seconds": 40 if scenario == "short" else seconds,
                 "device": _option(args, "--device"), "file": _option(args, "--file"),
                 "lift": float(lift) if lift is not None else None}
        (folder / "session.toml").write_text("# stand-in session\n", encoding="utf-8")
        (folder / "fake_state.json").write_text(json.dumps(state), encoding="utf-8")
        sys.stderr.write("done: the watch can be moved\n")
        # FAKE_TG_HEARS (0.6.1): the microphones, by id, that hear a watch; unset, every one does.
        hears = os.environ.get("FAKE_TG_HEARS")
        heard = hears is None or (_option(args, "--device") or "") in hears.split(",")
        heard = heard and scenario != "no_beat"
        found = int(os.environ.get("FAKE_TG_BPH", "28800"))
        check = _check(heard, found, held, seconds)
        check.update(rate_s_per_day=5.9 if heard else None, amplitude_deg=271.3 if heard else None,
                     beat_error_ms=-0.31 if heard else None,
                     clipping={"samples": 0, "peak_dbfs": -6.0 if heard else -48.0})
        check.update(_measured(found if heard else None, check["rate_s_per_day"]))
        _print({"schema": RECORD_SCHEMA, "software": SOFTWARE, "take": str(take),
                "library_watch": None, "session_file": str(folder / "session.toml"),
                "position": position, "wind_h": None, "seconds": seconds, "check": check})
        return 0

    if command == "session":
        target = Path(args[0])
        if (target / "fake_state.json").is_file():
            state, corrected = json.loads((target / "fake_state.json").read_text("utf-8")), True
        elif (target.parent / "fake_state.json").is_file():
            # The take inside the folder: its own session file names the short clock
            # log, so nothing is corrected. The bridge must never ask for this.
            state, corrected = json.loads((target.parent / "fake_state.json").read_text("utf-8")), False
        else:
            sys.stderr.write("error: no session file\n")
            return 1
        if scenario == "left_out":
            _print({"schema": SESSION_SCHEMA, "software": SOFTWARE, "bph": None,
                    "lift_deg": 52.0, "readings": [],
                    "left_out": [{"file": ".", "position": WITSCHI[state["position"]], "start_s": 0,
                                  "why": "the settling time leaves nothing of this entry to read"}]})
            return 0
        seconds = state["seconds"]
        measurement = _measurement(scenario, seconds, corrected, state.get("lift") is not None)
        # 1.2: where no watch is heard, on Auto, no beat rate (#2738); before, the rate read at.
        bph = None if SHAPES_1_2 and not measurement["watch_heard"] else 28800
        first = {"position": WITSCHI[state["position"]], "wind_h": None, "bph": bph,
                 "bph_set": None, "duration_s": float(seconds) + 0.02,
                 "date": "2026-11-13T15:00Z", "label": "stand-in", "notes": None,
                 "reference": None, "cycles": [], "shape": {"from_s": 20.0},
                 "measurement": measurement}
        rate = measurement["rate_s_per_day"]
        first.update(_measured(bph, rate if isinstance(rate, float) and rate == rate else None))
        _print({"schema": SESSION_SCHEMA, "software": SOFTWARE,
                "input": {"settings": {"calibre": None, "analysis_only": None}},
                "watch": None, "owner": None, "notes": None, "calibre": None,
                "bph": bph, "lift_deg": state.get("lift") or 52.0,
                "readings": [first],
                "left_out": [],
                "report": {"states": [], "findings": [], "isochronism": []}})
        return 0

    sys.stderr.write(f"stand-in timegrapher: unknown command {command}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
