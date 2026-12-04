# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Settings, the server address and the token store."""

import json
import unittest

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
