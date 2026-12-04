# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""A recording test's own trend, read every half second (0.9.1): runs.sample and runs.Sampler.

Timegrapher after 1.1.0 (its #2320) keeps the live
file's trend as the whole take in at most 300 points: the first reading of each step,
the step starting at 1 second and doubling each time 300 points would be passed, the
newest reading always last (its docs/reference/agent-interface.md, `trend`). Up to 0.9.0
the bridge folded the file only for its summary, every 15 seconds, and from about 20
minutes a quarter minute held at most 3 readings, under the 5 a point needs: the running
chart froze there. What these hold:

  * read every second from such a file, every quarter minute of a 30 minute run has its
    point, each with all three figures; read every 15 seconds, as 0.9.0 read it, no
    quarter minute past 20 minutes has one (so the test above can fail);
  * from Timegrapher 1.1.0's file (the last minutes in full) reading every second gives
    the same points as reading every 15 seconds: nothing is folded twice;
  * a run the bridge let go of is never read again, and a fold that raises leaves the
    trend as it was;
  * the thread reads until it is stopped, one test's trouble never stops it, and it is
    said in the log once.
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401
from bench_bridge import runs, trend


def amplitude_at(t: int) -> float:
    return round(280.0 - t * 0.01, 3)


def live_document(times) -> dict:
    """A live document as the recorder keeps it: here only what the trend is folded from."""
    times = list(times)
    return {"schema": "timegrapher.live/1", "recorded_s": float(times[-1]) if times else 0.0,
            "done": False, "reading": {"watch_heard": True, "rate_s_per_day": 4.0, "amplitude_deg": 270.0,
                                       "beat_error_ms": 0.3, "beat_error_source": "unlock", "bph": 28800},
            "trend": {"t_s": [float(t) for t in times], "rate": [4.0 + (t % 7) * 0.1 for t in times],
                      "amplitude": [amplitude_at(t) for t in times], "beat_error": [0.3] * len(times),
                      "beat_error_source": ["unlock"] * len(times)}}


def kept_after_1_1(now: int) -> list:
    """The seconds Timegrapher after 1.1.0 keeps in its live trend at second `now` of a take
    with a reading every second: the first of each step, the step doubling while more than
    300 steps would be kept, and the newest reading."""
    step = 1
    while now // step + 1 > 300:
        step *= 2
    kept = list(range(0, now + 1, step))
    if kept[-1] != now:
        kept.append(now)
    return kept


class KeptBy1_1_0:
    """Timegrapher 1.1.0's live trend, second by second: past 300 points every other point
    of the older half is dropped, so the last minutes are there in full."""

    def __init__(self):
        self.points = []

    def at(self, now: int) -> list:
        self.points.append(now)
        if len(self.points) > 300:
            half = len(self.points) // 2
            self.points = self.points[:half][::2] + self.points[half:]
        return list(self.points)


def a_run(tmp: Path, run_id: str = "run-sampled") -> runs.Run:
    run = runs.Run(id=run_id, reading_key="run-key", station="stand-1", position="DU",
                   folder=str(Path(tmp) / f"{run_id}-take"))
    run.bridge_dir.mkdir(parents=True, exist_ok=True)
    return run


def write_live(run: runs.Run, times) -> None:
    (run.bridge_dir / runs.LIVE_FILE).write_text(json.dumps(live_document(times)), encoding="utf-8")


class SamplerCase(unittest.TestCase):
    def setUp(self):
        for kept in (runs._trends, runs._saved_key, runs._sampled, runs._sample_said, runs._trend_said):
            kept.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)


class TestReadEveryHalfSecond(SamplerCase):
    RUN_S = 1800             # 30 minutes: the step is 8 seconds from 20 minutes on

    def test_read_every_second_every_quarter_minute_has_its_point(self):
        run = a_run(self.root)
        runs.sample_these([run])
        for now in range(0, self.RUN_S + 1):
            write_live(run, kept_after_1_1(now))
            self.assertTrue(runs.sample(run))
        out = runs.summary(run)                      # as the next round sends it
        points = out["trend"]
        self.assertEqual([int(p[0] // trend.STEP_S) for p in points], list(range(self.RUN_S // 15)))
        self.assertTrue(all(None not in p for p in points), [p for p in points if None in p][:3])
        # Each point is the median of its own fifteen readings: the amplitude falls a hundredth
        # of a degree a second, so the point in the middle of quarter minute k reads 280 - 0.15 k - 0.07.
        for p in points[::17]:
            k = int(p[0] // 15)
            self.assertAlmostEqual(p[2], amplitude_at(15 * k + 7), places=3)
        # And the file holds what was sent, so a bridge started again carries on from it.
        self.assertEqual(trend.recent(trend.load(run.bridge_dir)), points)

    def test_read_every_15_seconds_as_0_9_0_did_no_point_past_20_minutes(self):
        # Why 0.9.1 reads between the summaries: the same take, folded only for the summary.
        run = a_run(self.root)
        out = None
        for now in range(0, self.RUN_S + 1):
            if now % 15 == 0:
                write_live(run, kept_after_1_1(now))
                out = runs.summary(run)
        points = out["trend"]
        self.assertEqual([p for p in points if p[0] > 20 * 60 + 15], [])
        self.assertTrue(any(p[0] < 5 * 60 for p in points))      # its first minutes, still in full

    def test_from_1_1_0s_file_reading_every_second_folds_nothing_twice(self):
        # Timegrapher 1.1.0 keeps the last minutes in full: read every second or every 15
        # seconds, the points are the same.
        often, seldom = a_run(self.root, "run-often"), a_run(self.root, "run-seldom")
        runs.sample_these([often])
        kept, out_often, out_seldom = KeptBy1_1_0(), None, None
        for now in range(0, 1200 + 1):
            times = kept.at(now)
            write_live(often, times)
            runs.sample(often)
            if now % 15 == 0:
                write_live(seldom, times)
                out_seldom = runs.summary(seldom)
                out_often = runs.summary(often)
        self.assertEqual(len(out_often["trend"]), 80)
        self.assertEqual(out_often["trend"], out_seldom["trend"])
        self.assertEqual(out_often["whole"], out_seldom["whole"])

    def test_a_run_let_go_of_is_never_read_again(self):
        run = a_run(self.root)
        runs.sample_these([run])
        write_live(run, range(0, 40))
        self.assertTrue(runs.sample(run))
        runs.finish(run, "posted")
        self.assertNotIn(run.id, runs._sampled)
        self.assertNotIn(run.id, runs._trends)
        (run.bridge_dir / trend.TREND_FILE).unlink()
        write_live(run, range(0, 80))
        self.assertFalse(runs.sample(run))
        self.assertFalse((run.bridge_dir / trend.TREND_FILE).exists())
        self.assertNotIn(run.id, runs._trends)
        # A test at its first read is not read: its own trend starts with the recording.
        first = a_run(self.root, "run-first")
        first.phase = runs.FIRST_READ
        runs.sample_these([first])
        self.assertNotIn(first.id, runs._sampled)

    def test_a_fold_that_raises_leaves_the_trend_as_it_was(self):
        run = a_run(self.root)
        runs.sample_these([run])
        write_live(run, range(0, 61))
        runs.sample(run)
        before = json.dumps(runs._trends[run.id][1])
        write_live(run, range(0, 121))
        fold = trend.fold

        def half_then_raise(state, document):
            fold(state, {"trend": {key: values[:80] for key, values in document["trend"].items()}})
            raise ValueError("a figure Timegrapher never writes")

        with self.assertLogs("bench_bridge", level="WARNING") as said:
            with mock.patch.object(trend, "fold", side_effect=half_then_raise):
                self.assertFalse(runs.sample(run))
                self.assertFalse(runs.sample(run))           # said once, not every half second
        self.assertEqual(len(said.output), 1)
        self.assertIn("could not be folded into its trend (ValueError)", said.output[0])
        self.assertEqual(json.dumps(runs._trends[run.id][1]), before)
        self.assertTrue(runs.sample(run))                    # and it carries on
        self.assertEqual(len(trend.recent(runs._trends[run.id][1])), 8)   # 0 to 119 s: eight quarter minutes

    def test_a_trend_file_that_cannot_be_read_is_left_alone_and_read_next_time(self):
        run = a_run(self.root)
        runs.sample_these([run])
        write_live(run, range(0, 61))
        runs.sample(run)
        kept = (run.bridge_dir / trend.TREND_FILE).read_bytes()
        runs._forget_trend(run.id)                           # as a bridge started again
        runs.sample_these([run])
        write_live(run, range(0, 121))
        with mock.patch.object(trend, "read", side_effect=trend.Unreadable("in use")):
            self.assertFalse(runs.sample(run))
        self.assertEqual((run.bridge_dir / trend.TREND_FILE).read_bytes(), kept)
        self.assertNotIn(run.id, runs._trends)
        self.assertTrue(runs.sample(run))
        self.assertEqual(len(trend.recent(runs._trends[run.id][1])), 8)


class TestTheThread(SamplerCase):
    def test_it_reads_until_stopped(self):
        run = a_run(self.root)
        runs.sample_these([run])
        write_live(run, range(0, 46))
        sampler = runs.Sampler(every=0.01).start()
        try:
            deadline = time.monotonic() + 10
            while run.id not in runs._trends and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn(run.id, runs._trends)
            write_live(run, range(0, 91))
            while len(trend.recent(runs._trends[run.id][1])) < 6 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(trend.recent(runs._trends[run.id][1])), 6)
        finally:
            sampler.stop()
        self.assertFalse(sampler.alive)
        self.assertNotIn("bench-bridge-trend", [t.name for t in threading.enumerate() if t.is_alive()])

    def test_one_tests_trouble_never_stops_the_others(self):
        bad, good = a_run(self.root, "run-bad"), a_run(self.root, "run-good")
        runs.sample_these([bad, good])
        write_live(good, range(0, 31))
        write_live(bad, range(0, 31))
        sample = runs.sample

        def trouble(run):
            if run.id == bad.id:
                raise OSError("the disk went away")
            return sample(run)

        with self.assertLogs("bench_bridge", level="WARNING") as said:
            with mock.patch.object(runs, "sample", side_effect=trouble):
                self.assertEqual(runs.sample_all(), 1)
                self.assertEqual(runs.sample_all(), 1)
        self.assertEqual(len(said.output), 1)
        self.assertIn("run run-bad: its trend could not be read (OSError)", said.output[0])
        self.assertIn(good.id, runs._trends)


if __name__ == "__main__":
    unittest.main()
