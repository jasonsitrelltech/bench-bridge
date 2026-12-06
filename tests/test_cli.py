# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The command line, end to end, against a stand-in Timegrapher and a stand-in server.

What these hold:

  * setup checks the address and the token against the server, saves both, and
    deletes the file the token came from; the token is never printed or logged;
  * read looks the watch up, records, reads the report on the FOLDER the recorder
    was given (so the stored clock correction applies), posts the reading and
    leaves nothing in the outbox;
  * a reading is never lost: with the server away it is kept (exit 3) and resend
    posts it, with the same key, so it is stored once;
  * a reading the server will never accept is set aside, not sent again; since
    0.9.3 a redirect, or a 404 page that is not the server's own, is not such a
    refusal and the reading is kept;
  * the wrong copy is refused before anything is sent;
  * what Timegrapher did not give is not sent.
"""

import json
import unittest

import support
from bench_bridge import config, outbox


class CliCase(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)
        self.bench = support.Bench()
        self.bench.__enter__()
        self.addCleanup(self.bench.__exit__, None, None, None)

    def posted(self):
        return list(self.server.readings.values())


class TestSetup(CliCase):
    def test_it_saves_the_settings_and_the_token_and_deletes_the_token_file(self):
        token_file = self.bench.token_file()
        code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                    str(token_file), "--no-clock")
        self.assertEqual(code, 0, text)
        self.assertIn("This computer is now the bench 'Main bench' of Test Shop.", text)
        self.assertIn("timegrapher 1.0.1", text)
        self.assertIn("80 seconds, DU", text)
        self.assertFalse(token_file.exists())                 # the file is gone
        settings = config.load_settings()
        self.assertEqual((settings.server, settings.instance, settings.bench_name, settings.shop),
                         (self.server.url, "test-copy", "Main bench", "Test Shop"))
        self.assertEqual(config.load_token(), support.TOKEN)
        # The token is in the token store and nowhere else.
        self.assertNotIn(support.TOKEN, text)
        self.assertNotIn(support.TOKEN, self.bench.log_text())
        self.assertNotIn(support.TOKEN, config.settings_path().read_text(encoding="utf-8"))
        self.assertEqual(self.server.paths(), [("GET", "/api/health"), ("GET", "/api/v1/bench/hello")])

    def test_a_terminal_with_nobody_typing_does_not_crash_setup(self):
        # The first real run: the terminal looked interactive, setup asked a question,
        # and the input had already ended. Every question now takes "" for an answer.
        from bench_bridge import cli
        cli._interactive = lambda: True
        try:
            code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                        str(self.bench.token_file()), "--no-clock")
        finally:
            cli._interactive = lambda: False
        self.assertEqual(code, 0, text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(config.load_settings().device, "")      # Enter: the default microphone

    def test_a_wrong_token_saves_nothing(self):
        code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                    str(self.bench.token_file(support.OTHER_TOKEN)), "--no-clock")
        self.assertEqual(code, 1, text)
        self.assertIn("refused the bench token", text)
        # 0.9.5: a replaced token is fixed with the bench's New token, which keeps its tests;
        # adding the bench again is said only for one that was revoked
        self.assertIn("run setup with the New token", text)
        self.assertIn("If it was revoked, add it again", text)
        self.assertNotIn("Add this bench again", text)
        self.assertFalse(config.settings_path().exists())
        self.assertFalse(config.token_path().exists())
        self.assertNotIn(support.OTHER_TOKEN, text)

    def test_something_that_is_not_a_token_or_an_address_is_refused_before_any_call(self):
        code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                    str(self.bench.token_file("password123")), "--no-clock")
        self.assertEqual(code, 1, text)
        self.assertIn("That is not a bench token", text)
        code, text = self.bench.run("setup", "--server", "http://example.com", "--token-file",
                                    str(self.bench.token_file()), "--no-clock")
        self.assertEqual(code, 1, text)
        self.assertIn("must start with https://", text)
        self.assertEqual(self.server.requests, [])

    def test_a_server_with_the_bridge_switched_off_says_so(self):
        self.server.switch_on = False
        code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                    str(self.bench.token_file()), "--no-clock")
        self.assertEqual(code, 1, text)
        self.assertIn("switched off on the shop's server", text)


class TestRead(CliCase):
    def setUp(self):
        super().setUp()
        self.bench.setup(self.server)
        self.server.requests.clear()

    def test_a_reading_is_taken_posted_and_stored_once(self):
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("TST-3001, watch 1: Omega Seamaster.", text)
        self.assertIn("Listening for 80 seconds (DU).", text)
        self.assertIn("Reading: +4.2 s/d +/-0.8, 271 deg +/-3.1, beat error 0.3 ms +/-0.1, "
                      "lift angle default", text)
        self.assertIn("Stored.", text)
        (reading,) = self.posted()
        self.assertEqual(reading["work_order_id"], support.ORDER["id"])
        self.assertEqual(reading["watch_item_id"], support.WATCHES[0]["id"])
        self.assertEqual((reading["position"], reading["seconds"]), ("DU", 80))
        self.assertEqual((reading["rate_s_per_day"], reading["rate_se"]), (4.2, 0.8))
        self.assertEqual((reading["beat_error_ms"], reading["beat_error_source"]), (-0.31, "unlock"))
        self.assertEqual((reading["read_from_s"], reading["read_to_s"]), (20.0, 80.0))
        self.assertEqual(reading["software"], "timegrapher 1.0.1 (fake000)")
        self.assertRegex(reading["reading_key"], r"\Atake-[0-9a-f]{32}\Z")
        # The report was read on the recorder's FOLDER, so the stored clock
        # correction applied: the report on the take inside it would say otherwise.
        self.assertIs(reading["rate_corrected"], True)
        self.assertEqual(reading["clock_source"], "a stored correction for this input")
        self.assertEqual(outbox.waiting(), [])
        self.assertEqual(self.server.paths(), [
            ("GET", "/api/health"), ("GET", "/api/v1/bench/orders/3001/watches"),
            ("POST", "/api/v1/bench/readings")])
        self.assertNotIn(support.TOKEN, text + self.bench.log_text())

    def test_the_microphone_and_the_length_reach_the_recorder(self):
        settings = config.load_settings()
        settings.device = "mic-two"
        config.save_settings(settings)
        code, text = self.bench.run("read", "TST-3001", "2", "--seconds", "60", "--position", "CL")
        self.assertEqual(code, 0, text)
        (reading,) = self.posted()
        self.assertEqual((reading["position"], reading["seconds"]), ("CL", 60))
        self.assertEqual(reading["watch_item_id"], support.WATCHES[1]["id"])
        (take,) = (self.bench.data / "takes").iterdir()
        state = json.loads((take / "fake_state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["device"], state["seconds"], state["position"]), ("mic-two", 60, "CL"))

    def test_the_lift_angle_on_the_watchs_record_reaches_the_recorder(self):
        # 0.4.0: the server says which lift angle the watch's record holds.
        self.server.watches[0] = {**support.WATCHES[0], "lift_deg": 53.0}
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Listening for 80 seconds (DU, lift angle 53 deg).", text)
        (reading,) = self.posted()
        self.assertEqual((reading["lift_deg"], reading["lift_default"]), (53.0, False))
        (record,) = [a for a in self.bench.timegrapher_runs() if a[:1] == ["record"]]
        self.assertEqual(record[-2:], ["--lift", "53"])

    def test_a_lift_angle_typed_at_the_bench_wins_and_one_out_of_range_is_refused(self):
        self.server.watches[0] = {**support.WATCHES[0], "lift_deg": 53.0}
        code, text = self.bench.run("read", "3001", "1", "--lift", "52.5")
        self.assertEqual(code, 0, text)
        self.assertIn("(DU, lift angle 52.5 deg)", text)
        self.assertEqual(self.posted()[0]["lift_deg"], 52.5)
        for bad in ("95", "9", "nan"):
            code, text = self.bench.run("read", "3001", "1", "--lift", bad)
            self.assertEqual(code, 2, text)                  # wrong usage
            self.assertIn("The lift angle must be from 10 to 90 degrees.", text)
        self.assertEqual(len(self.posted()), 1)              # nothing more was measured
        records = [a for a in self.bench.timegrapher_runs() if a[:1] == ["record"]]
        self.assertEqual(len(records), 1)

    def test_a_record_with_no_lift_angle_leaves_it_to_timegrapher(self):
        self.server.watches[0] = {**support.WATCHES[0], "lift_deg": None}
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Listening for 80 seconds (DU).", text)
        (record,) = [a for a in self.bench.timegrapher_runs() if a[:1] == ["record"]]
        self.assertNotIn("--lift", record)
        self.assertTrue(self.posted()[0]["lift_default"])

    def test_an_order_with_several_watches_asks_which(self):
        code, text = self.bench.run("read", "3001")
        self.assertEqual(code, 2, text)
        self.assertIn("TST-3001 has 2 watches. Say which one, by number:", text)
        self.assertIn("1. Omega Seamaster, 2500", text)
        self.assertIn("2. Rolex Datejust (intake done)", text)
        self.assertEqual(self.posted(), [])
        code, text = self.bench.run("read", "3001", "7")
        self.assertEqual(code, 2, text)
        self.assertIn("no watch number 7", text)

    def test_no_answer_to_which_watch_measures_nothing(self):
        # Someone at the keyboard who presses Enter (or whose input has ended) is told
        # plainly; the answer used to be read as watch number -1.
        from bench_bridge import cli
        cli._interactive = lambda: True
        try:
            code, text = self.bench.run("read", "3001")
        finally:
            cli._interactive = lambda: False
        self.assertEqual(code, 2, text)
        self.assertIn("TST-3001 has 2 watches:", text)
        self.assertIn("No watch number was given, so nothing was measured.", text)
        self.assertNotIn("-1", text)
        self.assertEqual(self.posted(), [])
        self.assertFalse((self.bench.data / "takes").exists()
                         and any((self.bench.data / "takes").iterdir()))

    def test_an_order_with_one_watch_needs_no_number(self):
        self.server.watches = [support.WATCHES[0]]
        code, text = self.bench.run("read", "3001")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.posted()), 1)

    def test_an_unknown_order_stops_before_the_recorder_runs(self):
        code, text = self.bench.run("read", "9999", "1")
        self.assertEqual(code, 1, text)
        self.assertIn("No open work order has that number.", text)
        self.assertFalse((self.bench.data / "takes").exists())

    def test_the_wrong_copy_is_refused_before_anything_is_sent(self):
        self.server.instance = "another-copy"
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 1, text)
        self.assertIn("calls itself 'another-copy'", text)
        self.assertIn("Nothing was sent.", text)
        self.assertEqual(self.server.paths(), [("GET", "/api/health")])
        self.assertNotIn("Authorization", self.server.requests[0][2])

    def test_with_the_server_away_the_reading_is_kept_and_resend_stores_it_once(self):
        self.server.status_for_post = 503
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 3, text)
        self.assertIn("The reading is kept on this computer.", text)
        ((key, kept),) = outbox.waiting()
        self.assertEqual(self.posted(), [])

        self.server.status_for_post = None
        code, text = self.bench.run("resend")
        self.assertEqual(code, 0, text)
        self.assertIn("Stored.", text)
        self.assertEqual(self.posted(), [kept])
        self.assertEqual(outbox.waiting(), [])
        code, text = self.bench.run("resend")
        self.assertIn("Nothing is waiting to be sent.", text)

        # Sent again by hand (a lost answer): the same key, stored once.
        outbox.put(kept)
        code, text = self.bench.run("resend")
        self.assertEqual(code, 0, text)
        self.assertIn("Already stored", text)
        self.assertEqual(len(self.posted()), 1)

    def test_a_revoked_token_keeps_the_reading_for_later(self):
        config.save_token(support.OTHER_TOKEN)
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 1, text)                     # the lookup is refused first
        self.assertIn("refused the bench token", text)
        self.assertFalse((self.bench.data / "takes").exists())

    def test_a_reading_the_server_will_never_accept_is_set_aside(self):
        reading = {"reading_key": "take-" + "0" * 32, "position": "XX", "seconds": 80,
                   "measured_at": "2026-11-13T15:00:00+00:00"}
        outbox.put(reading)
        code, text = self.bench.run("resend")
        self.assertEqual(code, 1, text)
        self.assertIn("did not accept the reading: That reading was refused. (position)", text)
        self.assertEqual(outbox.waiting(), [])
        refused = json.loads((self.bench.data / "refused" / f"{reading['reading_key']}.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(refused["reading"], reading)
        self.assertIn("422", refused["refused"])

    def test_a_redirect_or_a_hosts_own_page_keeps_the_reading_for_later(self):
        # 0.9.3. A redirect, or a 404 page with none of the server's words (a host whose server
        # is down or being restored), said nothing about the reading, yet set it aside for good
        # as if the server had refused its content.
        for answer, words in (("redirect", "The server address redirects elsewhere."),
                              ("page", "a page that is not the server's own (404)")):
            if answer == "redirect":
                self.server.status_for_post = 302
            else:
                self.server.host_pages.append(("/api/v1/bench/readings", 404))
            code, text = self.bench.run("read", "3001", "1")
            self.server.status_for_post = None
            self.assertEqual(code, 3, text)
            self.assertIn(words, text)
            self.assertIn("The reading is kept on this computer.", text)
            self.assertEqual(len(outbox.waiting()), 1)
            self.assertFalse((self.bench.data / "refused").exists())
            code, text = self.bench.run("resend")
            self.assertEqual(code, 0, text)
            self.assertIn("Stored.", text)
            self.assertEqual(outbox.waiting(), [])
        self.assertEqual(len(self.posted()), 2)
        # The server's own 404, with its own words, is still a refusal for good.
        self.server.status_for_post = 404
        self.server.detail_for_post = "That watch is not on that work order."
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 1, text)
        self.assertIn("did not accept the reading: That watch is not on that work order.", text)
        self.assertEqual(outbox.waiting(), [])
        self.assertEqual(len(list((self.bench.data / "refused").glob("*.json"))), 1)


class TestWhatTheWatchDoes(CliCase):
    def setUp(self):
        super().setUp()
        self.bench.setup(self.server)

    def test_a_short_take_posts_a_rate_with_no_plus_or_minus(self):
        self.bench.scenario("short")
        code, text = self.bench.run("read", "3001", "1", "--seconds", "40")
        self.assertEqual(code, 0, text)
        (reading,) = self.posted()
        self.assertEqual(reading["rate_s_per_day"], 4.2)
        self.assertNotIn("rate_se", reading)
        self.assertEqual(reading["seconds"], 40)
        self.assertIn("Reading: +4.2 s/d, 271 deg", text)

    def test_no_regular_beat_posts_no_figures(self):
        self.bench.scenario("no_beat")
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Reading: no regular beat heard", text)
        (reading,) = self.posted()
        self.assertIs(reading["watch_heard"], False)
        for key in ("rate_s_per_day", "amplitude_deg", "beat_error_ms", "rate_se"):
            self.assertNotIn(key, reading)

    def test_a_beat_error_from_the_drop_goes_without_a_plus_or_minus(self):
        self.bench.scenario("drop")
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        (reading,) = self.posted()
        self.assertEqual((reading["beat_error_ms"], reading["beat_error_source"]), (0.4, "drop"))
        self.assertNotIn("beat_error_se", reading)

    def test_a_figure_that_is_not_a_number_is_left_out(self):
        self.bench.scenario("nan")
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        (reading,) = self.posted()
        self.assertNotIn("rate_s_per_day", reading)
        self.assertEqual(reading["amplitude_deg"], 271.3)

    def test_no_reading_in_the_report_posts_nothing(self):
        self.bench.scenario("left_out")
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 1, text)
        self.assertIn("Timegrapher gave no reading: the settling time leaves nothing", text)
        self.assertEqual(self.posted(), [])
        self.assertEqual(outbox.waiting(), [])

    def test_a_recorder_that_fails_or_prints_nonsense_posts_nothing(self):
        for scenario, words in (("fail", "stopped with an error"), ("garbage", "did not print a JSON")):
            self.bench.scenario(scenario)
            code, text = self.bench.run("read", "3001", "1")
            self.assertEqual(code, 1, text)
            self.assertIn(words, text)
        self.assertEqual(self.posted(), [])
        self.assertEqual(outbox.waiting(), [])


class TestSelftestAndStatus(CliCase):
    def test_selftest_needs_no_setup_and_sends_nothing(self):
        code, text = self.bench.run("selftest")
        self.assertEqual(code, 0, text)
        self.assertIn("Reading: +4.2 s/d +/-0.8", text)
        self.assertIn("Nothing was sent to the server.", text)
        self.assertEqual(self.server.requests, [])
        self.assertFalse((self.bench.data / "selftest").exists() and
                         any((self.bench.data / "selftest").iterdir()))

    def test_status_before_and_after_setup(self):
        code, text = self.bench.run("status")
        self.assertEqual(code, 0, text)
        self.assertIn("Not set up yet.", text)
        self.bench.setup(self.server)
        code, text = self.bench.run("status", "--check")
        self.assertEqual(code, 0, text)
        self.assertIn("Bench        Main bench of Test Shop", text)
        self.assertIn("Token        saved", text)
        self.assertIn("token accepted", text)
        self.assertNotIn(support.TOKEN, text)

    def test_another_timegrapher_is_checked_and_saved_and_the_token_is_kept(self):
        # 0.7.1: a bench moves to a newer Timegrapher (1.1.0 for Stop test) with no new
        # token: `bench-bridge timegrapher PATH` checks the program, then saves its path.
        import os
        self.bench.setup(self.server)
        token = (self.bench.home / "token.bin").read_bytes()
        self.server.requests.clear()
        code, text = self.bench.run("timegrapher")
        self.assertEqual(code, 0, text)
        self.assertIn("timegrapher 1.0.1", text)
        self.assertIn("cannot stop a Power Reserve Test early", text)
        # Another program: in these tests every program is the same stand-in, so what
        # the bridge remembers of the first one is forgotten here.
        from bench_bridge import timegrapher
        timegrapher._CAN_STOP.clear()
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        code, text = self.bench.run("timegrapher", r'"C:\Timegrapher 1.1.0\Command Line\timegrapher.exe"')
        self.assertEqual(code, 0, text)
        self.assertIn("This bench now runs timegrapher 1.1.0", text)
        self.assertIn("can stop a Power Reserve Test early (Stop test).", text)
        self.assertEqual(config.load_settings().timegrapher,
                         r"C:\Timegrapher 1.1.0\Command Line\timegrapher.exe")
        self.assertEqual((self.bench.home / "token.bin").read_bytes(), token)
        self.assertEqual(self.server.requests, [])          # nothing is sent anywhere
        # A program that is not there changes nothing.
        saved = os.environ.pop("BENCH_BRIDGE_TIMEGRAPHER_CMD")
        try:
            code, text = self.bench.run("timegrapher", str(self.bench.root / "no-such" / "timegrapher.exe"))
        finally:
            os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"] = saved
        self.assertEqual(code, 2, text)
        self.assertIn("Nothing was changed.", text)
        self.assertEqual(config.load_settings().timegrapher,
                         r"C:\Timegrapher 1.1.0\Command Line\timegrapher.exe")

    def test_open_timegrapher_1_2_is_taken_by_what_its_version_says(self):
        # 0.9.6. Timegrapher is Open Timegrapher from 1.2.0, unzipped into a folder of that
        # name; its command line is still timegrapher.exe, and `--version` still says
        # "timegrapher 1.2.0 (<commit>, built <date>)".
        import os
        from bench_bridge import timegrapher
        self.bench.setup(self.server)
        timegrapher._CAN_STOP.clear()
        os.environ["FAKE_TG_VERSION"] = "1.2.0"
        path = r"C:\Open Timegrapher 1.2.0\Command Line\timegrapher.exe"
        code, text = self.bench.run("timegrapher", f'"{path}"')
        self.assertEqual(code, 0, text)
        self.assertIn("This bench now runs timegrapher 1.2.0 (fake000, built 2026-11-01), from "
                      + path, text)
        self.assertIn("can stop a Power Reserve Test early (Stop test).", text)
        self.assertEqual(config.load_settings().timegrapher, path)
        code, text = self.bench.run("timegrapher")
        self.assertEqual(code, 0, text)
        self.assertIn("timegrapher 1.2.0", text)

    def test_a_command_before_setup_says_to_run_setup(self):
        for argv in (("read", "3001"), ("resend",), ("clock",)):
            code, text = self.bench.run(*argv)
            self.assertEqual(code, 1, text)
            self.assertIn("bench-bridge setup", text)

    def test_old_takes_are_pruned_and_new_ones_kept(self):
        import os
        import time
        self.bench.setup(self.server)
        old = self.bench.data / "takes" / "2026-01-01T00-00-00_old_take"
        old.mkdir(parents=True)
        (old / "audio-001.wav").write_bytes(b"sound")
        long_ago = time.time() - 40 * 86400
        os.utime(old, (long_ago, long_ago))
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        left = [p.name for p in (self.bench.data / "takes").iterdir()]
        self.assertEqual(len(left), 1)
        self.assertNotIn(old.name, left)


if __name__ == "__main__":
    unittest.main()
