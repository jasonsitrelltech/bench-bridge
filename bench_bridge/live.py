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
v1.0.1, docs/reference/agent-interface.md, the `timegrapher.live/1` document,
which Open Timegrapher 1.2.0 still writes, with fields only added.

What is sent is numbers only, and bounded:

    recorded_s, beats_heard, watch_heard
    rate_s_per_day, amplitude_deg, beat_error_ms, beat_error_source, bph
    bph_measured       the beat rate heard, as Timegrapher 1.2 gives it (0.9.6, below)
    bph_heard          the beat rate the watch is heard at, where Timegrapher says it
                       is not the rate the bench listens at (0.9.6, below)
    period_ms          the beat's period at the beat rate being listened for
    strip              the last 30 seconds of beats, each [time_s, lead_ms, side]:
                       lead_ms is how early the beat came against a clock at the
                       beat rate (early is positive), side is 0 or 1 for the two
                       beats of the escapement

The same two rules as everywhere else: a figure Timegrapher did not give is left
out (it gives none until enough beats are heard, and none when no regular beat
is found), and only a finite number is a number. And since 0.9.3 a running figure
outside what the shop's server keeps (FIGURE_BOUNDS) is left out too, never moved
to the bound, as a finished result's are (runs.py).

Open Timegrapher 1.2.0 gives no figures more often, mid-take and mid-run (its #2566,
#2738, #2720 and #2731): where no watch is heard, on only a second or two of beats
after a dropout (`fit_waiting`: a watch heard, `watch_heard` still true, and no
figures), and at a beat rate the watch does not beat at (#2338, #2656, #2843). Each
document is translated on its own, so such a reading is sent with no figures, never
with the last ones (the server replaces the view or summary it had whole).

The rate heard (0.9.6), two ways, each only as Timegrapher gives it, never worked out
here. `bph_measured` is the beat rate heard worked out by Timegrapher from the rate
(its #2223): given beside a rate, and without one only for a lock on Auto off every
standard rate. It is a figure like the others: sent as given (not rounded), withheld
with no regular beat. `bph_heard` is the rate Timegrapher names in its caveat
`set_rate_disagrees` (`heard`, a whole bph) where a rate set (here, the rate a Power
Reserve Test holds, runs.py) is not the one it hears: whether or not a rate is read at
the rate held, and whether or not a watch is heard there, since a watch held at a rate
it does not beat at is mostly heard as no regular beat at it, with no rate, for the
whole run. It goes as a whole number (rounded, should one ever come with a fraction: the
server takes only a whole number there, and one with a fraction would cost the whole
view), so the back office can say what the watch beats at. A server that does not know
either drops it (unknown fields are ignored).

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
# What the shop's server keeps of each running figure (0.9.3), as for a finished result's
# hours (runs._HOUR_BOUNDS) and the trend's points (trend._BOUNDS). The server drops a whole
# view or summary that holds one figure outside them, so before, one such figure (an
# amplitude past 400 degrees, read with too high a lift angle, say) stopped the strip for
# the rest of a check, and left a running test's card on its old figures and trend.
FIGURE_BOUNDS = {"rate_s_per_day": (-9999.0, 9999.0), "amplitude_deg": (0.0, 400.0),
                 "beat_error_ms": (-100.0, 100.0), "bph": (3600, 144000)}


def _figure(value, name: str, digits: int | None):
    """A running figure as it is sent: rounded (not with digits None), or None when it is not
    a finite number or is outside what the server keeps (left out, never moved to the bound)."""
    figure = number(value)
    if figure is None:
        return None
    if digits is not None:
        figure = round(figure, digits)
    low, high = FIGURE_BOUNDS[name]
    return figure if low <= figure <= high else None


def heard_rate(reading) -> int | None:
    """The beat rate Timegrapher names as heard where it is not the rate listened at (0.9.6):
    the `heard` of its caveat `set_rate_disagrees`, as a whole bph the server keeps, else None.
    Only that caveat names it; nothing is worked out here."""
    caveats = reading.get("caveats") if isinstance(reading, dict) else None
    for caveat in caveats if isinstance(caveats, list) else []:
        if isinstance(caveat, dict) and caveat.get("code") == "set_rate_disagrees":
            heard = _figure(caveat.get("heard"), "bph", 0)
            return None if heard is None else int(heard)
    return None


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
        rate = _figure(reading.get("rate_s_per_day"), "rate_s_per_day", 2)
        if rate is not None:
            out["rate_s_per_day"] = rate
        amplitude = _figure(reading.get("amplitude_deg"), "amplitude_deg", 1)
        if amplitude is not None:
            out["amplitude_deg"] = amplitude
        beat_error, source = _beat_error(reading)
        beat_error = _figure(beat_error, "beat_error_ms", _DECIMALS)
        if beat_error is not None:
            out["beat_error_ms"] = beat_error
            out["beat_error_source"] = source
        measured = _figure(reading.get("bph_measured"), "bph", None)
        if measured is not None:
            out["bph_measured"] = measured
    bph = _figure(reading.get("bph"), "bph", 0)
    if bph is not None:
        out["bph"] = int(bph)
    heard_at = heard_rate(reading)
    if heard_at is not None:
        out["bph_heard"] = heard_at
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
