# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The contract test: the REAL Timegrapher, when it is on this computer.

Every other test uses a stand-in that prints documents written from
Timegrapher's published contract. This one runs the real command line, so a
change in what Timegrapher prints shows up here as a red test, not at the bench.

It needs no microphone: Timegrapher writes a synthetic recording and its
recorder reads that file (and a recording of an empty stand is quiet hiss these
tests write). It is skipped when Timegrapher is not found. Point it at the
program with TIMEGRAPHER_EXE, or put timegrapher on the PATH. From 1.2.0 the
program is Open Timegrapher; its command line is still `timegrapher`.
"""

import array
import json
import os
import random
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

import support  # noqa: F401
from bench_bridge import live, reading, runs, timegrapher

EXE = os.environ.get("TIMEGRAPHER_EXE") or timegrapher.find()


def _version(cmd) -> tuple:
    """(1, 1, 0) from "timegrapher 1.1.0 (6e94d23, built 2026-11-21)"."""
    words = timegrapher.version(cmd).split()
    try:
        return tuple(int(p) for p in words[1].split(".")[:3])
    except (IndexError, ValueError):
        return (0, 0, 0)


def _hiss(path: Path, seconds: int, rate: int = 48000) -> None:
    """A recording of an empty stand: quiet random hiss and no watch, 16-bit mono."""
    noise = random.Random(7)
    samples = array.array("h", (int(noise.gauss(0.0, 120.0)) for _ in range(seconds * rate)))
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.tobytes())


@unittest.skipUnless(EXE and Path(EXE).is_file(), "Timegrapher is not installed on this computer")
class TestTheRealProgram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.pop("BENCH_BRIDGE_TIMEGRAPHER_CMD", None)
        cls.cmd = timegrapher.command(EXE)
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls._tmp.name)
        cls.folder = root / "check"
        wav = root / "synthetic.wav"
        timegrapher.synth(cls.cmd, wav, seconds=80)
        cls.wav = wav
        cls.record_doc = timegrapher.record(cls.cmd, cls.folder, position="DU", seconds=80,
                                            audio_file=str(wav))
        cls.report = timegrapher.session(cls.cmd, cls.folder)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_it_says_which_version_it_is(self):
        self.assertIn("timegrapher", timegrapher.version(self.cmd).lower())

    def test_the_report_on_the_folder_holds_one_reading_with_the_fields_the_bridge_reads(self):
        self.assertTrue(str(self.report.get("schema", "")).startswith("timegrapher.session/"))
        readings = self.report["readings"]
        self.assertEqual(len(readings), 1)
        first = readings[0]
        measurement = first["measurement"]
        for key in ("position", "bph", "duration_s"):
            self.assertIn(key, first)
        for key in ("watch_heard", "rate_s_per_day", "amplitude_deg", "beat_error_ms",
                    "beat_error_unlock_ms", "beat_error_source", "start_s", "end_s",
                    "calibrated", "confidence", "caveats"):
            self.assertIn(key, measurement)
        self.assertIn("lift_deg", self.report)
        self.assertIn("version", self.report["software"])

    def test_the_bridge_translates_it_into_a_full_reading(self):
        out = reading.from_timegrapher(
            self.record_doc, self.report, work_order_id="o-1", watch_item_id="w-1",
            reading_key="take-contract-test", measured_at="2026-11-13T15:00:00+00:00",
            position="DU", seconds=80)
        self.assertTrue(out["watch_heard"])
        self.assertEqual((out["position"], out["seconds"]), ("DU", 80))
        for key in ("rate_s_per_day", "amplitude_deg", "amplitude_se", "beat_error_ms",
                    "bph", "lift_deg", "read_from_s", "read_to_s", "rate_corrected", "software"):
            self.assertIn(key, out)
        # 80 seconds: 20 to settle and 60 read. Timegrapher 1.0.1 gave the rate a
        # plus-or-minus from that; since 1.1.0 each plus-or-minus comes from at least
        # 30 values (its #1470), which an 80 second check does not hold, so the rate
        # has none and it stays absent: never filled in.
        self.assertGreaterEqual(out["read_to_s"] - out["read_from_s"], 50)
        if _version(self.cmd) >= (1, 1, 0):
            self.assertNotIn("rate_se", out)
        else:
            self.assertIn("rate_se", out)
        self.assertTrue(out["lift_default"])        # no lift angle was set

    def test_a_lift_angle_given_is_the_one_the_report_uses(self):
        # 0.4.0: --lift reaches Timegrapher, its report names that lift angle and drops
        # the lift_unknown condition, and the bridge's reading says it was not the default.
        folder = Path(self._tmp.name) / "lifted"
        timegrapher.record(self.cmd, folder, position="DU", seconds=40,
                           audio_file=str(self.wav), lift=53)
        report = timegrapher.session(self.cmd, folder)
        self.assertEqual(report["lift_deg"], 53.0)
        codes = [c.get("code") for c in report["readings"][0]["measurement"]["caveats"]]
        self.assertNotIn("lift_unknown", codes)
        out = reading.from_timegrapher(
            {}, report, work_order_id="o-1", watch_item_id="w-1", reading_key="take-lift-test",
            measured_at="2026-11-13T15:00:00+00:00", position="DU", seconds=40)
        self.assertEqual((out["lift_deg"], out["lift_default"]), (53.0, False))

    def test_a_take_played_at_its_real_speed_is_watched_and_can_be_stopped(self):
        # Read from Bench: while the recorder runs the bridge is called back every
        # couple of seconds, and a check staff cancelled is stopped by ending the
        # recorder. With a live file the real program plays a recording back at its
        # real speed, so this is a real 80 second take, stopped after about two.
        root = Path(self._tmp.name)
        wav = root / "real-time.wav"
        timegrapher.synth(self.cmd, wav, seconds=80)
        folder = root / "stopped"
        calls = []

        def watch():
            calls.append(time.monotonic())
            return len(calls) < 2

        saved, timegrapher.WATCH_EVERY_S = timegrapher.WATCH_EVERY_S, 1.0
        started = time.monotonic()
        try:
            with self.assertRaises(timegrapher.Stopped):
                timegrapher.record(self.cmd, folder, position="DU", seconds=80,
                                   audio_file=str(wav), real_time=True, watch=watch)
        finally:
            timegrapher.WATCH_EVERY_S = saved
        self.assertEqual(len(calls), 2)
        self.assertLess(time.monotonic() - started, 20)      # stopped, not played to the end

    def test_the_live_file_of_a_real_take_translates_into_a_strip_and_running_figures(self):
        # The live view: while the real recorder plays a 20 second recording at its
        # real speed, its live file is read about once a second, as `run` reads it.
        root = Path(self._tmp.name)
        wav = root / "live-view.wav"
        timegrapher.synth(self.cmd, wav, seconds=20)
        folder = root / "live-view"
        live_file = folder / "live.json"
        views = []

        def watch():
            view = live.read(live_file)
            if view is not None and (not views or view != views[-1]):
                views.append(view)
            return True

        saved, timegrapher.WATCH_EVERY_S = timegrapher.WATCH_EVERY_S, 1.0
        try:
            timegrapher.record(self.cmd, folder, position="DU", seconds=20, audio_file=str(wav),
                               live_file=live_file, watch=watch)
        finally:
            timegrapher.WATCH_EVERY_S = saved
        last = live.read(live_file)
        self.assertGreaterEqual(len(views), 5)                # about one a second for 20 seconds
        counts = [len(view["strip"]) for view in views]
        self.assertEqual(counts, sorted(counts))              # under 30 seconds it only grows
        self.assertGreater(last["beats_heard"], 100)          # 8 beats a second at 28,800 bph
        self.assertEqual((last["period_ms"], last["bph"]), (125.0, 28800))
        self.assertTrue(last["watch_heard"])
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "recorded_s"):
            self.assertIn(key, last)
        self.assertIn(last["beat_error_source"], ("unlock", "drop"))
        if _version(self.cmd) >= (1, 2, 0):
            # 0.9.6: the beat rate heard beside the rate, as 1.2 gives it (its #2223): the rate
            # listened at, read at that rate, unrounded.
            self.assertAlmostEqual(last["bph_measured"], 28800 * (1 + last["rate_s_per_day"] / 86400),
                                   delta=0.5)
        sides = {side for _at, _lead, side in last["strip"]}
        self.assertEqual(sides, {0, 1})                       # both beats of the escapement
        self.assertTrue(all(0 <= at <= 21 and abs(lead) < 1000 for at, lead, _side in last["strip"]))
        # The take itself is as it is without a live file: the report still reads it.
        report = timegrapher.session(self.cmd, folder)
        self.assertEqual(len(report["readings"]), 1)

    def test_a_take_on_a_microphone_that_is_not_there_says_it_is_missing(self):
        # 0.9.7: a stand whose microphone is unplugged. Open Timegrapher 1.2.0 stops at once
        # ("no sound input matches"), opening no microphone, so this needs none. Where this
        # computer has no list of microphones to give, nobody can tell, and it stays as it was.
        gone = "wasapi:{0.0.1.00000000}.{00000000-0000-4000-8000-000000000000}"
        try:
            answered = not timegrapher.listed(gone, timegrapher.devices(self.cmd))
        except timegrapher.TimegrapherError:
            answered = False
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with self.assertRaises(timegrapher.TimegrapherError) as raised:
                timegrapher.record(self.cmd, Path(tmp) / "gone", position="DU", seconds=20,
                                   device=gone, quiet=True)
        self.assertEqual(raised.exception.code, "microphone_missing" if answered else "timegrapher_failed")

    def test_an_empty_stand_is_no_regular_beat_and_a_first_read_of_it_gives_no_rate(self):
        # A Power Reserve Test's first read of a stand with no watch records nothing (0.9.0).
        # From 1.2.0 the check names no beat rate where no watch was heard on Auto, and counts
        # no beats (#2738); before, it named the rate it read at.
        root = Path(self._tmp.name)
        wav = root / "empty-stand.wav"
        _hiss(wav, 45)
        folder = root / "empty-stand"
        document = timegrapher.record(self.cmd, folder, position="DU", seconds=45, audio_file=str(wav))
        check = document["check"]
        self.assertIs(check["watch_heard"], False, check)
        with self.assertRaises(runs.RunError) as raised:
            runs.first_rate(document)
        self.assertEqual(raised.exception.code, "no_rate")
        if _version(self.cmd) >= (1, 2, 0):
            self.assertEqual(document["schema"], "timegrapher.record/3")
            self.assertEqual((check["bph"], check["beats_found"], check["beats_expected"]), (None, 0, None))
        out = reading.from_timegrapher(
            document, timegrapher.session(self.cmd, folder), work_order_id="o-1", watch_item_id="w-1",
            reading_key="take-empty-stand", measured_at="2026-12-06T15:00:00+00:00", position="DU",
            seconds=45)
        self.assertIs(out["watch_heard"], False)
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"):
            self.assertNotIn(key, out)
        if _version(self.cmd) >= (1, 2, 0):
            self.assertNotIn("bph", out)                          # a rate guessed from noise is none

    def test_a_take_held_at_a_rate_the_watch_does_not_beat_at_names_the_rate_heard(self):
        # 0.9.6. A Power Reserve Test holds its first read's beat rate (`--bph`). A 21,600
        # watch held at 28,800: from 1.2.0 Timegrapher reads no rate at it and names the
        # rate it hears (#2338, #2656, #2843), which the bridge sends as bph_heard. Played
        # at its real speed, as a live file is kept.
        root = Path(self._tmp.name)
        wav = root / "21600.wav"
        timegrapher._run(self.cmd, ["synth", str(wav), "--duration", "25", "--bph", "21600"], timeout=300,
                         want_json=False)
        folder = root / "held-wrong"
        live_file = folder / "live.json"
        views = []

        def watch():
            view = live.read(live_file)
            if view is not None:
                views.append(view)
            return True

        folder.mkdir(parents=True, exist_ok=True)
        saved, timegrapher.WATCH_EVERY_S = timegrapher.WATCH_EVERY_S, 1.0
        try:
            document = timegrapher._run(
                self.cmd, ["record", str(folder), "--position", "DU", "--seconds", "25", "--json", "--file",
                           str(wav), "--live", str(live_file), "--bph", "28800"], timeout=300, watch=watch)
        finally:
            timegrapher.WATCH_EVERY_S = saved
        last = live.read(live_file)
        if last is not None:
            views.append(last)
        self.assertGreaterEqual(len(views), 5)
        for view in views:
            for key, value in view.items():
                if key != "strip":
                    self.assertTrue(isinstance(value, (int, float, bool)) or value in ("unlock", "drop"),
                                    (key, value))
        if _version(self.cmd) < (1, 2, 0):
            return
        named = [view for view in views if "bph_heard" in view]
        self.assertIn(21600, {view["bph_heard"] for view in named}, views)
        for view in named:
            self.assertEqual(view["bph"], 28800, view)
            self.assertNotIn("rate_s_per_day", view)
            self.assertNotIn("bph_measured", view)               # 1.2 gives none with no rate
        check = document["check"]
        self.assertEqual((check["watch_heard"], check["bph"], check["beats_found"], check["beats_expected"]),
                         (False, 28800, 0, None), check)


def _through_the_first_read(test, settings, cmd, run, summaries=None) -> int:
    """0.9.0: wait for a test's first read to end (a played-back recording runs in real
    time), keeping its summaries, then start the recorder at the rate it found."""
    from bench_bridge import runs
    deadline = time.monotonic() + 120
    while runs.running(run) and time.monotonic() < deadline:
        if summaries is not None:
            summary = runs.summary(run)
            if summary is not None:
                summaries.append(summary)
        time.sleep(1.0)
    test.assertFalse(runs.running(run), "the first read did not end")
    return runs.begin_recording(settings, cmd, run)


@unittest.skipUnless(EXE and Path(EXE).is_file(), "Timegrapher is not installed on this computer")
class TestARealPowerReserveTest(unittest.TestCase):
    """A Power Reserve Test (0.5.0) through the real recorder: started detached by
    runs.start, watched until it ends, its live file read as a summary and its
    power-reserve/1 document translated. A 40 second recording played back in
    real time ends while the "watch" still runs, so Timegrapher says by_hand.
    Since 0.9.0 the test's first read plays the same recording first, and the
    recorder is then given the rate that read found."""

    def setUp(self):
        # runs.start notes the runs folder in the bridge's settings folder (0.8.7). A test
        # never writes into this computer's own: both of the bridge's folders are its own.
        from unittest import mock
        folders = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folders.cleanup)
        own = mock.patch.dict(os.environ, {"BENCH_BRIDGE_HOME": str(Path(folders.name) / "home"),
                                           "BENCH_BRIDGE_DATA": str(Path(folders.name) / "data")})
        own.start()
        self.addCleanup(own.stop)

    def test_a_played_back_run_ends_by_hand_and_translates_into_a_result(self):
        from bench_bridge import config, runs
        os.environ.pop("BENCH_BRIDGE_TIMEGRAPHER_CMD", None)
        cmd = timegrapher.command(EXE)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            wav = root / "synthetic.wav"
            timegrapher.synth(cmd, wav, seconds=40)
            settings = config.Settings(server="https://example.invalid", runs_dir=str(root / "runs"))
            request = {"id": "55555555-5555-4555-8555-555555555555", "reading_key": "run-" + "e" * 32,
                       "position": "CU", "station": "stand-1", "lift": 53.0, "label": "TST-3001_w1"}
            run = runs.start(settings, cmd, request, audio_file=str(wav))
            first = []
            self.assertEqual(_through_the_first_read(self, settings, cmd, run, first), 28800)
            # While the first read listened: its own figures, never done, no trend.
            self.assertTrue(first)
            self.assertTrue(all(s["done"] is False and s["trend"] == [] for s in first), first)
            self.assertTrue(any("amplitude_deg" in s for s in first), first)
            summaries, deadline = [], time.monotonic() + 120
            while runs.running(run) and time.monotonic() < deadline:
                summary = runs.summary(run)
                if summary is not None:
                    summaries.append(summary)
                time.sleep(1.0)
            self.assertFalse(runs.running(run), "the recorder did not end")
            result = runs.result(run)
            # The recorder was given the rate (Timegrapher's own settings say so).
            printed = json.loads((run.bridge_dir / runs.RESULT_FILE).read_text(encoding="utf-8"))
            self.assertEqual(printed["input"]["settings"]["bph"], 28800)
        self.assertEqual((result["schema"], result["position"], result["ending"]),
                         ("power-reserve/1", "CU", "by_hand"))
        self.assertEqual((result["lift_deg"], result["lift_default"]), (53.0, False))
        self.assertTrue(30 <= result["run_s"] <= 41, result["run_s"])
        self.assertEqual(len(result["hours"]), 1)
        hour = result["hours"][0]
        self.assertEqual(hour["beat_error_source"], "unlock")
        self.assertTrue(250 <= hour["amplitude_deg"] <= 300, hour)
        self.assertTrue(summaries)
        self.assertTrue(summaries[-1]["trend"])
        self.assertIn("amplitude_deg", summaries[-1])
        # 0.8.0: the beat rate the run was read at, from the real record document's own
        # check, and the same the live reading named while it ran.
        self.assertEqual(result["bph"], 28800)
        self.assertEqual(result["bph"], summaries[-1].get("bph"))
        # 0.8.2: the run's own trend of a real take: whole quarter minutes, each from at
        # least five of Timegrapher's readings, at the middle of its stretch.
        self.assertEqual(summaries[-1]["trend_step_s"], 15.0)
        self.assertTrue(all(point[0] % 15.0 == 7.5 for point in summaries[-1]["trend"]), summaries[-1]["trend"])

    def test_a_run_stopped_by_its_stop_file_ends_by_hand_with_its_hours(self):
        # 0.7.0: Timegrapher 1.1.0's --stop-file, asked for by the shop (its #1570):
        # the run ends early, "by hand", with the hours so far and its document.
        from bench_bridge import config, runs
        os.environ.pop("BENCH_BRIDGE_TIMEGRAPHER_CMD", None)
        cmd = timegrapher.command(EXE)
        if not timegrapher.can_stop(cmd):
            self.skipTest("this Timegrapher cannot stop a recording early (before 1.1.0)")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            wav = root / "synthetic.wav"
            timegrapher.synth(cmd, wav, seconds=90)
            settings = config.Settings(server="https://example.invalid", runs_dir=str(root / "runs"))
            request = {"id": "66666666-6666-4666-8666-666666666666", "reading_key": "run-" + "d" * 32,
                       "position": "DU", "station": "stand-1", "lift": None, "label": "TST-3002_w1"}
            run = runs.start(settings, cmd, request, audio_file=str(wav))
            self.assertFalse(run.stop_file)                     # 0.9.0: no recorder yet
            self.assertEqual(_through_the_first_read(self, settings, cmd, run), 28800)
            self.assertTrue(run.stop_file)
            time.sleep(25)
            self.assertTrue(runs.running(run), "the recorder ended before it was stopped")
            self.assertTrue(runs.stop(run))
            asked, deadline = time.monotonic(), time.monotonic() + 60
            while runs.running(run) and time.monotonic() < deadline:
                time.sleep(0.5)
            self.assertFalse(runs.running(run), "the recorder did not answer its stop file")
            self.assertLess(time.monotonic() - asked, 30)
            result = runs.result(run)
        self.assertEqual((result["schema"], result["position"], result["ending"]),
                         ("power-reserve/1", "DU", "by_hand"))
        self.assertTrue(15 <= result["run_s"] <= 40, result["run_s"])
        self.assertEqual(len(result["hours"]), 1)
        self.assertTrue(250 <= result["hours"][0]["amplitude_deg"] <= 300, result["hours"][0])
        self.assertTrue(result["lift_default"])


if __name__ == "__main__":
    unittest.main()
