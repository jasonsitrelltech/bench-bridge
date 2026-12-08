# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The stand-in Timegrapher's own promises to the other tests (0.9.8)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def _whole(line: str) -> bool:
    try:
        json.loads(line)
        return True
    except ValueError:
        return False


class TestTheRunLog(unittest.TestCase):
    def test_runs_that_start_at_once_each_leave_one_whole_line(self):
        # Two stand-in runs can start at once (a detached first read beside the bridge's own
        # --version). On Windows an append is a seek and then a write, so before 0.9.8 two at
        # once could write over each other: a line lost, or part of one left that json.loads
        # refuses, and a test that read the log failed at random on a busy computer. Eight
        # processes of 200 runs each made that all but certain there.
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "timegrapher-argv.jsonl"
            env = dict(os.environ, FAKE_TG_ARGV_LOG=str(log))
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import fake_timegrapher as tg\n"
                    "for i in range(200): tg.main(['--version', sys.argv[2], str(i)])")
            processes = [subprocess.Popen([sys.executable, "-I", "-c", code, str(TESTS), f"p{n}"],
                                          env=env, stdout=subprocess.DEVNULL)
                         for n in range(8)]
            for process in processes:
                self.assertEqual(process.wait(timeout=300), 0)
            lines = log.read_text("utf-8").splitlines()
            self.assertEqual([line for line in lines if not _whole(line)], [])
            self.assertEqual(sorted(tuple(json.loads(line)) for line in lines),
                             sorted(("--version", f"p{n}", str(i)) for n in range(8) for i in range(200)))


if __name__ == "__main__":
    unittest.main()
