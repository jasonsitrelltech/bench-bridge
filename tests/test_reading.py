# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Translating Timegrapher's report into the reading the server stores.

The two rules: a figure Timegrapher did not give is left out, never filled in;
and only a finite number is a number.
"""

import copy
import unittest

import support  # noqa: F401  (puts the repository on sys.path)
from bench_bridge import reading

IDS = {"work_order_id": "o-1", "watch_item_id": "w-1", "reading_key": "take-00000001",
       "measured_at": "2026-11-13T15:00:00+00:00"}


def report(**measurement_changes):
    """A session report written from Timegrapher's published contract (v1.0.1)."""
    measurement = {
        "watch_heard": True, "rate_s_per_day": 4.2, "amplitude_deg": 271.3,
        "beat_error_ms": 0.28, "beat_error_unlock_ms": -0.31, "beat_error_source": "unlock",
        "start_s": 20.0, "end_s": 80.0, "calibrated": True, "clock_ppm": -19.3,
        "clock_source": "a stored  correction for this input",
        "confidence": {"rate": {"se": 0.8}, "amplitude": {"se": 3.1}, "beat_error": {"se": 0.05}},
        "caveats": [{"code": "lift_unknown"}, {"code": "clipped", "fraction": 0.02}],
    }
    measurement.update(measurement_changes)
    return {
        "schema": "timegrapher.session/2",
        "software": {"version": "1.0.1", "git_hash": "abc1234"},
        "bph": 28800, "lift_deg": 52.0,
        "readings": [{"position": "CH", "bph": 28800, "bph_set": None, "duration_s": 80.02,
                      "measurement": measurement}],
        "left_out": [],
    }


def translate(document, **over):
    kwargs = {**IDS, "position": "DU", "seconds": 80, **over}
    return reading.from_timegrapher({"seconds": 80}, document, **kwargs)


class TestAFullReading(unittest.TestCase):
    def test_every_figure_is_carried_with_its_plus_or_minus(self):
        out = translate(report())
        self.assertEqual(out, {
            **IDS, "position": "DU", "seconds": 80, "watch_heard": True,
            "lift_default": True, "caveats": ["lift_unknown", "clipped"],
            "read_from_s": 20.0, "read_to_s": 80.0, "bph": 28800, "lift_deg": 52.0,
            "clock_ppm": -19.3, "rate_s_per_day": 4.2, "rate_se": 0.8,
            "amplitude_deg": 271.3, "amplitude_se": 3.1,
            "beat_error_ms": -0.31, "beat_error_se": 0.05, "beat_error_source": "unlock",
            "rate_corrected": True, "clock_source": "a stored correction for this input",
            "software": "timegrapher 1.0.1 (abc1234)",
        })

    def test_the_report_names_the_position_by_witschis_code(self):
        for witschi, common in (("CH", "DU"), ("CB", "DD"), ("3H", "CU"), ("9H", "CD"),
                                ("6H", "CL"), ("12H", "CR"), ("du", "DU")):
            document = report()
            document["readings"][0]["position"] = witschi
            self.assertEqual(translate(document)["position"], common)
        document = report()
        document["readings"][0]["position"] = "??"
        self.assertEqual(translate(document, position="CL")["position"], "CL")   # what was asked

    def test_the_length_is_the_one_recorded(self):
        document = report()
        document["readings"][0]["duration_s"] = 40.4
        self.assertEqual(translate(document)["seconds"], 40)
        for odd in (None, 5.0, 4000.0, "80"):
            document["readings"][0]["duration_s"] = odd
            self.assertEqual(translate(document)["seconds"], 80)   # falls back to what was asked


class TestWhatTimegrapherDidNotGive(unittest.TestCase):
    def test_a_short_reading_has_a_rate_and_no_plus_or_minus(self):
        document = report()
        document["readings"][0]["measurement"]["confidence"]["rate"]["se"] = None
        out = translate(document)
        self.assertEqual(out["rate_s_per_day"], 4.2)
        self.assertNotIn("rate_se", out)
        self.assertEqual(out["amplitude_se"], 3.1)

    def test_no_regular_beat_carries_no_figure_at_all(self):
        out = translate(report(watch_heard=False, rate_s_per_day=None, amplitude_deg=None,
                               beat_error_ms=None, beat_error_unlock_ms=None,
                               beat_error_source=None, confidence=None,
                               caveats=[{"code": "no_watch", "reason": "scatter"}]))
        self.assertFalse(out["watch_heard"])
        for key in ("rate_s_per_day", "rate_se", "amplitude_deg", "amplitude_se",
                    "beat_error_ms", "beat_error_se", "beat_error_source"):
            self.assertNotIn(key, out)
        self.assertEqual(out["caveats"], ["no_watch"])
        self.assertEqual(out["bph"], 28800)     # the rate listened for is not a reading
        self.assertEqual(reading.summary(out), "no regular beat heard")

    def test_figures_beside_no_regular_beat_are_still_left_out(self):
        out = translate(report(watch_heard=False))
        self.assertNotIn("rate_s_per_day", out)
        self.assertNotIn("amplitude_deg", out)

    def test_a_beat_error_from_the_drop_goes_without_a_plus_or_minus(self):
        # Timegrapher works the standard error out from the unlock windows only.
        out = translate(report(beat_error_unlock_ms=None, beat_error_ms=0.4,
                               beat_error_source="drop"))
        self.assertEqual((out["beat_error_ms"], out["beat_error_source"]), (0.4, "drop"))
        self.assertNotIn("beat_error_se", out)

    def test_the_unlock_wins_where_it_was_found(self):
        out = translate(report(beat_error_source=None))
        self.assertEqual((out["beat_error_ms"], out["beat_error_source"]), (-0.31, "unlock"))
        out = translate(report(beat_error_source=None, beat_error_unlock_ms=None))
        self.assertEqual((out["beat_error_ms"], out["beat_error_source"]), (0.28, "drop"))
        out = translate(report(beat_error_source=None, beat_error_unlock_ms=None, beat_error_ms=None))
        self.assertNotIn("beat_error_ms", out)
        self.assertNotIn("beat_error_source", out)

    def test_only_a_finite_number_is_a_number(self):
        for junk in (float("nan"), float("inf"), "4.2", True, None, [4.2]):
            out = translate(report(rate_s_per_day=junk, clock_ppm=junk))
            self.assertNotIn("rate_s_per_day", out, junk)
            self.assertNotIn("clock_ppm", out, junk)
        self.assertEqual(reading.number(3), 3.0)
        self.assertIsNone(reading.number(False))

    def test_an_uncorrected_rate_says_so(self):
        document = report(calibrated=False)
        for key in ("clock_ppm", "clock_source"):
            del document["readings"][0]["measurement"][key]     # left out when there is no clock
        out = translate(document)
        self.assertIs(out["rate_corrected"], False)
        self.assertNotIn("clock_ppm", out)
        self.assertNotIn("clock_source", out)
        self.assertIn("rate not corrected for the microphone's clock", reading.summary(out))

    def test_on_open_timegrapher_1_2_no_watch_on_auto_has_no_beat_rate_either(self):
        # session/5: where no watch is heard and no rate was set, the reading's beat rate is
        # null (its #2566 and #2738: a rate guessed from noise is no rate heard), and no beats
        # of a watch are counted. The reading goes with none; 1.1.0 named the rate read at.
        document = report(watch_heard=False, rate_s_per_day=None, amplitude_deg=None,
                          beat_error_ms=None, beat_error_unlock_ms=None, beat_error_source=None,
                          confidence=None, beats=0, clean_fraction=0.0,
                          caveats=[{"code": "no_watch", "reason": "scatter"}])
        document.update(schema="timegrapher.session/5", bph=None)
        document["readings"][0].update(bph=None, bph_set=None)
        out = translate(document)
        self.assertIs(out["watch_heard"], False)
        for key in ("bph", "rate_s_per_day", "rate_se", "amplitude_deg", "beat_error_ms", "beat_error_source"):
            self.assertNotIn(key, out)
        self.assertEqual(reading.summary(out), "no regular beat heard")

    def test_on_open_timegrapher_1_2_a_watch_heard_with_no_rate_keeps_what_it_gave(self):
        # A watch off every standard rate on Auto gives no rate; 1.2 names the rate heard in
        # its caveat and beside the reading (`bph_measured`), and the other figures stay.
        document = report(rate_s_per_day=None, confidence={"rate": None, "amplitude": {"se": 3.1}},
                          caveats=[{"code": "off_standard_rate", "bph_measured": 19012.0}])
        document["readings"][0].update(bph_measured=19012.0, bph_measured_se=None)
        out = translate(document)
        self.assertTrue(out["watch_heard"])
        self.assertNotIn("rate_s_per_day", out)
        self.assertNotIn("rate_se", out)
        self.assertEqual((out["amplitude_deg"], out["amplitude_se"], out["bph"]), (271.3, 3.1, 28800))
        self.assertEqual(out["caveats"], ["off_standard_rate"])
        self.assertNotIn("bph_measured", out)                  # what the server stores, only
        self.assertEqual(reading.summary(out), "271 deg +/-3.1, beat error 0.3 ms")

    def test_a_missing_confidence_block_or_measurement_does_not_break_it(self):
        out = translate(report(confidence=None))
        self.assertEqual(out["rate_s_per_day"], 4.2)
        self.assertNotIn("rate_se", out)
        document = report()
        document["readings"][0]["measurement"] = None
        out = translate(document)
        self.assertTrue(out["watch_heard"])
        self.assertNotIn("rate_s_per_day", out)


class TestNoReading(unittest.TestCase):
    def test_an_entry_that_was_left_out_says_why(self):
        document = report()
        document["readings"] = []
        document["left_out"] = [{"file": ".", "position": "CH", "start_s": 0,
                                 "why": "the settling time leaves nothing to read"}]
        with self.assertRaises(reading.NoReading) as caught:
            translate(document)
        self.assertEqual(str(caught.exception), "the settling time leaves nothing to read")

    def test_a_report_with_no_readings_at_all(self):
        for document in ({}, {"readings": None}, {"readings": []}, {"readings": ["x"]}, None):
            with self.assertRaises(reading.NoReading):
                translate(copy.deepcopy(document))


class TestTheConsoleLine(unittest.TestCase):
    def test_it_is_plain_ascii_and_shows_the_size_of_the_beat_error(self):
        line = reading.summary(translate(report()))
        self.assertEqual(line, "+4.2 s/d +/-0.8, 271 deg +/-3.1, beat error 0.3 ms +/-0.1, "
                               "lift angle default")
        self.assertTrue(line.isascii())


if __name__ == "__main__":
    unittest.main()
