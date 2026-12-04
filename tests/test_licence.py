# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The licence (0.9.2): the bridge is free software under the GNU General Public License,
version 3 or later, and says so everywhere it should.

What these hold:

  * LICENSE is the GNU GPL version 3 text, unchanged (its git blob, with LF line ends);
  * every source file carries the SPDX line and the copyright line, so a file added
    later without them is a red test;
  * pyproject.toml and the README say the same licence;
  * `bench-bridge --version` prints the version on its first line, then the copyright
    line and the licence's short notice, and exits 0.
"""

import contextlib
import hashlib
import io
import unittest
from pathlib import Path

import bench_bridge
from bench_bridge import cli

REPO = Path(__file__).resolve().parents[1]
SPDX = "SPDX-License-Identifier: GPL-3.0-or-later"
COPYRIGHT = "Copyright (C) 2026 Sitrell Tech LLC"
GPL_3_BLOB = "f288702d2fa16d3cdf0035b15a9fcbc552cd88e7"


def _text(path):
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


class TestTheLicenceFile(unittest.TestCase):
    def test_it_is_the_gpl_version_3_text_unchanged(self):
        body = _text(REPO / "LICENSE").encode("utf-8")
        blob = hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()
        self.assertEqual(blob, GPL_3_BLOB)
        self.assertTrue(body.lstrip().startswith(b"GNU GENERAL PUBLIC LICENSE"))
        self.assertIn(b"Version 3, 29 June 2007", body)


class TestEverySourceFileSaysIt(unittest.TestCase):
    def test_python_files_start_with_the_two_lines(self):
        files = sorted(list((REPO / "bench_bridge").glob("*.py")) + list((REPO / "tests").glob("*.py")))
        self.assertGreaterEqual(len(files), 26)
        for path in files:
            lines = _text(path).split("\n")
            self.assertEqual(lines[:3], [f"# {SPDX}", f"# {COPYRIGHT}", ""], path.name)

    def test_the_launcher_says_it_too(self):
        lines = _text(REPO / "bench-bridge.cmd").split("\n")
        self.assertEqual(lines[:3], ["@echo off", f"rem {SPDX}", f"rem {COPYRIGHT}"])


class TestThePackagingAndTheReadme(unittest.TestCase):
    def test_pyproject_declares_it(self):
        text = _text(REPO / "pyproject.toml")
        self.assertIn('license = "GPL-3.0-or-later"', text)
        self.assertIn('license-files = ["LICENSE"]', text)
        self.assertIn(f'version = "{bench_bridge.__version__}"', text)

    def test_the_readme_states_who_and_what(self):
        section = _text(REPO / "README.md").split("## Licence", 1)[1]
        self.assertIn(COPYRIGHT, section)
        self.assertIn("either version\n3 of the License, or (at your option) any later version", section)
        self.assertIn("WITHOUT ANY WARRANTY", section)
        self.assertIn("in the file `LICENSE`", section)
        self.assertIn("holds no Timegrapher code", section)


class TestTheProgramSaysIt(unittest.TestCase):
    def test_version_prints_the_version_then_the_notice_and_exits_0(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            cli.build_parser().parse_args(["--version"])
        self.assertEqual(stop.exception.code, 0)
        lines = out.getvalue().split("\n")
        self.assertEqual(lines[0], f"bench-bridge {bench_bridge.__version__}")     # as before 0.9.2
        self.assertEqual(lines[1], COPYRIGHT)
        notice = " ".join(lines[2:])
        self.assertIn("ABSOLUTELY NO WARRANTY", notice)
        self.assertIn("GNU General Public License, version 3 or (at your option) any later version", notice)
        self.assertIn("See the file LICENSE.", notice)
        self.assertEqual(bench_bridge.COPYRIGHT, COPYRIGHT)

    def test_the_help_names_the_option(self):
        self.assertIn("--version", cli.build_parser().format_help())


if __name__ == "__main__":
    unittest.main()
