"""Offline tests for dota.stratz: the token stays secret and problems get plain sentences."""

import contextlib
import http.server
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from dota import net, stratz

TOKEN = "eyJhbGciOi.eyJ0ZXN0Ijox.c2lnbmF0dXJl-_"


class Handler(http.server.BaseHTTPRequestHandler):
    seen = []
    status = 200
    body = {"data": {"n": 1}}
    location = None

    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Handler.seen.append((self.command, self.path, dict(self.headers), body))
        redirect = Handler.location and self.path == "/graphql"
        self.send_response(302 if redirect else Handler.status)
        if redirect:
            self.send_header("Location", Handler.location)
        self.end_headers()
        self.wfile.write(json.dumps(Handler.body).encode())

    do_GET = do_POST = answer

    def log_message(self, *args):
        pass


class StratzTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file = self.folder / "stratz_token.txt"
        self.file.write_text(TOKEN, encoding="utf-8")
        Handler.seen, Handler.status, Handler.location = [], 200, None
        Handler.body = {"data": {"n": 1}}
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        for patcher in (mock.patch.object(stratz, "URL", self.base + "/graphql"),
                        mock.patch.object(stratz, "TOKEN_FILE", self.file),
                        mock.patch.object(stratz, "RETRY_AFTER", (0, 0)),
                        mock.patch.object(net, "CACHE_DIR", self.folder / "cache")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_request_and_answer(self):
        self.assertEqual(stratz.query("{ n }", {"hero": 1}).data, {"n": 1})
        method, _, headers, body = Handler.seen[0]
        self.assertEqual((method, headers["User-Agent"]), ("POST", "STRATZ_API"))
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(json.loads(body), {"query": "{ n }", "variables": {"hero": 1}})

    def test_answers_are_cached_per_question(self):
        for hero in (1, 1, 2):
            self.assertEqual(stratz.query("{ n }", {"hero": hero}).data, {"n": 1})
        self.assertEqual(len(Handler.seen), 2)

    def test_token_is_never_stored(self):
        stratz.query("{ n }")
        saved = [path for path in (self.folder / "cache").rglob("*") if path.is_file()]
        self.assertEqual(len(saved), 1)
        self.assertNotIn(TOKEN, saved[0].read_text("utf-8"))

    def test_token_is_not_passed_on_by_a_redirect(self):
        Handler.location = self.base + "/elsewhere"
        stratz.query("{ n }")
        self.assertEqual(Handler.seen[1][1], "/elsewhere")
        self.assertNotIn("Authorization", Handler.seen[1][2])

    def test_token_file_forms(self):
        for text in (f"# a note\n\n  {TOKEN}  \n", f"\ufeff{TOKEN}\r\n", f'"{TOKEN}"', f"Bearer {TOKEN}"):
            self.file.write_text(text, encoding="utf-8")
            self.assertEqual(stratz._token(), TOKEN)

    def test_missing_or_broken_token_sends_nothing(self):
        for text, words in (("", "no STRATZ token"), ("# only a note", "no STRATZ token"),
                            ("two words here and more text", "not hold a valid token"),
                            (f"{TOKEN}\n{TOKEN}", "not hold a valid token")):
            self.file.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(stratz.TokenError, words) as caught:
                stratz.query("{ n }")
            self.assertNotIn(TOKEN, str(caught.exception))
        self.file.unlink()
        with self.assertRaisesRegex(stratz.TokenError, "no STRATZ token"):
            stratz.query("{ n }")
        self.assertEqual(Handler.seen, [])

    def test_rejected_token(self):
        for status in (401, 403):
            Handler.status = status
            with self.assertRaisesRegex(stratz.TokenError, "did not accept"):
                stratz.query("{ n }")

    def test_a_short_refusal_is_tried_again(self):
        Handler.status = 403
        def recover(_):
            Handler.status = 200
        with mock.patch.object(stratz.time, "sleep", side_effect=recover):
            self.assertEqual(stratz.query("{ n }").data, {"n": 1})
        self.assertEqual(len(Handler.seen), 2)

    def test_problem(self):
        self.assertIsNone(stratz.problem())
        self.file.write_text("", encoding="utf-8")
        self.assertIn("no STRATZ token", stratz.problem())

    def test_errors_inside_an_answer_are_not_cached(self):
        Handler.body = {"errors": [{"message": "Unknown field"}]}
        with self.assertRaisesRegex(net.FetchError, "Unknown field"):
            stratz.query("{ n }")
        Handler.body = {"data": {"n": 2}}
        self.assertEqual(stratz.query("{ n }").data, {"n": 2})

    def test_check_command_does_not_show_the_token(self):
        # From the second round on there is an older answer in the cache.
        for status, words in ((403, "did not accept"), (200, "works"), (403, "did not accept"),
                              (404, "did not answer")):
            Handler.status = status
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(stratz.main(), 0 if status == 200 else 1)
            self.assertIn(words, out.getvalue())
            self.assertNotIn(TOKEN, out.getvalue())


if __name__ == "__main__":
    unittest.main()
