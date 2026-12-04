# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The live view: Timegrapher's live file, translated for the shop's server.

While it records, Timegrapher keeps its latest readings in a file the bridge
names (`record ... --live FILE`), replaced whole about once a second: the
paper strip's beats for the last 30 seconds and the running figures. The
bridge reads that file while it tells the server the bench is still listening,
and sends a small translation along, so the back office can draw the strip a
second or two behind the watch.

The server never reads Timegrapher's format: this module is the one place that
does (reading.py is the other, for the finished reading). Source: Timegrapher
v1.0.1, docs/reference/agent-interface.md, the `timegrapher.live/1` document.

What is sent is numbers only, and bounded:

    recorded_s, beats_heard, watch_heard
    rate_s_per_day, amplitude_deg, beat_error_ms, beat_error_source, bph
    period_ms          the beat's period at the beat rate being listened for
    strip              the last 30 seconds of beats, each [time_s, lead_ms, side]:
                       lead_ms is how early the beat came against a clock at the
                       beat rate (early is positive), side is 0 or 1 for the two
                       beats of the escapement

The same two rules as everywhere else: a figure Timegrapher did not give is left
out (it gives none until enough beats are heard, and none when no regular beat
is found), and only a finite number is a number.

The running figures are Timegrapher's own live reading: an average over its
last 10 seconds, on the sound card's own clock. They are a view while the bench
listens. The reading the server stores comes from the session report, after the
take, and that is the one that carries the clock correction.
"""

import json
from pathlib import Path

from .reading import _beat_error, number

MAX_BEATS = 400            # 30 seconds at 36,000 bph is 300
_DECIMALS = 3


def from_timegrapher(document) -> dict | None:
    """The live update to send, or None when the document is not a live one."""
    if not isinstance(document, dict):
        return None
    if not str(document.get("schema") or "").startswith("timegrapher.live/"):
        return None
    reading = document.get("reading") if isinstance(document.get("reading"), dict) else {}
    strip = document.get("strip") if isinstance(document.get("strip"), dict) else {}

    out = {}
    recorded = number(document.get("recorded_s"))
    if recorded is not None and recorded >= 0:
        out["recorded_s"] = round(recorded, 1)
    heard_beats = number(document.get("beats_heard"))
    if heard_beats is not None and heard_beats >= 0:
        out["beats_heard"] = int(heard_beats)
    heard = reading.get("watch_heard")
    if isinstance(heard, bool):
        out["watch_heard"] = heard

    if heard is not False:
        rate = number(reading.get("rate_s_per_day"))
        if rate is not None:
            out["rate_s_per_day"] = round(rate, 2)
        amplitude = number(reading.get("amplitude_deg"))
        if amplitude is not None:
            out["amplitude_deg"] = round(amplitude, 1)
        beat_error, source = _beat_error(reading)
        if beat_error is not None:
            out["beat_error_ms"] = round(beat_error, _DECIMALS)
            out["beat_error_source"] = source
    bph = number(reading.get("bph"))
    if bph is not None and bph > 0:
        out["bph"] = int(round(bph))
    period = number(strip.get("period_s"))
    if period is not None and period > 0:
        out["period_ms"] = round(period * 1000.0, _DECIMALS)

    beats = []
    for beat in strip.get("beats") if isinstance(strip.get("beats"), list) else []:
        if not isinstance(beat, (list, tuple)) or len(beat) < 3:
            continue
        at, lead, side = number(beat[0]), number(beat[1]), number(beat[2])
        if at is None or lead is None or side is None or at < 0:
            continue
        beats.append([round(at, _DECIMALS), round(lead, _DECIMALS), 1 if side else 0])
    out["strip"] = beats[-MAX_BEATS:]
    return out


def read(path: Path) -> dict | None:
    """The live update in Timegrapher's live file right now, or None when there
    is none to send: the file is not there yet, is being replaced this instant,
    or holds something else. Never raises: the live view is a view, and a take
    must not stop over it."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return from_timegrapher(document)


# ─── A Power Reserve run's summary (0.5.0) ───
# At the back office's pace while a run records, the server is sent the latest reading and
# the trend of the run so far, each point [t_s, rate_s_per_day, amplitude_deg,
# beat_error_ms] (Timegrapher keeps at most 300, older ones thinned). No strip:
# a run lasts hours, and the card shows the latest figures. `done` says the
# recording has ended and Timegrapher is reading the take.
# Timegrapher's list is NOT the whole run: past 300 points Timegrapher 1.1.0 drops
# every other point of the older half, so on a long run it holds the run's first
# point and about its last eleven minutes; after 1.1.0 (its #2320) it holds the
# whole take evenly, one reading a step, the step doubling as the take grows (8
# seconds from 20 minutes). Since 0.8.0 the trend that is SENT to a server
# that draws it is the bridge's own (trend.py: a little over the last hour in
# quarter minutes and the whole run in quarter hours); runs.summary puts it in
# place of the list built here, which goes to an older server and stays the
# fallback when the run's own cannot be kept.

MAX_TREND = 300


def _column(trend: dict, name: str, length: int) -> list:
    values = trend.get(name) if isinstance(trend.get(name), list) else []
    values = values[:length] + [None] * (length - len(values))
    out = []
    for value in values:
        figure = number(value)
        out.append(None if figure is None else round(figure, _DECIMALS))
    return out


def summary_from_timegrapher(document) -> dict | None:
    """A run's summary to send, or None when the document is not a live one."""
    view = from_timegrapher(document)
    if view is None:
        return None
    out = {key: value for key, value in view.items() if key not in ("strip", "period_ms")}
    out["done"] = document.get("done") is True
    trend = document.get("trend") if isinstance(document.get("trend"), dict) else {}
    times = trend.get("t_s") if isinstance(trend.get("t_s"), list) else []
    rates = _column(trend, "rate", len(times))
    amplitudes = _column(trend, "amplitude", len(times))
    beat_errors = _column(trend, "beat_error", len(times))
    points = []
    for index, at in enumerate(times):
        t = number(at)
        if t is None or t < 0:
            continue
        amplitude = amplitudes[index]
        if amplitude is not None and not 0 <= amplitude <= 400:
            amplitude = None
        rate = rates[index] if rates[index] is not None and abs(rates[index]) <= 9999 else None
        beat_error = beat_errors[index] if beat_errors[index] is not None and abs(beat_errors[index]) <= 100 else None
        points.append([round(t, 1), rate, amplitude, beat_error])
    out["trend"] = points[-MAX_TREND:]
    return out


def read_document(path: Path):
    """Timegrapher's live document as it is in the file right now, or None when it
    cannot be read this instant (as read() says). 0.8.0: the run's own trend is
    folded from it (trend.py)."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_summary(path: Path) -> dict | None:
    """The summary in a run's live file right now, or None (as read() does)."""
    return summary_from_timegrapher(read_document(path))
