# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Settings, the server address and the token store."""

import json
import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

import support
from bench_bridge import config, dpapi


class TestTheServerAddress(unittest.TestCase):
    def test_it_is_reduced_to_scheme_and_host(self):
        ok = config.normalize_server
        self.assertEqual(ok(" https://Backend.Example.com/ "), "https://backend.example.com")
        self.assertEqual(ok("backend.example.com"), "https://backend.example.com")
        self.assertEqual(ok("https://backend.example.com:8443"), "https://backend.example.com:8443")
        self.assertEqual(ok("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        self.assertEqual(ok("http://localhost:8000/"), "http://localhost:8000")

    def test_plain_http_a_path_or_a_login_is_refused(self):
        for bad in ("", "http://backend.example.com", "ftp://backend.example.com",
                    "https://backend.example.com/api", "https://user:pw@backend.example.com",
                    "https://backend.example.com/?token=x", "https://"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.normalize_server(bad)


class TestSettings(unittest.TestCase):
    def test_they_round_trip_and_unknown_keys_are_dropped(self):
        with support.Bench() as bench:
            self.assertEqual(config.load_settings(), config.Settings())
            saved = config.Settings(server="https://backend.example.com", instance="copy",
                                    bench_name="Main bench", timegrapher="C:/tg/timegrapher.exe")
            path = config.save_settings(saved)
            self.assertEqual(path, bench.home / "settings.json")
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("token", raw)
            raw["something_new"] = 1
            path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(config.load_settings(), saved)
            self.assertEqual(saved.seconds, 80)

    def test_a_setting_outside_its_bounds_is_refused(self):
        for change in ({"server": ""}, {"position": "XX"}, {"seconds": 19}, {"seconds": 121}):
            settings = config.Settings(**{"server": "https://backend.example.com", **change})
            with self.assertRaises(config.ConfigError, msg=change):
                settings.check()


class TestTheToken(unittest.TestCase):
    def test_it_round_trips_and_is_not_stored_in_the_clear_on_windows(self):
        with support.Bench():
            with self.assertRaises(config.ConfigError):
                config.load_token()
            config.save_token(support.TOKEN)
            self.assertEqual(config.load_token(), support.TOKEN)
            stored = config.token_path().read_bytes()
            if dpapi.available():
                self.assertNotIn(support.TOKEN.encode(), stored)
            config.forget_token()
            config.forget_token()                      # twice is fine
            self.assertFalse(config.token_path().exists())

    def test_only_something_shaped_like_a_token_is_saved(self):
        with support.Bench():
            for bad in ("", "password", "bbk_short", support.TOKEN + "x", "Bearer " + support.TOKEN):
                with self.assertRaises(config.ConfigError, msg=bad):
                    config.save_token(bad)
            self.assertFalse(config.token_path().exists())

    def test_a_damaged_token_file_says_to_run_setup_again(self):
        with support.Bench():
            config.token_path().parent.mkdir(parents=True, exist_ok=True)
            config.token_path().write_bytes(b"not a protected token")
            with self.assertRaises(config.ConfigError) as caught:
                config.load_token()
            self.assertIn("setup again", str(caught.exception))


class TestTheFilesAreTheUsersOwnFromTheStart(unittest.TestCase):
    """0.9.3. Off Windows the settings and the token were written with the default
    permissions and narrowed to the user's own after, so for a moment the token was as
    readable as any new file. Each is now made with the user's permissions only, as a new
    file: one left there by a write that was cut short is removed first, never reused."""

    def test_off_windows_each_file_is_made_new_with_the_users_permissions_only(self):
        made = []
        real_open = os.open

        def recording_open(path, flags, mode=0o777, *args, **kwargs):
            made.append((Path(path).name, flags, mode))
            return real_open(path, flags, mode, *args, **kwargs)

        with support.Bench() as bench:
            bench.home.mkdir(parents=True)
            (bench.home / "settings.json.tmp").write_text("left by a write cut short", encoding="utf-8")
            saved = config.Settings(server="https://backend.example.com", bench_name="Main bench")
            with mock.patch.object(config.sys, "platform", "linux"), \
                    mock.patch.object(config.os, "open", recording_open):
                config.save_settings(saved)
            self.assertEqual(config.load_settings(), saved)
            self.assertFalse((bench.home / "settings.json.tmp").exists())
        self.assertEqual(len(made), 1, made)
        name, flags, mode = made[0]
        self.assertEqual((name, mode), ("settings.json.tmp", 0o600))
        self.assertEqual(flags & (os.O_CREAT | os.O_EXCL), os.O_CREAT | os.O_EXCL)

    @unittest.skipIf(sys.platform == "win32", "file modes are not Windows' protection")
    def test_the_token_is_the_users_own_whatever_the_umask_and_a_link_is_not_followed(self):
        with support.Bench() as bench:
            bench.home.mkdir(parents=True)
            elsewhere = bench.root / "elsewhere.txt"
            elsewhere.write_text("not the bridge's", encoding="utf-8")
            os.symlink(elsewhere, bench.home / "token.bin.tmp")
            umask = os.umask(0)
            try:
                config.save_token(support.TOKEN)
            finally:
                os.umask(umask)
            self.assertEqual(stat.S_IMODE(config.token_path().stat().st_mode), 0o600)
            self.assertEqual(config.load_token(), support.TOKEN)
            self.assertEqual(elsewhere.read_text(encoding="utf-8"), "not the bridge's")


@unittest.skipUnless(dpapi.available(), "Windows data protection is only on Windows")
class TestWindowsProtection(unittest.TestCase):
    def test_protect_and_unprotect(self):
        secret = b"bench token bytes"
        blob = dpapi.protect(secret)
        self.assertNotEqual(blob, secret)
        self.assertNotIn(secret, blob)
        self.assertEqual(dpapi.unprotect(blob), secret)
        with self.assertRaises(OSError):
            dpapi.unprotect(b"garbage that windows never wrote")


if __name__ == "__main__":
    unittest.main()
