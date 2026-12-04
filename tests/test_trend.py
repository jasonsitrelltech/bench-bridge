# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""A Power Reserve run's own trend (0.8.0), trend.py.

What these hold:

  * a recent point is the median of a quarter minute of Timegrapher's readings, at the
    middle of that quarter minute; the quarter minute still being filled is not a point;
  * only readings newer than the last one folded in are taken, so reading the same live
    file again, or one that overlaps, adds nothing twice;
  * a beat error is a size; a measure with too few readings in a quarter minute is None,
    and a quarter minute with no measure at all leaves no point; a figure out of the
    server's bounds, or that is not a number, is left out;
  * what makes a point (0.8.2): five readings a quarter minute and a third of its quarter
    minutes a quarter hour, so a run already under way when its bench was updated no
    longer opens with a "quarter hour" made of one reading;
  * a quarter minute's beat error comes from the unlock where it has readings enough, and
    from the drop only where it has not (0.8.2): one median over both dipped where the
    source changed;
  * read every 30 seconds from a live file thinned the way Timegrapher thins it, the
    recent points are the last 65 minutes, 15 seconds apart, and the whole run is there
    in quarter hours, while Timegrapher's own list holds almost nothing but its last
    minutes;
  * the state is kept in a file beside the run and read back; a file that is missing or
    damaged starts again; a file of 0.8.0 or 0.8.1 keeps its last hour and has its quarter
    hours made again with the floor; a file that is there and cannot be read is left alone
    (0.8.2), and a trend that could not be kept is said so.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401
from bench_bridge import trend


def live_document(times, rate=None, amplitude=None, beat_error=None, source=None):
    """A live document's trend, as Timegrapher writes it: columns of the same length."""
    times = list(times)
    count = len(times)
    return {"schema": "timegrapher.live/1", "trend": {
        "t_s": times,
        "rate": list(rate) if rate is not None else [5.0] * count,
        "amplitude": list(amplitude) if amplitude is not None else [270.0] * count,
        "beat_error": list(beat_error) if beat_error is not None else [0.4] * count,
        "beat_error_source": list(source) if source is not None else ["unlock"] * count,
    }}


def thinned(total_s, figure=lambda t: (5.0, 270.0, 0.4), read_every=30):
    """Play a run of `total_s` seconds the way Timegrapher keeps its live trend (a
    reading a second; past 300 points every other point of the older half is dropped)
    and yield the live document as the bridge would read it every `read_every` seconds."""
    points = []
    for t in range(1, total_s + 1):
        points.append(t)
        if len(points) > 300:
            half = len(points) // 2
            points = points[:half][::2] + points[half:]
        if t % read_every == 0 or t == total_s:
            figures = [figure(p) for p in points]
            yield live_document(points, [f[0] for f in figures], [f[1] for f in figures],
                                [f[2] for f in figures])


class TestAQuarterMinute(unittest.TestCase):
    def test_a_point_is_the_median_of_its_readings_at_the_middle_of_the_quarter_minute(self):
        times = list(range(0, 31))                       # seconds 0 to 30: two quarter minutes and one reading more
        rates = [5.0] * 15 + [7.0] * 15 + [9.0]
        rates[3] = 400.0                                 # one wild reading does not move a median
        state = trend.fold(trend.new(), live_document(times, rate=rates))
        self.assertEqual(trend.recent(state), [[7.5, 5.0, 270.0, 0.4], [22.5, 7.0, 270.0, 0.4]])
        # The quarter minute still being filled (30 to 45 s) is not a point yet.
        self.assertEqual(state["key"], 2)
        self.assertEqual(state["open"][0], [9.0])

    def test_only_newer_readings_are_folded(self):
        first = live_document(range(0, 40))
        state = trend.fold(trend.new(), first)
        again = trend.fold(json.loads(json.dumps(state)), first)
        self.assertEqual(again, state)                   # the same file read twice adds nothing
        later = trend.fold(state, live_document(range(20, 70)))   # the next read overlaps the last
        self.assertEqual([p[0] for p in trend.recent(later)], [7.5, 22.5, 37.5, 52.5])
        self.assertEqual(later["last_t"], 69)

    def test_a_beat_error_is_a_size_and_what_was_not_read_is_none_or_no_point(self):
        times = list(range(0, 61))
        beat_error = [-0.4] * 15 + [0.4] * 15 + [None] * 15 + [0.4] * 16
        rate = [5.0] * 30 + [None] * 15 + [5.0] * 16
        amplitude = [270.0] * 30 + [None] * 15 + [270.0] * 16
        state = trend.fold(trend.new(), live_document(times, rate, amplitude, beat_error))
        points = trend.recent(state)
        # Signed -0.4 is drawn as 0.4, and the quarter minute with no reading at all
        # (30 to 45 s) leaves no point, so the chart shows the gap.
        self.assertEqual(points, [[7.5, 5.0, 270.0, 0.4], [22.5, 5.0, 270.0, 0.4], [52.5, 5.0, 270.0, 0.4]])
        # One measure missing in a quarter minute is None there; the others stay.
        some = trend.fold(trend.new(), live_document(range(0, 16), rate=[None] * 16))
        self.assertEqual(trend.recent(some), [[7.5, None, 270.0, 0.4]])

    def test_junk_and_figures_out_of_bounds_are_left_out(self):
        good = list(range(0, 5))
        document = live_document(good + [5, 6, "x", None, -5, 16],
                                 rate=[5.0] * 5 + [99999.0, float("nan"), 5.0, 5.0, 5.0, 5.0],
                                 amplitude=[270.0] * 5 + [999.0, "wide", 270.0, 270.0, 270.0, 270.0],
                                 beat_error=[0.4] * 5 + [-500.0, True, 0.4, 0.4, 0.4, 0.4])
        state = trend.fold(trend.new(), document)
        self.assertEqual(trend.recent(state), [[7.5, 5.0, 270.0, 0.4]])
        # A figure out of bounds is not a reading at all (the shop's server refuses a whole
        # summary for one such point). Four good readings and six out of bounds are four
        # readings: too few for a figure, so no point. Left in, the wild value would be the
        # median of the ten. (With five good ones first, as this test stood in 0.8.2, the
        # median was the same with or without the check, and the test could not fail.)
        times = list(range(0, 10)) + [16]
        wild = live_document(times, rate=[5.0] * 4 + [99999.0] * 6 + [5.0],
                             amplitude=[270.0] * 4 + [999.0] * 6 + [270.0],
                             beat_error=[0.4] * 4 + [-500.0] * 6 + [0.4])
        self.assertEqual(trend.recent(trend.fold(trend.new(), wild)), [])
        # One measure out of bounds leaves the other two their figures.
        one = live_document(times, rate=[5.0] * 4 + [-99999.0] * 6 + [5.0])
        self.assertEqual(trend.recent(trend.fold(trend.new(), one)), [[7.5, None, 270.0, 0.4]])
        for not_a_trend in (None, {}, {"trend": "soon"}, {"trend": {"t_s": "many"}}, [1, 2, 3]):
            self.assertEqual(trend.fold(trend.new(), not_a_trend), trend.new())
        # Columns shorter than the times: the figures that are there are taken.
        short = {"trend": {"t_s": list(range(0, 16)), "rate": [5.0] * 6}}
        self.assertEqual(trend.recent(trend.fold(trend.new(), short)), [[7.5, 5.0, None, None]])


class TestWhatMakesAPoint(unittest.TestCase):
    """0.8.2. Before it one reading made a point: on two tests,
    each already under way when its bench moved to 0.8.0, the whole run opened with
    [450.0, 5.92, 271.86, 0.389], a "quarter hour" made of the one reading taken four
    seconds in, and the last hour held points from one or two thinned readings, one of
    them an outlier of -2.2 s/d beside neighbours of 6.7 and 9.1."""

    def test_a_quarter_minute_needs_five_readings_of_a_measure(self):
        self.assertEqual(trend.LEAST_READINGS, 5)
        # Four readings in the first quarter minute, five in the second.
        four_then_five = live_document([0, 3, 6, 9, 15, 17, 19, 21, 23, 30])
        self.assertEqual(trend.recent(trend.fold(trend.new(), four_then_five)), [[22.5, 5.0, 270.0, 0.4]])
        # Enough of one measure and too few of another: the point is there, with a None.
        times = list(range(0, 16))
        thin_rate = live_document(times, rate=[5.0] * 4 + [None] * 12)
        self.assertEqual(trend.recent(trend.fold(trend.new(), thin_rate)), [[7.5, None, 270.0, 0.4]])

    def test_a_run_already_under_way_does_not_open_with_its_one_old_reading(self):
        # What Timegrapher holds 20 minutes into a run: the reading at 4 s, then about its
        # last eleven minutes, the older of them thinned to one in 30 to 75 seconds.
        old = [4] + [540 + 60 * n for n in range(4)] + list(range(900, 1201))
        state = trend.fold(trend.new(), live_document(old))
        times = [p[0] for p in trend.recent(state)]
        self.assertEqual(times[0], 907.5)                # nothing from the lone readings before
        self.assertEqual({round(b - a, 1) for a, b in zip(times, times[1:])}, {15.0})
        self.assertEqual(trend.whole(state), [])         # and no quarter hour made of them

    def test_a_quarter_hour_needs_a_third_of_its_quarter_minutes(self):
        self.assertEqual(trend.LEAST_QUARTER_MINUTES, 20)
        state = trend.new()
        # 19 quarter minutes of the first quarter hour, all of the second, one of the third.
        seconds = list(range(0, 19 * 15)) + list(range(900, 1800)) + list(range(1800, 1816))
        trend.fold(state, live_document(seconds))
        self.assertEqual(trend.whole(state), [[1350.0, 5.0, 270.0, 0.4]])
        # A measure with too few quarter minutes is None in the quarter hour's point.
        rate = [5.0] * (19 * 15) + [None] * (41 * 15) + [5.0] * 16
        some = trend.fold(trend.new(), live_document(range(0, 916), rate=rate))
        self.assertEqual(trend.whole(some), [[450.0, None, 270.0, 0.4]])


class TestTheBeatErrorsSource(unittest.TestCase):
    """0.8.2. The unlock figure and the drop figure are two measurements (0.39 and 0.31
    ms on the shop's bench). One median over a quarter minute holding 4 unlock and 11
    drop readings came out 0.212 between neighbours of 0.33 to 0.40: a dip made by the
    change of source."""

    def test_a_quarter_minute_is_read_from_the_unlock_where_it_has_readings_enough(self):
        times = list(range(0, 61))
        beat_error = ([0.39] * 15                         # all from the unlock
                      + [0.39] * 5 + [0.21] * 10          # a third from the unlock: still the unlock's
                      + [0.39] * 4 + [0.21] * 11          # four from the unlock are too few: the drop's
                      + [0.21] * 15                       # all from the drop
                      + [0.39])
        source = (["unlock"] * 15 + ["unlock"] * 5 + ["drop"] * 10 + ["unlock"] * 4 + ["drop"] * 11
                  + ["drop"] * 15 + ["unlock"])
        state = trend.fold(trend.new(), live_document(times, beat_error=beat_error, source=source))
        # One median over both would have said 0.21 for the second quarter minute too.
        self.assertEqual([p[3] for p in trend.recent(state)], [0.39, 0.39, 0.21, 0.21])

    def test_a_quarter_minute_that_falls_to_the_drop_reads_what_the_drop_reads(self):
        # 0.8.3, words only. 0.8.2 said this rule cured the dips; it does not, and should
        # not. On one run, 1447.5 s into it, a quarter minute with
        # 4 unlock and 11 drop readings read 0.186 ms between neighbours of 0.327 and 0.329:
        # on that watch the drop reads lower than the unlock. The figure is the drop's own
        # median, honestly; a point does not say which of the two it is.
        times = list(range(0, 46))
        beat_error = [0.327] * 15 + [0.33] * 4 + [0.186] * 11 + [0.329] * 15 + [0.329]
        source = ["unlock"] * 15 + ["unlock"] * 4 + ["drop"] * 11 + ["unlock"] * 15 + ["unlock"]
        state = trend.fold(trend.new(), live_document(times, beat_error=beat_error, source=source))
        self.assertEqual([p[3] for p in trend.recent(state)], [0.327, 0.186, 0.329])
        self.assertEqual(len(trend.recent(state)[1]), 4)      # [t, rate, amplitude, beat error]: no source

    def test_too_few_of_either_is_no_beat_error_and_an_unnamed_source_counts_as_the_unlock(self):
        times = list(range(0, 31))
        beat_error = [0.39] * 4 + [0.31] * 4 + [None] * 7 + [0.5] * 15 + [0.5]
        source = ["unlock"] * 4 + ["drop"] * 4 + [None] * 7 + [None] * 15 + [None]
        state = trend.fold(trend.new(), live_document(times, beat_error=beat_error, source=source))
        # Four and four: eight readings, but not five of one measurement.
        self.assertEqual([p[3] for p in trend.recent(state)], [None, 0.5])
        # A live document with no source column at all: every reading counts as the unlock.
        plain = {"trend": {"t_s": list(range(0, 16)), "beat_error": [0.4] * 16}}
        self.assertEqual(trend.recent(trend.fold(trend.new(), plain)), [[7.5, None, None, 0.4]])


class TestAWholeRun(unittest.TestCase):
    def test_the_last_65_minutes_in_quarter_minutes_and_the_whole_run_in_quarter_hours(self):
        # Three hours, read every 30 s from a list thinned as Timegrapher thins it; the
        # amplitude falls a degree every ten minutes so the points can be told apart.
        figure = lambda t: (5.0, 300.0 - t / 600.0, 0.4)  # noqa: E731
        state = trend.new()
        last = None
        for last in thinned(3 * 3600, figure):
            trend.fold(state, last)
        recent, whole = trend.recent(state), trend.whole(state)
        # The last 65 minutes, evenly, a point every 15 seconds, and no more than 260:
        # the shop's paper is an hour across and its line looks five minutes back.
        self.assertEqual((trend.RECENT_S, trend.MAX_RECENT), (3900.0, 260))
        self.assertEqual(len(recent), 260)
        self.assertEqual({round(b[0] - a[0], 1) for a, b in zip(recent, recent[1:])}, {15.0})
        self.assertGreaterEqual(recent[0][0], 3 * 3600 - 3900 - 15)
        self.assertAlmostEqual(recent[-1][2], 300.0 - (3 * 3600 - 22.5) / 600.0, places=1)
        # The whole run from its first quarter hour, a point every 15 minutes: all twelve, the
        # last closed by the reading at 3:00:00, the first after it (0.8.5; before, a quarter
        # hour waited for a later POINT, and the last stayed open).
        self.assertEqual([p[0] for p in whole], [450.0 + 900.0 * n for n in range(12)])
        self.assertAlmostEqual(whole[0][2], 300.0 - 450.0 / 600.0, places=1)
        self.assertAlmostEqual(whole[-1][2], 300.0 - (11 * 900 + 450) / 600.0, places=1)
        # Timegrapher's own list, meanwhile, is almost all from its last ten minutes:
        # the reason the bridge keeps its own.
        times = last["trend"]["t_s"]
        self.assertLessEqual(len(times), 300)
        self.assertGreater(len([t for t in times if t > 3 * 3600 - 600]), len(times) - 10)

    def test_a_quarter_hour_is_closed_by_time_when_no_point_follows(self):
        # 0.8.5. A quarter hour was closed only by a later POINT: while Timegrapher heard
        # beats with no figures (a watch running down), the last quarter hour stayed open,
        # and after 65 minutes it was in neither list.
        count = 2000
        rate = [5.0] * 900 + [None] * (count - 900)
        amplitude = [270.0] * 900 + [None] * (count - 900)
        beat_error = [0.4] * 900 + [None] * (count - 900)
        state = trend.fold(trend.new(), live_document(range(count), rate, amplitude, beat_error))
        self.assertEqual(trend.whole(state), [[450.0, 5.0, 270.0, 0.4]])
        self.assertIsNone(state["whole_key"])
        # Figures again later: the next quarter hour opens as usual.
        more = trend.fold(state, live_document(range(count, count + 1900)))
        self.assertEqual([p[0] for p in trend.whole(more)], [450.0, 2250.0, 3150.0])

    def test_the_recent_points_are_kept_by_time_not_only_by_their_number(self):
        # Sound heard for a quarter minute in every minute: 65 minutes hold 64 points and
        # the one being filled. The points older than that go, though there are far fewer
        # than the cap of 260.
        seconds = [t for t in range(0, 3 * 3600) if t % 60 < 15]
        state = trend.fold(trend.new(), live_document(seconds))
        recent = trend.recent(state)
        self.assertLess(len(recent), trend.MAX_RECENT)
        self.assertGreaterEqual(recent[0][0], state["last_t"] - trend.RECENT_S)
        self.assertLess(recent[0][0], state["last_t"] - trend.RECENT_S + 60)
        self.assertEqual(len(recent), 64)

    def test_a_bridge_that_was_away_leaves_a_gap_never_a_made_up_point(self):
        state = trend.new()
        documents = list(thinned(40 * 60))
        for document in documents[:20]:                 # the first ten minutes
            trend.fold(state, document)
        trend.fold(state, documents[-1])                # then nothing until the fortieth
        times = [p[0] for p in trend.recent(state)]
        steps = [round(b - a, 1) for a, b in zip(times, times[1:])]
        self.assertGreater(max(steps), 15.0)            # the stretch it was away is not filled in
        # No point stands on a reading or two of that stretch: what is there is whole
        # quarter minutes (before it went) and the last minutes Timegrapher still held.
        away = [t for t in times if 620 < t < 40 * 60 - 700]
        self.assertEqual(away, [])
        self.assertTrue(all(p[1] == 5.0 and p[2] == 270.0 for p in trend.recent(state)))

    def test_the_whole_run_never_grows_past_its_cap(self):
        state = trend.new()
        state["whole"] = [[450.0 + 900.0 * n, 5.0, 270.0, 0.4] for n in range(trend.MAX_WHOLE)]
        state["whole_key"] = trend.MAX_WHOLE
        state["whole_open"] = [[5.0] * 20, [270.0] * 20, [0.4] * 20]
        trend._close_whole(state)
        self.assertEqual(len(state["whole"]), trend.MAX_WHOLE)
        self.assertEqual(state["whole"][-1][0], (trend.MAX_WHOLE + 0.5) * 900.0)


class TestTheFile(unittest.TestCase):
    def test_it_is_kept_beside_the_run_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state = trend.fold(trend.new(), live_document(range(0, 100)))
            self.assertIs(trend.save(folder, state), True)
            raw = (folder / trend.TREND_FILE).read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(trend.load(folder), state)
            # Carried on after a restart: the next read folds only what is newer.
            carried = trend.fold(trend.load(folder), live_document(range(50, 130)))
            self.assertEqual([p[0] for p in trend.recent(carried)][-2:], [97.5, 112.5])

    def test_a_missing_or_damaged_file_starts_again_and_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(trend.load(folder), trend.new())
            self.assertEqual(trend.load(folder / "no-such-folder"), trend.new())
            for junk in ("not json", "[]", '{"recent": []}', '{"last_t": "x"}',
                         json.dumps({**trend.new(), "recent": [[1, 2]]}),
                         json.dumps({**trend.new(), "open": []}),
                         json.dumps({**trend.new(), "open": [[], [], []]}),        # the shape before 0.8.2, under this one's "v"
                         json.dumps({**trend.new(), "v": 3}),
                         # every value fold() counts on is checked, so a damaged file is never folded
                         json.dumps({**trend.new(), "key": "4"}), json.dumps({**trend.new(), "key": -1}),
                         json.dumps({**trend.new(), "whole_key": 1.5}), json.dumps({**trend.new(), "key": True}),
                         json.dumps({**trend.new(), "open": [["x"], [], [], []]}),
                         json.dumps({**trend.new(), "whole_open": [[], [None], []]}),
                         json.dumps({**trend.new(), "recent": [["7.5", 1, 2, 3]]}),
                         json.dumps({**trend.new(), "whole": [[450.0, "x", 2, 3]]}),
                         json.dumps({**trend.new(), "last_t": True})):
                (folder / trend.TREND_FILE).write_text(junk, encoding="utf-8")
                self.assertEqual(trend.load(folder), trend.new(), junk)
                self.assertEqual(trend.read(folder), (trend.new(), "damaged"), junk)
            # 0.8.3. Bytes that are not text at all: reading them as text raised from the
            # read itself, past the handling of a damaged file, so the caller never saved and
            # the file was never replaced. (This test only ever wrote text.)
            for raw in (b"\xff\xfe{\x00", b"{\"v\": 2, \"last_t\": \x80}", b"\x00" * 64, b""):
                (folder / trend.TREND_FILE).write_bytes(raw)
                self.assertEqual(trend.read(folder), (trend.new(), "damaged"), raw)
            # How a file came: none yet and a good one say nothing.
            (folder / trend.TREND_FILE).unlink()
            self.assertEqual(trend.read(folder), (trend.new(), ""))
            good = trend.fold(trend.new(), live_document(range(0, 100)))
            trend.save(folder, good)
            self.assertEqual(trend.read(folder), (good, ""))

    def test_a_file_that_is_there_and_cannot_be_read_is_not_no_trend(self):
        # 0.8.2. Another program holding trend.json for a moment was taken for "no trend
        # yet": the trend was made again from Timegrapher's last minutes alone and saved
        # over the good file (three hours in: 36 points and two quarter hours where there
        # had been 240 and 12, and nothing said).
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = trend.fold(trend.new(), live_document(range(0, 2000)))
            trend.save(folder, good)
            kept = (folder / trend.TREND_FILE).read_bytes()
            with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("in use")):
                with self.assertRaises(trend.Unreadable):
                    trend.load(folder)
            self.assertEqual((folder / trend.TREND_FILE).read_bytes(), kept)
            self.assertEqual(trend.load(folder), good)

    def test_a_trend_that_could_not_be_kept_is_said_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIs(trend.save(Path(tmp) / "no-such-folder", trend.new()), False)
            with mock.patch("os.replace", side_effect=PermissionError("in use")):
                self.assertIs(trend.save(Path(tmp), trend.new()), False)

    def test_a_file_of_0_8_1_keeps_its_last_hour_and_has_its_quarter_hours_made_again(self):
        # As two real tests' files stood: a whole run that opens with a
        # "quarter hour" made of one reading, then real ones, and 70 minutes of quarter
        # minutes in the last-hour list.
        recent = [[7.5 + 15.0 * n, 5.0, 270.0, 0.4] for n in range(401, 680)]      # 6022.5 s to 10192.5 s
        before = {"last_t": 10215.0, "key": 681, "open": [[5.0, 5.0], [270.0], [0.4]], "recent": recent,
                  "whole_key": 11, "whole_open": [[5.0], [270.0], [0.4]],
                  "whole": [[450.0, 5.92, 271.86, 0.389], [5850.0, 6.1, 268.0, 0.4], [6750.0, 5.0, 270.0, 0.4]]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / trend.TREND_FILE).write_text(json.dumps(before), encoding="utf-8")
            state = trend.load(folder)
            self.assertEqual(trend.read(folder)[1], "older")       # said once in the log by runs.summary
        self.assertEqual(state["v"], trend.VERSION)
        self.assertEqual((state["last_t"], state["key"]), (10215.0, 681))
        self.assertEqual(state["open"], [[5.0, 5.0], [270.0], [0.4], []])
        self.assertEqual(state["recent"], recent)
        # The quarter hours the last hour's points fill are made again, with the floor: the
        # first (6300 to 7200 s) holds 60 of them, the last (9900 to 10800) is still open.
        # The lone point at 450 s is gone, and so is 5850 (only 19 of its quarter minutes).
        self.assertEqual([p[0] for p in state["whole"]], [6750.0, 7650.0, 8550.0, 9450.0])
        self.assertEqual(state["whole_key"], 11)
        self.assertEqual(len(state["whole_open"][0]), 20)
        # It folds on from there like any other.
        trend.fold(state, live_document(range(10216, 10900)))
        self.assertEqual(trend.whole(state)[-1][0], 10350.0)
        # Something that only looks like one is not taken for one.
        for near in ({**before, "extra": 1}, {**before, "open": [[], []]}, {**before, "recent": [[1, 2]]},
                     {**before, "last_t": None}):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / trend.TREND_FILE).write_text(json.dumps(near), encoding="utf-8")
                self.assertEqual(trend.load(Path(tmp)), trend.new())


if __name__ == "__main__":
    unittest.main()
