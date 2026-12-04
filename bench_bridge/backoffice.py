# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The bridge's side of the conversation with the shop's server.

Every call is an HTTPS request the bridge starts. The token rides in the
Authorization header and nowhere else: never in a URL, never in an error
message, never in the log. Redirects are refused, so the header can never be
sent on to another host.

The bench routes (contract 1):

    GET  /api/v1/bench/hello
    GET  /api/v1/bench/orders/{number}/watches
    POST /api/v1/bench/readings

and, for Read from Bench (a server whose hello says "requests": true):

    POST /api/v1/bench/requests/claim             ask for work
    POST /api/v1/bench/requests/{id}/progress     still listening, with the live view
                                                  (a server whose hello says "live": true);
                                                  learns of a Cancel
    POST /api/v1/bench/requests/{id}/fail         the reading could not be taken

and, for Power Reserve Tests (a server whose hello says "power_reserve": true;
bridge 0.5.0):

    POST /api/v1/bench/stations                   this bench's stations, when it starts
    POST /api/v1/bench/runs/{id}/summary          a running test's word at the back office's pace;
                                                  learns of an Abandon, and (0.7.0) of a
                                                  Stop test
    POST /api/v1/bench/runs/{id}/result           the finished test (safe to resend)

(a run is handed over by the same claim, which then says "runs": true, and a run
that cannot start or ends with no result is reported by the same fail)

and the server's public health answer, used to refuse the wrong copy:

    GET  /api/health
"""

import json
import http.client
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

TIMEOUT_S = 20
VERSION_HEADER = "X-Bench-Bridge-Version"
INSTALL_HEADER = "X-Bench-Bridge-Install"   # 0.8.7: which install of the bridge this is


class ServerError(Exception):
    """The server answered, and refused. `status` is the HTTP status and
    `detail` the server's own words (never anything the bridge sent)."""

    def __init__(self, status: int, detail):
        self.status, self.detail = status, detail
        super().__init__(f"{status}: {self.words()}")

    def words(self) -> str:
        detail = self.detail
        if isinstance(detail, dict):
            message = str(detail.get("message") or "The server refused the request.")
            problems = detail.get("problems") or []
            fields = ", ".join(str(p.get("field")) for p in problems if isinstance(p, dict))
            return f"{message} ({fields})" if fields else message
        return str(detail or "The server refused the request.")


class Unreachable(Exception):
    """No answer at all: no network, a wrong address, a certificate problem, or (0.8.5)
    an answer cut short: fewer bytes than it said, a chunked body without its last chunk,
    a status line that is not one. Those are http.client.HTTPException, not OSError, and
    from 0.5.0 to 0.8.4 they left every loop and ended `bench-bridge run` with a
    traceback: nothing more was reported and no Stop test acted on until a person started
    the bridge again, though the recorders went on."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):   # noqa: D102
        return None     # a 3xx becomes an HTTPError: the token never follows a redirect


class Client:
    def __init__(self, server: str, token: str = "", timeout: float = TIMEOUT_S, *, install: str = ""):
        self.server = server.rstrip("/")
        self._token = token
        self._install = install
        self.timeout = timeout
        handlers = [_NoRedirect()]
        if self.server.startswith("https://"):
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self._opener = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:      # never the token
        return f"Client({self.server!r})"

    def _call(self, method: str, path: str, body=None, *, token: bool = True) -> dict:
        headers = {"Accept": "application/json", "User-Agent": f"bench-bridge/{__version__}",
                   VERSION_HEADER: __version__}
        if token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._install:
            headers[INSTALL_HEADER] = self._install
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.server + path, data=data, headers=headers,
                                         method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return self._json(response.read())
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise ServerError(exc.code, "The server address redirects elsewhere. Use the "
                                            "address the back office shows for this bench.") from None
            try:
                raw = exc.read()
            except (http.client.HTTPException, OSError):
                raw = b""                      # a refusal whose words were cut short: still a refusal
            raise ServerError(exc.code, self._detail(raw)) from None
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, ConnectionError, OSError,
                http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise Unreachable(f"The server could not be reached ({reason}).") from None

    @staticmethod
    def _json(raw: bytes) -> dict:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ServerError(502, "The server's answer was not JSON. Check the address.") from None
        if not isinstance(value, dict):
            raise ServerError(502, "The server's answer was not what the bridge expects.")
        return value

    @staticmethod
    def _detail(raw: bytes):
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return value.get("detail") if isinstance(value, dict) else None

    # ─── the calls ───

    def health(self) -> dict:
        """The server's public health answer: which copy this is. No token is sent."""
        return self._call("GET", "/api/health", token=False)

    def hello(self) -> dict:
        return self._call("GET", "/api/v1/bench/hello")

    def watches(self, order: str) -> dict:
        number = urllib.parse.quote(order.strip(), safe="")
        return self._call("GET", f"/api/v1/bench/orders/{number}/watches")

    def post_reading(self, reading: dict) -> dict:
        return self._call("POST", "/api/v1/bench/readings", reading)

    def claim(self, *, position: str, seconds: int, runs: bool = False) -> dict:
        """Ask for work, saying how this bench is set to listen and, to a server
        that takes them, that it runs Power Reserve Tests (0.5.0). The answer's
        `request` is None, or the one request this bench should do now."""
        body = {"position": position, "seconds": seconds}
        if runs:
            body["runs"] = True
        return self._call("POST", "/api/v1/bench/requests/claim", body)

    def stations(self, stations: list, *, runs_at_once: bool = False) -> dict:
        """Report this bench's stations (Power Reserve Tests, 0.5.0): each a key, a
        name and a position. Which microphone a station is stays on this computer.
        Since 0.6.0 it also says this bridge can run several recorders at once, so
        the shop may let a station take a job while another runs (the shop's
        setting for the bench)."""
        listed = [{"key": s["key"], "name": s["name"], "position": s["position"]} for s in stations]
        body = {"stations": listed}
        if runs_at_once:
            body["runs_at_once"] = True
        return self._call("POST", "/api/v1/bench/stations", body)

    def run_summary(self, run_id: str, summary=None, *, stoppable=None) -> dict:
        """A running test's word at the back office's pace, with its summary when there is
        one. The answer's `status` says how the run stands ("abandoned" when staff
        ended it). Since 0.7.0 it also says whether this run can be stopped early
        and kept (its recorder has a stop file), and the answer's `stop` is true
        once staff asked for Stop test."""
        rid = urllib.parse.quote(str(run_id), safe="")
        body = {"summary": summary} if summary is not None else {}
        if stoppable is not None:
            body["stoppable"] = bool(stoppable)
        return self._call("POST", f"/api/v1/bench/runs/{rid}/summary", body)

    def run_result(self, run_id: str, result: dict) -> dict:
        """Post a finished test's power-reserve/1 result. Safe to resend."""
        rid = urllib.parse.quote(str(run_id), safe="")
        return self._call("POST", f"/api/v1/bench/runs/{rid}/result", result)

    def progress(self, request_id: str, live=None) -> dict:
        """Say the bench is still listening, with the live view when there is one
        to send (live.py). The answer's `status` says how the request stands
        ("cancelled" when staff stopped it); `live` is False when the server did
        not take the live view it was sent."""
        rid = urllib.parse.quote(str(request_id), safe="")
        body = {"live": live} if live is not None else {}
        return self._call("POST", f"/api/v1/bench/requests/{rid}/progress", body)

    def fail(self, request_id: str, reason: str) -> dict:
        """Say the reading could not be taken: a short code, never free text."""
        rid = urllib.parse.quote(str(request_id), safe="")
        return self._call("POST", f"/api/v1/bench/requests/{rid}/fail", {"reason": reason})
