# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Shared test pieces: a stand-in for the shop's server and a clean bench.

FakeServer answers the routes the bridge calls, the way the real server's
contract 1 does (see the bridge's README), and records every request so a test
can look at what was really sent. It runs on 127.0.0.1 on a free port.

For Read from Bench it keeps a queue of requests to hand out: a claim takes the
first, with the position and the length the bridge said its bench is set to.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

TOKEN = "bbk_" + "T" * 43          # a token's shape; it opens nothing real
OTHER_TOKEN = "bbk_" + "X" * 43
ORDER = {"id": "11111111-1111-4111-8111-111111111111", "display_id": "TST-3001"}
WATCHES = [
    {"number": 1, "id": "22222222-2222-4222-8222-222222222221", "brand": "Omega",
     "model": "Seamaster", "movement": "2500", "intake_done": False},
    {"number": 2, "id": "22222222-2222-4222-8222-222222222222", "brand": "Rolex",
     "model": "Datejust", "movement": None, "intake_done": True},
]
POSITIONS = ("DU", "DD", "CU", "CD", "CL", "CR")
REQUEST_ID = "33333333-3333-4333-8333-333333333333"
REQUEST_KEY = "req-" + "c" * 32


def a_request(**over) -> dict:
    """A Read from Bench request as the server hands it over (position and
    seconds are filled in from the claim unless a test names them)."""
    request = {"id": REQUEST_ID, "kind": "timing", "stage": "intake", "reading_key": REQUEST_KEY,
               "work_order_id": ORDER["id"], "watch_item_id": WATCHES[0]["id"],
               "order": {"display_id": ORDER["display_id"]},
               "watch": {"number": 1, "brand": "Omega", "model": "Seamaster"}}
    request.update(over)
    return request


RUN_ID = "44444444-4444-4444-8444-444444444444"
RUN_KEY = "run-" + "d" * 32


def a_run(**over) -> dict:
    """A Power Reserve Test as the server hands it over (0.5.0): its station's key
    and position, no number of seconds."""
    run = a_request(id=RUN_ID, kind="power_reserve", stage="after_service", reading_key=RUN_KEY,
                    position="CU", seconds=None, station="stand-1", lift_deg=None)
    run.update(over)
    return run


class FakeServer:
    def __init__(self):
        self.requests = []           # (method, path, headers, body)
        self.readings = {}           # reading_key -> body
        self.instance = "test-copy"
        self.watches = list(WATCHES)
        self.switch_on = True
        self.status_for_post = None  # force a status for POST /readings
        self.detail_for_post = "The server is unwell."
        self.redirect_to = None
        self.takes_requests = True   # what hello says
        self.takes_live = True       # hello's "live": this server stores the live view
        self.lives = []              # every live view a progress call carried
        self.refuse_live = False     # answer "live": false, as for a view out of bounds
        self.queue = []              # Read from Bench requests waiting to be claimed
        self.claims = []             # every claim's body
        self.status_for_claim = []   # statuses to answer the next claims with, then 200
        self.status_for_hello = []   # the same for hello
        self.progress = []           # request ids that said "still listening"
        self.cancel_after = None     # answer "cancelled" from this many progress calls on
        self.failed = []             # (request id, reason)
        # Power Reserve Tests (0.5.0)
        self.takes_runs = False      # what hello says ("power_reserve": true)
        self.summary_every_s = 30
        self.draws_own_trend = True  # what hello says ("run_trend": true)
        # What a summary's answer says of it (0.8.2). None: as the hello, since a back office
        # says it in both or in neither; "absent": nothing, whatever the hello said (a back
        # office rolled back under a running bridge); True or False: that.
        self.summary_says_trend = None
        self.stations = []           # every stations report's body
        self.status_for_stations = None
        self.summaries = []          # (run id, body) of every summary call
        self.results = {}            # run id -> the result body
        self.result_calls = 0
        self.abandoned = set()       # run ids staff abandoned
        self.stopped = set()         # run ids staff stopped by hand (0.7.0): the answer says "stop"
        self.status_for_result = None
        # 0.8.5: answers cut short, each ONCE: (path prefix, status), sent with fewer bytes
        # than the answer says; and statuses to refuse the next summaries and fails with.
        self.cut_short = []
        self.status_for_summary = []
        self.status_for_fail = []
        # 0.8.6: answers cut short AFTER the call was done, each once (path prefix, status): the
        # real server hands a claimed test over and only then loses the answer on the way
        # (`cut_short` above loses it before anything is done, and the test is handed over again).
        self.cut_short_after = []
        self.handed_runs = []        # (run id, install) of every Power Reserve Test a claim handed over
        # Tests open on this bench though no claim here handed them: a run id (open under
        # whichever install asks) or (run id, install).
        self.open_also = []
        self.lists_open_runs = True  # what hello says ("open_runs": a back office since 0.8.6's)
        self.installs = []           # 0.8.7: the install id each call carried (None: none)
        self.results_refused = []    # 0.8.7: (status, detail) to answer the next results with, once each
        # 0.9.3: answers that are not the server's own, each ONCE: (path prefix, status), sent as a
        # host's own HTML page, with none of the server's words (a host whose server is down or
        # being restored).
        self.host_pages = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):   # keep the test output clean
                pass

            def _send(self, status, body, headers=None):
                for at, (prefix, cut) in enumerate(server.cut_short_after):
                    if self.path.startswith(prefix):
                        del server.cut_short_after[at]
                        self.send_response(cut)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "100")
                        self.end_headers()
                        self.wfile.write(b'{"ok": tr')       # 9 of the 100 bytes it said
                        self.wfile.flush()
                        self.close_connection = True
                        return None
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                server.requests.append((method, self.path, dict(self.headers.items()), body))
                install = self.headers.get("X-Bench-Bridge-Install")
                server.installs.append(install)
                for at, (prefix, status) in enumerate(server.cut_short):
                    if self.path.startswith(prefix):
                        del server.cut_short[at]
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "100")
                        self.end_headers()
                        self.wfile.write(b'{"ok": tr')       # 9 of the 100 bytes it said
                        self.wfile.flush()
                        self.close_connection = True
                        return None
                for at, (prefix, status) in enumerate(server.host_pages):
                    if self.path.startswith(prefix):
                        del server.host_pages[at]
                        page = b"<html><body><h1>404</h1><p>This page could not be found.</p></body></html>"
                        self.send_response(status)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", str(len(page)))
                        self.end_headers()
                        self.wfile.write(page)
                        return None
                if server.redirect_to:
                    return self._send(302, {}, {"Location": server.redirect_to + self.path})
                if self.path == "/api/health":
                    return self._send(200, {"status": "healthy", "instance": server.instance})
                if not self.path.startswith("/api/v1/bench/"):
                    return self._send(404, {"detail": "Not Found"})
                if not server.switch_on:
                    return self._send(404, {"detail": "Not Found"})
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self._send(401, {"detail": "Bench token missing, wrong or revoked."})
                if method == "GET" and self.path == "/api/v1/bench/hello":
                    if server.status_for_hello:
                        return self._send(server.status_for_hello.pop(0),
                                          {"detail": "The server is unwell."})
                    hello = {"ok": True, "bench": {"id": "b-1", "name": "Main bench"},
                             "shop": "Test Shop", "contract": 1,
                             "min_bridge_version": "0.1.0", "poll_after_s": 2}
                    if server.takes_requests:
                        hello["requests"] = True
                    if server.takes_live:
                        hello["live"] = True
                    if server.takes_runs:
                        hello["power_reserve"] = True
                        hello["summary_every_s"] = server.summary_every_s
                        if server.draws_own_trend:
                            hello["run_trend"] = True
                        if server.lists_open_runs:
                            hello["open_runs"] = server.open_runs(install)
                    return self._send(200, hello)
                if method == "POST" and self.path == "/api/v1/bench/stations":
                    server.stations.append(body)
                    if server.status_for_stations:
                        return self._send(server.status_for_stations, {"detail": "Those stations were refused."})
                    return self._send(200, {"ok": True, "stations": len((body or {}).get("stations") or [])})
                if method == "POST" and self.path.startswith("/api/v1/bench/runs/"):
                    _, _, _, _, _, rid, what = self.path.split("/")
                    if what == "summary":
                        server.summaries.append((rid, body))
                        if server.status_for_summary:
                            return self._send(server.status_for_summary.pop(0), {"detail": "Too many requests."})
                        if rid in server.abandoned:
                            status = "abandoned"
                        elif rid in server.results:
                            status = "done"
                        elif rid in {r for r, _why in server.failed}:
                            status = "failed"
                        else:
                            status = "checking" if ((body or {}).get("summary") or {}).get("done") else "running"
                        answer = {"ok": True, "status": status}
                        says = server.summary_says_trend
                        if says is None:
                            says = True if server.draws_own_trend else "absent"
                        if says != "absent":
                            answer["run_trend"] = says
                        if rid in server.stopped and status in ("running", "checking"):
                            answer["stop"] = True
                        return self._send(200, answer)
                    if what == "result":
                        server.result_calls += 1
                        if server.results_refused:
                            status, detail = server.results_refused.pop(0)
                            return self._send(status, {"detail": detail})
                        if server.status_for_result:
                            return self._send(server.status_for_result, {"detail": "The server is unwell."})
                        if rid in server.abandoned:
                            return self._send(409, {"detail": "That test was abandoned."})
                        created = rid not in server.results
                        server.results.setdefault(rid, body)
                        return self._send(200, {"ok": True, "created": created, "status": "done"})
                if method == "POST" and self.path == "/api/v1/bench/requests/claim":
                    server.claims.append(body)
                    if server.status_for_claim:
                        return self._send(server.status_for_claim.pop(0),
                                          {"detail": "The server is unwell."})
                    handed = None
                    if server.queue:
                        handed = dict(server.queue.pop(0))
                        handed.setdefault("position", body.get("position"))
                        handed.setdefault("seconds", body.get("seconds"))
                        if handed.get("kind") == "power_reserve":
                            server.handed_runs.append((handed["id"], install))
                    return self._send(200, {"ok": True, "request": handed, "poll_after_s": 2})
                if method == "POST" and self.path.startswith("/api/v1/bench/requests/"):
                    _, _, _, _, _, rid, what = self.path.split("/")
                    if what == "progress":
                        server.progress.append(rid)
                        gone = server.cancel_after is not None \
                            and len(server.progress) >= server.cancel_after
                        answer = {"ok": True, "status": "cancelled" if gone else "listening"}
                        if isinstance(body, dict) and "live" in body:
                            server.lives.append(body["live"])
                            answer["live"] = not server.refuse_live
                        return self._send(200, answer)
                    if what == "fail":
                        if server.status_for_fail:
                            return self._send(server.status_for_fail.pop(0), {"detail": "The server is unwell."})
                        server.failed.append((rid, (body or {}).get("reason")))
                        return self._send(200, {"ok": True, "status": "failed"})
                if method == "GET" and self.path.startswith("/api/v1/bench/orders/"):
                    number = self.path.split("/")[5].upper()
                    if number not in ("TST-3001", "3001"):
                        return self._send(404, {"detail": "No open work order has that number."})
                    return self._send(200, {"order": ORDER, "watches": server.watches})
                if method == "POST" and self.path == "/api/v1/bench/readings":
                    if server.status_for_post:
                        return self._send(server.status_for_post, {"detail": server.detail_for_post})
                    if body.get("position") not in POSITIONS or not 20 <= body.get("seconds", 0) <= 120:
                        return self._send(422, {"detail": {
                            "message": "That reading was refused.",
                            "problems": [{"field": "position", "problem": "not a position"}]}})
                    created = body["reading_key"] not in server.readings
                    server.readings.setdefault(body["reading_key"], body)
                    return self._send(200, {"ok": True, "created": created,
                                            "reading": {"id": "r-" + body["reading_key"][-6:]}})
                return self._send(404, {"detail": "Not Found"})

            def do_GET(self):    # noqa: N802
                self._handle("GET")

            def do_POST(self):   # noqa: N802
                self._handle("POST")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def open_runs(self, install=None) -> list:
        """The tests open on this bench, as the hello lists them to the install that asks
        (0.8.7): the ones it took and that no result, failure or Abandon has ended. An
        install that says none is listed none."""
        failed = {rid for rid, _why in self.failed}
        listed = []
        for entry in self.handed_runs + self.open_also:
            rid, owner = entry if isinstance(entry, tuple) else (entry, install)
            if not install or owner != install or rid in listed:
                continue
            if rid not in failed and rid not in self.results and rid not in self.abandoned:
                listed.append(rid)
        return listed

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def paths(self):
        return [(method, path) for method, path, _headers, _body in self.requests]

    def everything_sent(self) -> str:
        """Every request line, header and body as one text, to search for a leak."""
        return json.dumps([[m, p, h, b] for m, p, h, b in self.requests])


class Bench:
    """A clean bench computer: empty settings and data folders, the stand-in
    Timegrapher, and the environment restored afterwards."""

    KEYS = ("BENCH_BRIDGE_HOME", "BENCH_BRIDGE_DATA", "BENCH_BRIDGE_TIMEGRAPHER_CMD",
            "BENCH_BRIDGE_QUIET", "BENCH_BRIDGE_STARTUP_DIR", "FAKE_TG_SCENARIO", "FAKE_TG_SLOW_S",
            "FAKE_TG_ARGV_LOG", "FAKE_TG_PR_S", "FAKE_TG_HEARS", "FAKE_TG_VERSION", "FAKE_TG_BPH",
            "FAKE_TG_PR_ENDING", "FAKE_TG_HEARD_BPH", "FAKE_TG_DEVICES", "FAKE_TG_PR_START_S")

    def __enter__(self):
        from bench_bridge import cli, timegrapher
        self._interactive, self._ask = cli._interactive, cli._ask
        cli._interactive = lambda: False        # never wait for someone to type
        self._pause, self.pauses = cli._pause, []
        cli._pause = self.pauses.append         # a waiting loop takes no time; the waits are kept
        self._watch_every = timegrapher.WATCH_EVERY_S
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["BENCH_BRIDGE_QUIET"] = "1"
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self._tmp.name)
        self.home, self.data = root / "home", root / "data"
        os.environ["BENCH_BRIDGE_HOME"] = str(self.home)
        os.environ["BENCH_BRIDGE_DATA"] = str(self.data)
        os.environ["BENCH_BRIDGE_TIMEGRAPHER_CMD"] = json.dumps(
            [sys.executable, str(TESTS / "fake_timegrapher.py")])
        for key in ("FAKE_TG_SCENARIO", "FAKE_TG_SLOW_S", "BENCH_BRIDGE_STARTUP_DIR", "FAKE_TG_PR_S",
                    "FAKE_TG_HEARS", "FAKE_TG_VERSION", "FAKE_TG_BPH", "FAKE_TG_PR_ENDING",
                    "FAKE_TG_HEARD_BPH", "FAKE_TG_DEVICES", "FAKE_TG_PR_START_S"):
            os.environ.pop(key, None)
        timegrapher._CAN_STOP.clear()           # each test says which Timegrapher it has
        self.argv_log = root / "timegrapher-argv.jsonl"
        os.environ["FAKE_TG_ARGV_LOG"] = str(self.argv_log)
        self.root = root
        return self

    def __exit__(self, *exc):
        import logging
        from bench_bridge import cli, timegrapher
        cli._interactive, cli._ask = self._interactive, self._ask
        cli._pause = self._pause
        timegrapher.WATCH_EVERY_S = self._watch_every
        timegrapher._CAN_STOP.clear()
        logger = logging.getLogger("bench_bridge")
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def scenario(self, name, slow_s=None):
        os.environ["FAKE_TG_SCENARIO"] = name
        if slow_s is not None:
            os.environ["FAKE_TG_SLOW_S"] = str(slow_s)

    def timegrapher_runs(self) -> list:
        """Every command line the stand-in Timegrapher was started with."""
        if not self.argv_log.is_file():
            return []
        return [json.loads(line) for line in self.argv_log.read_text("utf-8").splitlines() if line]

    def takes(self) -> list:
        folder = self.data / "takes"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def token_file(self, token=TOKEN) -> Path:
        path = self.root / "token.txt"
        path.write_text(token + "\n", encoding="utf-8")
        return path

    def run(self, *argv):
        """Run the command line in this process: (exit code, everything it printed)."""
        from bench_bridge import cli
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = cli.main(list(argv))
            except SystemExit as exc:      # argparse
                code = exc.code
        return code, out.getvalue()

    def setup(self, server: FakeServer):
        code, text = self.run("setup", "--server", server.url, "--token-file",
                              str(self.token_file()), "--no-clock")
        assert code == 0, text
        return text

    def log_text(self) -> str:
        path = self.data / "bridge.log"
        return path.read_text(encoding="utf-8") if path.is_file() else ""
