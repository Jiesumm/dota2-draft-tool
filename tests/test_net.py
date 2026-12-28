"""Offline tests for dota.net, against a throwaway local HTTP server."""

import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from dota import net


class Handler(http.server.BaseHTTPRequestHandler):
    hits = 0
    status = 200
    body = b'{"n": 1}'

    def do_GET(self):
        Handler.hits += 1
        self.send_response(Handler.status)
        self.end_headers()
        self.wfile.write(Handler.body)

    def log_message(self, *args):
        pass


class NetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old_dir = net.CACHE_DIR
        net.CACHE_DIR = Path(self.tmp.name)
        self.addCleanup(setattr, net, "CACHE_DIR", old_dir)
        Handler.hits, Handler.status, Handler.body = 0, 200, b'{"n": 1}'
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/x"

    def test_second_call_uses_cache(self):
        net.fetch_json(self.url, ttl=60)
        again = net.fetch_json(self.url, ttl=60)
        self.assertEqual((again.data, again.stale, Handler.hits), ({"n": 1}, False, 1))

    def test_force_downloads_again(self):
        net.fetch_json(self.url, ttl=60)
        Handler.body = b'{"n": 2}'
        self.assertEqual(net.fetch_json(self.url, ttl=60, force=True).data, {"n": 2})

    def test_failure_falls_back_to_expired_copy(self):
        net.fetch_json(self.url, ttl=60)
        Handler.status = 404
        old = net.fetch_json(self.url, ttl=0)
        self.assertTrue(old.stale)
        self.assertEqual(old.data, {"n": 1})
        self.assertIn("404", old.error)

    def test_failure_without_copy_raises(self):
        Handler.status = 404
        with self.assertRaises(net.FetchError):
            net.fetch_json(self.url, ttl=60)

    def test_rejected_or_broken_body_is_not_cached(self):
        def reject(data):
            raise ValueError("bad shape")
        with self.assertRaises(net.FetchError):
            net.fetch_json(self.url, ttl=60, validate=reject)
        self.assertFalse(net.cache_path(self.url).exists())
        Handler.body = b"<html>"
        with self.assertRaises(net.FetchError):
            net.fetch_json(self.url, ttl=60)

    def test_damaged_cache_file_is_a_miss(self):
        net.fetch_json(self.url, ttl=60)
        net.cache_path(self.url).write_text("{oops", encoding="utf-8")
        self.assertEqual(net.fetch_json(self.url, ttl=60).data, {"n": 1})
        self.assertEqual(Handler.hits, 2)

    def test_parallel_calls_download_once(self):
        threads = [threading.Thread(target=net.fetch_json, args=(self.url, 60)) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(Handler.hits, 1)
        self.assertEqual(json.loads(net.cache_path(self.url).read_text("utf-8"))["data"], {"n": 1})


if __name__ == "__main__":
    unittest.main()
