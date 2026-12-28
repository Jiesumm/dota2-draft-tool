"""Offline tests for the HTTP layer, with a stand-in backend."""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from dota import server
from dota.net import FetchError


class NotReady(Exception):
    pass


class Backend:
    """Records calls and raises self.fail when it is set."""

    def __init__(self):
        self.calls = []
        self.fail = None
        self.state = {"state": "ready", "stale": False}
        self.gamedata = SimpleNamespace(heroes=lambda: [{"id": 1}], items=lambda: [],
                                        hero=lambda id: {"id": 1} if id == 1 else None)
        self.ranked = SimpleNamespace(RANKS={"all": 1, "legend": 2}, status=lambda: {"ready": True},
                                      items=self._call("ranked", {"items": {}}),
                                      forget_old=self._call("forget_old", None))
        self.patches = SimpleNamespace(
            patch_list=self._call("patch_list", {"current": "7.42a", "stale": False, "error": None}),
            patch=self._call("patch", {"version": "x"}), history=self._call("history", []))
        self.stats = SimpleNamespace(status=lambda: self.state, refresh=self._call("refresh", None))
        self.recommend = SimpleNamespace(
            NotReady=NotReady, recommend=self._call("recommend", {"stages": []}),
            draft_chance=self._call("draft", {"unavailable": "x"}))

    def _call(self, name, result):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if self.fail:
                raise self.fail
            return result
        return call


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.backend = Backend()
        api = server.Api(self.backend.gamedata, self.backend.patches,
                         self.backend.stats, self.backend.recommend, self.backend.ranked)
        self.server = server.Server(0, api)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        web = Path(tmp.name).resolve() / "web"
        web.mkdir()
        (web / "index.html").write_text("<p>hi</p>", encoding="utf-8")
        (web / "app.js").write_text("1", encoding="utf-8")
        (web / "notes.txt").write_text("x", encoding="utf-8")
        (web.parent / "secret.js").write_text("secret", encoding="utf-8")
        self.addCleanup(setattr, server, "WEB_DIR", server.WEB_DIR)
        server.WEB_DIR = web

    def request(self, path, method="GET", **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = response.read().decode()
        is_json = "json" in response.headers["Content-Type"]
        return response.status, json.loads(body) if is_json else body, response.headers

    def test_recommend_passes_the_draft(self):
        status, body, _ = self.request("/api/recommend?hero=1&allies=2,3&enemies=4,5&role=core")
        self.assertEqual((status, body), (200, {"stages": []}))
        self.assertEqual(self.backend.calls[-1], ("recommend", (1, [2, 3], [4, 5], "core"), {}))

    def test_partial_draft(self):
        self.assertEqual(self.request("/api/recommend?hero=1&allies=&enemies=")[0], 200)
        self.assertEqual(self.backend.calls[-1][1], (1, [], [], "any"))

    def test_bad_input_is_a_400(self):
        for query in ("", "hero=x", "hero=1,2", "hero=1&allies=a", "hero=1&role=mid"):
            status, body, _ = self.request("/api/recommend?" + query)
            self.assertEqual(status, 400, query)
            self.assertIn("error", body)
        self.backend.fail = ValueError("A hero is listed twice.")
        self.assertEqual(self.request("/api/recommend?hero=1")[1], {"error": "A hero is listed twice."})

    def test_rank(self):
        self.assertEqual(self.request("/api/ranked?hero=1&rank=legend&role=core")[1], {"items": {}})
        self.assertEqual(self.backend.calls[-1], ("ranked", (1, "legend", "core"), {}))
        self.request("/api/draft?hero=1&enemies=4&rank=legend")
        self.assertEqual(self.backend.calls[-1], ("draft", (1, [], [4], "legend"), {}))
        self.request("/api/draft?hero=1")
        self.assertEqual(self.backend.calls[-1][1], (1, [], [], "all"))
        for query in ("hero=1&rank=pro", "hero=99", "hero=1&role=mid", ""):
            self.assertEqual(self.request("/api/ranked?" + query)[0], 400, query)
        self.assertEqual(self.request("/api/status")[1]["ranked"], {"ready": True})

    def test_error_statuses(self):
        self.backend.fail = NotReady()
        status, body, _ = self.request("/api/recommend?hero=1")
        self.assertEqual((status, body["status"]["state"]), (503, "ready"))
        self.backend.fail = FetchError("host: down")
        self.assertEqual(self.request("/api/patches")[0], 502)
        status, body, _ = self.request("/api/status")
        self.assertEqual((status, body["patch"]["current"]), (200, None))
        self.backend.fail = KeyError("9.99")
        self.assertEqual(self.request("/api/patch/9.99")[0], 404)
        self.backend.fail = RuntimeError("internal detail")
        with contextlib.redirect_stderr(io.StringIO()):
            status, body, _ = self.request("/api/patches")
        self.assertEqual(status, 500)
        self.assertNotIn("internal detail", body["error"])

    def test_static_files(self):
        self.assertEqual(self.request("/")[1], "<p>hi</p>")
        self.assertIn("text/javascript", self.request("/app.js")[2]["Content-Type"])
        for path in ("/../secret.js", "/%2e%2e/secret.js", "/..%5Csecret.js", "/notes.txt", "/none.js", "/C:/x.js"):
            self.assertEqual(self.request(path)[0], 404, path)

    def test_other_hosts_and_sites_are_refused(self):
        self.assertEqual(self.request("/api/status", Host="evil.example")[0], 403)
        self.assertEqual(self.request("/api/refresh", "POST", Origin="https://evil.example")[0], 403)
        self.assertEqual(self.backend.calls, [])
        origin = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.request("/api/refresh", "POST", Origin=origin)[0], 200)
        self.assertEqual(self.backend.calls[-1][0], "refresh")
        self.assertEqual(self.request("/api/refresh")[0], 404)  # never starts from a plain link

    def test_keep_fresh_refreshes_only_when_needed(self):
        def refreshes(**state):
            self.backend.state, self.backend.calls = state, []
            stop = threading.Event()
            stop.set()
            self.server.api.keep_fresh(stop)
            return [name for name, *_ in self.backend.calls].count("refresh")
        self.assertEqual(refreshes(state="ready", stale=False), 0)
        self.assertEqual(refreshes(state="ready", stale=True), 1)
        self.assertEqual(refreshes(state="missing", stale=False), 1)

    def test_dropped_connections_are_quiet_and_real_errors_are_not(self):
        for error, quiet in ((ConnectionResetError(), True), (RuntimeError("broken"), False)):
            with contextlib.redirect_stderr(io.StringIO()) as shown:
                try:
                    raise error
                except Exception:
                    self.server.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual(shown.getvalue() == "", quiet)

    def test_two_servers_cannot_share_a_port(self):
        with self.assertRaises(OSError):
            server.Server(self.server.server_port, self.server.api)


if __name__ == "__main__":
    unittest.main()
