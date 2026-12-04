# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""A Power Reserve run's own trend (0.8.0): the last hour in quarter minutes, and the
whole run in quarter hours.

Timegrapher's live file keeps its readings about once a second, but only the last few
minutes of them in full: past 300 points it drops every other point of the older half
(Timegrapher's docs/reference/agent-interface.md, `trend`). On a run of hours almost
every point it holds is from the last five minutes: a 41 minute run held one point
at 4 seconds and 244 from its last ten minutes, so a chart drawn from it is one long
straight line and then a dense scribble. Timegrapher after
1.1.0 (its #2320) keeps the whole take evenly instead, in at most 300 points: the first
reading of each step, the step starting at 1 second and doubling each time 300 would
be passed (8 seconds from 20 minutes, 1,024 from about 42 hours), the newest reading
always last. Neither is the trend the shop's chart wants, so the bridge keeps its own:

    recent   one point every STEP_S (15 seconds): the median of Timegrapher's readings
             in that quarter minute, for a little over the last hour (RECENT_S, 65
             minutes: at most 260 points). The shop's paper is an hour across and its
             line is a five minute average, so the five minutes more give every point
             on the paper its whole window (0.8.2).
    whole    one point every WHOLE_STEP_S (15 minutes): the median of the quarter
             minute points in that quarter hour, for the whole run: 320 for 80 hours.

A point is [t_s, rate_s_per_day, amplitude_deg, beat_error_ms], at the middle of its
stretch. Nothing is filled in or smoothed beyond that: each figure is a median of
readings Timegrapher gave.

What makes a point (0.8.2; before it a single reading did, so a run already under way
when its bench moved to 0.8.0 opened with a "quarter hour" made of one reading taken
four seconds in). A quarter minute's figure needs LEAST_READINGS readings of that
measure (a full one has about fifteen), and a quarter hour's needs
LEAST_QUARTER_MINUTES quarter minutes (a third of its sixty), in the spirit of
Timegrapher's own Read %. Below that the measure is None, and a stretch with no
measure at all leaves no point, so the chart shows the gap.

The beat error is a size (never signed): the shop shows it as one, and a median of
signed values would read near zero across a change of sign. It is also two different
measurements, from the unlock and, when that is lost, from the drop, and Timegrapher
says which with every reading. A quarter minute's beat error is never one median over
both: it is the median of its UNLOCK readings when it has LEAST_READINGS of them, and
of its drop readings only when it has not (0.8.2), which is Timegrapher's own rule for
one reading, the unlock where it was found. A quarter minute read mostly from the drop
still shows the unlock's figure if a third of it was read from the unlock; one read
from the drop shows the drop's.

That does not make the points agree, and 0.8.2's words said it did. On a watch whose
drop reads lower than its unlock, a quarter minute that falls to the drop sits lower
than its neighbours: on the shop's bench one with 4 unlock and 11 drop readings read
0.186 ms between neighbours of 0.327 and 0.329. That dip is the measurement, not the
mixing (one median over both read 0.212 there). The figure is honest; what a point
does not carry is which of the two it is, as an hour of a finished run does.

It is folded from the readings newer than the last one folded in: with each summary (every
15 seconds) and, since 0.9.1, about every half second between them (runs.Sampler). Up to
0.9.0 only the summary folded it, which was enough while Timegrapher kept well over the
last two minutes in full (1.1.0). After 1.1.0 only the newest reading is there for sure,
so a bridge that read the file every 15 seconds found 3 or 4 readings in a quarter minute
from about 10 minutes and none past 2 from about 20, too few for a point: the chart
froze, and from 85 minutes (RECENT_S) it was empty. Read every half second, every
reading is folded on either Timegrapher; a bridge that is not running leaves a gap. The
state is kept beside the run (FOLDER.bridge/trend.json), so the trend survives the
bridge being stopped and started again, as the run does.

Pure functions over a small dict; runs.py reads and writes the file.
"""

import json
import os
from pathlib import Path
from statistics import median

from .reading import number

STEP_S = 15.0             # one recent point: a quarter minute of Timegrapher's readings
RECENT_S = 3900.0         # the recent points kept: the last hour and five minutes more
WHOLE_STEP_S = 900.0      # one whole-run point: a quarter hour
MAX_RECENT = 260          # 65 minutes of quarter minutes
MAX_WHOLE = 330           # 80 hours of quarter hours is 320
LEAST_READINGS = 5        # a quarter minute's figure: at least this many readings of it
LEAST_QUARTER_MINUTES = 20    # a quarter hour's figure: at least a third of its quarter minutes
TREND_FILE = "trend.json"
VERSION = 2               # the state file's shape (0.8.2); a file of 0.8.0 or 0.8.1 has none
_DECIMALS = 3
_BOUNDS = ((-9999.0, 9999.0), (0.0, 400.0), (0.0, 100.0))    # the server's own bounds
_RATE, _AMPLITUDE, _UNLOCK, _DROP = 0, 1, 2, 3                # the lists of a quarter minute being filled


def new() -> dict:
    """A run's trend before any reading. `open` is the quarter minute being filled:
    its rates, its amplitudes, and its beat errors by where they were measured."""
    return {"v": VERSION, "last_t": -1.0, "key": None, "open": [[], [], [], []], "recent": [],
            "whole_key": None, "whole_open": [[], [], []], "whole": []}


def _figure(values: list, least: int):
    return round(median(values), _DECIMALS) if len(values) >= least else None


def _beat_error(unlock: list, drop: list):
    """A quarter minute's beat error: from the unlock where it has readings enough,
    else from the drop. Never one median over both."""
    return _figure(unlock if len(unlock) >= LEAST_READINGS else drop, LEAST_READINGS)


def _whole_point(key: int, opened: list):
    figures = [_figure(values, LEAST_QUARTER_MINUTES) for values in opened]
    if all(value is None for value in figures):
        return None
    return [round((key + 0.5) * WHOLE_STEP_S, 1), *figures]


def _close_whole(state: dict) -> None:
    """Close the quarter hour being filled: its point, if it has one, joins the whole run's."""
    if state["whole_key"] is not None:
        point = _whole_point(state["whole_key"], state["whole_open"])
        if point is not None:
            state["whole"].append(point)
            del state["whole"][:-MAX_WHOLE]
    state["whole_open"] = [[], [], []]


def _into_whole(state: dict, point: list) -> None:
    """A quarter minute's point goes into the quarter hour it lies in."""
    whole_key = int(point[0] // WHOLE_STEP_S)
    if state["whole_key"] is not None and whole_key != state["whole_key"]:
        _close_whole(state)
    state["whole_key"] = whole_key
    for index in range(3):
        if point[index + 1] is not None:
            state["whole_open"][index].append(point[index + 1])


def _close(state: dict) -> None:
    """Close the quarter minute being filled: its point, if it has one, joins the
    recent ones, and its figures go into the quarter hour being filled."""
    key, opened = state["key"], state["open"]
    if key is not None:
        figures = [_figure(opened[_RATE], LEAST_READINGS), _figure(opened[_AMPLITUDE], LEAST_READINGS),
                   _beat_error(opened[_UNLOCK], opened[_DROP])]
        if any(value is not None for value in figures):
            point = [round((key + 0.5) * STEP_S, 1), *figures]
            state["recent"].append(point)
            _into_whole(state, point)
    state["open"] = [[], [], [], []]


def fold(state: dict, document) -> dict:
    """Fold the readings in Timegrapher's live document that are newer than the last
    one folded in, and keep the recent points to RECENT_S. Returns `state`.
    A document that is not a live one, or holds no trend, changes nothing."""
    trend = document.get("trend") if isinstance(document, dict) and isinstance(document.get("trend"), dict) else {}
    times = trend.get("t_s") if isinstance(trend.get("t_s"), list) else []
    columns = [trend.get(name) if isinstance(trend.get(name), list) else []
               for name in ("rate", "amplitude", "beat_error")]
    sources = trend.get("beat_error_source") if isinstance(trend.get("beat_error_source"), list) else []
    for index, at in enumerate(times):
        t = number(at)
        if t is None or t < 0 or t <= state["last_t"]:
            continue
        key = int(t // STEP_S)
        if state["key"] is not None and key != state["key"]:
            _close(state)
            # A quarter hour is closed by time as well (0.8.5): before, only a later POINT
            # closed it, so one left open while Timegrapher heard beats with no figures for
            # over 65 minutes ended up in neither list.
            if state["whole_key"] is not None and int(key * STEP_S // WHOLE_STEP_S) != state["whole_key"]:
                _close_whole(state)
                state["whole_key"] = None
        state["key"] = key
        for which, column in enumerate(columns):
            value = number(column[index]) if index < len(column) else None
            if value is None:
                continue
            into = which
            if which == 2:
                value = abs(value)                  # a beat error is a size
                into = _DROP if (sources[index] if index < len(sources) else None) == "drop" else _UNLOCK
            low, high = _BOUNDS[which]
            if low <= value <= high:
                state["open"][into].append(value)
        state["last_t"] = t
    horizon = state["last_t"] - RECENT_S
    state["recent"] = [p for p in state["recent"] if p[0] >= horizon][-MAX_RECENT:]
    return state


def recent(state: dict) -> list:
    """A little over the last hour, a point a quarter minute, oldest first."""
    return [list(p) for p in state["recent"]]


def whole(state: dict) -> list:
    """The whole run so far, a point a quarter hour, oldest first."""
    return [list(p) for p in state["whole"]]


def _is_number(value) -> bool:
    return number(value) is not None


def _points(value) -> bool:
    return (isinstance(value, list)
            and all(isinstance(p, list) and len(p) == 4 and _is_number(p[0])
                    and all(x is None or _is_number(x) for x in p[1:]) for p in value))


def _lists(value, count: int) -> bool:
    return (isinstance(value, list) and len(value) == count
            and all(isinstance(v, list) and all(_is_number(x) for x in v) for v in value))


def _key(value) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)


def _well_formed(state) -> bool:
    """Whether a file read back is a trend as this module writes one: every key, and
    every value of the kind fold() counts on, so a damaged file is never folded."""
    if not isinstance(state, dict) or set(state) != set(new()) or state["v"] != VERSION:
        return False
    return (_key(state["key"]) and _key(state["whole_key"]) and _lists(state["open"], 4)
            and _lists(state["whole_open"], 3) and _points(state["recent"]) and _points(state["whole"])
            and _is_number(state["last_t"]))


def _from_before(state):
    """A state file of 0.8.0 or 0.8.1 as this one's, or None when it is not one.

    Those made a point from any reading at all, so their whole-run points cannot be
    told from thin ones (a run could open with a quarter hour made of one reading). The quarter minutes of the last hour are kept, and the quarter hours
    are made again from them with today's floor; older quarter hours are let go.
    """
    old = {"last_t", "key", "open", "recent", "whole_key", "whole_open", "whole"}
    if not isinstance(state, dict) or set(state) != old:
        return None
    if not (_key(state["key"]) and _lists(state["open"], 3) and _points(state["recent"])
            and _is_number(state["last_t"])):
        return None
    rates, amplitudes, beat_errors = state["open"]
    out = new()
    out.update(last_t=state["last_t"], key=state["key"], open=[rates, amplitudes, beat_errors, []])
    for point in state["recent"]:
        out["recent"].append(point)
        _into_whole(out, point)
    return out


class Unreadable(Exception):
    """The trend's file is there and cannot be read this instant (another program has
    it): not the same as no file. The file is left as it is, and tried again next time."""


def read(bridge_dir: Path) -> tuple:
    """(the run's trend as it was last saved, how it came): "" for the file as it is or
    for none yet, "older" for a file of 0.8.0 or 0.8.1 made into this shape, "damaged" for
    one that could not be used, where the trend starts again. A damaged file never stops
    a run. A file that is there but cannot be READ raises Unreadable (0.8.2): taking that
    for "no trend yet" made the trend again from Timegrapher's last minutes alone and
    saved it over the good file.

    The bytes are read first and only then taken for text (0.8.3). A file with one byte
    that is not UTF-8 raised a ValueError from the read itself, outside the handling of
    a damaged file: the caller sent Timegrapher's list without saving, so the damaged
    file was never replaced and the run's own trend was gone for the rest of the run."""
    path = Path(bridge_dir) / TREND_FILE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return new(), ""
    except OSError as exc:
        raise Unreadable(str(exc)) from exc
    try:
        state = json.loads(raw.decode("utf-8"))
    except ValueError:
        return new(), "damaged"
    if _well_formed(state):
        return state, ""
    made = _from_before(state)
    return (made, "older") if made else (new(), "damaged")


def load(bridge_dir: Path) -> dict:
    """The run's trend as read() gives it, without the word on how it came."""
    return read(bridge_dir)[0]


def save(bridge_dir: Path, state: dict) -> bool:
    """Keep the run's trend beside it. Says whether it was kept: a disk that refuses
    is not the run's trouble, but a trend that was not kept is not sent either."""
    path = Path(bridge_dir) / TREND_FILE
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(state) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError:
        return False
    return True
