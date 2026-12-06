# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The live view: Timegrapher's live file, translated and sent while the bench listens.

What these hold:

  * the translation (live.py) reads a `timegrapher.live/1` document as the
    published contract describes it and sends numbers only: the running
    figures, and the strip's beats as [time_s, lead_ms, side]. A figure that is
    not there is left out, a number that is not finite is not a number, a beat
    that is not a beat is skipped, and the strip is capped; since 0.9.3 a running
    figure outside what the server keeps is left out too, never moved to the bound;
  * a live file that is missing, half-written or something else is no view at
    all, and never an error: the take goes on;
  * `run` asks Timegrapher for a live file only when the server says it takes
    the live view, sends what the file holds with each "still listening" call,
    does not send the same view twice, and stops sending (but keeps listening)
    when the server will not take it;
  * the live view never carries the token, a path or any text.
"""

import json
import math
import unittest
from pathlib import Path

import support
from bench_bridge import live, timegrapher


def document(**over) -> dict:
    """A live document shaped as Timegrapher's reference describes it."""
    doc = {
        "schema": "timegrapher.live/1", "position": "DU", "seconds": 80.0, "recorded_s": 24.04,
        "done": False, "average_s": 10.0, "beats_heard": 184,
        "reading": {
            "watch_heard": True, "rate_s_per_day": -6.948753, "amplitude_deg": 261.56727,
            "amplitude_error_deg": 0.18, "beat_error_unlock_ms": 0.79275, "beat_error_ms": 0.79961,
            "beat_error_source": "unlock", "beat_error_unlock_error_ms": 0.0056,
            "rate_error_s_per_day": None, "bph": 28800, "beats_used": 80, "span_s": 9.97,
            "jitter_us": 8.9, "snr": 17.9, "caveats": [{"code": "lift_unknown"}],
        },
        "strip": {"span_s": 30.0, "period_s": 0.125, "beats": [
            [0.3006032903847437, -0.32774591309808754, 0.0],
            [0.4248056448696582, 0.4698996019874002, 1.0],
            [0.5506028148107172, -0.32727033907153924, 0.0]]},
        "trend": {"t_s": [4.0, 5.0], "rate": [-7.1, -7.2], "amplitude": [261.6, 261.5],
                  "beat_error": [0.79, 0.8], "beat_error_source": ["unlock", "unlock"]},
    }
    doc.update(over)
    return doc


class TestTheTranslation(unittest.TestCase):
    def test_a_live_document_becomes_figures_and_beats_and_nothing_else(self):
        view = live.from_timegrapher(document())
        self.assertEqual(view, {
            "recorded_s": 24.0, "beats_heard": 184, "watch_heard": True,
            "rate_s_per_day": -6.95, "amplitude_deg": 261.6,
            "beat_error_ms": 0.793, "beat_error_source": "unlock",
            "bph": 28800, "period_ms": 125.0,
            "strip": [[0.301, -0.328, 0], [0.425, 0.47, 1], [0.551, -0.327, 0]],
        })
        # Numbers, two words from a fixed pair, and nothing else: no path, no text.
        text = json.dumps(view)
        for word in ("schema", "trend", "caveats", "position", "lift_unknown"):
            self.assertNotIn(word, text)

    def test_the_beat_error_is_the_one_timegrapher_selects(self):
        reading = dict(document()["reading"], beat_error_unlock_ms=None, beat_error_source="drop")
        view = live.from_timegrapher(document(reading=reading))
        self.assertEqual((view["beat_error_ms"], view["beat_error_source"]), (0.8, "drop"))

    def test_before_enough_beats_are_heard_there_are_no_figures(self):
        reading = dict(document()["reading"], rate_s_per_day=None, amplitude_deg=None,
                       beat_error_unlock_ms=None, beat_error_ms=None, beat_error_source=None)
        view = live.from_timegrapher(document(reading=reading, recorded_s=2.0, beats_heard=12))
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"):
            self.assertNotIn(key, view)
        self.assertEqual((view["recorded_s"], view["beats_heard"], view["watch_heard"]), (2.0, 12, True))
        self.assertEqual(len(view["strip"]), 3)             # the beats are still drawn

    def test_no_regular_beat_means_no_figures_whatever_the_document_holds(self):
        reading = dict(document()["reading"], watch_heard=False)
        view = live.from_timegrapher(document(reading=reading))
        self.assertIs(view["watch_heard"], False)
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"):
            self.assertNotIn(key, view)

    def test_only_a_finite_number_is_a_number(self):
        reading = dict(document()["reading"], rate_s_per_day=float("nan"), amplitude_deg="261",
                       beat_error_unlock_ms=float("inf"), beat_error_ms=True, bph=None)
        strip = {"period_s": float("nan"), "beats": [
            [1.0, 0.5, 0.0], [float("nan"), 0.5, 1.0], [2.0, float("inf"), 0.0], ["3", 0.1, 0.0],
            [4.0, 0.1], "beat", None, [-1.0, 0.1, 0.0], [5.0, -0.25, 1.0, 99]]}
        view = live.from_timegrapher(document(reading=reading, strip=strip, recorded_s=float("inf"),
                                              beats_heard="many"))
        self.assertEqual(view, {"watch_heard": True, "strip": [[1.0, 0.5, 0], [5.0, -0.25, 1]]})
        self.assertTrue(all(math.isfinite(v) for beat in view["strip"] for v in beat))

    def test_a_figure_the_server_would_not_keep_is_left_out_never_moved_to_the_bound(self):
        # 0.9.3. The server drops a whole view holding one figure outside what it keeps (an
        # amplitude past 400 degrees, read with too high a lift angle, say), and the strip
        # stopped for the rest of the check. Such a figure is left out; the rest goes.
        reading = dict(document()["reading"], rate_s_per_day=12000.0, amplitude_deg=455.3,
                       beat_error_unlock_ms=150.0, bph=1800)
        view = live.from_timegrapher(document(reading=reading))
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source", "bph"):
            self.assertNotIn(key, view)
        self.assertEqual((view["watch_heard"], view["beats_heard"], view["period_ms"], len(view["strip"])),
                         (True, 184, 125.0, 3))
        # The other side of each bound, the same.
        reading = dict(document()["reading"], rate_s_per_day=-10000.0, amplitude_deg=-1.0,
                       beat_error_unlock_ms=-100.5, bph=150000)
        view = live.from_timegrapher(document(reading=reading))
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source", "bph"):
            self.assertNotIn(key, view)
        # At the bounds themselves every figure goes, as it was read.
        reading = dict(document()["reading"], rate_s_per_day=-9999.0, amplitude_deg=400.0,
                       beat_error_unlock_ms=100.0, bph=3600)
        view = live.from_timegrapher(document(reading=reading))
        self.assertEqual((view["rate_s_per_day"], view["amplitude_deg"], view["beat_error_ms"],
                          view["beat_error_source"], view["bph"]), (-9999.0, 400.0, 100.0, "unlock", 3600))

    def test_the_strip_is_capped_at_the_newest_beats(self):
        beats = [[n * 0.1, 0.0, float(n % 2)] for n in range(1000)]
        view = live.from_timegrapher(document(strip={"period_s": 0.1, "beats": beats}))
        self.assertEqual(len(view["strip"]), live.MAX_BEATS)
        self.assertEqual(view["strip"][-1][0], 99.9)
        self.assertEqual(view["strip"][0][0], round((1000 - live.MAX_BEATS) * 0.1, 3))

    def test_anything_that_is_not_a_live_document_is_no_view(self):
        for other in (None, [], "text", 7, {}, {"schema": "timegrapher.record/2"},
                      {"schema": None, "strip": {}}):
            self.assertIsNone(live.from_timegrapher(other), other)
        # A live document with nothing in it yet is still a view: an empty strip.
        self.assertEqual(live.from_timegrapher({"schema": "timegrapher.live/1"}), {"strip": []})


def reading_1_2(**over) -> dict:
    """A live reading as Open Timegrapher 1.2.0 writes it: the fields of 1.1.0, and the beat
    rate heard beside the rate (`bph_measured`, left out with no rate), `finding_beat` and
    `fit_waiting` (#2731)."""
    reading = dict(document()["reading"], bph_measured=28797.7, bph_measured_se=None,
                   bph_set=None, finding_beat=False, fit_waiting=False)
    reading.update(over)
    return {key: value for key, value in reading.items() if value != "absent"}


NO_FIGURES = dict(rate_s_per_day=None, amplitude_deg=None, amplitude_error_deg=None,
                  beat_error_unlock_ms=None, beat_error_ms=None, beat_error_source=None,
                  beat_error_unlock_error_ms=None, bph_measured="absent", bph_measured_se="absent")


class TestOpenTimegrapher12(unittest.TestCase):
    """Open Timegrapher 1.2.0 gives no figures where no watch was heard, on only a second or
    two of beats, and at a beat rate the watch does not beat at (its #2566, #2738, #2720,
    #2731, #2338, #2656, #2843): mid-take, where 1.1.0 gave a number. Its live document is
    still `timegrapher.live/1`, with fields only added."""

    def test_figures_that_go_blank_mid_take_are_sent_blank_never_the_last_ones(self):
        figured = live.from_timegrapher(document(reading=reading_1_2()))
        self.assertEqual((figured["rate_s_per_day"], figured["amplitude_deg"], figured["bph_measured"]),
                         (-6.95, 261.6, 28797.7))
        # A watch heard whose beats span too little for figures since a dropout: no figures,
        # and the watch still heard.
        waiting = live.from_timegrapher(document(reading=reading_1_2(fit_waiting=True, **NO_FIGURES),
                                                 strip={"period_s": 0.125, "generation": 3, "beats": []}))
        self.assertEqual(waiting, {"recorded_s": 24.0, "beats_heard": 184, "watch_heard": True,
                                   "bph": 28800, "period_ms": 125.0, "strip": []})
        # No regular beat, and no rate locked on yet (`finding_beat`): no figures, no beat rate.
        none = live.from_timegrapher(document(reading=reading_1_2(
            watch_heard=False, finding_beat=True, bph=None, caveats=[{"code": "no_watch", "reason": "scatter"}],
            **NO_FIGURES)))
        self.assertEqual({key: none[key] for key in none if key != "strip"},
                         {"recorded_s": 24.0, "beats_heard": 184, "watch_heard": False, "period_ms": 125.0})
        # Of 1.2's own additions only the beat rate heard is sent: numbers the bridge names.
        for word in ("bph_measured_se", "fit_waiting", "finding_beat", "generation", "bph_set"):
            self.assertNotIn(word, json.dumps([figured, waiting, none]))

    def test_the_beat_rate_heard_from_the_rate_goes_only_as_timegrapher_gives_it(self):
        # 0.9.6. `bph_measured` (1.2's #2223): Timegrapher works it out from the rate, beside
        # a rate; without one only for a lock on Auto off every standard rate. Sent as given,
        # not rounded, bounded as the beat rate is, and withheld with no regular beat.
        view = live.from_timegrapher(document(reading=reading_1_2(bph_measured=28797.66449)))
        self.assertEqual(view["bph_measured"], 28797.66449)
        self.assertIs(type(view["bph_measured"]), float)
        off = live.from_timegrapher(document(reading=reading_1_2(
            rate_s_per_day=None, bph_measured=19012.4,
            caveats=[{"code": "off_standard_rate", "bph_measured": 19012.4, "bph_measured_se": None}])))
        self.assertEqual(off["bph_measured"], 19012.4)
        self.assertNotIn("rate_s_per_day", off)
        # Never worked out here from the rate and the rate listened at, never sent with no
        # regular beat, and never a value the server would not keep.
        for reading in (reading_1_2(bph_measured="absent"), reading_1_2(watch_heard=False),
                        reading_1_2(bph_measured="28797.7"), reading_1_2(bph_measured=True),
                        reading_1_2(bph_measured=float("nan")), reading_1_2(bph_measured=3599.9),
                        reading_1_2(bph_measured=144000.1)):
            with self.subTest(reading={key: reading.get(key) for key in ("bph_measured", "watch_heard")}):
                self.assertNotIn("bph_measured", live.from_timegrapher(document(reading=reading)))
        self.assertEqual(live.summary_from_timegrapher(document(reading=reading_1_2()))["bph_measured"], 28797.7)

    def test_the_rate_timegrapher_names_as_heard_is_sent_where_the_rate_held_is_not_the_watchs(self):
        # A Power Reserve Test holds its first read's rate. A 21,600 watch held at 28,800 is
        # no regular beat at that rate, with no figures, and the rate heard named (#2656).
        held_wrong = document(reading=reading_1_2(
            watch_heard=False, bph=28800, bph_set=28800,
            caveats=[{"code": "no_watch", "reason": "skips_places"},
                     {"code": "set_rate_disagrees", "heard": 21600}], **NO_FIGURES))
        view = live.from_timegrapher(held_wrong)
        self.assertEqual((view["watch_heard"], view["bph"], view["bph_heard"]), (False, 28800, 21600))
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"):
            self.assertNotIn(key, view)
        self.assertEqual(live.summary_from_timegrapher(held_wrong)["bph_heard"], 21600)
        # Where a watch is heard and the rate read at the rate held stays (read far from it,
        # #2326), the rate heard is named beside it all the same (17,571 set to 18,000).
        far = live.from_timegrapher(document(reading=reading_1_2(
            rate_s_per_day=-2064.0, bph=18000, bph_set=18000, bph_measured=17571.0,
            caveats=[{"code": "set_rate_disagrees", "heard": 17571}])))
        self.assertEqual((far["watch_heard"], far["rate_s_per_day"], far["bph_measured"], far["bph_heard"]),
                         (True, -2064.0, 17571.0, 17571))
        # A whole number always: the server takes an int there, and a float with a fraction
        # would cost the whole view. Timegrapher's is whole; one that is not is rounded.
        for heard, sent in ((21600, 21600), (21600.0, 21600), (17570.6, 17571), (144000.0, 144000)):
            got = live.from_timegrapher(document(reading=reading_1_2(
                caveats=[{"code": "set_rate_disagrees", "heard": heard}])))["bph_heard"]
            self.assertEqual((got, type(got)), (sent, int), heard)
        # Only that caveat names it: never the rate worked out from the rate, nor another
        # caveat's rate, nor a rate the server would not keep.
        for reading in (reading_1_2(),
                        reading_1_2(caveats=[{"code": "off_standard_rate", "bph_measured": 19012.0}]),
                        reading_1_2(caveats=[{"code": "other_rate_heard", "heard": 21600}]),
                        reading_1_2(caveats=[{"code": "set_rate_disagrees"}]),
                        reading_1_2(caveats=[{"code": "set_rate_disagrees", "heard": "21600"}]),
                        reading_1_2(caveats=[{"code": "set_rate_disagrees", "heard": True}]),
                        reading_1_2(caveats=[{"code": "set_rate_disagrees", "heard": 1800}]),
                        reading_1_2(caveats=[{"code": "set_rate_disagrees", "heard": 150000}]),
                        reading_1_2(caveats="set_rate_disagrees")):
            with self.subTest(caveats=reading.get("caveats")):
                self.assertNotIn("bph_heard", live.from_timegrapher(document(reading=reading)))


class TestReadingTheFile(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "live.json"

    def test_a_file_that_is_not_there_yet_is_no_view(self):
        self.assertIsNone(live.read(self.path))
        self.assertIsNone(live.read(Path(self._tmp.name)))          # a folder

    def test_a_half_written_or_foreign_file_is_no_view_and_never_an_error(self):
        for content in ("", "{", '{"schema": "timegrapher.live/1", "strip": {"beats": [[1, 2',
                        "not json", "[1, 2, 3]", '"text"'):
            self.path.write_text(content, encoding="utf-8")
            self.assertIsNone(live.read(self.path), content)
        self.path.write_bytes(b"\xff\xfe\x00bad bytes")
        self.assertIsNone(live.read(self.path))

    def test_a_whole_file_is_read(self):
        self.path.write_text(json.dumps(document()), encoding="utf-8")
        self.assertEqual(live.read(self.path)["beats_heard"], 184)


class TestSendingItWhileListening(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)
        self.bench = support.Bench()
        self.bench.__enter__()
        self.addCleanup(self.bench.__exit__, None, None, None)
        self.bench.setup(self.server)
        self.server.requests.clear()
        timegrapher.WATCH_EVERY_S = 0.2

    def run_once(self, *extra):
        self.server.queue.append(support.a_request())
        return self.bench.run("run", "--polls", "1", *extra)

    def records(self):
        return [argv for argv in self.bench.timegrapher_runs() if argv[:1] == ["record"]]

    def test_the_strip_grows_on_the_server_while_the_bench_listens(self):
        self.bench.scenario("slow", slow_s=1.6)
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        [record] = self.records()
        live_file = Path(record[record.index("--live") + 1])
        self.assertEqual(live_file.name, "live.json")
        self.assertEqual(live_file.parent, Path(record[1]))             # inside the take's own folder
        self.assertGreaterEqual(len(self.server.lives), 2)
        counts = [len(view["strip"]) for view in self.server.lives]
        self.assertEqual(counts, sorted(counts))                         # it only grows
        self.assertGreater(counts[-1], counts[0])
        newest = self.server.lives[-1]
        self.assertEqual(set(newest), {"recorded_s", "beats_heard", "watch_heard", "rate_s_per_day",
                                       "amplitude_deg", "beat_error_ms", "beat_error_source", "bph",
                                       "period_ms", "strip"})
        self.assertEqual((newest["period_ms"], newest["bph"], newest["rate_s_per_day"]),
                         (125.0, 28800, -6.95))
        for at, lead, side in newest["strip"]:
            self.assertIn(side, (0, 1))
        # The reading itself is still the session report's, posted once at the end.
        self.assertEqual(len(self.server.readings), 1)
        self.assertEqual(self.server.failed, [])

    def test_the_same_view_is_not_sent_twice(self):
        # Once the recorder has finished, the file stops changing while the report is
        # worked out: the bench still says it is listening, with no view to add.
        self.bench.scenario("slow", slow_s=1.2)
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        sent = [json.dumps(view, sort_keys=True) for view in self.server.lives]
        self.assertEqual(len(sent), len(set(sent)))
        self.assertGreater(len(self.server.progress), 0)

    def test_a_server_that_does_not_take_the_live_view_is_sent_none(self):
        self.server.takes_live = False
        self.bench.scenario("slow", slow_s=0.8)
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        [record] = self.records()
        self.assertNotIn("--live", record)                               # Timegrapher is not even asked
        self.assertEqual(self.server.lives, [])
        self.assertGreater(len(self.server.progress), 0)                 # it still says it is listening
        for method, path, _headers, body in self.server.requests:
            if path.endswith("/progress"):
                self.assertEqual(body, {})
        self.assertEqual(len(self.server.readings), 1)

    def test_a_refused_view_is_not_sent_again_and_the_take_goes_on(self):
        self.server.refuse_live = True
        self.bench.scenario("slow", slow_s=1.4)
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.server.lives), 1)                      # one try, then no more
        self.assertGreater(len(self.server.progress), 1)                 # the beat goes on
        self.assertEqual(len(self.server.readings), 1)                   # and so does the reading
        self.assertIn("did not take the live view", self.bench.log_text())

    def test_a_cancel_still_stops_the_take(self):
        self.bench.scenario("slow", slow_s=30)
        self.server.cancel_after = 3
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        self.assertIn("Cancelled from the shop's server. Nothing was read.", text)
        self.assertEqual((list(self.server.readings), self.bench.takes()), ([], []))

    def test_the_live_view_carries_no_token_path_or_text(self):
        self.bench.scenario("slow", slow_s=1.0)
        self.run_once()
        self.assertTrue(self.server.lives)
        everything = json.dumps(self.server.lives)
        self.assertNotIn(support.TOKEN, everything)
        self.assertNotIn(str(self.bench.data).replace("\\", "/").split("/")[-1], everything)
        for view in self.server.lives:
            for key, value in view.items():
                if key == "strip":
                    continue
                self.assertTrue(isinstance(value, (int, float, bool)) or value in ("unlock", "drop"),
                                (key, value))

    def test_on_timegrapher_1_2_figures_that_go_blank_mid_take_go_blank_to_the_server(self):
        # The stand-in's 1.2 "gaps": from second 30 of each minute, ten seconds of a watch
        # heard with no figures (#2731), then ten of no regular beat. The stand-in records
        # ten times faster than the clock, so 5.8 s of it reach past second 50.
        import os
        os.environ["FAKE_TG_VERSION"] = "1.2.0"
        self.bench.scenario("gaps", slow_s=5.8)
        code, text = self.run_once()
        self.assertEqual(code, 0, text)
        states = set()
        for view in self.server.lives:
            phase = view["recorded_s"] % 60
            if view["recorded_s"] < 5 or min(abs(phase - edge) for edge in (0, 30, 40, 50, 60)) < 0.2:
                continue                                  # recorded_s is rounded: not at an edge
            figured = {"rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"} & set(view)
            if 30 <= phase < 40:
                states.add("waiting")
                self.assertEqual((figured, view["watch_heard"]), (set(), True), view)
            elif 40 <= phase < 50:
                states.add("none")
                self.assertEqual((figured, view["watch_heard"]), (set(), False), view)
            else:
                states.add("read")
                self.assertEqual((view["rate_s_per_day"], view["amplitude_deg"]), (-6.95, 261.6), view)
        self.assertEqual(states, {"read", "waiting", "none"})            # every kind was sent
        self.assertEqual(len(self.server.readings), 1)                     # and the reading posted
        self.assertEqual(self.server.failed, [])

    def test_a_read_by_hand_sends_no_live_view(self):
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        [record] = self.records()
        self.assertNotIn("--live", record)
        self.assertEqual(self.server.lives, [])


if __name__ == "__main__":
    unittest.main()
