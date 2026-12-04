# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The bridge's calls to the shop's server: what is sent, and where the token goes.

The token rides in the Authorization header and nowhere else. It is never in a
URL, never in an error's text, never in the client's repr, and it never follows
a redirect to another host.
"""

import unittest

import support
from bench_bridge import __version__, backoffice


class TestTheCalls(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)
        self.client = backoffice.Client(self.server.url, support.TOKEN)

    def test_hello_sends_the_token_in_the_header_only(self):
        hello = self.client.hello()
        self.assertEqual(hello["bench"]["name"], "Main bench")
        (method, path, headers, body), = self.server.requests
        self.assertEqual((method, path, body), ("GET", "/api/v1/bench/hello", None))
        self.assertEqual(headers["Authorization"], f"Bearer {support.TOKEN}")
        self.assertEqual(headers[backoffice.VERSION_HEADER], __version__)
        self.assertEqual(headers["User-Agent"], f"bench-bridge/{__version__}")
        self.assertNotIn(support.TOKEN, path)

    def test_health_sends_no_token(self):
        self.assertEqual(self.client.health()["instance"], "test-copy")
        (_method, path, headers, _body), = self.server.requests
        self.assertEqual(path, "/api/health")
        self.assertNotIn("Authorization", headers)

    def test_the_order_number_is_quoted_into_the_path(self):
        found = self.client.watches(" 3001 ")
        self.assertEqual(found["order"]["display_id"], "TST-3001")
        self.assertEqual(self.server.paths(), [("GET", "/api/v1/bench/orders/3001/watches")])
        with self.assertRaises(backoffice.ServerError) as caught:
            self.client.watches("../../admin/users?x=1")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.server.paths()[-1],
                         ("GET", "/api/v1/bench/orders/..%2F..%2Fadmin%2Fusers%3Fx%3D1/watches"))

    def test_a_reading_is_posted_as_json_and_a_repeat_is_not_created_again(self):
        reading = {"reading_key": "take-00000001", "position": "DU", "seconds": 80}
        self.assertTrue(self.client.post_reading(reading)["created"])
        self.assertFalse(self.client.post_reading(reading)["created"])
        method, path, headers, body = self.server.requests[0]
        self.assertEqual((method, path, body), ("POST", "/api/v1/bench/readings", reading))
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(len(self.server.readings), 1)

    def test_asking_for_work_says_how_the_bench_listens_and_gets_one_request_or_none(self):
        self.assertIsNone(self.client.claim(position="DU", seconds=80)["request"])
        self.server.queue.append(support.a_request())
        handed = self.client.claim(position="CR", seconds=60)["request"]
        self.assertEqual((handed["id"], handed["position"], handed["seconds"]),
                         (support.REQUEST_ID, "CR", 60))
        method, path, headers, body = self.server.requests[-1]
        self.assertEqual((method, path, body),
                         ("POST", "/api/v1/bench/requests/claim", {"position": "CR", "seconds": 60}))
        self.assertEqual(headers["Authorization"], f"Bearer {support.TOKEN}")
        self.assertEqual(headers[backoffice.VERSION_HEADER], __version__)

    def test_still_listening_and_failed_name_the_request_in_the_path_quoted(self):
        self.assertEqual(self.client.progress(support.REQUEST_ID)["status"], "listening")
        self.assertEqual(self.client.fail(support.REQUEST_ID, "timed_out")["status"], "failed")
        self.assertEqual(self.server.paths(), [
            ("POST", f"/api/v1/bench/requests/{support.REQUEST_ID}/progress"),
            ("POST", f"/api/v1/bench/requests/{support.REQUEST_ID}/fail")])
        self.assertEqual(self.server.requests[0][3], {})
        self.assertEqual(self.server.requests[1][3], {"reason": "timed_out"})
        self.assertEqual(self.server.failed, [(support.REQUEST_ID, "timed_out")])
        # An id is never trusted to be one: it cannot walk out of its place in the path.
        self.client.progress("../../admin/users?x=1")
        self.assertEqual(self.server.paths()[-1][1],
                         "/api/v1/bench/requests/..%2F..%2Fadmin%2Fusers%3Fx%3D1/progress")
        for _method, path, headers, _body in self.server.requests:
            self.assertEqual(headers["Authorization"], f"Bearer {support.TOKEN}")
            self.assertNotIn(support.TOKEN, path)


class TestRefusals(unittest.TestCase):
    def setUp(self):
        self.server = support.FakeServer()
        self.addCleanup(self.server.close)

    def test_a_wrong_token_is_a_server_error_with_the_servers_words(self):
        client = backoffice.Client(self.server.url, support.OTHER_TOKEN)
        with self.assertRaises(backoffice.ServerError) as caught:
            client.hello()
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.words(), "Bench token missing, wrong or revoked.")
        self.assertNotIn(support.OTHER_TOKEN, str(caught.exception))
        self.assertNotIn(support.OTHER_TOKEN, repr(client))

    def test_a_refused_reading_names_its_fields(self):
        client = backoffice.Client(self.server.url, support.TOKEN)
        with self.assertRaises(backoffice.ServerError) as caught:
            client.post_reading({"reading_key": "take-00000002", "position": "XX", "seconds": 80})
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.words(), "That reading was refused. (position)")

    def test_a_switched_off_server_is_a_plain_not_found(self):
        self.server.switch_on = False
        with self.assertRaises(backoffice.ServerError) as caught:
            backoffice.Client(self.server.url, support.TOKEN).hello()
        self.assertEqual((caught.exception.status, caught.exception.words()), (404, "Not Found"))

    def test_the_token_never_follows_a_redirect(self):
        elsewhere = support.FakeServer()
        self.addCleanup(elsewhere.close)
        self.server.redirect_to = elsewhere.url
        with self.assertRaises(backoffice.ServerError) as caught:
            backoffice.Client(self.server.url, support.TOKEN).hello()
        self.assertEqual(caught.exception.status, 302)
        self.assertIn("redirects", caught.exception.words())
        self.assertEqual(elsewhere.requests, [])           # nothing was sent on

    def test_an_answer_cut_short_is_no_answer(self):
        # 0.8.5. Fewer bytes than the answer said (a connection dropped mid-answer) raised
        # http.client.IncompleteRead, which is not an OSError: it left every loop and ended
        # `bench-bridge run` with a traceback, the shop's bench (0.6.2) as well.
        client = backoffice.Client(self.server.url, support.TOKEN)
        self.server.cut_short.append(("/api/v1/bench/hello", 200))
        with self.assertRaises(backoffice.Unreachable) as caught:
            client.hello()
        self.assertNotIn(support.TOKEN, str(caught.exception))
        self.assertTrue(client.hello()["ok"])                  # the next answer is whole again
        # A refusal whose words were cut short is still a refusal, with no words.
        self.server.cut_short.append(("/api/v1/bench/hello", 503))
        with self.assertRaises(backoffice.ServerError) as refused:
            client.hello()
        self.assertEqual((refused.exception.status, refused.exception.detail), (503, None))

    def test_no_answer_at_all_is_unreachable(self):
        url = self.server.url
        self.server.close()
        with self.assertRaises(backoffice.Unreachable) as caught:
            backoffice.Client(url, support.TOKEN, timeout=3).hello()
        self.assertNotIn(support.TOKEN, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
