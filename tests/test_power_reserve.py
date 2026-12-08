# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Power Reserve Tests (0.5.0), against a stand-in Timegrapher and server.

What these hold:

  * `run` reports the bench's stations to a server that takes Power Reserve Tests,
    and says in every claim that it runs them; a server that does not take them is
    never told, so an older server sees the bridge it knew;
  * a run starts its recorder as its own process and returns at once: the bench
    keeps asking for work (it stays online) while the watch runs down;
  * while the recorder runs, the summary goes every so often (the latest reading
    and the trend); when it ends, the power-reserve/1 result is posted, with the
    lift angle the run used and Timegrapher's version, and nothing else;
  * a run survives the bridge being stopped and started again: the recorder goes
    on, and the next `run` finds it and posts its result, without starting it twice;
  * a recorder that ends with no result is reported (recorder_ended); a run with no
    room for its sound (disk_full), on a station this computer does not have
    (no_station), or with a value outside the bridge's own bounds (bad_request) is
    refused and nothing starts;
  * a run the shop abandoned is ended at the next word, and nothing is posted;
  * a result the server cannot take now is kept and posted later;
  * the computer is asked to stay awake while a recorder runs, and let go after;
  * a finished run's folders go after keep_run_days; a running one never does;
  * since 0.6.0, several recorders at once, one a station on its own microphone,
    when the shop hands a second run while one records (its setting for the
    bench); the room a recording run may still need is kept for it; two stations
    never share a microphone; and `bench-bridge stations` lists, adds and removes
    stations, never the first (where Read from Bench listens);
  * since 0.6.1, `stations set` changes a stand's microphone (the first stand's is
    the bench's own) or position; by hand, add and set listen to the free
    microphones and take the one picked; `stations check` says what each stand
    hears; and `run` turns the tests off while two stands are on one microphone,
    and says a stand whose microphone is not connected;
  * since 0.6.2, by hand, the bridge listens when the person says the watch is on,
    and Enter listens again; with nobody to answer it neither listens nor changes
    anything;
  * since 0.7.0, a Timegrapher that can stop a recording when asked (1.1.0) is
    started with the run's own stop file and every summary says the run can be
    stopped; when the shop stops it the bridge makes that file once, the recorder
    ends by hand with its hours and the result is posted as for any ending; an
    older Timegrapher gets no stop file and its run says it cannot be stopped;
  * since 0.8.3, a file of a run that cannot be read or replaced for an instant
    (a virus scanner, a backup, another program) never ends the bridge and never
    fails a finished run: a state that was not kept is kept on a later round, a
    result that could not be read is read again, and a run whose state could not
    be written at its start is not left recording alone; and the server's word on
    the trend is followed down as well as up;
  * since 0.9.0, a test starts with a 45 second read on Auto in a folder of its own,
    and the recorder holds the rate it found (`--bph`) for the whole run; a first
    read that heard no regular beat, or only 72,000 bph (a timing microphone's own
    hum), or that Timegrapher ended with an error, records nothing and fails the
    test; while it listens its latest reading is the summary (never done, no trend)
    and every summary says whether its recorder will be stoppable, so a stop asked
    then ends the test once it records; Abandon ends it; it carries on across a
    restart of the bridge; and a recorder whose state cannot be written after it is
    ended and never started again;
  * since 0.9.3, a clock that steps back never holds a running test's summaries (and
    with them Stop and Abandon); setup moves the first stand with the bench's own
    microphone, and `stations remove` takes a name; a latest figure the server would
    not keep is left out of a summary; and a run whose result the server refused is
    kept until a person deletes it;
  * since 0.9.4, `bench-bridge resend` sends such a result again once the cause is put
    right (taken, the run is a posted one; refused again, or not sent, it stays kept;
    `run` never sends one again by itself); and `run` watches the tests already
    recording here whatever became of its stations report, sends again stations the
    server could not take when it started (the tests come on once it does), and starts
    no recorder after a first read while two stands share a microphone.
"""

import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import support
from bench_bridge import backoffice, cli, config, live, outbox, runs


def _first_read(argv) -> bool:
    if argv[:1] != ["record"] or len(argv) < 2:
        return False
    folder = Path(argv[1])
    return folder.name == runs.FIRST_READ_DIR and folder.parent.name.endswith(".bridge")


class PowerReserveCase(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)
        self.server.takes_runs = True
        self.bench = support.Bench()
        self.bench.__enter__()
        self.addCleanup(self.bench.__exit__, None, None, None)
        self.bench.setup(self.server)
        self.server.requests.clear()
        self.server.installs.clear()
        every = cli._summary_every
        cli._summary_every = lambda hello: 0.2
        self.addCleanup(setattr, cli, "_summary_every", every)
        self.awake_calls = []
        awake = runs.awake
        runs.awake = self.awake_calls.append
        self.addCleanup(setattr, runs, "awake", awake)
        free = runs.free_bytes
        self.addCleanup(setattr, runs, "free_bytes", free)
        # Room for every run, whatever disk the tests run on (a CI runner has had
        # under 30 GB free); a test of the room check sets its own figure.
        runs.free_bytes = lambda path: 500 * 1000 ** 3
        runs._children.clear()
        for kept in (runs._unsaved, runs._unread, runs._unread_said, runs._trend_said, runs._ended,
                     runs._trends, runs._saved_key, runs._sampled, runs._sample_said, runs._left_out_said,
                     cli._summary_sent, cli._refused_said, cli._unsent_fails, cli._fail_said,
                     cli._held_state, cli._handed, cli._handed_state, cli._checked_failed, cli._check_said):
            kept.clear()
        self.addCleanup(self._end_all)
        self.stop_when = lambda: False

    def _end_all(self):
        for run in runs.load_all(config.load_settings()):
            runs.end(run)
        runs._children.clear()

    def _pause(self, _seconds):
        if self.stop_when():
            raise KeyboardInterrupt
        time.sleep(0.05)

    def run_until(self, done, polls=600, *extra):
        """Run the bridge until `done()` holds (it is asked between rounds), or polls run out."""
        self.stop_when = done
        cli._pause = self._pause            # support.Bench puts its own back afterwards
        return self.bench.run("run", "--polls", str(polls), *extra)

    def states(self) -> dict:
        return {run.id: run for run in runs.load_all(config.load_settings())}

    def records(self) -> list:
        """Every recorder started, and every take `stations` listened with; not `record
        --help`, which (0.7.0) only asks whether this Timegrapher can stop a recording
        when asked, and not a test's first read (0.9.0: first_reads)."""
        return [argv for argv in self.bench.timegrapher_runs()
                if argv[:1] == ["record"] and "--help" not in argv and not _first_read(argv)]

    def first_reads(self) -> list:
        """Every test's first read (0.9.0): a take into the run's own first-read folder."""
        return [argv for argv in self.bench.timegrapher_runs() if _first_read(argv)]


class TestTheFirstRead(PowerReserveCase):
    """0.9.0: a test starts with a 45 second read on Auto, and its recorder
    holds the rate that read found for the whole run (`--bph`). On Auto, noise at the
    bench made the recorder's live reading lock another rate and its stop check end a
    test while the watch ran (Timegrapher #2496)."""

    def test_the_first_read_listens_45_seconds_on_auto_and_the_recorder_holds_its_rate(self):
        os.environ["FAKE_TG_PR_S"] = "1.5"
        os.environ["FAKE_TG_BPH"] = "21600"           # not the stand-in's usual 28,800
        self.server.queue.append(support.a_run(lift_deg=53.0))
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        (first,) = self.first_reads()
        (argv,) = self.records()
        takes = [a for a in self.bench.timegrapher_runs() if a[:1] == ["record"] and "--help" not in a]
        self.assertEqual(takes, [first, argv])          # the first read, then the recorder
        state = self.states()[support.RUN_ID]
        self.assertEqual(first[1], str(state.bridge_dir / runs.FIRST_READ_DIR))
        self.assertEqual(first[2:9], ["--position", "CU", "--seconds", "45", "--json", "--live",
                                      str(state.bridge_dir / runs.FIRST_LIVE_FILE)])
        self.assertEqual(first[-2:], ["--lift", "53"])
        self.assertFalse({"--bph", "--power-reserve", "--stop-file"} & set(first))   # Auto, one take
        self.assertEqual(argv[1], state.folder)
        self.assertEqual(argv[argv.index("--bph") + 1], "21600")
        self.assertEqual((state.phase, state.bph), (runs.RECORDING, 21600))
        self.assertEqual(self.server.results[support.RUN_ID]["bph"], 21600)
        # The first read's take stays with the run, in a session folder of its own.
        self.assertTrue((state.bridge_dir / runs.FIRST_READ_DIR / "session.toml").is_file())
        self.assertFalse((Path(state.folder) / "fake_state.json").exists())
        self.assertEqual(self.server.failed, [])
        self.assertIn("45 seconds to find the watch's beat rate", text)
        self.assertIn("21,600 bph found in the first 45 seconds", text)

    def test_a_first_read_that_hears_no_watch_records_nothing_and_fails_no_rate(self):
        os.environ["FAKE_TG_HEARS"] = "a-microphone-not-this-one"   # the stand hears no watch
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_rate")])
        self.assertEqual((len(self.first_reads()), self.records()), (1, []))
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")
        self.assertEqual(self.server.results, {})
        self.assertIn("heard no regular beat", text)
        self.assertIn("Nothing is recording.", text)

    def test_a_first_read_of_72000_bph_is_a_microphones_own_hum_and_records_nothing(self):
        os.environ["FAKE_TG_BPH"] = "72000"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_rate")])
        self.assertEqual(self.records(), [])
        self.assertIn("72,000 bph", text)

    def test_a_first_read_that_timegrapher_ends_with_an_error_records_nothing(self):
        self.bench.scenario("fail")                     # the take stops with an error: no document
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "timegrapher_failed")])
        self.assertEqual(self.records(), [])
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")

    # 0.9.7: a first read that stops with an error while Timegrapher no longer lists the
    # station's microphone says the microphone is missing.
    def on_microphone(self, device):
        settings = config.load_settings()
        settings.stations = [{"key": "stand-1", "name": "Stand 1", "device": device, "position": "DU"}]
        config.save_settings(settings.check())

    def asked_after_the_first_read(self) -> list:
        """The lists of microphones asked for after the test's first read; the bridge also
        asks once when it starts, for its stations check."""
        log = self.bench.timegrapher_runs()
        first = next(index for index, argv in enumerate(log) if _first_read(argv))
        return [argv for argv in log[first:] if argv[:1] == ["devices"]]

    def test_a_first_read_whose_microphone_is_gone_says_so_and_records_nothing(self):
        self.on_microphone("mic-gone")
        self.bench.scenario("fail")
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "microphone_missing")])
        self.assertEqual(len(self.asked_after_the_first_read()), 1)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")
        self.assertIn("Timegrapher does not see Stand 1's microphone on this computer, so the first "
                      "read heard nothing. Nothing is recording.", text)
        self.assertIn("in the USB port it was set up on, and start the test again", text)

    def test_a_first_read_whose_microphone_is_listed_keeps_timegrapher_failed(self):
        self.on_microphone("mic-two")
        self.bench.scenario("fail")
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "timegrapher_failed")])

    def test_a_played_back_first_read_that_fails_never_asks_for_the_microphones(self):
        # `run --file` plays a recording in place of the microphones, so a first read that
        # fails there is Timegrapher's error, never a microphone gone.
        os.environ["FAKE_TG_DEVICES"] = "none"
        self.on_microphone("mic-gone")
        self.bench.scenario("fail")
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed), 600, "--file", str(self.bench.root / "take.wav"))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "timegrapher_failed")])
        self.assertIn("--file", self.first_reads()[0])
        self.assertEqual(self.asked_after_the_first_read(), [])

    def test_a_first_read_with_no_list_of_microphones_keeps_timegrapher_failed(self):
        os.environ["FAKE_TG_DEVICES"] = "fail"
        self.on_microphone("mic-gone")
        self.bench.scenario("fail")
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "timegrapher_failed")])

    def test_while_it_listens_its_latest_reading_is_sent_never_done_with_no_trend(self):
        # The first read takes 10 s of real time (0.9.8; 3 s before). The test ends at the
        # first summary with figures while it listens, so this costs nothing; with 3 s a
        # busy computer could send that summary only once the recorder ran, and the test
        # waited out its polls. The first read still listening is ended at cleanup.
        self.bench.scenario("slow", slow_s=10)
        self.server.queue.append(support.a_run())

        def heard_while_listening():
            return not self.records() and any("amplitude_deg" in (body.get("summary") or {})
                                              for _rid, body in self.server.summaries)

        code, text = self.run_until(heard_while_listening)
        self.assertEqual(code, 130, text)               # stopped while the first read listened
        self.assertEqual(self.states()[support.RUN_ID].phase, runs.FIRST_READ)
        sent = [body for rid, body in self.server.summaries if rid == support.RUN_ID]
        for body in sent:
            self.assertIs(body.get("stoppable"), False)  # this Timegrapher (1.0.1) cannot stop one
            summary = body.get("summary")
            if summary:
                self.assertIs(summary["done"], False)
                self.assertEqual(summary["trend"], [])
                self.assertFalse({"whole", "trend_step_s", "whole_step_s"} & set(summary), summary)
        figured = [body["summary"] for body in sent if "amplitude_deg" in (body.get("summary") or {})]
        self.assertEqual((figured[0]["amplitude_deg"], figured[0]["bph"]), (261.6, 28800))

    def test_a_stop_asked_while_the_first_read_listens_ends_the_test_once_it_records(self):
        # On a Timegrapher that can stop a recording (1.1.0) the card offers Stop test from
        # the start, as before the first read; asked then, it is acted on once the recorder
        # records, which then ends by hand moments later.
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "60"                # would run a minute: the stop ends it
        self.bench.scenario("slow", slow_s=2)            # the first read takes 2 s
        self.server.queue.append(support.a_run())
        asked_while_listening = []

        def posted():
            if self.server.summaries and not self.records() and not self.server.stopped:
                self.server.stopped.add(support.RUN_ID)
                asked_while_listening.append(True)
            return bool(self.server.results)

        code, text = self.run_until(posted)
        self.assertIn(code, (0, 130), text)
        self.assertEqual(asked_while_listening, [True])
        said = [body.get("stoppable") for rid, body in self.server.summaries if rid == support.RUN_ID]
        self.assertTrue(said and all(s is True for s in said), said)   # offered from the start
        (argv,) = self.records()                          # the recorder, with its rate and stop file
        self.assertIn("--bph", argv)
        self.assertIn("--stop-file", argv)
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "by_hand")
        state = self.states()[support.RUN_ID]
        self.assertTrue(state.stop_asked_at)
        self.assertEqual(state.state, "posted")

    def test_a_stop_asked_before_the_recorder_records_waits_until_it_does(self):
        # 0.9.8: Timegrapher refuses a stop file that is already there when it
        # starts. Made in the moment after the recorder was started, before its own check (a
        # busy computer starts it slowly), the stop file ended the test with no recording and
        # no result. The stop now waits until the recorder records: its live file is there.
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "60"                # would run a minute: the stop ends it
        os.environ["FAKE_TG_PR_START_S"] = "1.5"         # the recorder takes 1.5 s to begin
        self.server.queue.append(support.a_run())

        def ended():
            if self.server.summaries:
                self.server.stopped.add(support.RUN_ID)   # Stop test, asked from the start
            return bool(self.server.results or self.server.failed)

        code, text = self.run_until(ended)
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [], text)
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "by_hand")
        self.assertEqual(len(self.records()), 1)         # one recorder, and it recorded

    def test_the_first_reads_summary_is_never_done_and_folds_nothing_into_the_runs_trend(self):
        settings = config.load_settings()
        run = runs.Run(id=support.RUN_ID, reading_key=support.RUN_KEY, station="stand-1", position="DU",
                       folder=str(config.runs_dir(settings) / "TST_power-reserve_x"), phase=runs.FIRST_READ)
        run.bridge_dir.mkdir(parents=True)
        document = {"schema": "timegrapher.live/1", "position": "DU", "seconds": 45.0,
                    "recorded_s": 45.0, "done": True, "beats_heard": 360,
                    "reading": {"watch_heard": True, "rate_s_per_day": 3.04, "amplitude_deg": 284.44,
                                "beat_error_unlock_ms": -0.31, "beat_error_source": "unlock", "bph": 28800},
                    "strip": {"period_s": 0.125, "beats": [[1.0, 0.1, 0]]},
                    "trend": {"t_s": [30, 40], "rate": [3.1, 3.0], "amplitude": [285.0, 284.0],
                              "beat_error": [0.3, 0.3], "beat_error_source": ["unlock"] * 2}}
        (run.bridge_dir / runs.FIRST_LIVE_FILE).write_text(json.dumps(document), encoding="utf-8")
        out = runs.summary(run)
        self.assertIs(out["done"], False)              # the first read's end is not the recorder's
        self.assertEqual(out["trend"], [])
        self.assertEqual((out["amplitude_deg"], out["bph"]), (284.4, 28800))
        self.assertFalse((run.bridge_dir / "trend.json").exists())
        run.phase = runs.RECORDING                     # the recorder's own live file is not there yet
        self.assertIsNone(runs.summary(run))

    def test_a_test_abandoned_while_its_first_read_listens_ends_it_and_records_nothing(self):
        self.bench.scenario("slow", slow_s=30)
        self.server.queue.append(support.a_run())

        def abandoned():
            if self.server.summaries:
                self.server.abandoned.add(support.RUN_ID)
            state = self.states().get(support.RUN_ID)
            return state is not None and state.state == "abandoned"

        code, text = self.run_until(abandoned)
        self.assertEqual(code, 130, text)
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.phase, runs.FIRST_READ)
        self.assertFalse(runs.running(state))           # the first read is ended
        self.assertEqual((self.records(), self.server.results), ([], {}))
        self.assertIn("ended from the shop's server", text)

    def test_a_first_read_carries_on_when_the_bridge_is_stopped_and_started_again(self):
        self.bench.scenario("slow", slow_s=2)
        os.environ["FAKE_TG_PR_S"] = "1.5"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.first_reads()))
        self.assertEqual(code, 130, text)
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.phase, runs.FIRST_READ)
        self.assertTrue(runs.running(state))           # the first read outlived the bridge
        runs._children.clear()                          # a new bridge process starts empty
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn("Watching 1 Power Reserve Test(s) started before", text)
        self.assertEqual((len(self.first_reads()), len(self.records())), (1, 1))   # neither twice
        self.assertEqual(self.server.results[support.RUN_ID]["bph"], 28800)
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_recorder_whose_state_cannot_be_written_is_ended_and_never_started_again(self):
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.status_for_fail = [503, 503]       # and the server is not told at once
        save, end, ended = runs.save, runs.end, []

        def refused(run):
            if run.phase == runs.RECORDING and run.state == "running":
                raise PermissionError(13, "The process cannot access the file", str(run.bridge_dir))
            save(run)

        def ending(run):
            ended.append(run.phase)
            end(run)

        runs.save, runs.end = refused, ending
        self.addCleanup(setattr, runs, "end", end)
        self.addCleanup(setattr, runs, "save", save)
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "failed")])
        self.assertEqual(len(self.records()), 1)       # one recorder, never started again
        self.assertIn(runs.RECORDING, ended)            # and it was ended
        self.assertNotIn(support.RUN_ID, runs._children)

    def test_a_first_read_that_cannot_be_read_for_a_moment_is_read_again(self):
        from unittest import mock
        os.environ["FAKE_TG_PR_S"] = "1.5"
        self.server.queue.append(support.a_run())
        read_bytes, refused = Path.read_bytes, []

        def held(path):
            if path.name == runs.FIRST_FILE and len(refused) < 3:
                refused.append(str(path))
                raise PermissionError(13, "The process cannot access the file", str(path))
            return read_bytes(path)

        with mock.patch.object(Path, "read_bytes", held):
            with self.assertLogs("bench_bridge", level="WARNING") as said:
                code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(len(refused), 3)
        self.assertEqual(self.server.failed, [])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual([line.split(": ", 1)[1] for line in said.output if "first read could not" in line],
                         ["its first read could not be read (PermissionError); it is tried again"])

    def test_a_test_at_its_first_read_keeps_its_room_and_its_folder_with_no_process(self):
        # Its read has ended and its recorder starts on the next round: until then nothing
        # runs, and it must still hold the room its 80 hours need and keep the runs folder
        # where its next `run` will look for it.
        settings = config.load_settings()
        run = runs.Run(id=support.RUN_ID, reading_key=support.RUN_KEY, station="stand-1", position="DU",
                       folder=str(config.runs_dir(settings) / "TST_power-reserve_z"), phase=runs.FIRST_READ)
        runs.save(run)
        self.assertFalse(runs.running(run))
        self.assertTrue(runs.busy(run))
        self.assertEqual(runs.still_to_write(settings), runs.RUN_MAX_BYTES)
        code, text = self.bench.run("setup", "--server", self.server.url, "--token-file",
                                    str(self.bench.token_file()), "--no-clock", "--runs-dir",
                                    str(self.bench.root / "elsewhere"))
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("is recording", text)
        run.phase = runs.RECORDING                       # a recorder that has ended holds neither
        runs.save(run)
        self.assertFalse(runs.busy(run))
        self.assertEqual(runs.still_to_write(settings), 0)

    def test_a_state_file_from_before_0_9_0_is_a_run_already_recording(self):
        settings = config.load_settings()
        run = runs.Run(id=support.RUN_ID, reading_key=support.RUN_KEY, station="stand-1", position="DU",
                       folder=str(config.runs_dir(settings) / "TST_power-reserve_y"))
        runs.save(run)
        path = run.bridge_dir / runs.STATE_FILE
        raw = json.loads(path.read_text(encoding="utf-8"))
        for key in ("phase", "bph", "audio_file"):
            del raw[key]
        path.write_text(json.dumps(raw), encoding="utf-8")
        (loaded,) = runs.load_all(settings)
        self.assertEqual((loaded.phase, loaded.bph, loaded.first_reading), (runs.RECORDING, None, False))


class TestTheFirstReadsRate(unittest.TestCase):
    """0.9.0: the rate a first read gives is Timegrapher's own check of a beat it heard."""

    def test_the_rate_is_a_whole_number_of_a_beat_heard_and_never_72000(self):
        def doc(**check):
            return {"schema": "timegrapher.record/2", "check": check}

        self.assertEqual(runs.first_rate(doc(watch_heard=True, bph=28800)), 28800)
        self.assertEqual(runs.first_rate(doc(watch_heard=True, bph=21600.0)), 21600)
        self.assertEqual(runs.first_rate(doc(watch_heard=True, bph=3600)), 3600)
        self.assertEqual(runs.first_rate(doc(watch_heard=True, bph=144000)), 144000)
        for bad in (doc(watch_heard=False, bph=28800),      # the rate listened for, not a watch's
                    doc(watch_heard=None, bph=28800), doc(watch_heard="true", bph=28800),
                    doc(watch_heard=True, bph=None), doc(watch_heard=True),
                    doc(watch_heard=True, bph=72000),          # a timing microphone's own hum
                    doc(watch_heard=True, bph=28800.5), doc(watch_heard=True, bph="28800"),
                    doc(watch_heard=True, bph=True), doc(watch_heard=True, bph=float("nan")),
                    doc(watch_heard=True, bph=3599), doc(watch_heard=True, bph=144001),
                    {"check": None}, {}, None, []):
            with self.subTest(bad=bad):
                with self.assertRaises(runs.RunError) as raised:
                    runs.first_rate(bad)
                self.assertEqual(raised.exception.code, "no_rate")


class TestStations(PowerReserveCase):
    def test_the_stations_are_reported_and_every_claim_says_it_runs_tests(self):
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "2")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.server.stations,
                         [{"stations": [{"key": "stand-1", "name": "Stand 1", "position": "DU"}],
                           "runs_at_once": True}])
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80, "runs": True}] * 2)
        self.assertIn("Power Reserve Tests on: Stand 1 (DU).", text)

    def test_the_microphone_stays_on_this_computer(self):
        settings = config.load_settings()
        settings.stations = [{"key": "stand-2", "name": "Back stand", "device": "mic-two", "position": "CL"}]
        config.save_settings(settings.check())
        cli._pause = lambda s: None
        self.bench.run("run", "--polls", "1")
        self.assertEqual(self.server.stations[0]["stations"],
                         [{"key": "stand-2", "name": "Back stand", "position": "CL"}])
        self.assertNotIn("mic-two", self.server.everything_sent())

    def test_a_server_that_takes_no_tests_is_never_told(self):
        self.server.takes_runs = False
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "2")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.server.stations, [])
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80}] * 2)

    def test_stations_refused_leave_the_bench_to_read_from_bench(self):
        self.server.status_for_stations = 422
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Power Reserve Tests are off for now", text)
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80}])

    def test_the_settings_hold_checked_stations(self):
        settings = config.load_settings()
        self.assertEqual(config.stations_of(settings),
                         [{"key": "stand-1", "name": "Stand 1", "device": "", "position": "DU"}])
        good = {"key": "stand-1", "name": "Stand 1", "device": "", "position": "DU"}
        for bad in ([{**good, "key": "Stand 1"}], [good, good], [{**good, "position": "UP"}],
                    [{**good, "name": ""}], [{**good, "key": f"s{n}"} for n in range(7)], "stand-1",
                    # 0.6.0: two stations on one microphone (here both on the default input).
                    [good, {**good, "key": "stand-2", "name": "Stand 2"}],
                    [{**good, "device": "mic-two"}, {**good, "key": "stand-2", "device": "mic-two"}]):
            with self.assertRaises(config.ConfigError):
                config.check_stations(bad)


class TestARun(PowerReserveCase):
    def test_a_run_starts_without_waiting_sends_its_summary_and_posts_its_result(self):
        os.environ["FAKE_TG_PR_S"] = "1.5"
        self.server.queue.append(support.a_run(lift_deg=53.0))
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        (argv,) = self.records()
        self.assertEqual(argv[2:5], ["--position", "CU", "--power-reserve"])
        self.assertIn("--live", argv)
        self.assertEqual(argv[-2:], ["--lift", "53"])
        self.assertNotIn("--seconds", argv)
        self.assertNotIn("--device", argv)          # the default input: Timegrapher picks it
        # 0.9.0: after its first read, at the rate that read found.
        self.assertEqual(argv[argv.index("--bph") + 1], "28800")
        (first,) = self.first_reads()
        self.assertNotIn("--device", first)
        # The bench kept asking while the watch ran down: it stayed online.
        self.assertGreater(len(self.server.claims), 3)
        # The summary: the latest reading and the trend, numbers only.
        sent = [body["summary"] for rid, body in self.server.summaries if rid == support.RUN_ID
                and body.get("summary")]
        self.assertTrue(sent, self.server.summaries)
        # The very first summary may be read before the recorder has a figure (it gives none
        # in its first seconds, and a slow machine reads the live file that early), so the
        # figure is checked on the first summary that has one.
        figured = [summary for summary in sent if "amplitude_deg" in summary]
        self.assertTrue(figured, sent)
        self.assertEqual(figured[0]["amplitude_deg"], 261.6)
        self.assertTrue(all(len(point) == 4 for point in sent[-1]["trend"]))
        self.assertNotIn("strip", sent[0])
        # 0.8.0: the trend is the run's own, a point every quarter minute at the middle
        # of its stretch (the stand-in runs a hundred times faster than the clock), with
        # the whole run in quarter hours beside it and what a point of each stands for.
        last = sent[-1]
        self.assertEqual((last["trend_step_s"], last["whole_step_s"]), (15.0, 900.0))
        self.assertTrue(last["trend"], last)
        self.assertTrue(all(point[0] % 15.0 == 7.5 for point in last["trend"]), last["trend"])
        self.assertEqual({tuple(point[1:]) for point in last["trend"]}, {(-6.95, 261.5, 0.79)})
        self.assertEqual(last["whole"], [])          # no quarter hour has passed
        kept = self.states()[support.RUN_ID]
        self.assertTrue((kept.bridge_dir / "trend.json").is_file())
        # The result, as Timegrapher printed it, with the lift angle and its version.
        result = self.server.results[support.RUN_ID]
        self.assertEqual((result["schema"], result["position"], result["ending"]),
                         ("power-reserve/1", "CU", "stopped"))
        self.assertEqual(result["hours"][1], {"hour": 1, "span_s": 12.5, "rate_s_per_day": None,
                                              "amplitude_deg": None, "beat_error_ms": 0.4,
                                              "beat_error_source": "drop", "read_s": 0.0,
                                              "caveats": ["beat_error_from_drop"]})
        self.assertEqual((result["lift_deg"], result["lift_default"]), (53.0, False))
        self.assertEqual(result["software"], "timegrapher 1.0.1 (fake000)")
        self.assertEqual(result["bph"], 28800)       # 0.8.0: the beat rate the run was read at
        self.assertEqual(result["pauses"], [{"from_s": 40.0, "to_s": 75.5}])
        self.assertEqual(self.server.readings, {})   # never posted as a timing reading
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertIn(True, self.awake_calls)
        self.assertEqual(self.awake_calls[-1], False)
        self.assertIn("Power Reserve Test started on Stand 1", text)

    def test_an_older_back_office_is_sent_timegraphers_own_list_and_the_trend_is_still_kept(self):
        # 0.8.1: a back office whose hello does not say it draws the run's own trend
        # draws `trend` as the whole run from its start. Sent the last hour only, its
        # chart would be an empty stretch and a squeezed hour, so it gets what every
        # bridge before 0.8.0 sent; the run's own trend is kept all the same.
        os.environ["FAKE_TG_PR_S"] = "1.5"
        self.server.draws_own_trend = False
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        sent = [body["summary"] for rid, body in self.server.summaries if rid == support.RUN_ID
                and body.get("summary")]
        self.assertTrue(sent, self.server.summaries)
        for summary in sent:
            self.assertFalse({"whole", "trend_step_s", "whole_step_s"} & set(summary), summary)
        # Timegrapher's list: a reading a second from the fourth, not quarter minutes.
        listed = [point[0] for point in sent[-1]["trend"]]
        self.assertEqual(listed[:3], [4.0, 5.0, 6.0])
        kept = self.states()[support.RUN_ID]
        own = json.loads((kept.bridge_dir / "trend.json").read_text(encoding="utf-8"))
        self.assertTrue(own["recent"], own)
        self.assertTrue(all(point[0] % 15.0 == 7.5 for point in own["recent"]))

    def test_a_back_office_updated_under_a_running_bridge_gets_the_trend_with_no_restart(self):
        # 0.8.2. 0.8.1 read the server's word about the trend from the hello when `run`
        # started and never again, so a bench updated BEFORE its back office went on
        # sending Timegrapher's list after the release until someone restarted its
        # bridge. The server now says it in its answer to every summary too.
        os.environ["FAKE_TG_PR_S"] = "4"
        self.server.draws_own_trend = False             # the hello of a back office not yet updated
        self.server.queue.append(support.a_run())

        def sent():
            return [body["summary"] for rid, body in self.server.summaries
                    if rid == support.RUN_ID and body.get("summary")]

        def released_then_done():
            if len(sent()) >= 2 and self.server.summary_says_trend is None:
                self.server.summary_says_trend = True   # the release, under the running bridge
            return bool(self.server.results)

        code, text = self.run_until(released_then_done)
        self.assertIn(code, (0, 130), text)
        own = ["trend_step_s" in summary for summary in sent()]
        self.assertGreaterEqual(own.count(False), 2, own)
        self.assertGreaterEqual(own.count(True), 1, own)
        # Timegrapher's list up to the release, the run's own trend from the next summary on.
        self.assertEqual(own, sorted(own), own)
        self.assertEqual(len(self.records()), 1)        # one recorder throughout: nothing was restarted
        last = sent()[-1]
        self.assertTrue(all(point[0] % 15.0 == 7.5 for point in last["trend"]), last["trend"])

    def test_a_back_office_rolled_back_under_a_running_bridge_is_sent_the_list_again(self):
        # 0.8.3. A back office from before the trend leaves `run_trend` out of its answers; it
        # never says false. 0.8.2 changed its mind only on a plain true or false, so after a
        # real rollback it went on sending its own trend, which the older page draws as the
        # whole run from its start: the last 65 minutes on an axis from 0. (This test answered
        # false, which no back office gives.)
        for answers in ("absent", False):
            with self.subTest(answers=answers):
                os.environ["FAKE_TG_PR_S"] = "3"
                self.server.summaries.clear()
                self.server.results.clear()
                self.server.summary_says_trend = answers     # the hello said yes before the rollback
                self.server.queue.append(support.a_run())
                code, text = self.run_until(lambda: bool(self.server.results))
                self.assertIn(code, (0, 130), text)
                sent = [body["summary"] for rid, body in self.server.summaries
                        if rid == support.RUN_ID and body.get("summary")]
                self.assertGreaterEqual(len(sent), 2, sent)
                self.assertTrue(all("trend_step_s" not in summary for summary in sent[1:]), sent)
                for run in runs.load_all(config.load_settings()):
                    runs.end(run)
                    import shutil
                    shutil.rmtree(run.bridge_dir, ignore_errors=True)
                runs._children.clear()

    def test_a_run_survives_the_bridge_being_stopped_and_started_again(self):
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: len(self.records()) == 1 and len(self.server.summaries) >= 1)
        self.assertEqual(code, 130, text)
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.state, "running")
        self.assertTrue(state.pid)
        self.assertTrue(runs.running(state))           # the recorder outlived the bridge
        runs._children.clear()                          # a new bridge process starts empty
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn("Watching 1 Power Reserve Test(s) started before", text)
        self.assertEqual(len(self.records()), 1)        # never started twice
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_recorder_that_ends_with_no_result_is_reported(self):
        self.bench.scenario("pr_none")
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "recorder_ended")])
        self.assertEqual(self.server.results, {})
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")

    def test_a_run_the_shop_abandoned_is_ended_and_nothing_is_posted(self):
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())

        def abandoned():
            if self.records() and self.server.summaries:
                self.server.abandoned.add(support.RUN_ID)
            state = self.states().get(support.RUN_ID)
            return state is not None and state.state == "abandoned"

        code, text = self.run_until(abandoned)
        self.assertEqual(code, 130, text)
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.phase, runs.RECORDING)
        self.assertFalse(runs.running(state))           # the recorder is ended
        self.assertEqual((self.server.results, self.server.result_calls), ({}, 0))
        self.assertIn("ended from the shop's server", text)

    def test_a_result_the_server_cannot_take_now_is_posted_later(self):
        self.server.status_for_result = 503
        self.server.queue.append(support.a_run())

        def posted():
            if self.server.result_calls >= 1:
                self.server.status_for_result = None
            return bool(self.server.results)

        self.run_until(posted)
        self.assertGreaterEqual(self.server.result_calls, 2)
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")


FIGURES = {"rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source"}
HOUR_KEYS = {"hour", "span_s", "rate_s_per_day", "amplitude_deg", "beat_error_ms", "beat_error_source",
             "read_s", "caveats"}


class TestOnOpenTimegrapher12(PowerReserveCase):
    """0.9.6: Open Timegrapher 1.2.0 prints `record/3`, and gives no figures where no watch was
    heard, on a second or two of beats, and at a beat rate the watch does not beat at (its
    #2566, #2738, #2720, #2731, #2338, #2656, #2843): nulls turn up mid-run in the latest
    reading, the trend and the hours, where 1.1.0 gave a number. A run with them goes on and
    posts its result, and a figure not given is sent as absent: never filled in, never
    carried from an earlier reading."""

    def setUp(self):
        super().setUp()
        os.environ["FAKE_TG_VERSION"] = "1.2.0"

    def sent(self) -> list:
        return [body["summary"] for rid, body in self.server.summaries
                if rid == support.RUN_ID and body.get("summary")]

    def test_figures_that_go_blank_mid_run_go_blank_and_the_run_posts_its_result(self):
        # The stand-in's "gaps": from second 30 of each minute, ten seconds of a watch heard
        # with no figures (#2731), then ten of no regular beat; 200 of its seconds in all.
        os.environ["FAKE_TG_PR_S"] = "2"
        os.environ["FAKE_TG_SLOW_S"] = "0.5"                # its first read, over half a second
        os.environ["FAKE_TG_PR_ENDING"] = "stop_not_confirmed"
        self.bench.scenario("gaps")
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        sent = self.sent()
        self.assertTrue(sent, self.server.summaries)
        for summary in sent:
            at = summary.get("recorded_s", 0.0)
            phase = at % 60
            if at < 5 or min(abs(phase - edge) for edge in (0, 30, 40, 50, 60)) < 0.2:
                continue                                    # recorded_s is rounded: not at an edge
            if 30 <= phase < 50:                            # blank in the document: blank here
                self.assertFalse((FIGURES | {"bph_measured"}) & set(summary), summary)
                self.assertIs(summary["watch_heard"], phase < 40, summary)
            else:
                self.assertEqual((summary["rate_s_per_day"], summary["amplitude_deg"], summary["bph_measured"]),
                                 (-6.95, 261.6, 28797.7), summary)
        # The run's own trend: a quarter minute with no figures leaves no point (37.5, 97.5,
        # 157.5), and every point there is is made of the figures Timegrapher gave, nothing else.
        points = [point for summary in sent for point in summary.get("trend", [])]
        self.assertIn(52.5, {point[0] for point in points})
        self.assertFalse({37.5, 97.5, 157.5} & {point[0] for point in points}, points)
        self.assertEqual({tuple(point[1:]) for point in points}, {(-6.95, 261.5, 0.79)})
        result = self.server.results[support.RUN_ID]
        self.assertEqual((result["ending"], result["bph"], result["software"]),
                         ("stop_not_confirmed", 28800, "timegrapher 1.2.0 (fake000)"))
        self.assertTrue(all(set(hour) == HOUR_KEYS for hour in result["hours"]), result["hours"])
        self.assertEqual([(h["rate_s_per_day"], h["amplitude_deg"], h["beat_error_ms"]) for h in result["hours"]],
                         [(-6.9, 261.5, 0.79), (None, None, 0.4), (None, None, None)])
        self.assertEqual(result["hours"][2]["caveats"], ["no_watch"])
        self.assertEqual((self.states()[support.RUN_ID].state, self.server.failed), ("posted", []))
        self.assertIn("finished (ended early while the watch still ran; its run time is at least that", text)

    def test_a_run_held_at_a_rate_the_watch_does_not_beat_at_names_the_rate_heard_and_posts(self):
        # Its first read found 28,800 and the watch beats at 21,600: held at 28,800, 1.2 hears
        # no regular beat at it and gives no figures for the whole run, and names the rate it
        # hears; the bridge sends that rate as bph_heard.
        os.environ["FAKE_TG_PR_S"] = "1"
        self.bench.scenario("wrong_rate")
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        (argv,) = self.records()
        self.assertEqual(argv[argv.index("--bph") + 1], "28800")
        heard = [summary for summary in self.sent() if "bph_heard" in summary]
        self.assertTrue(heard, self.sent())
        for summary in heard:
            self.assertEqual((summary["bph_heard"], summary["bph"], summary["watch_heard"]), (21600, 28800, False))
            self.assertFalse(FIGURES & set(summary), summary)
            self.assertEqual((summary["trend"], summary.get("whole")), ([], []))   # nothing to draw: nothing made up
        result = self.server.results[support.RUN_ID]
        self.assertEqual((result["ending"], result["bph"]), ("stopped", 28800))   # the rate it was read at
        (hour,) = result["hours"]
        self.assertEqual((hour["rate_s_per_day"], hour["amplitude_deg"], hour["beat_error_ms"],
                          hour["beat_error_source"], hour["caveats"]),
                         (None, None, None, None, ["no_watch", "other_rate_heard"]))
        self.assertEqual((self.states()[support.RUN_ID].state, self.server.failed), ("posted", []))

    def test_a_first_read_that_hears_no_watch_has_no_rate_at_all_and_records_nothing(self):
        # 1.2's check where no watch is heard, on Auto: no beat rate, no beats of a watch (#2738).
        os.environ["FAKE_TG_HEARS"] = "a-microphone-not-this-one"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_rate")])
        printed = json.loads((self.states()[support.RUN_ID].bridge_dir / runs.FIRST_FILE).read_text("utf-8"))
        self.assertEqual(printed["schema"], "timegrapher.record/3")
        self.assertEqual({key: printed["check"][key] for key in ("watch_heard", "bph", "beats_found", "beats_expected")},
                         {"watch_heard": False, "bph": None, "beats_found": 0, "beats_expected": None})
        self.assertEqual(self.records(), [])
        self.assertIn("heard no regular beat", text)


class TestStopByHand(PowerReserveCase):
    """0.7.0: Stop test in the back office ends a run early and keeps its hours,
    through Timegrapher 1.1.0's own stop file (asked for by the shop: Timegrapher
    issue #1570)."""

    def _stop_file_of(self, argv):
        return argv[argv.index("--stop-file") + 1]

    def test_a_timegrapher_that_can_stop_is_given_the_runs_own_stop_file(self):
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "1.5"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        (argv,) = self.records()
        state = self.states()[support.RUN_ID]
        stop_file = Path(self._stop_file_of(argv))
        self.assertEqual(stop_file, state.bridge_dir / runs.STOP_FILE)
        self.assertEqual(state.stop_file, str(stop_file))
        self.assertFalse(stop_file.exists())             # nobody stopped it
        said = [body.get("stoppable") for rid, body in self.server.summaries if rid == support.RUN_ID]
        # 0.9.0: from the first read on, as the recorder will be.
        self.assertTrue(said and all(s is True for s in said), self.server.summaries)
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")

    def test_stopped_in_the_shop_it_ends_by_hand_with_its_hours_and_is_posted(self):
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "60"                # would run a minute: the stop ends it
        self.server.queue.append(support.a_run())
        started = time.monotonic()

        def posted():
            if self.server.summaries:
                self.server.stopped.add(support.RUN_ID)
            return bool(self.server.results)

        code, text = self.run_until(posted)
        self.assertIn(code, (0, 130), text)
        self.assertLess(time.monotonic() - started, 45)
        result = self.server.results[support.RUN_ID]
        self.assertEqual((result["schema"], result["ending"]), ("power-reserve/1", "by_hand"))
        self.assertTrue(result["hours"])                  # the hours so far are kept
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.state, "posted")
        self.assertTrue(state.stop_asked_at)
        self.assertTrue((state.bridge_dir / runs.STOP_FILE).is_file())
        self.assertEqual(len(self.records()), 1)          # stopping never starts anything
        self.assertIn("stopping, as asked in the shop", text)
        self.assertIn("finished (stopped by hand while the watch still ran", text)   # 0.9.1: in words

    def test_stopping_twice_makes_the_stop_file_once(self):
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "30"
        settings = config.load_settings()
        cmd = json.loads(os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"])
        request = {"id": support.RUN_ID, "reading_key": "run-" + "f" * 32, "position": "DU",
                   "station": "stand-1", "lift": None, "label": "TST-3001_w1"}
        run = runs.start(settings, cmd, request)
        self.assertFalse(runs.stop(run))                 # 0.9.0: its first read has nothing to stop
        deadline = time.monotonic() + 20
        while runs.running(run) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(runs.begin_recording(settings, cmd, run), 28800)
        deadline = time.monotonic() + 20                 # until it records (its live file is there)
        while not (run.bridge_dir / runs.LIVE_FILE).is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(runs.stop(run))
        first = run.stop_asked_at
        self.assertTrue(runs.stop(run))
        self.assertEqual(run.stop_asked_at, first)
        self.assertEqual([p.name for p in run.bridge_dir.iterdir() if p.name == runs.STOP_FILE],
                         [runs.STOP_FILE])
        deadline = time.monotonic() + 20
        while runs.running(run) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(runs.running(run))              # the recorder answered the stop file
        self.assertEqual(runs.result(run)["ending"], "by_hand")

    def test_an_older_timegrapher_gets_no_stop_file_and_says_it_cannot_be_stopped(self):
        os.environ["FAKE_TG_PR_S"] = "1.5"               # the stand-in says 1.0.1
        self.server.queue.append(support.a_run())

        def posted():
            if self.server.summaries:
                self.server.stopped.add(support.RUN_ID)  # asked anyway: nothing to do
            return bool(self.server.results)

        code, text = self.run_until(posted)
        self.assertIn(code, (0, 130), text)
        (argv,) = self.records()
        self.assertNotIn("--stop-file", argv)
        said = [body.get("stoppable") for rid, body in self.server.summaries if rid == support.RUN_ID]
        self.assertTrue(said and all(s is False for s in said), self.server.summaries)
        state = self.states()[support.RUN_ID]
        self.assertEqual((state.stop_file, state.stop_asked_at), ("", ""))
        self.assertFalse(runs.stop(state))
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertNotIn("stopping, as asked", text)

    def test_whether_timegrapher_can_stop_is_read_from_its_own_help(self):
        from bench_bridge import timegrapher
        cmd = json.loads(os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"])
        self.assertFalse(timegrapher.can_stop(cmd))      # 1.0.1
        timegrapher._CAN_STOP.clear()
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        self.assertTrue(timegrapher.can_stop(cmd))
        os.environ["FAKE_TG_VERSION"] = "1.0.1"
        self.assertTrue(timegrapher.can_stop(cmd))       # asked once for each program
        self.assertFalse(timegrapher.can_stop([cmd[0], "no-such-program.py"]))


class TestRefused(PowerReserveCase):
    def test_no_room_for_the_sound_or_no_such_station_and_nothing_starts(self):
        runs.free_bytes = lambda path: 10 * 1000 ** 3
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "disk_full")])
        runs.free_bytes = lambda path: 100 * 1000 ** 3
        self.server.failed.clear()
        self.server.queue.append(support.a_run(station="stand-9"))
        self.run_until(lambda: bool(self.server.failed))
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_station")])
        self.assertEqual(self.records(), [])

    def test_a_request_outside_the_bridges_bounds_is_refused_and_nothing_runs(self):
        for bad in ({"position": "UP"}, {"station": "Stand 1"}, {"lift_deg": 99},
                    {"reading_key": "x"}, {"id": "not an id"}):
            self.server.failed.clear()
            self.server.queue.append(support.a_run(**bad))
            self.run_until(lambda: not self.server.queue, polls=5)
            if "id" not in bad:
                self.assertEqual(self.server.failed, [(support.RUN_ID, "bad_request")], bad)
        self.assertEqual(self.records(), [])


RUN_ID_2 = "55555555-5555-4555-8555-555555555555"
RUN_KEY_2 = "run-" + "e" * 32
TWO_STATIONS = [{"key": "stand-1", "name": "Stand 1", "device": "", "position": "DU"},
                {"key": "stand-2", "name": "Stand 2", "device": "mic-two", "position": "CL"}]


class TestSeveralAtOnce(PowerReserveCase):
    """0.6.0: the shop may hand this bench a second run while one records (its
    setting for the bench)."""

    def setUp(self):
        super().setUp()
        settings = config.load_settings()
        settings.stations = [dict(s) for s in TWO_STATIONS]
        config.save_settings(settings.check())

    def test_two_runs_on_two_stations_record_side_by_side_and_both_post(self):
        # Long enough that the two overlap even where a process is slow to start
        # (a Windows CI runner).
        os.environ["FAKE_TG_PR_S"] = "8"
        self.server.queue.append(support.a_run(position="DU"))
        self.server.queue.append(support.a_run(id=RUN_ID_2, reading_key=RUN_KEY_2, station="stand-2",
                                               position="CL"))
        both = []

        def done():
            states = self.states()
            if len(states) == 2 and all(runs.running(s) for s in states.values()):
                both.append(True)              # the two recorders ran at the same moment
            return len(self.server.results) == 2

        code, text = self.run_until(done)
        self.assertIn(code, (0, 130), text)
        self.assertTrue(both, "the two recorders never ran at once")
        first, second = sorted(self.records(), key=lambda argv: "--device" in argv)
        self.assertNotIn("--device", first)                       # Stand 1: the default input
        self.assertEqual(first[2:4], ["--position", "DU"])
        self.assertEqual(second[second.index("--device") + 1], "mic-two")   # Stand 2: its own
        self.assertEqual(second[2:4], ["--position", "CL"])
        self.assertEqual({rid for rid, body in self.server.summaries if body.get("summary")},
                         {support.RUN_ID, RUN_ID_2})
        self.assertEqual(set(self.server.results), {support.RUN_ID, RUN_ID_2})
        self.assertEqual({s.state for s in self.states().values()}, {"posted"})
        self.assertEqual(self.awake_calls[-1], False)
        self.assertIn("Power Reserve Test started on Stand 2", text)

    def test_the_room_a_recording_run_may_still_need_is_kept_for_it(self):
        os.environ["FAKE_TG_PR_S"] = "30"
        runs.free_bytes = lambda path: 40 * 1000 ** 3       # room for one run, not two
        self.server.queue.append(support.a_run())

        def second_refused():
            states = self.states()
            if len(states) == 1 and not self.server.queue and not self.server.failed:
                self.server.queue.append(support.a_run(id=RUN_ID_2, reading_key=RUN_KEY_2,
                                                       station="stand-2", position="CL"))
            # 0.9.0: refused while the first is at its first read too, which then records.
            return bool(self.server.failed) and bool(self.records())

        self.run_until(second_refused)
        self.assertEqual(self.server.failed, [(RUN_ID_2, "disk_full")])
        self.assertEqual(len(self.records()), 1)
        self.assertTrue(runs.running(self.states()[support.RUN_ID]))   # the first goes on
        self.assertGreater(runs.still_to_write(config.load_settings()), 27 * 1000 ** 3)


class TestTheStationsCommand(PowerReserveCase):
    """`bench-bridge stations` (0.6.0)."""

    def stations(self) -> list:
        return config.stations_of(config.load_settings())

    def test_list_names_the_stations_and_the_microphones_timegrapher_sees(self):
        code, text = self.bench.run("stations")
        self.assertEqual(code, 0, text)
        self.assertIn("stand-1", text)
        self.assertIn("(Read from Bench listens here)", text)
        self.assertIn("mic-two  Stand-in Microphone", text)

    def test_add_a_stand_on_its_own_microphone_then_remove_it(self):
        code, text = self.bench.run("stations", "add", "Stand 2", "--device", "mic-two", "--position", "CL")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.stations()[1], {"key": "stand-2", "name": "Stand 2", "device": "mic-two",
                                              "position": "CL"})
        self.assertEqual(self.stations()[0]["key"], "stand-1")    # the first is kept as it was
        self.assertIn("Start the bridge again", text)
        code, text = self.bench.run("stations", "remove", "stand-2")
        self.assertEqual(code, 0, text)
        self.assertEqual([s["key"] for s in self.stations()], ["stand-1"])

    def test_remove_takes_a_station_by_its_name_as_its_help_says(self):
        # 0.9.3: `remove` matched keys only, so "remove Stand 2" said there was no such station.
        self.bench.run("stations", "add", "Stand 2", "--device", "mic-two")
        code, text = self.bench.run("stations", "remove", "stand 2")           # its name, any case
        self.assertEqual(code, 0, text)
        self.assertEqual([s["key"] for s in self.stations()], ["stand-1"])
        for argv, words in ((("remove", "Stand 1"), "Read from Bench listens"),   # the first, by its name
                            (("remove", "Stand 9"), "no station 'Stand 9'"),
                            (("remove",), "bench-bridge stations remove stand-2")):
            code, text = self.bench.run("stations", *argv)
            self.assertEqual(code, cli.EXIT_USAGE, text)
            self.assertIn(words, text)
        self.assertEqual([s["key"] for s in self.stations()], ["stand-1"])

    def test_a_microphone_is_taken_when_timegrapher_cannot_list_them(self):
        # With no list to look in nobody can tell whether it is there, so add and set take
        # it as given.
        os.environ["FAKE_TG_DEVICES"] = "fail"
        code, text = self.bench.run("stations", "add", "Stand 2", "--device", "mic-nine")
        self.assertEqual(code, 0, text)
        code, text = self.bench.run("stations", "set", "stand-2", "--device", "mic-ten")
        self.assertEqual(code, 0, text)
        self.assertEqual([s["device"] for s in self.stations()][1:], ["mic-ten"])

    def test_a_microphone_already_in_use_or_unknown_is_refused(self):
        for device, words in (("mic-default", "already"), ("mic-nine", "sees no microphone")):
            code, text = self.bench.run("stations", "add", "Stand 2", "--device", device)
            self.assertEqual(code, cli.EXIT_USAGE, text)
            self.assertIn(words, text)
        code, text = self.bench.run("stations", "add", "Stand 2")
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("--device", text)
        self.assertEqual(len(self.stations()), 1)

    def test_the_first_station_stays_and_a_running_one_is_not_removed(self):
        code, text = self.bench.run("stations", "remove", "stand-1")
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("Read from Bench listens", text)
        self.bench.run("stations", "add", "Stand 2", "--device", "mic-two")
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run(station="stand-2", position="DU"))
        self.run_until(lambda: len(self.records()) == 1 and bool(self.server.summaries))
        for argv in (("remove", "stand-2"), ("set", "stand-2", "--position", "CL")):
            code, text = self.bench.run("stations", *argv)
            self.assertEqual(code, cli.EXIT_USAGE, text)
            self.assertIn("running on that station", text)
        self.assertEqual(len(self.stations()), 2)
        self.assertEqual(self.stations()[1]["position"], "DU")

    # 0.6.1: set, check, picking a microphone by ear, and the check when the bridge starts.

    def test_set_moves_a_stand_and_the_first_stands_microphone_is_the_benchs_own(self):
        code, text = self.bench.run("stations", "set", "stand-1", "--device", "mic-two", "--position", "CU")
        self.assertEqual(code, 0, text)
        settings = config.load_settings()
        self.assertEqual(config.stations_of(settings)[0],
                         {"key": "stand-1", "name": "Stand 1", "device": "mic-two", "position": "CU"})
        self.assertEqual(settings.device, "mic-two")      # Read from Bench and `clock` follow it
        self.assertEqual(settings.position, "DU")         # a check's own position is unchanged
        self.assertIn("Start the bridge again", text)
        code, text = self.bench.run("stations", "add", "Stand 2", "--device", "mic-default")
        self.assertEqual(code, 0, text)
        for argv, words in ((("set", "Stand 2", "--device", "mic-two"), "already Stand 1's"),
                            (("set", "stand-2", "--device", "mic-nine"), "sees no microphone"),
                            (("set", "stand-7", "--position", "CL"), "no station"),
                            (("set",), "Name the station"),
                            (("set", "stand-2"), "--device")):
            code, text = self.bench.run("stations", *argv)
            self.assertEqual(code, cli.EXIT_USAGE, text)
            self.assertIn(words, text)
        code, text = self.bench.run("stations", "set", "stand 2", "--position", "CL")   # by its name
        self.assertEqual(code, 0, text)
        self.assertEqual(self.stations()[1], {"key": "stand-2", "name": "Stand 2", "device": "mic-default",
                                              "position": "CL"})

    def setup_again(self, *extra):
        return self.bench.run("setup", "--server", self.server.url, "--token-file",
                              str(self.bench.token_file()), "--no-clock", *extra)

    def test_setup_with_a_microphone_named_moves_the_first_stand_with_the_bench(self):
        # 0.9.3: with nobody typing, setup --device moved the bench's own microphone (Read
        # from Bench, `clock`) and left Stand 1, where they listen, on the old one: its Power
        # Reserve Tests went on listening on another microphone.
        self.bench.run("stations", "add", "Stand 2", "--device", "mic-two")
        code, text = self.setup_again("--device", "mic-default")
        self.assertEqual(code, 0, text)
        settings = config.load_settings()
        self.assertEqual(settings.device, "mic-default")
        self.assertEqual([s["device"] for s in config.stations_of(settings)], ["mic-default", "mic-two"])
        self.assertEqual(self.stations()[1]["name"], "Stand 2")              # the others are kept
        # Onto the microphone another stand has: refused, and nothing changes.
        code, text = self.setup_again("--device", "mic-two")
        self.assertEqual(code, cli.EXIT_FAILED, text)
        self.assertIn("already", text)
        self.assertEqual([s["device"] for s in self.stations()], ["mic-default", "mic-two"])
        self.assertEqual(config.load_settings().device, "mic-default")

    def test_by_hand_enter_at_the_microphone_keeps_the_current_one_and_says_so(self):
        # 0.9.3: the question said "Enter for the default" and Enter kept the bench's own.
        code, text = self.setup_again("--device", "mic-two")
        self.assertEqual(code, 0, text)
        asked = []
        cli._interactive = lambda: True
        cli._ask = lambda prompt, ended="": asked.append(prompt) or ""     # support.Bench puts both back
        code, text = self.setup_again()
        cli._interactive = lambda: False
        self.assertEqual(code, 0, text)
        self.assertIn("  2. Stand-in Microphone (current)", text)
        self.assertIn("Which one is on the watch stand? Number, or Enter to keep the current one: ", asked)
        self.assertEqual(config.load_settings().device, "mic-two")
        self.assertEqual(self.stations()[0]["device"], "mic-two")

    def test_by_hand_the_bridge_listens_and_the_stand_takes_the_microphone_picked(self):
        os.environ["FAKE_TG_HEARS"] = "mic-two"
        asked = []
        cli._interactive = lambda: True
        cli._ask = lambda prompt, ended="": asked.append(prompt) or "1"     # support.Bench puts both back
        code, text = self.bench.run("stations", "add", "Stand 2")
        cli._interactive = lambda: False
        self.assertEqual(code, 0, text)
        # Stand 1 is on the default input, so only the other microphone is offered and heard,
        # once the person says the watch is on (0.6.2).
        self.assertIn("1. Stand-in Microphone: a watch, 28,800 bph, 271 degrees", text)
        self.assertEqual(asked, ["Put the watch on the new stand's microphone, keep it still, and "
                                 "press Enter to listen for 20 seconds: ",
                                 "Which microphone is the new stand's? Number, or Enter to listen again: "])
        self.assertEqual(self.stations()[1]["device"], "mic-two")
        heard = [argv[argv.index("--device") + 1] for argv in self.records() if "--device" in argv]
        self.assertEqual(heard, ["mic-two"])
        self.assertEqual(list((config.data_dir() / "listen").rglob("*.*")), [])   # each take is deleted
        # Nothing chosen: nothing changes.
        cli._interactive = lambda: True
        cli._ask = lambda prompt, ended="": "" if "press Enter to listen" in prompt else "no"
        code, text = self.bench.run("stations", "set", "stand-2")
        cli._interactive = lambda: False
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("nothing changed", text)
        self.assertEqual(self.stations()[1]["device"], "mic-two")

    def test_by_hand_enter_listens_again_after_no_microphone_heard_a_watch(self):
        # A listen that runs while the watch is still being put on its stand says
        # "no watch" of a microphone that works.
        os.environ["FAKE_TG_HEARS"] = "nothing"
        asked = []

        def answer(prompt, ended=""):
            asked.append(prompt)
            if prompt.startswith("Which microphone") and "FAKE_TG_HEARS" in os.environ \
                    and os.environ["FAKE_TG_HEARS"] == "nothing":
                os.environ["FAKE_TG_HEARS"] = "mic-two"         # the watch is on now
                return ""                                        # Enter: listen again
            return "1"

        cli._interactive = lambda: True
        cli._ask = answer
        code, text = self.bench.run("stations", "add", "Stand 2")
        cli._interactive = lambda: False
        self.assertEqual(code, 0, text)
        self.assertIn("1. Stand-in Microphone: no watch", text)
        self.assertIn("None of them heard a watch: check that the watch is ticking and sits still "
                      "on the new stand's microphone.", text)
        self.assertIn("1. Stand-in Microphone: a watch, 28,800 bph, 271 degrees", text)
        self.assertEqual(len(asked), 3)
        heard = [argv[argv.index("--device") + 1] for argv in self.records() if "--device" in argv]
        self.assertEqual(heard, ["mic-two", "mic-two"])         # it listened twice
        self.assertEqual(self.stations()[1]["device"], "mic-two")

    def test_by_hand_with_nobody_to_answer_it_neither_listens_nor_changes_anything(self):
        # Windows calls `< NUL` a console too, so this can be reached without a person.
        cli._interactive = lambda: True
        cli._ask = lambda prompt, ended="": ended
        code, text = self.bench.run("stations", "add", "Stand 2")
        cli._interactive = lambda: False
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("nothing changed", text)
        self.assertEqual(self.records(), [])
        self.assertEqual(len(self.stations()), 1)

    def test_check_says_what_each_stand_hears(self):
        os.environ["FAKE_TG_HEARS"] = "mic-two"
        self.bench.run("stations", "add", "Stand 2", "--device", "mic-two")
        code, text = self.bench.run("stations", "check")
        self.assertEqual(code, 0, text)
        self.assertIn("Stand 1 (DU, Stand-in Microphone): no watch", text)
        self.assertIn("Stand 2 (DU, Stand-in Microphone): a watch, 28,800 bph, 271 degrees", text)

    def two_stations(self, second_device: str) -> None:
        settings = config.load_settings()
        settings.stations = [{"key": "stand-1", "name": "Stand 1", "device": "", "position": "DU"},
                             {"key": "stand-2", "name": "Stand 2", "device": second_device, "position": "DU"}]
        config.save_settings(settings.check())

    def test_two_stands_now_on_one_microphone_turn_the_tests_off_when_the_bridge_starts(self):
        # Stand 1 follows the default input, and Stand 2's microphone has become the default.
        self.two_stations("mic-default")
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Power Reserve Tests are off for now: Stand 1 and Stand 2 are both on "
                      "Stand-in Microphone", text)
        self.assertEqual(self.server.stations, [])
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80}])    # checks still taken
        code, text = self.bench.run("stations", "check")
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("both on", text)

    def test_a_stand_whose_microphone_is_not_connected_is_said_and_still_reported(self):
        self.two_stations("mic-gone")
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "1")
        self.assertEqual(code, 0, text)
        self.assertIn("Stand 2's microphone is not connected", text)
        self.assertEqual(len(self.server.stations), 1)


class TestTranslations(unittest.TestCase):
    # What Timegrapher 1.0.1 printed for a 240 second recording played back as a
    # Power Reserve Test, trimmed to the keys the bridge reads.
    RECORD = {
        "schema": "timegrapher.record/2",
        "software": {"name": "timegrapher", "version": "1.0.1", "git_hash": "94ae474-dirty"},
        "input": {"files": [], "settings": {"bph": None, "calibre": None, "device": None,
                                            "lift_deg": 52.0, "seconds": 288000.0}},
        "power_reserve": {
            "schema": "power-reserve/1", "started_utc": "2026-11-14T00:29:48.740Z", "position": "DU",
            "sound_kept": True, "ending": "by_hand", "first_beat_s": 0.17499431179687475,
            "last_beat_s": 239.93607893552337, "run_s": 239.76108462743164, "pauses": [],
            "hours": [{"hour": 0, "span_s": 239.76108462743164, "rate_s_per_day": -4.000588005254713,
                       "amplitude_deg": 269.5617907084183, "beat_error_ms": 0.3993799161501809,
                       "beat_error_source": "unlock", "caveats": [], "read_s": 230.0}]},
    }

    def _run(self, folder: Path, text: str, lift=None) -> runs.Run:
        run = runs.Run(id=support.RUN_ID, reading_key=support.RUN_KEY, station="stand-1", position="DU",
                       folder=str(folder / "take"), lift=lift)
        run.bridge_dir.mkdir(parents=True, exist_ok=True)
        (run.bridge_dir / runs.RESULT_FILE).write_text(text, encoding="utf-8")
        return run

    def test_the_result_is_timegraphers_document_with_the_lift_angle_and_version(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            result = runs.result(self._run(Path(tmp), json.dumps(self.RECORD)))
        self.assertEqual(set(result), {"schema", "started_utc", "position", "sound_kept", "ending",
                                       "first_beat_s", "last_beat_s", "run_s", "pauses", "hours",
                                       "lift_deg", "lift_default", "software", "bph"})
        self.assertEqual((result["ending"], result["lift_deg"], result["lift_default"]), ("by_hand", 52.0, True))
        self.assertEqual(result["software"], "timegrapher 1.0.1 (94ae474-dirty)")
        self.assertEqual(result["hours"][0]["read_s"], 230.0)
        self.assertIsNone(result["bph"])             # this document has no check

    def test_the_beat_rate_is_the_recorders_own_check_or_nothing(self):
        # 0.8.0: `check.bph` of the record document (1.0.1 and 1.1.0 both print it), a
        # whole number inside the server's bounds; anything else is not said.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for given, said in ((28800, 28800), (21600.4, 21600), (18000.0, 18000), (None, None),
                                ("fast", None), (100, None), (999999, None), (True, None),
                                # the edges of the server's own bounds, and just outside them
                                (3600, 3600), (144000, 144000), (3599, None), (144001, None),
                                (3599.6, None), (144000.4, None), (3600.4, 3600), (143999.6, 144000)):
                record = {**self.RECORD, "check": {"watch_heard": True, "bph": given}}
                result = runs.result(self._run(Path(tmp), json.dumps(record)))
                self.assertEqual(result["bph"], said, given)
            for check in (None, "heard", [28800]):
                result = runs.result(self._run(Path(tmp), json.dumps({**self.RECORD, "check": check})))
                self.assertIsNone(result["bph"], check)

    def test_a_document_cut_short_or_without_a_run_is_no_result(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for text in (json.dumps(self.RECORD)[:200], "", json.dumps({**self.RECORD, "power_reserve": None}),
                         json.dumps({**self.RECORD, "power_reserve": {"schema": "power-reserve/9"}})):
                with self.assertRaises(runs.NoResult):
                    runs.result(self._run(Path(tmp), text))

    def test_a_figure_the_server_would_not_keep_is_left_out_never_the_whole_result(self):
        # 0.9.1: the server refuses a result with any figure outside
        # its bounds, and a refused result lost the test's hours. Such a figure is left out
        # (null), never moved to the bound; a condition the server would refuse goes; the
        # hours go once each, in order; the ending goes as Timegrapher wrote it.
        import copy
        import tempfile
        record = copy.deepcopy(self.RECORD)
        reserve = record["power_reserve"]
        reserve.update(ending="stop_not_confirmed", first_beat_s=-1.0, last_beat_s=100.0,
                       run_s=81 * 3600.0 + 5.0,
                       pauses=[{"from_s": 40.0, "to_s": 75.5}, {"from_s": -5.0, "to_s": 10.0},
                               {"from_s": 10.0, "to_s": 81 * 3600.0 + 1.0}])
        reserve["hours"] = [
            {"hour": 1, "span_s": 3600.0, "rate_s_per_day": 12000.0, "amplitude_deg": 999.0,
             "beat_error_ms": 0.3, "beat_error_source": "unlock", "read_s": 3600.0,
             "caveats": [{"code": "lift_unknown"}, "Not A Code", {"code": "x" * 41}, {"code": "beat_error_from_drop"}]},
            {"hour": 0, "span_s": 3600.0, "rate_s_per_day": -4.0, "amplitude_deg": 270.0,
             "beat_error_ms": 150.0, "beat_error_source": "drop", "read_s": 4000.0, "caveats": []},
            {"hour": 1, "span_s": 12.0, "rate_s_per_day": 1.0, "amplitude_deg": 200.0,
             "beat_error_ms": 0.2, "beat_error_source": "unlock", "read_s": 0.0, "caveats": []},
        ]
        record["input"]["settings"]["lift_deg"] = 120.0
        runs._left_out_said.discard(support.RUN_ID)
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp), json.dumps(record))
            with self.assertLogs("bench_bridge", level="WARNING") as said:
                result = runs.result(run)
                again = runs.result(run)                      # each round until it is posted
        self.assertEqual(result, again)
        self.assertEqual(len(said.output), 1)                 # said once
        self.assertIn("7 of its figures are outside what the shop's server keeps", said.output[0])
        self.assertEqual(result["ending"], "stop_not_confirmed")
        self.assertEqual((result["first_beat_s"], result["last_beat_s"], result["run_s"]), (None, 100.0, None))
        self.assertEqual(result["pauses"], [{"from_s": 40.0, "to_s": 75.5}])
        self.assertIsNone(result["lift_deg"])
        self.assertEqual([h["hour"] for h in result["hours"]], [0, 1])
        zero, one = result["hours"]
        self.assertEqual((zero["rate_s_per_day"], zero["amplitude_deg"], zero["beat_error_ms"], zero["read_s"]),
                         (-4.0, 270.0, None, None))
        self.assertEqual((one["span_s"], one["rate_s_per_day"], one["amplitude_deg"], one["beat_error_ms"]),
                         (3600.0, None, None, 0.3))           # the first hour 1 given, its odd figures left out
        self.assertEqual(one["caveats"], ["lift_unknown", "beat_error_from_drop"])

    def test_a_1_2_result_goes_whole_with_its_nulls_whatever_its_ending(self):
        # 0.9.6: what Open Timegrapher 1.2.0 prints for a run held at a rate the watch did
        # not beat at for its first hour (record/3: no regular beat, the rate set, no beats
        # counted), its hours with their own beat rate and plus-or-minus. Every ending its
        # documents name goes as written, and one it adds later goes too.
        import copy
        import tempfile
        record = copy.deepcopy(self.RECORD)
        record.update(schema="timegrapher.record/3", stopped_early=False,
                      software={"name": "timegrapher", "version": "1.2.0", "git_hash": "44c99eb"},
                      check={"from_s": 20.0, "to_s": 7200.0, "watch_heard": False, "bph": 28800,
                             "bph_set": 28800, "bph_set_from": "standard", "beats_found": 0,
                             "beats_expected": None, "rate_s_per_day": None, "amplitude_deg": None,
                             "beat_error_ms": None})
        record["power_reserve"]["hours"] = [
            {"hour": 0, "span_s": 3600.0, "rate_s_per_day": None, "amplitude_deg": None, "beat_error_ms": None,
             "beat_error_source": None, "read_s": 0.0, "bph": 28800,
             "caveats": [{"code": "no_watch", "reason": "skips_places"}, {"code": "other_rate_heard", "heard": 21600}]},
            {"hour": 1, "span_s": 1800.0, "rate_s_per_day": -3.5, "amplitude_deg": 250.0, "beat_error_ms": 0.4,
             "beat_error_source": "unlock", "read_s": 1790.0, "bph": 28800, "rate_se": 0.3, "amplitude_se": 1.1,
             "beat_error_se": 0.02, "caveats": []}]
        with tempfile.TemporaryDirectory() as tmp:
            for ending in ("stopped", "by_hand", "limit", "stop_not_confirmed", "recording_failed",
                           "input_failed", "take_ended"):
                record["power_reserve"]["ending"] = ending
                result = runs.result(self._run(Path(tmp), json.dumps(record)))
                with self.subTest(ending=ending):
                    self.assertEqual((result["ending"], result["bph"], result["software"]),
                                     (ending, 28800, "timegrapher 1.2.0 (44c99eb)"))
                    self.assertEqual(result["hours"], [
                        {"hour": 0, "span_s": 3600.0, "rate_s_per_day": None, "amplitude_deg": None,
                         "beat_error_ms": None, "beat_error_source": None, "read_s": 0.0,
                         "caveats": ["no_watch", "other_rate_heard"]},
                        {"hour": 1, "span_s": 1800.0, "rate_s_per_day": -3.5, "amplitude_deg": 250.0,
                         "beat_error_ms": 0.4, "beat_error_source": "unlock", "read_s": 1790.0, "caveats": []}])
                    json.dumps(result, allow_nan=False)           # numbers, nulls and words only
        for ending in ("stopped", "by_hand", "limit", "stop_not_confirmed", "recording_failed", "input_failed"):
            self.assertNotEqual(cli.ending_words(ending), f"ended: {ending}")   # each said in words

    def test_an_ending_is_said_in_words_on_the_console(self):
        # 0.9.1: the console said Timegrapher's code ("finished (stopped, ran 41 h 12 min)").
        self.assertEqual(cli.ending_words("stopped"), "the watch stopped")
        self.assertEqual(cli.ending_words("stop_not_confirmed"),
                         "ended early while the watch still ran; its run time is at least that")
        self.assertEqual(cli.ending_words("a_reason_from_2027"), "ended: a_reason_from_2027")
        self.assertEqual(cli.ending_words(None), "ended")

    def test_a_trend_file_that_cannot_be_read_or_kept_sends_timegraphers_list_and_spoils_nothing(self):
        # 0.8.2. The run goes on whatever happens to its trend. A file another program
        # holds for a moment was taken for no trend at all, made again from Timegrapher's
        # last minutes and saved over the good one; and a trend that could not be saved
        # was sent all the same, made from scratch each round.
        import tempfile
        from unittest import mock
        from bench_bridge import trend
        document = {"schema": "timegrapher.live/1", "position": "DU", "seconds": 288000.0,
                    "recorded_s": 120.0, "done": False, "beats_heard": 960,
                    "reading": {"watch_heard": True, "rate_s_per_day": 3.0, "amplitude_deg": 284.0,
                                "beat_error_ms": 0.3, "beat_error_source": "unlock", "bph": 28800},
                    "trend": {"t_s": list(range(4, 121)), "rate": [3.0] * 117, "amplitude": [284.0] * 117,
                              "beat_error": [0.3] * 117, "beat_error_source": ["unlock"] * 117}}
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp), "{}")
            (run.bridge_dir / runs.LIVE_FILE).write_text(json.dumps(document), encoding="utf-8")
            first = runs.summary(run)
            self.assertEqual((first["trend_step_s"], len(first["trend"])), (15.0, 8))     # 4 s to 120 s: eight quarter minutes closed
            kept = (run.bridge_dir / trend.TREND_FILE).read_bytes()
            # Two minutes on, with other figures: a trend made again from this alone would not be
            # the file kept (0.8.6: with the same document it was, so a spoiled file passed).
            later = json.loads(json.dumps(document))
            later.update(recorded_s=240.0, beats_heard=1920)
            later["trend"] = {"t_s": list(range(124, 241)), "rate": [5.0] * 117, "amplitude": [270.0] * 117,
                              "beat_error": [0.5] * 117, "beat_error_source": ["unlock"] * 117}
            (run.bridge_dir / runs.LIVE_FILE).write_text(json.dumps(later), encoding="utf-8")
            # Since 0.9.1 the trend is held in memory and read from its file when the bridge
            # holds none for the run: as when it is started again, here.
            runs._forget_trend(run.id)
            # It cannot be read this instant: Timegrapher's list goes, and the file is as it was.
            # The log says so once, however many rounds it lasts, and says when it is over (0.8.3:
            # nothing said why a page drew the older chart).
            with self.assertLogs("bench_bridge", level="INFO") as said:
                with mock.patch.object(trend, "read", side_effect=trend.Unreadable("in use")):
                    unread = runs.summary(run)
                    runs.summary(run)
                    # Checked here, while it cannot be read: a later round would put it back.
                    self.assertEqual((run.bridge_dir / trend.TREND_FILE).read_bytes(), kept)
                after = runs.summary(run)
            self.assertEqual([line.split(": ", 1)[1] for line in said.output], [
                "its own trend could not be read this round; Timegrapher's list was sent",
                "its own trend is kept again"])
            self.assertNotIn("trend_step_s", unread)
            self.assertEqual(unread["trend"][0], [124.0, 5.0, 270.0, 0.5])      # Timegrapher's own list
            # Readable again, the later minutes are folded into the trend that was kept.
            self.assertEqual([p[0] for p in after["trend"][:8]], [p[0] for p in first["trend"]])
            self.assertGreater(len(after["trend"]), len(first["trend"]))
            kept = (run.bridge_dir / trend.TREND_FILE).read_bytes()
            # It cannot be kept: the same, and nothing is said to be the run's own.
            with self.assertLogs("bench_bridge", level="WARNING") as said:
                with mock.patch.object(trend, "save", return_value=False):
                    unkept = runs.summary(run)
                    self.assertEqual((run.bridge_dir / trend.TREND_FILE).read_bytes(), kept)
            self.assertIn("its own trend could not be kept; Timegrapher's list was sent", said.output[0])
            self.assertNotIn("trend_step_s", unkept)
            self.assertNotIn("whole", unkept)
            # A back office that does not draw it: kept all the same, never sent.
            older = runs.summary(run, own_trend=False)
            self.assertNotIn("trend_step_s", older)
            self.assertEqual((run.bridge_dir / trend.TREND_FILE).read_bytes(), kept)

    def test_the_summary_is_the_latest_reading_and_the_trend(self):
        document = {"schema": "timegrapher.live/1", "position": "DU", "seconds": 288000.0,
                    "recorded_s": 3600.0, "done": False, "beats_heard": 28800,
                    "reading": {"watch_heard": True, "rate_s_per_day": 3.04, "amplitude_deg": 284.44,
                                "beat_error_unlock_ms": -0.31, "beat_error_ms": -0.29,
                                "beat_error_source": "unlock", "bph": 28800},
                    "strip": {"period_s": 0.125, "beats": [[1.0, 0.1, 0]]},
                    "trend": {"t_s": [30, 60, 90], "rate": [3.1, None, 3.0], "amplitude": [285.0, 999.0, 284.0],
                              "beat_error": [0.3, 0.3, "x"], "beat_error_source": ["unlock"] * 3}}
        summary = live.summary_from_timegrapher(document)
        self.assertEqual(summary["amplitude_deg"], 284.4)
        self.assertEqual((summary["beat_error_ms"], summary["beat_error_source"]), (-0.31, "unlock"))
        self.assertFalse(summary["done"])
        self.assertNotIn("strip", summary)
        self.assertEqual(summary["trend"], [[30.0, 3.1, 285.0, 0.3], [60.0, None, None, 0.3],
                                            [90.0, 3.0, 284.0, None]])
        self.assertTrue(live.summary_from_timegrapher({**document, "done": True})["done"])
        self.assertIsNone(live.summary_from_timegrapher({"schema": "something else"}))

    def test_a_latest_figure_the_server_would_not_keep_is_left_out_and_the_summary_goes(self):
        # 0.9.3. The server drops a whole summary holding one figure outside what it keeps,
        # and only the trend's points were held to it: with too high a lift angle every
        # summary of the test read past 400 degrees, and the card had no figures and no trend.
        document = {"schema": "timegrapher.live/1", "recorded_s": 3600.0, "done": False, "beats_heard": 28800,
                    "reading": {"watch_heard": True, "rate_s_per_day": 3.04, "amplitude_deg": 455.2,
                                "beat_error_unlock_ms": -0.31, "beat_error_source": "unlock", "bph": 28800},
                    "trend": {"t_s": [30, 60], "rate": [3.1, 3.0], "amplitude": [455.0, 399.9],
                              "beat_error": [0.3, 0.3]}}
        summary = live.summary_from_timegrapher(document)
        self.assertNotIn("amplitude_deg", summary)
        self.assertEqual((summary["rate_s_per_day"], summary["beat_error_ms"], summary["bph"]), (3.04, -0.31, 28800))
        self.assertEqual(summary["trend"], [[30.0, 3.1, None, 0.3], [60.0, 3.0, 399.9, 0.3]])


class TestPrune(PowerReserveCase):
    def test_a_finished_runs_folders_go_after_keep_run_days_and_a_running_one_never(self):
        settings = config.load_settings()
        root = config.runs_dir(settings)
        old = runs.Run(id="a" * 8 + "-1", reading_key="run-" + "a" * 32, station="stand-1",
                       position="DU", folder=str(root / "old_run"))
        live_run = runs.Run(id="b" * 8 + "-1", reading_key="run-" + "b" * 32, station="stand-1",
                            position="DU", folder=str(root / "live_run"))
        for run in (old, live_run):
            Path(run.folder).mkdir(parents=True)
            (Path(run.folder) / "audio-001.flac").write_bytes(b"sound")
            runs.save(run)
        runs.finish(old, "posted")
        old.ended_at = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        runs.save(old)
        runs.prune(settings)
        self.assertFalse(Path(old.folder).exists())
        self.assertFalse(old.bridge_dir.exists())
        self.assertTrue(Path(live_run.folder).exists())  # still recording: never touched

    def test_a_run_whose_result_the_server_refused_is_kept_until_a_person_deletes_it(self):
        # 0.9.3: its folders went 14 days after it ended, though the server keeps nothing of
        # the test and tells the shop the recording stays on the bench computer.
        settings = config.load_settings()
        root = config.runs_dir(settings)
        made = []
        for letter, refused in (("c", True), ("d", False)):
            run = runs.Run(id=letter * 8 + "-1", reading_key="run-" + letter * 32, station="stand-1",
                           position="DU", folder=str(root / f"{letter}_run"), label=f"TST-300{len(made)}_w1")
            Path(run.folder).mkdir(parents=True)
            (Path(run.folder) / "audio-001.flac").write_bytes(b"sound")
            runs.save(run)
            runs.finish(run, "failed", result_refused=refused)
            run.ended_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            runs.save(run)
            made.append(run)
        kept, gone = made
        runs.prune(settings)
        self.assertTrue((Path(kept.folder) / "audio-001.flac").is_file())
        self.assertTrue(kept.bridge_dir.is_dir())
        self.assertFalse(Path(gone.folder).exists())      # one that ended with no result goes, as before
        code, text = self.bench.run("status")
        self.assertEqual(code, 0, text)
        self.assertIn(f"Kept         {kept.label}: its result was not accepted by the server. The "
                      f"recording stays until you delete {kept.folder} and {kept.bridge_dir}", text)
        self.assertNotIn(gone.label, text)

    def test_a_refused_runs_ending_kept_on_a_later_round_is_still_kept_from_prune(self):
        # Its ending could not be saved at once (another program had the state file): the
        # next round keeps it, and the mark with it.
        settings = config.load_settings()
        root = config.runs_dir(settings)
        run = runs.Run(id="e" * 8 + "-1", reading_key="run-" + "e" * 32, station="stand-1",
                       position="DU", folder=str(root / "e_run"))
        Path(run.folder).mkdir(parents=True)
        runs.save(run)
        save = runs.save

        def held(this):
            raise PermissionError(13, "in use", str(this.bridge_dir / runs.STATE_FILE))

        runs.save = held
        try:
            runs.finish(run, "failed", result_refused=True)
        finally:
            runs.save = save
        again = self.states()[run.id]                      # the file still says it runs
        self.assertEqual((again.state, again.result_refused), ("running", False))
        self.assertTrue(runs.retry_ending(again))
        kept = self.states()[run.id]
        self.assertEqual((kept.state, kept.result_refused), ("failed", True))


class TestSendingARefusedResultAgain(PowerReserveCase):
    """0.9.4: a test whose result the server refused was kept on this computer (0.9.3), but
    nothing could send its result again once the cause was put right (an update of the
    bridge, or of the server): its hours were only here. `bench-bridge resend` now sends it,
    read afresh from what the recorder printed; taken (or already there), the run is a posted
    one, kept keep_run_days from then; refused again, or not sent, it stays kept as it was.
    `run` never sends one again by itself."""

    def refused_run(self):
        os.environ["FAKE_TG_PR_S"] = "1"
        self.server.status_for_result = 422
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "result_refused")])
        state = self.states()[support.RUN_ID]
        self.assertEqual((state.state, state.result_refused), ("failed", True))
        return state, text

    def test_resend_sends_a_refused_result_again_once_the_server_takes_it(self):
        state, text = self.refused_run()
        self.assertIn("Once the cause is put right, send the result again with: bench-bridge resend", text)
        code, out = self.bench.run("status")
        self.assertIn(f"Kept         {state.label}: its result was not accepted by the server.", out)
        self.assertIn("send the result again with: bench-bridge resend", out)
        self.server.status_for_result = None                      # the cause put right, weeks later
        state.ended_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        runs.save(state)
        runs.prune(config.load_settings())
        self.assertTrue(Path(state.folder).is_dir())               # still kept: refused
        reading = {"reading_key": "take-" + "1" * 32, "position": "DU", "seconds": 80,
                   "measured_at": "2026-11-13T15:00:00+00:00"}
        outbox.put(reading)                                       # a reading still waiting too
        calls = self.server.result_calls
        code, out = self.bench.run("resend")
        self.assertEqual(code, cli.EXIT_OK, out)
        self.assertIn(f"Sending the Power Reserve result of {state.label} again...", out)
        self.assertIn("Stored: the test is in the back office.", out)
        self.assertEqual(self.server.result_calls, calls + 1)
        posted = self.server.results[support.RUN_ID]
        self.assertEqual((posted["schema"], posted["ending"], posted["position"]),
                         ("power-reserve/1", "stopped", "CU"))
        self.assertEqual(list(self.server.readings), [reading["reading_key"]])   # one command, both
        again = self.states()[support.RUN_ID]
        self.assertEqual((again.state, again.result_refused), ("posted", False))
        self.assertGreater(datetime.fromisoformat(again.ended_at),
                           datetime.now(timezone.utc) - timedelta(minutes=1))
        code, out = self.bench.run("status")
        self.assertNotIn("its result was not accepted", out)
        # A posted run now: kept keep_run_days from the moment it was taken, then pruned.
        runs.prune(config.load_settings())
        self.assertTrue(Path(again.folder).is_dir())
        again.ended_at = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        runs.save(again)
        runs.prune(config.load_settings())
        self.assertFalse(Path(again.folder).exists())
        code, out = self.bench.run("resend")
        self.assertIn("Nothing is waiting to be sent.", out)

    def test_a_result_the_server_still_refuses_stays_kept_and_says_why(self):
        state, _ = self.refused_run()
        code, out = self.bench.run("resend")                     # the cause not put right yet
        self.assertEqual(code, cli.EXIT_FAILED, out)
        self.assertIn("The server still did not accept it: The server is unwell.", out)
        self.assertIn(f"It stays in {state.folder} until you delete it.", out)
        again = self.states()[support.RUN_ID]
        self.assertEqual((again.state, again.result_refused, again.ended_at),
                         ("failed", True, state.ended_at))
        self.assertNotIn(support.RUN_ID, self.server.results)

    def test_a_result_resent_while_the_server_cannot_take_it_now_stays_kept(self):
        self.refused_run()
        for answer in (503, 429):
            self.server.status_for_result = answer
            code, out = self.bench.run("resend")
            self.assertEqual(code, cli.EXIT_KEPT, out)
            self.assertIn("Send it again later with: bench-bridge resend", out)
            self.assertTrue(self.states()[support.RUN_ID].result_refused)

    def test_a_result_the_server_already_has_is_marked_posted(self):
        # A resend whose answer was lost: the server has it, and says so.
        self.refused_run()
        self.server.status_for_result = None
        self.server.results[support.RUN_ID] = {"schema": "power-reserve/1"}
        code, out = self.bench.run("resend")
        self.assertEqual(code, cli.EXIT_OK, out)
        self.assertIn("Already stored (it was sent before)", out)
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_refused_run_whose_result_is_gone_says_so_and_stays_kept(self):
        state, _ = self.refused_run()
        (state.bridge_dir / runs.RESULT_FILE).unlink()
        self.server.status_for_result = None
        calls = self.server.result_calls
        code, out = self.bench.run("resend")
        self.assertEqual(code, cli.EXIT_FAILED, out)
        self.assertIn("There is no result to send: the recorder printed no document.", out)
        self.assertEqual(self.server.result_calls, calls)          # nothing was sent
        self.assertTrue(self.states()[support.RUN_ID].result_refused)

    def test_run_never_sends_a_refused_result_again_by_itself(self):
        self.refused_run()
        self.server.status_for_result = None
        calls = self.server.result_calls
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "4")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.server.result_calls, calls)
        self.assertTrue(self.states()[support.RUN_ID].result_refused)


class TestTheTestsHereAreWatchedWhateverTheStations(PowerReserveCase):
    """0.9.4: `run` reported the stations once when it started, and a report that failed (a
    server in trouble for a moment, two stands on one microphone, a station the server would
    not take) turned the tests off AND the watching of the tests already recording here for
    the whole session: no summaries, no Stop or Abandon, no result, and the computer not kept
    awake, until a person started the bridge again. Now the tests here are watched whatever
    became of the report; stations the server could not take now are sent again until it
    does, and the tests come on then; and while two stands share a microphone no recorder is
    started after a first read."""

    def retry_at_once(self):
        retry = cli.STATIONS_RETRY_S
        cli.STATIONS_RETRY_S = 0.0
        self.addCleanup(setattr, cli, "STATIONS_RETRY_S", retry)

    def stations(self, *extra):
        settings = config.load_settings()
        settings.stations = [{"key": "stand-1", "name": "Stand 1", "device": "", "position": "DU"},
                             *extra]
        config.save_settings(settings.check())

    def test_stations_the_server_could_not_take_now_are_sent_again_and_the_tests_come_on(self):
        self.retry_at_once()
        self.server.status_for_stations = 503

        def back():
            if self.server.stations:
                self.server.status_for_stations = None             # the server answers again
            return any(claim.get("runs") for claim in self.server.claims)

        code, text = self.run_until(back)
        self.assertIn(code, (0, 130), text)
        self.assertIn("Power Reserve Tests are off for now: the stations could not be reported", text)
        self.assertIn("They are sent again every", text)
        self.assertIn("Power Reserve Tests on: Stand 1 (DU).", text)
        self.assertGreaterEqual(len(self.server.stations), 2)
        self.assertNotIn("runs", self.server.claims[0])              # off at first
        self.assertIs(self.server.claims[-1]["runs"], True)          # on once they were taken

    def test_stations_refused_for_good_are_not_sent_again(self):
        self.retry_at_once()
        self.server.status_for_stations = 422
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "4")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.server.stations), 1)
        self.assertEqual(self.server.claims, [{"position": "DU", "seconds": 80}] * 4)

    def recording_then_stopped(self):
        """A test that records here, with the bridge stopped while it does."""
        os.environ["FAKE_TG_PR_S"] = "8"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.records()) and bool(self.server.summaries))
        self.assertEqual(code, 130, text)
        self.assertTrue(runs.running(self.states()[support.RUN_ID]))
        runs._children.clear()                                       # a new bridge process starts empty
        return len(self.server.summaries), len(self.server.claims), len(self.awake_calls)

    def test_a_test_recording_here_is_watched_while_the_stations_are_refused(self):
        summaries, claims, awake = self.recording_then_stopped()
        self.server.status_for_stations = 422                       # a station the server will not take
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertIn("Power Reserve Tests are off for now", text)
        self.assertIn("Watching 1 Power Reserve Test(s) started before", text)
        self.assertGreater(len(self.server.summaries), summaries)    # its summaries went on
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertIn(True, self.awake_calls[awake:])                # kept awake while it recorded
        self.assertTrue(all("runs" not in claim for claim in self.server.claims[claims:]))

    def test_a_test_recording_here_is_watched_while_two_stands_share_a_microphone(self):
        summaries, claims, _awake = self.recording_then_stopped()
        # Stand 1 follows the default input, and Stand 2's microphone has become the default.
        self.stations({"key": "stand-2", "name": "Stand 2", "device": "mic-default", "position": "DU"})
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertIn("Stand 1 and Stand 2 are both on Stand-in Microphone", text)
        self.assertIn("Tests already recording on this computer are still watched", text)
        self.assertGreater(len(self.server.summaries), summaries)
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertEqual(self.server.stations, [{"stations": [{"key": "stand-1", "name": "Stand 1",
                                                               "position": "DU"}], "runs_at_once": True}])
        self.assertTrue(all("runs" not in claim for claim in self.server.claims[claims:]))

    def test_no_recorder_starts_after_a_first_read_while_two_stands_share_a_microphone(self):
        # One on the default input could record another stand's watch.
        self.bench.scenario("slow", slow_s=2)                       # the first read takes 2 s
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.first_reads()))
        self.assertEqual(code, 130, text)
        runs._children.clear()
        state = self.states()[support.RUN_ID]
        deadline = time.monotonic() + 20
        while runs.running(state) and time.monotonic() < deadline:  # the first read ends meanwhile
            time.sleep(0.1)
        self.assertFalse(runs.running(state))
        self.stations({"key": "stand-2", "name": "Stand 2", "device": "mic-default", "position": "DU"})
        cli._pause = lambda s: None
        code, text = self.bench.run("run", "--polls", "4")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.records(), [])                         # no recorder was started
        self.assertEqual(self.states()[support.RUN_ID].phase, runs.FIRST_READ)
        self.assertEqual(self.server.failed, [])
        # Each stand on its own microphone again, and the bridge started again: it records.
        self.stations()
        code, text = self.run_until(lambda: bool(self.records()))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.states()[support.RUN_ID].phase, runs.RECORDING)



class TestAFileThatCannotBeTouchedForAMoment(PowerReserveCase):
    """0.8.3. From 0.5.0 to 0.8.2 a run's state.json that could not be replaced at that
    instant (a virus scanner, a backup, the bridge's own `status`, a full disk) raised
    out of the round, and `bench-bridge run` ended with a traceback: the recorders went
    on, but nothing more was reported and no Stop test was acted on, for ANY run, until
    a person started the bridge again. And any trouble reading a finished run's document
    was taken for no document, which told the shop for good that a run of days had ended
    without a result. On tests that run for days with nobody watching, either could cost
    the test."""

    def held_for(self, calls_held):
        """runs.save, refusing the calls numbered in `calls_held` as Windows refuses a
        replace while another program holds the file."""
        save, calls = runs.save, []

        def held(run):
            calls.append(run.id)
            if len(calls) in calls_held:
                raise PermissionError(13, "The process cannot access the file because it is being used "
                                          "by another process", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)
        return calls

    def test_a_state_file_that_cannot_be_replaced_never_ends_the_bridge(self):
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.queue.append(support.a_run())
        # The start, the first read's rounds and (0.9.0) the recorder's start are kept; then the
        # next six tries are refused. Counted by phase: how many rounds the first read takes
        # (and so how many saves come before the recorder's start) is the machine's.
        save, calls, refused = runs.save, [], []

        def held(run):
            calls.append(run.phase)
            if run.phase == runs.RECORDING and calls.count(runs.RECORDING) > 1 and len(refused) < 6:
                refused.append(run.id)
                raise PermissionError(13, "The process cannot access the file because it is being used "
                                          "by another process", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)
        with self.assertLogs("bench_bridge", level="INFO") as said:
            code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(len(refused), 6, calls)
        self.assertGreater(calls.count(runs.RECORDING), 7, calls)   # it went on, and the save worked again
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertEqual(len(self.records()), 1)
        # Said once when it began and once when it was over, not on every round.
        words = [line.split(": ", 1)[1] for line in said.output if "state" in line]
        self.assertEqual(words, ["its state could not be saved (PermissionError); it is tried again",
                                 "its state is saved again"])

    def test_the_pace_of_the_summaries_holds_while_the_state_cannot_be_kept(self):
        # The time a summary went is kept in the state file. While that cannot be saved the
        # pace is held from this process's memory: without it every round sent a summary.
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.queue.append(support.a_run())
        save, refused = runs.save, []

        def held(run):
            if run.state == "running" and run.sent_summary_at:      # every save that follows a summary
                refused.append(run.id)
                raise PermissionError(13, "in use", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        sent = len(self.server.summaries)
        self.assertGreaterEqual(len(refused), 5, refused)
        # About 15 at this test's pace of 0.2 s over a 3 second run; one a round is about 60.
        self.assertLess(sent, 30, sent)
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_result_posted_whose_state_was_not_kept_is_posted_again_and_stored_once(self):
        os.environ["FAKE_TG_PR_S"] = "2"
        self.server.queue.append(support.a_run())
        save, ended = runs.save, []

        def held(run):
            if run.state == "posted":
                ended.append(run.id)
                if len(ended) <= 2:                       # the first two tries to keep "posted" are refused
                    raise PermissionError(13, "in use", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)
        code, text = self.run_until(lambda: len(ended) >= 3)
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        # Posted once (0.8.5): its ending is remembered, and only keeping it is tried again.
        # (0.8.3 posted it again each round, which the server allowed: created=false.)
        self.assertEqual(self.server.result_calls, 1)
        self.assertEqual(list(self.server.results), [support.RUN_ID])
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_stop_whose_state_cannot_be_kept_still_stops_the_run(self):
        os.environ["FAKE_TG_VERSION"] = "1.1.0"
        os.environ["FAKE_TG_PR_S"] = "60"                 # would run a minute: the stop ends it
        self.server.queue.append(support.a_run())
        save, asked = runs.save, []

        def held(run):
            if run.stop_asked_at and run.state != "posted":
                asked.append(run.id)
                if len(asked) == 1:                       # the save that follows the stop file
                    raise PermissionError(13, "in use", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)

        def posted():
            if self.server.summaries:
                self.server.stopped.add(support.RUN_ID)
            return bool(self.server.results)

        code, text = self.run_until(posted)
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        self.assertTrue(asked, "the stop was never asked for")
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "by_hand")
        state = self.states()[support.RUN_ID]
        self.assertEqual(state.state, "posted")
        # The stop file was made before the save that failed, so the recorder ended by hand
        # all the same. (When it ends before the next round, the state never says a stop was
        # asked; the result does.)
        self.assertTrue((state.bridge_dir / runs.STOP_FILE).is_file())
        self.assertEqual(len(self.records()), 1)

    def test_a_start_whose_first_save_is_refused_for_a_moment_starts_all_the_same(self):
        # 0.8.5. Another program holding state.tmp for an instant (a virus scanner) was
        # reported as disk_full, with 470 GB free, and the run never started.
        os.environ["FAKE_TG_PR_S"] = "2"
        self.server.queue.append(support.a_run())
        save, refused = runs.save, []

        def once(run):
            if not refused:
                refused.append(run.id)
                raise PermissionError(13, "The process cannot access the file", str(run.bridge_dir / "state.tmp"))
            save(run)

        runs.save = once
        self.addCleanup(setattr, runs, "save", save)
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(refused, [support.RUN_ID])
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")

    def test_a_start_whose_save_is_always_refused_is_failed_and_leaves_no_folders(self):
        os.environ["FAKE_TG_PR_S"] = "60"
        self.server.queue.append(support.a_run())
        save = runs.save

        def held(run):
            raise PermissionError(13, "The process cannot access the file", str(run.bridge_dir / "state.tmp"))

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)
        code, text = self.run_until(lambda: bool(self.server.failed), polls=60)
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "failed")])     # not disk_full: it is not full
        root = config.runs_dir(config.load_settings())
        self.assertEqual(sorted(p.name for p in root.iterdir()) if root.exists() else [], [])   # nothing left behind

    def test_a_run_whose_state_cannot_be_written_at_its_start_is_not_left_recording_alone(self):
        os.environ["FAKE_TG_PR_S"] = "60"
        self.server.queue.append(support.a_run())
        started, spawn, save = [], runs._spawn, runs.save

        def spawned(argv, out, err):
            started.append(spawn(argv, out, err))
            return started[-1]

        def full(run):
            raise OSError(28, "No space left on device", str(run.bridge_dir / runs.STATE_FILE))

        runs._spawn, runs.save = spawned, full
        self.addCleanup(setattr, runs, "_spawn", spawn)
        self.addCleanup(setattr, runs, "save", save)
        self.addCleanup(lambda: [child.kill() for child in started if child.poll() is None])
        code, text = self.run_until(lambda: bool(self.server.failed), polls=60)
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "disk_full")])
        self.assertEqual(len(started), 1)
        started[0].wait(timeout=20)
        self.assertIsNotNone(started[0].poll())           # the recorder was ended, not left with no state
        self.assertEqual(runs._children, {})
        self.assertIn("could not start", text)

    def test_a_result_that_cannot_be_read_for_a_moment_is_read_again_not_given_up(self):
        from unittest import mock
        os.environ["FAKE_TG_PR_S"] = "2"
        self.server.queue.append(support.a_run())
        read_bytes, refused = Path.read_bytes, []

        def held(path):
            if path.name == runs.RESULT_FILE and len(refused) < 4:
                refused.append(str(path))
                raise PermissionError(13, "The process cannot access the file", str(path))
            return read_bytes(path)

        with mock.patch.object(Path, "read_bytes", held):
            with self.assertLogs("bench_bridge", level="WARNING") as said:
                code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(len(refused), 4)
        self.assertEqual(self.server.failed, [])          # never reported as ended without a result
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertEqual([line.split(": ", 1)[1] for line in said.output if "result could not" in line],
                         ["its result could not be read (PermissionError); it is tried again"])

    def test_a_result_that_can_never_be_read_is_given_up_after_its_patience(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            run = runs.Run(id=support.RUN_ID, reading_key="run-" + "f" * 32, station="stand-1", position="DU",
                           folder=str(Path(tmp) / "run"), started_at="2026-11-25T08:00:00+00:00")
            run.bridge_dir.mkdir(parents=True)
            (run.bridge_dir / runs.RESULT_FILE).write_text("{}", encoding="utf-8")
            with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "in use")):
                with self.assertRaises(runs.NotYet):
                    runs.result(run)
                with self.assertRaises(runs.NotYet):
                    runs.result(run)
                runs._unread[run.id] -= runs.RESULT_PATIENCE_S        # ten minutes on
                with self.assertRaises(runs.NoResult):
                    runs.result(run)
            # No file at all is no document at once, as before.
            (run.bridge_dir / runs.RESULT_FILE).unlink()
            runs._unread.clear()
            with self.assertRaises(runs.NoResult):
                runs.result(run)
            self.assertEqual(runs.RESULT_PATIENCE_S, 600.0)


class TestTheSummariesPace(unittest.TestCase):
    """0.8.4. The round that sends a summary turns about every two seconds, and each summary
    went `every` after the last one WENT: told 15
    seconds, the reports came 16 or 17 seconds apart, and the page, asking just after each
    is due, often asked too early. Kept to its schedule the pace is the server's on average."""

    def test_the_next_summary_is_due_every_seconds_after_this_one_was_due(self):
        # Sent 1.9 s late, the next is still due 15 s after this one was due, not after it went.
        self.assertEqual(cli._next_due(100.0, 101.9, 15.0), 115.0)
        self.assertEqual(cli._next_due(100.0, 100.0, 15.0), 115.0)
        # Over a long run, rounds that turn every 2.2 s keep 15 s on average. (The old rule took
        # the time after the summary had been built and posted, so each gap was 15 s plus that
        # and plus the wait for the next turn.)
        due, now, sent = 0.0, 0.0, []
        while now < 3600:
            if now >= due:
                sent.append(now)
                due = cli._next_due(due, now, 15.0)
            now = round(now + 2.2, 1)
        gaps = [b - a for a, b in zip(sent, sent[1:])]
        self.assertAlmostEqual(sum(gaps) / len(gaps), 15.0, delta=0.1)
        self.assertTrue(all(12.5 <= gap <= 17.7 for gap in gaps), gaps)

    def test_one_sent_well_late_is_not_followed_closely_by_the_next(self):
        # 0.8.5. A slow answer before it: sent 12 s late, the next was due 3 s later. Now it
        # waits at least `every` less one turn of the loop (2.5 s).
        self.assertEqual(cli._next_due(100.0, 112.0, 15.0), 124.5)
        self.assertGreaterEqual(cli._next_due(100.0, 112.0, 15.0) - 112.0, 12.5)
        # Late by up to a turn changes nothing: the schedule holds.
        self.assertEqual(cli._next_due(100.0, 102.5, 15.0), 115.0)
        self.assertEqual(cli.TURN_SLACK_S, 2.5)

    def test_far_behind_it_starts_again_from_now_and_never_sends_in_a_burst(self):
        # The server was away for a minute: one summary now, the next 15 s from now, not four
        # at once to catch up.
        self.assertEqual(cli._next_due(100.0, 160.0, 15.0), 175.0)
        self.assertEqual(cli._next_due(100.0, 115.0, 15.0), 130.0)
        # A run kept by 0.8.3, whose state holds when its last summary went (0.0 for none):
        # due at once, then on the schedule from there.
        self.assertEqual(cli._next_due(0.0, 1700000000.0, 15.0), 1700000015.0)

    def test_a_summary_due_further_off_than_the_pace_goes_now(self):
        # 0.9.3. The time a summary is due is this computer's clock. A summary is never due
        # more than the pace after the last went, so one due further off was scheduled before
        # the clock stepped back (a correction from the internet, a person setting it).
        # Waited for, it held every summary, and the shop's Stop and Abandon, for the step.
        self.assertTrue(cli._waits(110.0, 100.0, 15.0))           # due in 10 s: it waits
        self.assertTrue(cli._waits(115.0, 100.0, 15.0))           # due in the pace itself: it waits
        self.assertFalse(cli._waits(100.0, 100.0, 15.0))          # due now: it goes
        self.assertFalse(cli._waits(90.0, 100.0, 15.0))           # late: it goes
        self.assertFalse(cli._waits(3700.0, 100.0, 15.0))         # due in an hour: the clock stepped back
        self.assertFalse(cli._waits(115.5, 100.0, 15.0))
        # Sent then, the next is the pace from now, not from the hour ahead.
        self.assertEqual(cli._next_due(3700.0, 100.0, 15.0), 115.0)


class TestAClockThatStepsBack(PowerReserveCase):
    def test_a_clock_stepped_back_an_hour_never_holds_a_running_tests_summaries(self):
        # 0.9.3: a summary scheduled before the step went an hour late, and with it the
        # shop's Stop and Abandon.
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.records()) and bool(self.server.summaries))
        run = self.states()[support.RUN_ID]
        run.sent_summary_at = cli._summary_sent[run.id] = time.time() + 3600.0
        runs.save(run)
        before = len(self.server.summaries)
        settings = config.load_settings()
        client = backoffice.Client(settings.server, config.load_token())
        self.assertTrue(cli._supervise(client, settings, every=15.0, takes={}, cmd=None))
        self.assertEqual(len(self.server.summaries), before + 1)
        self.assertLessEqual(self.states()[support.RUN_ID].sent_summary_at, time.time() + 15.0)
        # Within the pace again: the next one waits for it.
        cli._supervise(client, settings, every=15.0, takes={}, cmd=None)
        self.assertEqual(len(self.server.summaries), before + 1)


class TestTheServersAnswers(PowerReserveCase):
    """0.8.5: what the server answers, or does not."""

    def test_answers_cut_short_never_end_the_bridge(self):
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.cut_short.extend([("/api/v1/bench/requests/claim", 200), ("/api/v1/bench/runs/", 200)])
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(self.server.cut_short, [])                 # both were met
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")

    def test_a_refused_summary_keeps_the_pace_and_is_said_once(self):
        # Every summary refused with 429 (a rate window full): sent at its pace all the same,
        # not again on every round, which kept the window full.
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.status_for_summary = [429] * 1000
        self.server.queue.append(support.a_run())
        with self.assertLogs("bench_bridge", level="INFO") as said:
            code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        sent = [rid for rid, _body in self.server.summaries if rid == support.RUN_ID]
        # A summary every 0.2 s for about 3 s is some 15; one a round would be well over 40.
        self.assertLess(len(sent), 30, len(sent))
        refused = [line for line in said.output if "refused a summary" in line]
        self.assertEqual(len(refused), 1, said.output)
        self.assertIn("status 429", refused[0])

    def test_a_failure_the_server_did_not_take_is_told_on_a_later_round(self):
        # The recorder ended with no result, and the server answered the report with 503 twice:
        # before 0.8.5 it was sent once and the run was finished here, so the server kept it
        # running for up to 92 hours and the bench took no other job.
        self.bench.scenario("pr_none")
        self.server.status_for_fail = [503, 503]
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "recorder_ended")])
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")
        self.assertEqual(text.count("the recorder ended without a result"), 1)

    def test_a_failure_not_told_before_the_bridge_stops_is_told_after_it_starts_again(self):
        # The run is not finished here until the server is told: finished at once, as before
        # 0.8.5, a bridge stopped before the server answered never told it at all.
        self.bench.scenario("pr_none")
        self.server.status_for_fail = [503] * 1000
        self.server.queue.append(support.a_run())
        tried = lambda: sum(1 for _m, path, _h, _b in self.server.requests if path.endswith("/fail"))  # noqa: E731
        code, text = self.run_until(lambda: tried() >= 2)
        self.assertEqual(code, 130, text)
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.states()[support.RUN_ID].state, "running")     # not finished: not told
        # A new bridge process: nothing of the last one's memory.
        cli._unsent_fails.clear()
        cli._fail_said.clear()
        cli._held_state.clear()
        cli._handed.clear()
        cli._handed_state.clear()
        runs._children.clear()
        self.server.status_for_fail = []
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "recorder_ended")])
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")

    def test_a_start_that_failed_is_told_on_a_later_round(self):
        self.server.status_for_fail = [503]
        self.server.queue.append(support.a_run(station="stand-9"))
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_station")])
        self.assertEqual(self.records(), [])

    def test_a_start_failure_not_told_before_the_bridge_stops_is_told_after_it_starts_again(self):
        # 0.8.6: a start that failed has no state file of its own,
        # so a failure held only in memory was lost when the bridge stopped, and the server kept
        # the test running for up to 92 hours. It is kept in a file in the data folder too.
        self.server.status_for_fail = [503] * 1000
        self.server.queue.append(support.a_run(station="stand-9"))
        tried = lambda: sum(1 for _m, path, _h, _b in self.server.requests if path.endswith("/fail"))  # noqa: E731
        code, text = self.run_until(lambda: tried() >= 2)
        self.assertEqual(code, 130, text)
        self.assertEqual(self.server.failed, [])
        held = config.data_dir() / cli.HELD_FAILS_FILE
        self.assertEqual(json.loads(held.read_text(encoding="utf-8")), {support.RUN_ID: "no_station"})
        # A new bridge process: nothing of the last one's memory.
        cli._unsent_fails.clear()
        cli._fail_said.clear()
        cli._held_state.clear()
        cli._handed.clear()
        cli._handed_state.clear()
        self.server.status_for_fail = []
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        # Its own reason, from the file: not the no_record a server's list would have led to.
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_station")])
        self.assertFalse(held.exists())                               # told: nothing is held
        self.assertEqual(self.records(), [])

    def test_a_held_failure_of_a_run_with_a_state_file_is_sent_once_a_round(self):
        # 0.8.6: a held recorder_ended went from the top of the round and from its run's own
        # branch, twice a round: at a 2 s round, the whole of the fail route's 60 a minute.
        self.bench.scenario("pr_none")
        self.server.status_for_fail = [503] * 1000
        self.server.queue.append(support.a_run())
        tried = lambda: sum(1 for _m, path, _h, _b in self.server.requests if path.endswith("/fail"))  # noqa: E731
        code, text = self.run_until(lambda: tried() >= 6)
        self.assertEqual(code, 130, text)
        paths = [path for _m, path, _h, _b in self.server.requests]
        first = next(at for at, path in enumerate(paths) if path.endswith("/fail"))
        fails = sum(1 for path in paths[first:] if path.endswith("/fail"))
        claims = sum(1 for path in paths[first:] if path.endswith("/claim"))
        self.assertLessEqual(fails, claims + 1, (fails, claims))

    def test_a_test_handed_over_in_an_answer_cut_short_is_failed_when_the_server_answers_again(self):
        # 0.8.6: the server handed the test over and the answer
        # was lost on the way. Nothing ran it, and the server kept it running for up to 92
        # hours while the bench took no other job. Once the server answers again, the bridge
        # asks which tests it has open on this bench and fails any it has no record of.
        # The claim that hands it over comes after the start's own question was asked, so this
        # holds the question asked after trouble, not the one at the start.
        hellos = lambda: sum(1 for _m, path, _h, _b in self.server.requests  # noqa: E731
                             if path == "/api/v1/bench/hello")
        armed = []

        def done():
            if hellos() >= 2 and not armed:
                armed.append(True)
                self.server.cut_short_after.append(("/api/v1/bench/requests/claim", 200))
                self.server.queue.append(support.a_run())
            return bool(self.server.failed)

        code, text = self.run_until(done)
        self.assertIn(code, (0, 130), text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(armed, [True])
        self.assertEqual([rid for rid, _i in self.server.handed_runs], [support.RUN_ID])   # it was handed over
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_record")])
        self.assertEqual(self.records(), [])                           # and nothing ran it here
        self.assertIn("start it again in the back office", text)

    def test_at_its_start_a_test_open_on_the_server_that_this_computer_has_no_record_of_is_failed(self):
        # A bridge stopped between the server handing it a test and keeping the test's state.
        self.server.open_also.append(support.RUN_ID)
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "no_record")])

    def test_a_server_that_lists_no_open_tests_has_nothing_failed(self):
        # A back office from before 0.8.6's says nothing of them: nothing is failed.
        self.server.lists_open_runs = False
        self.server.open_also.append(support.RUN_ID)
        code, text = self.run_until(lambda: len(self.server.claims) >= 3)
        self.assertEqual(code, 130, text)
        self.assertEqual(self.server.failed, [])

    def test_a_test_this_computer_runs_is_never_failed_when_it_asks(self):
        # The same question, asked while a test records here after the server could not be
        # reached: the test is this computer's, so nothing is failed and it is posted as usual.
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.queue.append(support.a_run())
        blipped = []

        def done():
            if self.server.summaries and not blipped:
                blipped.append(True)
                self.server.status_for_claim.append(503)
            return bool(self.server.results)

        code, text = self.run_until(done)
        self.assertIn(code, (0, 130), text)
        hellos = sum(1 for _m, path, _h, _b in self.server.requests if path == "/api/v1/bench/hello")
        self.assertGreaterEqual(hellos, 3, hellos)    # the start's own, its question, and again after the 503
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")

    def test_a_state_file_that_cannot_be_read_at_the_question_fails_nothing(self):
        # 0.8.6: a run whose state file another program held for an instant was skipped, and
        # its running test would have been taken for one with no record: failed on the server
        # and its recorder ended. The question waits until every state file can be read.
        os.environ["FAKE_TG_PR_S"] = "3"
        self.server.queue.append(support.a_run())
        known, calls = runs.load_all_known, []

        def held(settings):
            calls.append(1)
            return None if len(calls) <= 2 else known(settings)

        runs.load_all_known = held
        self.addCleanup(setattr, runs, "load_all_known", known)
        retry = cli.RECONCILE_RETRY_S
        cli.RECONCILE_RETRY_S = 0.0
        self.addCleanup(setattr, cli, "RECONCILE_RETRY_S", retry)
        with self.assertLogs("bench_bridge", level="WARNING") as said:
            code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertGreaterEqual(len(calls), 3)               # asked again once they could be read
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")
        self.assertEqual(sum("checked later" in line for line in said.output), 1)   # said once

    def test_the_state_files_are_known_only_when_every_one_can_be_read(self):
        from unittest import mock
        settings = config.load_settings()
        self.assertEqual(runs.load_all_known(settings), [])
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.summaries))
        self.assertEqual([run.id for run in runs.load_all_known(settings)], [support.RUN_ID])
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "in use")):
            self.assertIsNone(runs.load_all_known(settings))
            self.assertEqual(runs.load_all(settings), [])     # what load_all does: skips it
        (state,) = config.runs_dir(settings).glob(f"*.bridge/{runs.STATE_FILE}")
        good = state.read_bytes()
        state.write_text("{ damaged", encoding="utf-8")
        self.assertIsNone(runs.load_all_known(settings))
        state.write_bytes(good)
        self.assertEqual([run.id for run in runs.load_all_known(settings)], [support.RUN_ID])

    # ---- 0.8.7, the third review: the check must never fail a test that is really recording

    def test_a_runs_folder_out_of_sight_is_cannot_tell_never_no_tests(self):
        from unittest import mock
        settings = config.load_settings()
        root = config.runs_dir(settings)
        self.assertEqual(runs.load_all_known(settings), [])                 # never made: no tests here
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.server.summaries))
        self.assertEqual([run.id for run in runs.load_all_known(settings)], [support.RUN_ID])
        gone = FileNotFoundError(2, "not there")
        with mock.patch.object(runs, "_scan", side_effect=gone):
            self.assertIsNone(runs.load_all_known(settings))               # made here: cannot tell
        with mock.patch.object(runs, "_scan", side_effect=PermissionError(13, "denied")):
            self.assertIsNone(runs.load_all_known(settings))               # cannot list it
        (bridge_dir,) = [p for p in root.iterdir() if p.name.endswith(".bridge")]
        state = bridge_dir / runs.STATE_FILE
        read = Path.read_text

        def held(path, *a, **k):
            if Path(path) == state:
                raise PermissionError(13, "in use")
            return read(path, *a, **k)

        with mock.patch.object(Path, "read_text", held):
            self.assertIsNone(runs.load_all_known(settings))               # one run's file cannot be read
        (root / "left.bridge").mkdir()                                      # a run's folder with no state file
        self.assertEqual([run.id for run in runs.load_all_known(settings)], [support.RUN_ID])

    def test_a_test_recording_while_its_runs_folder_is_out_of_sight_is_never_failed(self):
        # A runs folder on a drive or share not there for a moment read as no
        # tests, every open test was failed no_record, and when the folder came back its
        # recorder was ended at its next summary.
        from unittest import mock
        os.environ["FAKE_TG_PR_S"] = "4"
        self.server.queue.append(support.a_run())
        scan, away = runs._scan, []

        def out_of_sight(root):
            if away:
                raise FileNotFoundError(2, "not there")
            return scan(root)

        def done():
            if self.server.summaries and not away:
                away.append(True)                           # the drive goes, and the server blips
                self.server.status_for_claim.append(503)
            elif away and len(self.server.claims) > 8:
                away.clear()                                # and it is back
            return bool(self.server.results)

        retry = cli.RECONCILE_RETRY_S
        cli.RECONCILE_RETRY_S = 0.0
        self.addCleanup(setattr, cli, "RECONCILE_RETRY_S", retry)
        with mock.patch.object(runs, "_scan", out_of_sight):
            code, text = self.run_until(done)
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.server.results[support.RUN_ID]["ending"], "stopped")

    def test_a_test_handed_here_with_no_state_file_is_left_for_a_person(self):
        # The bridge stopped between reading the claim's answer and keeping the test's state.
        # The check never fails a test this computer was handed: a runs folder moved or
        # changed would otherwise make every running test one with no record.
        start = runs.start

        def stopped(*a, **k):
            raise KeyboardInterrupt

        runs.start = stopped
        self.addCleanup(setattr, runs, "start", start)
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: False)
        self.assertEqual(code, 130, text)
        self.assertIn(support.RUN_ID, json.loads((config.home() / cli.HANDED_FILE).read_text(encoding="utf-8")))
        runs.start = start
        cli._handed.clear()
        cli._handed_state.clear()
        cli._held_state.clear()
        with self.assertLogs("bench_bridge", level="WARNING") as said:
            code, text = self.run_until(lambda: len(self.server.claims) >= 4)
        self.assertEqual(self.server.failed, [])
        self.assertEqual(sum("left for a person" in line for line in said.output), 1)    # said once
        self.assertIn("was handed to this computer", text)

    def test_only_the_tests_this_install_took_are_asked_about(self):
        # One bench token set up on two computers: each asks about its own tests only.
        self.server.open_also.append((support.RUN_ID, "another-install"))
        code, text = self.run_until(lambda: len(self.server.claims) >= 3)
        self.assertEqual(code, 130, text)
        self.assertEqual(self.server.failed, [])
        ids = {i for i in self.server.installs if i is not None}
        self.assertEqual(len(ids), 1, self.server.installs)
        (mine,) = ids
        self.assertRegex(mine, r"\A[0-9a-f]{32}\Z")
        self.assertEqual((config.data_dir() / "install_id").read_text(encoding="ascii").strip(), mine)
        run_calls = [i for (_m, path, _h, _b), i in zip(self.server.requests, self.server.installs)
                     if path.startswith("/api/v1/bench/")]
        self.assertTrue(run_calls and all(i == mine for i in run_calls))     # every call of `run` says it

    def test_the_question_waits_until_the_failures_not_told_yet_are_read(self):
        # unsent_fails.json not readable at the start: a held start failure was
        # sent as no_record, and its own reason was then refused by the server's guard.
        from unittest import mock
        held = config.data_dir() / cli.HELD_FAILS_FILE
        held.parent.mkdir(parents=True, exist_ok=True)
        held.write_text(json.dumps({support.RUN_ID: "disk_full"}), encoding="utf-8")
        self.server.open_also.append(support.RUN_ID)
        read, refused = Path.read_text, []

        def in_use(path, *a, **k):
            if Path(path) == held and len(refused) < 3:
                refused.append(1)
                raise PermissionError(13, "in use")
            return read(path, *a, **k)

        retry = cli.RECONCILE_RETRY_S
        cli.RECONCILE_RETRY_S = 0.0
        self.addCleanup(setattr, cli, "RECONCILE_RETRY_S", retry)
        with mock.patch.object(Path, "read_text", in_use):
            code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(len(refused), 3)
        self.assertEqual(self.server.failed, [(support.RUN_ID, "disk_full")])     # never no_record

    def test_a_result_refused_while_the_switch_is_off_is_posted_later(self):
        # A 404 Not Found (the bench switch off) was taken for a refusal for good.
        os.environ["FAKE_TG_PR_S"] = "1"
        self.server.results_refused.extend([(404, "Not Found"), (404, "Not Found"), (307, "Moved")])
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")
        self.assertEqual(self.server.result_calls, 4)

    def test_a_result_met_by_a_hosts_own_page_is_posted_later(self):
        # 0.9.3: a 404 page with none of the server's words (a host whose server is down or
        # being restored) gave a finished test's result up for good, and the test failed.
        os.environ["FAKE_TG_PR_S"] = "1"
        self.server.host_pages.append((f"/api/v1/bench/runs/{support.RUN_ID}/result", 404))
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.server.host_pages, [])                  # it was met
        self.assertEqual(self.server.failed, [])
        self.assertEqual(self.states()[support.RUN_ID].state, "posted")

    def test_a_recorder_ended_by_a_failure_this_computers_check_began_is_said(self):
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())

        def done():
            if self.server.summaries and not self.server.failed:
                self.server.failed.append((support.RUN_ID, "no_record"))
                cli._checked_failed.add(support.RUN_ID)
            state = self.states().get(support.RUN_ID)
            return state is not None and state.state == "failed"

        with self.assertLogs("bench_bridge", level="WARNING") as said:
            code, text = self.run_until(done)
        self.assertIn(code, (0, 130), text)
        self.assertTrue(any("began with this computer's own check" in line for line in said.output), said.output)

    def test_setup_never_moves_the_runs_while_a_test_records_and_keeps_a_full_path(self):
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        self.run_until(lambda: bool(self.records()) and bool(self.server.summaries))
        elsewhere = self.bench.root / "elsewhere"
        args = ("setup", "--server", self.server.url, "--token-file", str(self.bench.token_file()),
                "--no-clock", "--runs-dir")
        code, text = self.bench.run(*args, str(elsewhere))
        self.assertEqual(code, cli.EXIT_USAGE, text)
        self.assertIn("is recording", text)
        self.assertEqual(config.load_settings().runs_dir, "")                # unchanged
        self._end_all()                                                      # no test records now
        os.chdir(self.bench.root)
        self.addCleanup(os.chdir, str(Path(__file__).parent))
        code, text = self.bench.run(*args, "elsewhere")                     # a relative folder
        self.assertEqual(code, 0, text)
        self.assertEqual(config.load_settings().runs_dir, str(elsewhere.resolve()))

    def test_a_result_refused_for_good_tells_the_server_the_test_failed(self):
        # Its result refused for its content (422): ended on this computer, and nothing more
        # will come from it, so the server is told (0.8.6); before, the test stayed running there.
        # Since 0.9.1 it is told why (result_refused, not "failed"), and the console says where
        # the recording is.
        os.environ["FAKE_TG_PR_S"] = "1"
        self.server.status_for_result = 422
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.failed))
        self.assertIn(code, (0, 130), text)
        self.assertEqual(self.states()[support.RUN_ID].state, "failed")
        self.assertEqual(self.server.failed, [(support.RUN_ID, "result_refused")])
        self.assertIn("The recording and Timegrapher's result stay in", text)
        self.assertIn(self.states()[support.RUN_ID].folder, text)
        # 0.9.3: kept until a person deletes it, and said so (prune left it 14 days).
        self.assertIs(self.states()[support.RUN_ID].result_refused, True)
        self.assertIn("until you delete it; bench-bridge status lists it.", text)

    def test_an_abandoned_run_whose_ending_cannot_be_kept_stays_abandoned(self):
        # 0.8.5. Its save refused while Abandon was handled, the next round took the killed
        # recorder for one that ended without a result: recorder_ended went to the server
        # and the run was kept as failed, not abandoned.
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        save, refused = runs.save, []

        def held(run):
            if run.state == "abandoned" and len(refused) < 3:
                refused.append(run.id)
                raise PermissionError(13, "in use", str(run.bridge_dir / runs.STATE_FILE))
            save(run)

        runs.save = held
        self.addCleanup(setattr, runs, "save", save)

        def abandoned():
            if self.server.summaries:
                self.server.abandoned.add(support.RUN_ID)
            state = self.states().get(support.RUN_ID)
            return state is not None and state.state == "abandoned"

        code, text = self.run_until(abandoned)
        self.assertIn(code, (0, 130), text)
        self.assertEqual(len(refused), 3)
        self.assertEqual(self.server.failed, [])                     # never recorder_ended
        self.assertEqual(self.states()[support.RUN_ID].state, "abandoned")
        self.assertEqual(text.count("ended from the shop's server"), 1)


class TestTheTrendIsReadBetweenRounds(PowerReserveCase):
    """0.9.1: `run` reads each recording test's live file every
    half second in a thread of its own (runs.Sampler), for as long as it runs, and only the
    tests recording: not one at its first read, and not one that has ended."""

    def test_run_reads_each_recording_test_while_it_runs_and_stops_with_it(self):
        import threading
        os.environ["FAKE_TG_PR_S"] = "30"
        self.server.queue.append(support.a_run())
        seen = []

        def reading():
            alive = [t for t in threading.enumerate() if t.name == "bench-bridge-trend" and t.is_alive()]
            state = self.states().get(support.RUN_ID)
            seen.append((len(alive), support.RUN_ID in runs._sampled, state.phase if state else None))
            return support.RUN_ID in runs._trends and len(self.server.summaries) >= 3

        code, text = self.run_until(reading)
        self.assertIn(code, (0, 130), text)
        self.assertTrue(all(count == 1 for count, _, _ in seen), seen)          # one thread, all along
        self.assertTrue(any(sampled for _, sampled, _ in seen), seen)
        self.assertTrue(all(phase == runs.RECORDING for _, sampled, phase in seen if sampled), seen)
        self.assertNotIn("bench-bridge-trend", [t.name for t in threading.enumerate() if t.is_alive()])
        self.assertEqual(runs.SAMPLE_EVERY_S, 0.5)

    def test_a_test_that_ended_is_read_no_more(self):
        os.environ["FAKE_TG_PR_S"] = "1"
        self.server.queue.append(support.a_run())
        code, text = self.run_until(lambda: bool(self.server.results))
        self.assertIn(code, (0, 130), text)
        self.assertNotIn(support.RUN_ID, runs._sampled)
        self.assertNotIn(support.RUN_ID, runs._trends)


if __name__ == "__main__":
    unittest.main()
