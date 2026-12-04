# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""A stand-in for Timegrapher's command line, for the bridge's own tests.

It prints documents written from Timegrapher's PUBLISHED contract (v1.0.1,
docs/reference/agent-interface.md and sessions.md): the field names and shapes a
bridge may rely on, with made-up figures. It contains no Timegrapher code and
measures nothing.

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

FAKE_TG_ARGV_LOG, when set, names a file each run appends its arguments to (one
JSON list per line), so a test can see exactly what Timegrapher was started with.

FAKE_TG_BPH (0.9.0, default 28800) is the beat rate a take that hears the watch
reports in its `check`, as Auto finds it. A Power Reserve run given `--bph N` holds
N: its live reading, its settings and its check say N, as Timegrapher's do.

FAKE_TG_VERSION (default 1.0.1) is the version it says it is. From 1.1.0 its
`record --help` lists `--stop-file FILE`, and a Power Reserve run given one ends
"by hand" with its hours once that file exists, as Timegrapher 1.1.0's does
(`stopped_early` true); a stop file already there when it starts is refused.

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
CAN_STOP = tuple(int(p) for p in VERSION.split(".")[:3]) >= (1, 1, 0)
SOFTWARE = {"name": "timegrapher", "version": VERSION, "git_hash": "fake000", "git_dirty": False,
            "build_date": "2026-11-01", "os": "test", "arch": "test"}
WITSCHI = {"DU": "CH", "DD": "CB", "CU": "3H", "CD": "9H", "CL": "6H", "CR": "12H"}


def _option(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def _print(document):
    sys.stdout.write(json.dumps(document, indent=2) + "\n")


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
    enough = recorded >= 4 and not no_beat
    reading = {
        "watch_heard": not no_beat,
        "rate_s_per_day": -6.95 if enough else None,
        "amplitude_deg": 261.5673 if enough else None, "amplitude_error_deg": 0.18 if enough else None,
        "beat_error_unlock_ms": 0.7928 if enough else None, "beat_error_ms": 0.7996 if enough else None,
        "beat_error_source": "unlock" if enough else None,
        "beat_error_unlock_error_ms": 0.0056 if enough else None,
        "rate_error_s_per_day": None, "bph": bph, "bph_set": bph_set, "beats_used": min(count, 80),
        "span_s": min(recorded, 10.0), "jitter_us": 8.9, "timing_scatter_fraction": 0.00007,
        "snr": 17.9, "clipped_beats": 0, "clipped_fraction": 0.0, "time_s": recorded, "whole": True,
        "caveats": [{"code": "no_watch", "reason": "scatter"}] if no_beat
        else [{"code": "lift_unknown"}, {"code": "clock_unknown"}],
    }
    points = [float(t) for t in range(4, int(recorded) + 1)]
    return {
        "schema": "timegrapher.live/1", "position": position, "seconds": float(seconds),
        "recorded_s": float(recorded), "done": done, "average_s": 10.0, "beats_heard": count,
        "reading": reading,
        "strip": {"span_s": 30.0, "period_s": period, "beats": beats},
        "trend": {"t_s": points, "rate": [-6.95] * len(points), "amplitude": [261.5] * len(points),
                  "beat_error": [0.79] * len(points), "beat_error_source": ["unlock"] * len(points)},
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
            caveats=[{"code": "no_watch", "reason": "scatter"}])
    elif scenario == "nan":
        measurement["rate_s_per_day"] = float("nan")
    return measurement


def _power_reserve(folder: Path, args, scenario: str) -> int:
    """`record FOLDER ... --power-reserve`: keeps the live file while it "records"
    for FAKE_TG_PR_S seconds of real time (default 1; a hundred times faster than
    the clock), then, like the real program, writes power-reserve.json in FOLDER
    and prints the record/2 document with `power_reserve`, in the shape Timegrapher
    1.0.1 printed it. Scenarios: pr_none ends with no document (as a
    recorder stopped early does); pr_fail stops with an error. From 1.1.0, with
    --stop-file FILE it ends as soon as FILE exists, "by hand" with its hours."""
    from datetime import datetime, timezone
    position, live_path = _option(args, "--position"), _option(args, "--live")
    lift = _option(args, "--lift")
    stop_file = _option(args, "--stop-file")
    held = _option(args, "--bph")
    bph = int(held) if held is not None else 28800
    if stop_file is not None and not CAN_STOP:
        sys.stderr.write("error: unexpected argument '--stop-file' found\n")
        return 2
    if stop_file is not None and Path(stop_file).exists():
        sys.stderr.write(f"error: the stop file {stop_file} is already there\n")
        return 1
    if scenario == "pr_fail":
        sys.stderr.write("error: no input device found\n")
        return 1
    sys.stderr.write(f"Power Reserve Test in {position} until the watch stops (stand-in)\n")
    length = float(os.environ.get("FAKE_TG_PR_S", "1"))
    started, last, stopped = time.monotonic(), -10.0, False
    while time.monotonic() - started < length:
        recorded = (time.monotonic() - started) * 100.0
        if stop_file is not None and Path(stop_file).exists():
            sys.stderr.write(f"stopped: {stop_file} appeared\n")
            stopped = True
            break
        if live_path and recorded - last >= 10.0:
            _write_live(live_path, _live_document(position, 288000, recorded, False, "ok", bph,
                                                  int(held) if held else None))
            last = recorded
        time.sleep(0.05)
    recorded = round((time.monotonic() - started) * 100.0 if stopped else length * 100.0, 1)
    if live_path:
        _write_live(live_path, _live_document(position, 288000, recorded, True, "ok", bph,
                                              int(held) if held else None))
    if scenario == "pr_none":
        return 0
    take = folder / f"2026-11-13T15-00-00_{position}"
    take.mkdir(parents=True, exist_ok=True)
    reserve = {
        "schema": "power-reserve/1",
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "position": position, "sound_kept": True,
        "ending": "by_hand" if stopped or _option(args, "--file") else "stopped",
        "first_beat_s": 0.2, "last_beat_s": recorded - 0.1, "run_s": recorded - 0.3,
        "pauses": [{"from_s": 40.0, "to_s": 75.5}],
        "hours": [
            {"hour": 0, "span_s": recorded - 0.3, "rate_s_per_day": -6.9, "amplitude_deg": 261.5,
             "beat_error_ms": 0.79, "beat_error_source": "unlock", "caveats": [], "read_s": recorded - 10.0},
            {"hour": 1, "span_s": 12.5, "rate_s_per_day": None, "amplitude_deg": None,
             "beat_error_ms": 0.4, "beat_error_source": "drop",
             "caveats": [{"code": "beat_error_from_drop"}], "read_s": 0.0},
        ],
    }
    (folder / "power-reserve.json").write_text(json.dumps(reserve), encoding="utf-8")
    document = {"schema": "timegrapher.record/2", "software": SOFTWARE,
                "input": {"files": [], "settings": {"bph": int(held) if held else None, "calibre": None,
                                                    "device": _option(args, "--device"),
                                                    "lift_deg": float(lift) if lift else 52.0,
                                                    "seconds": 288000.0}},
                "take": str(take), "library_watch": None, "session_file": str(folder / "session.toml"),
                "position": position, "wind_h": None, "seconds": 288000.0,
                "source": _option(args, "--file") or "Stand-in Microphone", "sample_rate": 48000,
                "check": {"watch_heard": True, "bph": bph}, "power_reserve": reserve}
    if CAN_STOP:
        document["stopped_early"] = stopped
    _print(document)
    return 0


def main(argv) -> int:
    scenario = os.environ.get("FAKE_TG_SCENARIO", "ok")
    if os.environ.get("FAKE_TG_ARGV_LOG"):
        with open(os.environ["FAKE_TG_ARGV_LOG"], "a", encoding="utf-8") as log:
            log.write(json.dumps(argv) + "\n")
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
        _print({"schema": "timegrapher.devices/1", "software": SOFTWARE, "devices": [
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
        sys.stderr.write(f"recording {position} for {seconds} s (stand-in)\n")
        if scenario == "fail":
            sys.stderr.write("error: no input device found\n")
            return 1
        if scenario == "garbage":
            sys.stdout.write("this is not json\n")
            return 0
        live_path = _option(args, "--live")
        if scenario == "slow":
            started = time.monotonic()
            length = float(os.environ.get("FAKE_TG_SLOW_S", "3"))
            last = -1.0
            while time.monotonic() - started < length:
                # The stand-in "records" ten times faster than the clock, so a short
                # test still sees the strip grow.
                recorded = min(float(seconds), (time.monotonic() - started) * 10.0)
                if live_path and recorded - last >= 1.0:
                    _write_live(live_path, _live_document(position, seconds, recorded, False, scenario,
                                                          int(os.environ.get("FAKE_TG_BPH", "28800"))))
                    last = recorded
                time.sleep(0.05)
        if live_path:
            _write_live(live_path, _live_document(position, seconds, float(seconds), True, scenario,
                                                  int(os.environ.get("FAKE_TG_BPH", "28800"))))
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
        found = int(os.environ.get("FAKE_TG_BPH", "28800"))
        _print({"schema": "timegrapher.record/2", "software": SOFTWARE, "take": str(take),
                "library_watch": None, "session_file": str(folder / "session.toml"),
                "position": position, "wind_h": None, "seconds": seconds,
                "check": {"watch_heard": heard, "bph": found if heard else None,
                          "rate_s_per_day": 5.9 if heard else None,
                          "amplitude_deg": 271.3 if heard else None,
                          "beat_error_ms": -0.31 if heard else None,
                          "clipping": {"samples": 0, "peak_dbfs": -6.0 if heard else -48.0}}})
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
            _print({"schema": "timegrapher.session/2", "software": SOFTWARE, "bph": None,
                    "lift_deg": 52.0, "readings": [],
                    "left_out": [{"file": ".", "position": WITSCHI[state["position"]], "start_s": 0,
                                  "why": "the settling time leaves nothing of this entry to read"}]})
            return 0
        seconds = state["seconds"]
        _print({"schema": "timegrapher.session/2", "software": SOFTWARE,
                "input": {"settings": {"calibre": None, "analysis_only": None}},
                "watch": None, "owner": None, "notes": None, "calibre": None,
                "bph": 28800, "lift_deg": state.get("lift") or 52.0,
                "readings": [{"position": WITSCHI[state["position"]], "wind_h": None, "bph": 28800,
                              "bph_set": None, "duration_s": float(seconds) + 0.02,
                              "date": "2026-11-13T15:00Z", "label": "stand-in", "notes": None,
                              "reference": None, "cycles": [], "shape": {"from_s": 20.0},
                              "measurement": _measurement(scenario, seconds, corrected,
                                                          state.get("lift") is not None)}],
                "left_out": [],
                "report": {"states": [], "findings": [], "isochronism": []}})
        return 0

    sys.stderr.write(f"stand-in timegrapher: unknown command {command}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
