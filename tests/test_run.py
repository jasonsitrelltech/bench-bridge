# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""`bench-bridge run`: Read from Bench, against a stand-in Timegrapher and server.

What these hold:

  * run asks the server for work, saying how its bench is set to listen, and does
    the one request it is handed: it records, reads the report and posts the
    reading under the REQUEST'S key and ids, so the server finishes that request;
  * a request is a position from the bridge's own list and a number of seconds
    inside its own bounds, checked again here. Anything else in a request never
    reaches Timegrapher's command line, and a request the bridge cannot do is
    reported and nothing is run;
  * while Timegrapher listens the server is told so every couple of seconds, and
    a check staff cancelled is stopped: nothing is posted and the take is removed;
  * when the reading cannot be taken the server is told why with a short code;
  * a reading is never lost: with the server away it is kept, and run sends it by
    itself when the server answers again;
  * since 0.9.3, an outbox file another program holds for an instant, or one that
    went meanwhile, never ends run: what could not be done is done on a later round,
    and a reading the outbox could not take is posted all the same; a token refused
    while run runs is asked again for about ten minutes before it stops; and a 404
    page that is not the server's own is waited out at the start;
  * one bridge at a time: a second run, and a read, refuse while one is running;
  * the token is never printed or logged.
"""

import json
import unittest
from pathlib import Path

import support
from bench_bridge import __version__, cli, lock, outbox, timegrapher


class RunCase(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)
        self.bench = support.Bench()
        self.bench.__enter__()
        self.addCleanup(self.bench.__exit__, None, None, None)
        self.bench.setup(self.server)
        self.server.requests.clear()

    def run_for(self, polls=1, *extra):
        return self.bench.run("run", "--polls", str(polls), *extra)

    def posted(self):
        return list(self.server.readings.values())

    def records(self):
        return [argv for argv in self.bench.timegrapher_runs() if argv[:1] == ["record"]]


class TestPickingUpARequest(RunCase):
    def test_with_nothing_waiting_it_asks_and_does_nothing_else(self):
        code, text = self.run_for(3)
        self.assertEqual(code, 0, text)
        self.assertIn("'Main bench' is ready for Read from Bench (80 seconds, DU).", text)
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80}] * 3)
        self.assertEqual(self.bench.pauses, [2.0, 2.0, 2.0])      # the server's own pace
        self.assertEqual((self.posted(), self.records(), self.server.failed), ([], [], []))

    def test_a_request_is_recorded_and_posted_under_its_own_key_and_ids(self):
        self.server.queue.append(support.a_request())
        code, text = self.run_for(2)
        self.assertEqual(code, 0, text)
        self.assertIn("TST-3001, watch 1: Omega Seamaster. Listening for 80 seconds (DU).", text)
        self.assertIn("Reading: ", text)
        self.assertIn("Stored.", text)
        [reading] = self.posted()
        self.assertEqual(reading["reading_key"], support.REQUEST_KEY)
        self.assertEqual((reading["work_order_id"], reading["watch_item_id"]),
                         (support.ORDER["id"], support.WATCHES[0]["id"]))
        self.assertEqual((reading["position"], reading["seconds"], reading["watch_heard"]),
                         ("DU", 80, True))
        self.assertTrue(reading["rate_corrected"])                # the report on the folder
        self.assertEqual(outbox.waiting(), [])
        self.assertEqual(self.server.failed, [])
        # After a request it asks again at once: no wait between the two claims.
        self.assertEqual(len(self.server.claims), 2)
        self.assertEqual(self.bench.pauses, [2.0])

    def test_the_bench_listens_the_way_the_server_answered(self):
        # Today the server answers with the bench's own settings. A later server may
        # name the position itself; the bridge already does what the answer says.
        self.server.queue.append(support.a_request(position="CR", seconds=60))
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("Listening for 60 seconds (CR).", text)
        [record] = self.records()
        self.assertEqual(record[2:7], ["--position", "CR", "--seconds", "60", "--json"])
        self.assertEqual((self.posted()[0]["position"], self.posted()[0]["seconds"]), ("CR", 60))

    def test_nothing_but_a_position_and_a_number_reaches_the_command_line(self):
        self.server.queue.append(support.a_request(
            command="calc.exe", args=["--evil"], folder="C:/Windows",
            watch={"number": 1, "brand": "Omega & calc.exe", "model": "--file x"}))
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        [record] = self.records()
        self.assertEqual(record[0], "record")
        self.assertTrue(Path(record[1]).is_relative_to(self.bench.data / "takes"))
        # The position, the length, and the live file inside the take's own folder
        # (the bridge names it; the request has no say in it).
        self.assertEqual(record[2:], ["--position", "DU", "--seconds", "80", "--json",
                                      "--live", str(Path(record[1]) / "live.json")])
        everything = json.dumps(self.bench.timegrapher_runs())
        for word in ("calc.exe", "--evil", "C:/Windows", "--file"):
            self.assertNotIn(word, everything)

    def test_a_request_the_bridge_cannot_do_is_reported_and_nothing_is_run(self):
        bad = [
            support.a_request(position="XX"),
            support.a_request(position="DU; calc.exe"),
            support.a_request(seconds=5000),
            support.a_request(seconds="80"),
            support.a_request(seconds=True),
            support.a_request(reading_key="a key with spaces"),
            support.a_request(reading_key="../../outside"),
            support.a_request(work_order_id="not an id"),
            # 0.4.0: a lift angle outside Timegrapher's range, or not a number.
            support.a_request(lift_deg=5),
            support.a_request(lift_deg=95),
            support.a_request(lift_deg="53"),
            support.a_request(lift_deg=True),
            support.a_request(lift_deg=[53]),
            support.a_request(lift_deg=float("nan")),
        ]
        self.server.queue.extend(bad)
        code, text = self.run_for(len(bad))
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("this bridge cannot do"), len(bad))
        self.assertEqual(self.server.failed, [(support.REQUEST_ID, "bad_request")] * len(bad))
        self.assertEqual((self.records(), self.posted(), self.bench.takes()), ([], [], []))

    def test_the_lift_angle_asked_for_reaches_timegrapher_and_the_reading(self):
        # 0.4.0: the lift angle staff entered rides the request. Timegrapher computes
        # the amplitude with it, and the reading says the default was not used.
        self.server.queue.append(support.a_request(lift_deg=53.0))
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("Listening for 80 seconds (DU, lift angle 53 deg).", text)
        [record] = self.records()
        self.assertEqual(record[-2:], ["--lift", "53"])
        [reading] = self.posted()
        self.assertEqual((reading["lift_deg"], reading["lift_default"]), (53.0, False))
        self.assertNotIn("lift_unknown", reading["caveats"])
        self.assertNotIn("lift angle default", text)

    def test_with_no_lift_angle_timegrapher_uses_its_default_and_says_so(self):
        self.server.queue.append(support.a_request(lift_deg=None))
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("Listening for 80 seconds (DU).", text)
        [record] = self.records()
        self.assertNotIn("--lift", record)
        [reading] = self.posted()
        self.assertEqual((reading["lift_deg"], reading["lift_default"]), (52.0, True))
        self.assertIn("lift angle default", text)

    def test_a_server_that_takes_no_requests_is_said_so(self):
        self.server.takes_requests = False
        code, text = self.run_for()
        self.assertEqual(code, 1, text)
        self.assertIn("does not take Read from Bench requests yet", text)
        self.assertEqual(self.server.claims, [])

    def test_the_wrong_copy_is_refused_before_it_asks_for_work(self):
        self.server.instance = "another-copy"
        code, text = self.run_for()
        self.assertEqual(code, 1, text)
        self.assertIn("Nothing was sent.", text)
        self.assertEqual(self.server.paths(), [("GET", "/api/health")])


class TestWhileItListens(RunCase):
    def setUp(self):
        super().setUp()
        timegrapher.WATCH_EVERY_S = 0.2

    def test_the_server_is_told_the_bench_is_still_listening(self):
        self.bench.scenario("slow", slow_s=1.2)
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertGreaterEqual(len(self.server.progress), 2)
        self.assertEqual(set(self.server.progress), {support.REQUEST_ID})
        self.assertEqual(len(self.posted()), 1)
        for method, path, headers, _body in self.server.requests:
            if path.startswith("/api/v1/bench/"):
                self.assertEqual(headers.get("Authorization"), f"Bearer {support.TOKEN}")
                self.assertEqual(headers.get("X-Bench-Bridge-Version"), __version__)

    def test_a_cancel_stops_the_recorder_and_nothing_is_posted(self):
        self.bench.scenario("slow", slow_s=30)
        self.server.cancel_after = 2
        self.server.queue.append(support.a_request())
        code, text = self.run_for(2)
        self.assertEqual(code, 0, text)
        self.assertIn("Cancelled from the shop's server. Nothing was read.", text)
        self.assertEqual(len(self.server.progress), 2)            # it stopped at the cancel
        self.assertEqual((self.posted(), outbox.waiting(), self.server.failed), ([], [], []))
        self.assertEqual(self.bench.takes(), [])                  # the take is gone
        self.assertEqual(len(self.server.claims), 2)              # and it went on asking

    def test_a_server_that_stops_answering_does_not_stop_the_take(self):
        # The beat is best effort: with the server away mid-check the bench keeps
        # listening, and the reading is posted (or kept) at the end.
        self.bench.scenario("slow", slow_s=1.0)
        self.server.queue.append(support.a_request())
        original = cli.backoffice.Client.progress

        def away(_self, _rid, _live=None):
            raise cli.backoffice.Unreachable("The server could not be reached (test).")

        cli.backoffice.Client.progress = away
        self.addCleanup(setattr, cli.backoffice.Client, "progress", original)
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.posted()), 1)


class TestWhenTheReadingCannotBeTaken(RunCase):
    def reason_for(self, scenario):
        self.bench.scenario(scenario)
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)                           # run itself carries on
        self.assertEqual(self.posted(), [])
        [(rid, reason)] = self.server.failed
        self.assertEqual(rid, support.REQUEST_ID)
        return reason, text

    def test_timegrapher_stopping_with_an_error_is_reported(self):
        reason, text = self.reason_for("fail")
        self.assertEqual(reason, "timegrapher_failed")
        self.assertIn("Timegrapher stopped with an error", text)

    def test_output_that_is_not_a_document_is_reported(self):
        self.assertEqual(self.reason_for("garbage")[0], "timegrapher_failed")

    def test_a_report_with_no_reading_is_reported(self):
        reason, text = self.reason_for("left_out")
        self.assertEqual(reason, "no_reading")
        self.assertIn("Timegrapher gave no reading", text)

    def test_a_timegrapher_that_cannot_be_started_is_reported(self):
        import os
        os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"] = json.dumps(
            [str(self.bench.root / "no-such-folder" / "timegrapher.exe")])
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.server.failed, [(support.REQUEST_ID, "timegrapher_missing")])

    # 0.9.7: a take that stops with an error while Timegrapher no longer lists its
    # microphone says the microphone is missing, where before it said only that
    # Timegrapher stopped with an error.
    def listening_on(self, device):
        """The bench's own microphone, and so the first stand's, as `stations set stand-1
        --device` leaves them."""
        from bench_bridge import config
        settings = config.load_settings()
        settings.device = device
        stations = config.stations_of(settings)
        stations[0]["device"] = device
        settings.stations = stations
        config.save_settings(settings.check())

    def devices_asked(self):
        return [argv for argv in self.bench.timegrapher_runs() if argv[:1] == ["devices"]]

    def test_a_microphone_timegrapher_no_longer_lists_is_reported_as_missing(self):
        self.listening_on("mic-gone")
        reason, text = self.reason_for("fail")
        self.assertEqual(reason, "microphone_missing")
        # The stand by its name: a Windows id means nothing at the bench.
        self.assertIn("Timegrapher does not see Stand 1's microphone on this computer.", text)
        self.assertIn("in the USB port it was set up on", text)
        self.assertIn("bench-bridge stations set", text)
        self.assertNotIn("Timegrapher stopped with an error", text)
        self.assertEqual(len(self.devices_asked()), 1)

    def test_the_words_name_the_stand_else_the_microphone(self):
        # The stand where the caller knows it; else the microphone's id (`stations check`
        # listens by microphone); a stand on the default input misses every microphone.
        words = timegrapher.missing_words
        self.assertIn("does not see Stand 2's microphone on this computer.", words("mic-gone", "Stand 2"))
        self.assertIn("does not see the microphone mic-gone on this computer.", words("mic-gone"))
        self.assertIn("does not see any microphone on this computer.", words("", "Stand 1"))

    def test_an_empty_list_of_microphones_is_missing_too(self):
        # The bench's only microphone unplugged: Timegrapher answers, with no input at all.
        import os
        os.environ["FAKE_TG_DEVICES"] = "none"
        self.listening_on("mic-default")
        self.assertEqual(self.reason_for("fail")[0], "microphone_missing")

    def test_a_microphone_still_listed_keeps_timegrapher_failed(self):
        self.listening_on("mic-two")
        reason, text = self.reason_for("fail")
        self.assertEqual(reason, "timegrapher_failed")
        self.assertIn("Timegrapher stopped with an error", text)

    def test_a_list_that_cannot_be_had_keeps_timegrapher_failed(self):
        # Nobody can tell whether the microphone is there, so nothing is said of it.
        import os
        os.environ["FAKE_TG_DEVICES"] = "fail"
        self.listening_on("mic-gone")
        self.assertEqual(self.reason_for("fail")[0], "timegrapher_failed")
        self.assertEqual(len(self.devices_asked()), 1)

    def test_a_list_that_is_not_a_list_keeps_timegrapher_failed(self):
        # Timegrapher answered, but not with a list: nobody can tell either.
        import os
        os.environ["FAKE_TG_DEVICES"] = "odd"
        self.listening_on("mic-gone")
        self.assertEqual(self.reason_for("fail")[0], "timegrapher_failed")
        self.assertEqual(len(self.devices_asked()), 1)

    def test_a_take_that_runs_out_of_time_stays_timed_out_and_asks_nothing(self):
        # A microphone that is not there stops Timegrapher at once with an error, never by
        # the clock: only timegrapher_failed asks for the microphones.
        from unittest import mock
        asked = []

        def run(cmd, args, **_kw):
            asked.append(args[0])
            if args[0] == "record":
                raise timegrapher.TimegrapherError("Timegrapher did not finish in time (record).",
                                                   "timed_out")
            return {"devices": []}

        with mock.patch.object(timegrapher, "_run", run):
            with self.assertRaises(timegrapher.TimegrapherError) as raised:
                timegrapher.record(["timegrapher"], self.bench.root / "slow", position="DU",
                                   seconds=80, device="mic-gone", quiet=True, stand="Stand 1")
        self.assertEqual(raised.exception.code, "timed_out")
        self.assertEqual(asked, ["record"])

    def test_the_default_input_with_inputs_listed_keeps_timegrapher_failed(self):
        # A station on the default input has no id to look for: any input will do.
        self.listening_on("")
        self.assertEqual(self.reason_for("fail")[0], "timegrapher_failed")

    def test_the_default_input_with_no_input_at_all_is_missing(self):
        import os
        os.environ["FAKE_TG_DEVICES"] = "none"
        self.listening_on("")
        reason, text = self.reason_for("fail")
        self.assertEqual(reason, "microphone_missing")
        self.assertIn("Timegrapher does not see any microphone on this computer.", text)

    def test_a_played_back_recording_never_asks_for_the_microphones(self):
        import os
        self.bench.scenario("fail")
        os.environ["FAKE_TG_DEVICES"] = "none"
        cmd = json.loads(os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"])
        with self.assertRaises(timegrapher.TimegrapherError) as raised:
            timegrapher.record(cmd, self.bench.root / "played", position="DU", seconds=80,
                               audio_file=str(self.bench.root / "take.wav"), quiet=True)
        self.assertEqual(raised.exception.code, "timegrapher_failed")
        self.assertEqual(self.devices_asked(), [])

    def test_a_take_that_reads_fine_never_asks_for_the_microphones(self):
        self.listening_on("mic-gone")           # the stand-in records from any id
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.posted()), 1)
        self.assertEqual(self.devices_asked(), [])

    def test_no_regular_beat_is_a_reading_not_a_failure(self):
        # Timegrapher heard no watch: that is a result the dialog shows, with no figures.
        self.bench.scenario("no_beat")
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        [reading] = self.posted()
        self.assertFalse(reading["watch_heard"])
        self.assertNotIn("rate_s_per_day", {k for k, v in reading.items() if v is not None})
        self.assertEqual(self.server.failed, [])

    def test_a_reading_the_server_refuses_is_set_aside_and_the_request_failed(self):
        self.server.status_for_post = 409
        self.server.detail_for_post = "That check was cancelled."
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("The server did not accept the reading: That check was cancelled.", text)
        self.assertEqual(outbox.waiting(), [])
        self.assertTrue((self.bench.data / "refused" / f"{support.REQUEST_KEY}.json").is_file())
        self.assertEqual(self.server.failed, [(support.REQUEST_ID, "reading_refused")])


class TestNothingIsLost(RunCase):
    def test_a_reading_taken_while_the_server_is_away_is_sent_when_it_is_back(self):
        self.server.status_for_post = 503
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("The reading is kept and will be sent when the server answers again.", text)
        self.assertEqual([key for key, _ in outbox.waiting()], [support.REQUEST_KEY])
        self.assertEqual(self.server.failed, [])          # kept is not failed: the result will come
        # The server is back. The next run sends it before it asks for work.
        self.server.status_for_post = None
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("Sending the reading of ", text)
        self.assertIn("Stored.", text)
        self.assertEqual(list(self.server.readings), [support.REQUEST_KEY])
        self.assertEqual(outbox.waiting(), [])

    def test_trouble_is_said_once_and_run_carries_on(self):
        self.server.status_for_claim = [503, 503]
        self.server.queue.append(support.a_request())
        code, text = self.run_for(3)
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("Still trying."), 1)
        self.assertEqual(text.count("Connected again."), 1)
        self.assertEqual(self.bench.pauses[:2], [30.0, 30.0])
        self.assertEqual(len(self.posted()), 1)

    def test_a_switched_off_server_is_waited_for(self):
        self.server.status_for_claim = [404]
        code, text = self.run_for(2)
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("Still trying."), 1)

    def test_started_before_the_server_answers_it_waits_and_then_carries_on(self):
        # `run` starts at sign-in, when the bench computer may not be online yet.
        self.server.status_for_hello = [503, 503]
        self.server.queue.append(support.a_request())
        code, text = self.run_for(3)
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("Still trying."), 1)
        self.assertIn("Connected.", text)
        self.assertIn("is ready for Read from Bench", text)
        self.assertEqual(len(self.posted()), 1)
        self.assertEqual(self.bench.pauses[:2], [30.0, 30.0])

    def test_a_server_that_cannot_be_reached_at_all_is_waited_for(self):
        from bench_bridge import config
        settings = config.load_settings()
        settings.server = "http://127.0.0.1:9"            # nothing listens there
        config.save_settings(settings)
        code, text = self.run_for(3)
        self.assertEqual(code, 1, text)                   # only because the test bounds the wait
        self.assertEqual(text.count("Still trying."), 1)
        self.assertIn("could not be reached", text)
        self.assertEqual(self.bench.pauses, [5.0, 10.0])  # it backs off

    def test_a_token_refused_at_the_start_stops_at_once(self):
        self.server.status_for_hello = [401]
        code, text = self.run_for(5)
        self.assertEqual(code, 1, text)
        self.assertIn("The server refused the bench token.", text)
        self.assertEqual(self.bench.pauses, [])

    def test_a_revoked_token_stops_run_with_what_to_do(self):
        # Since 0.9.3 after about ten minutes of refusals, not at the first one: a server
        # whose database is being restored refuses the token for a moment too.
        self.server.status_for_claim = [401] * 30
        code, text = self.run_for(40)
        self.assertEqual(code, 1, text)
        self.assertIn("The server refused the bench token.", text)
        self.assertEqual(text.count("Still trying for about ten minutes, in case the server is being "
                                    "restored."), 1)
        self.assertEqual(len(self.server.claims), cli.REFUSED_TOKEN_TRIES)
        self.assertEqual(self.bench.pauses, [30.0] * (cli.REFUSED_TOKEN_TRIES - 1))
        self.assertEqual(cli.REFUSED_TOKEN_TRIES * cli.TROUBLE_WAIT_S[-1], 600.0)

    def test_a_token_refused_for_a_moment_is_waited_out(self):
        # 0.9.3: one 401 from a claim stopped `run` for good, and every test the bench was
        # recording went unwatched (no Stop, no Abandon, no result) until a person came.
        self.server.status_for_claim = [401, 401]
        self.server.queue.append(support.a_request())
        code, text = self.run_for(4)
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("Still trying"), 1)
        self.assertIn("Connected again.", text)
        self.assertEqual(len(self.posted()), 1)

    def test_refusals_with_an_answer_between_never_add_up_to_a_stop(self):
        last = cli.REFUSED_TOKEN_TRIES - 1
        self.server.status_for_claim = [401] * last + [200] + [401] * last
        code, text = self.run_for(2 * last + 3)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.server.claims), 2 * last + 3)

    def test_a_hosts_own_page_at_the_start_is_waited_for(self):
        # 0.9.3: a 404 page with none of the server's words (a host whose server is down or
        # being restored) stopped `run` at its start, though the switch's own 404 was waited for.
        self.server.host_pages.extend([("/api/v1/bench/hello", 404)] * 2)
        self.server.queue.append(support.a_request())
        code, text = self.run_for(3)
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("Still trying."), 1)
        self.assertIn("a page that is not the server's own (404)", text)
        self.assertIn("Connected.", text)
        self.assertEqual(len(self.posted()), 1)

    def test_the_servers_pace_is_kept_inside_bounds(self):
        self.assertEqual(cli._poll_wait({"poll_after_s": 5}), 5.0)
        self.assertEqual(cli._poll_wait({"poll_after_s": 0}), cli.MIN_POLL_S)
        self.assertEqual(cli._poll_wait({"poll_after_s": 99999}), cli.MAX_POLL_S)
        for junk in ({}, {"poll_after_s": "soon"}, {"poll_after_s": True}, {"poll_after_s": None}, None):
            self.assertEqual(cli._poll_wait(junk, 2.0), 2.0)


class TestTheOutboxNeverEndsRun(RunCase):
    """0.9.3. An outbox file another program held for an instant (a virus scanner, a
    backup), or one that went meanwhile, ended `bench-bridge run` with a traceback:
    done() took in its stride only a file already gone, refuse() wrote and removed with
    no guard, waiting() looked at each file's time outside any guard, put() had none, and
    `run` caught only the server's own troubles. A Power Reserve Test recording meanwhile
    was then reported on by nobody until a person started the bridge again."""

    def held(self, method: str, folder: str, times: int = 1) -> list:
        """Path.<method> refusing its first `times` calls on a file in the data folder's
        `folder`, as Windows refuses a file another program has open."""
        real, refused = getattr(Path, method), []

        def refusing(path, *args, **kwargs):
            if path.parent.name == folder and len(refused) < times:
                refused.append(path.name)
                raise PermissionError(13, "The process cannot access the file because it is being "
                                          "used by another process", str(path))
            return real(path, *args, **kwargs)

        setattr(Path, method, refusing)
        self.addCleanup(setattr, Path, method, real)
        return refused

    def test_a_stored_reading_that_cannot_leave_the_outbox_now_goes_again_and_is_stored_once(self):
        refused = self.held("unlink", "outbox")
        self.server.queue.append(support.a_request())
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertNotIn("Traceback", text)
        self.assertIn("Stored.", text)
        self.assertEqual(refused, [f"{support.REQUEST_KEY}.json"])
        self.assertEqual([key for key, _ in outbox.waiting()], [support.REQUEST_KEY])
        self.assertIn("could not be taken out of the outbox", self.bench.log_text())
        # The next round sends it again: the server has it already, and it leaves the outbox.
        code, text = self.run_for()
        self.assertEqual(code, 0, text)
        self.assertIn("Already stored", text)
        self.assertEqual(outbox.waiting(), [])
        self.assertEqual(list(self.server.readings), [support.REQUEST_KEY])
        self.assertEqual(self.server.failed, [])

    def test_a_refused_reading_that_cannot_be_set_aside_now_stays_and_is_moved_later(self):
        key = "take-" + "e" * 32
        reading = {"reading_key": key, "position": "DU"}
        outbox.put(reading)
        refused_copy = self.bench.data / "refused" / f"{key}.json"
        # Its copy cannot be written, then the reading cannot be read: it stays where it is,
        # whole, each time (never set aside empty).
        self.held("write_text", "refused")
        self.assertIs(outbox.refuse(key, "422: That reading was refused."), False)
        self.held("read_text", "outbox")
        self.assertIs(outbox.refuse(key, "422: That reading was refused."), False)
        self.assertEqual(outbox.waiting(), [(key, reading)])
        self.assertFalse(refused_copy.exists())
        # A moment later it moves, whole.
        self.assertIs(outbox.refuse(key, "422: That reading was refused."), True)
        self.assertEqual(outbox.waiting(), [])
        self.assertEqual(json.loads(refused_copy.read_text(encoding="utf-8")),
                         {"refused": "422: That reading was refused.", "reading": reading})

    def test_a_file_that_went_or_is_held_as_the_outbox_is_read_is_left_for_a_later_round(self):
        keys = ["take-" + letter * 32 for letter in "abc"]
        for key in keys:
            outbox.put({"reading_key": key})
        real = Path.stat

        def gone(path, *args, **kwargs):
            if path.name == f"{keys[1]}.json":
                raise FileNotFoundError(2, "The system cannot find the file specified", str(path))
            return real(path, *args, **kwargs)

        Path.stat = gone
        self.addCleanup(setattr, Path, "stat", real)
        self.assertEqual(sorted(key for key, _ in outbox.waiting()), [keys[0], keys[2]])
        # A file whose name is not a reading's key is never sent (refuse and done would refuse it).
        Path.stat = real
        (self.bench.data / "outbox" / "not a key!.json").write_text(
            json.dumps({"reading_key": "not a key!"}), encoding="utf-8")
        self.assertEqual(sorted(key for key, _ in outbox.waiting()), keys)

    def test_an_outbox_that_cannot_be_written_never_ends_run_and_the_reading_is_posted(self):
        put = outbox.put

        def full(reading):
            raise OSError(28, "No space left on device")

        outbox.put = full
        self.addCleanup(setattr, outbox, "put", put)
        self.server.queue.append(support.a_request())
        code, text = self.run_for(2)
        self.assertEqual(code, 0, text)
        self.assertIn("Stored.", text)
        self.assertEqual(list(self.server.readings), [support.REQUEST_KEY])
        self.assertIn("could not be written to the outbox", self.bench.log_text())
        # With the server away as well, it says plainly that this reading is not kept.
        self.server.readings.clear()
        self.server.status_for_post = 503
        self.server.queue.append(support.a_request())
        code, text = self.run_for(2)
        self.assertEqual(code, 0, text)
        self.assertIn("It could not be written to the outbox, so it is not sent again by itself.", text)
        self.assertEqual((outbox.waiting(), self.server.readings), ([], {}))


class TestOneBridgeAtATime(RunCase):
    def test_a_second_run_and_a_read_refuse_while_one_is_running(self):
        with lock.held():
            code, text = self.run_for()
            self.assertEqual(code, 2, text)
            self.assertIn("already running on this computer", text)
            self.assertEqual(self.server.claims, [])
            code, text = self.bench.run("read", "3001", "1")
            self.assertEqual(code, 2, text)
            self.assertIn("already running on this computer", text)
            self.assertEqual((self.records(), self.posted()), ([], []))
        # The lock is let go: both work again.
        code, text = self.bench.run("read", "3001", "1")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.run_for()[0], 0)

    def test_the_lock_is_let_go_however_the_block_ends(self):
        with self.assertRaises(RuntimeError):
            with lock.held():
                raise RuntimeError("boom")
        with lock.held():
            with self.assertRaises(lock.Busy):
                with lock.held():
                    pass

    def test_setup_measures_the_clock_only_when_no_bridge_is_running(self):
        # 0.9.3: setup's offer to measure the clock took no lock, unlike `clock`, so its 20
        # minutes recorded beside a running bridge's checks and tests on the same microphone.
        def setup():
            return self.bench.run("setup", "--server", self.server.url, "--token-file",
                                  str(self.bench.token_file()))

        def clocks():
            return [argv for argv in self.bench.timegrapher_runs() if argv[:1] == ["clock"]]

        cli._interactive = lambda: True                      # support.Bench puts both back
        cli._ask = lambda prompt, ended="": "y" if prompt.startswith("Measure this microphone") else ""
        with lock.held():
            code, text = setup()
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("its clock was not measured. Setup is done. Stop the running bridge, then run: "
                      "bench-bridge clock", text)
        self.assertEqual(clocks(), [])
        self.assertIn("This computer is now the bench 'Main bench'", text)    # the rest of setup is kept
        # With no bridge running, it measures.
        code, text = setup()
        self.assertEqual(code, 0, text)
        self.assertIn("The microphone's clock is measured and saved.", text)
        self.assertEqual(len(clocks()), 1)


class TestTheTokenStaysOut(RunCase):
    def test_run_never_prints_or_logs_the_token(self):
        self.bench.scenario("fail")
        self.server.queue.append(support.a_request())
        self.server.queue.append(support.a_request(position="XX"))
        _code, text = self.run_for(3)
        self.assertNotIn(support.TOKEN, text)
        self.assertNotIn(support.TOKEN, self.bench.log_text())
        self.assertIn("request " + support.REQUEST_ID, self.bench.log_text())


class TestAutostart(RunCase):
    def setUp(self):
        super().setUp()
        import os
        self.startup = self.bench.root / "Startup"
        os.environ["BENCH_BRIDGE_STARTUP_DIR"] = str(self.startup)

    def test_on_writes_one_file_that_starts_run_minimized_and_off_removes_it(self):
        code, text = self.bench.run("autostart", "status")
        self.assertEqual(code, 0, text)
        self.assertIn("Starts at sign-in: no", text)
        code, text = self.bench.run("autostart", "on")
        self.assertEqual(code, 0, text)
        target = self.startup / "bench-bridge.cmd"
        self.assertEqual([p.name for p in self.startup.iterdir()], ["bench-bridge.cmd"])
        raw = target.read_bytes()
        launcher = support.REPO / "bench-bridge.cmd"
        self.assertEqual(raw.decode("utf-8").split("\r\n")[2],
                         f'start "Bench bridge" /min "{launcher}" run')
        self.assertTrue(raw.endswith(b" run\r\n") and b"\n" not in raw.replace(b"\r\n", b""))
        self.assertNotIn(support.TOKEN.encode(), raw)
        self.assertIn("Starts at sign-in: yes", self.bench.run("autostart", "status")[1])
        code, text = self.bench.run("autostart", "off")
        self.assertEqual(code, 0, text)
        self.assertFalse(target.exists())
        self.assertIn("was not set to start", self.bench.run("autostart", "off")[1])

    def test_on_needs_the_bench_to_be_set_up_first(self):
        from bench_bridge import config
        config.settings_path().unlink()
        code, text = self.bench.run("autostart", "on")
        self.assertEqual(code, 1, text)
        self.assertIn("not set up yet", text)
        self.assertFalse(self.startup.exists())


if __name__ == "__main__":
    unittest.main()
