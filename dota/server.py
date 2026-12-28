"""Local HTTP server: the JSON API from DESIGN.md plus the static page in web/.

It binds to 127.0.0.1 only and rejects requests whose Host or Origin is not
local, so other machines and other web pages cannot reach it.
"""

from __future__ import annotations

import json
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import gamedata, patches, ranked, recommend, stats
from .net import FetchError

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CHECK_EVERY = 30 * 60  # seconds between background checks for new patches and matches

# Fixed here because Windows can map .js to text/plain in the registry.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
CSP = ("default-src 'self'; img-src 'self' data: https://cdn.cloudflare.steamstatic.com; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class ApiError(Exception):
    def __init__(self, status: int, message: str, /, **extra: Any):
        super().__init__(message)
        self.status = status
        self.body = {"error": message, **extra}


def _ids(query: dict[str, str], name: str) -> list[int]:
    raw = query.get(name, "")
    try:
        return [int(part) for part in raw.split(",") if part.strip()]
    except ValueError:
        raise ApiError(400, f"'{name}' must be a comma-separated list of hero ids.") from None


def _one_id(query: dict[str, str], name: str) -> int:
    values = _ids(query, name)
    if len(values) != 1:
        raise ApiError(400, f"'{name}' must be one id.")
    return values[0]


class Api:
    """Maps routes to the backend modules."""

    def __init__(self, gamedata=gamedata, patches=patches, stats=stats, recommend=recommend, ranked=ranked):
        self.gamedata, self.patches, self.stats = gamedata, patches, stats
        self.recommend, self.ranked = recommend, ranked

    def get(self, path: str, query: dict[str, str]) -> Any:
        if path == "/api/status":
            return self.status()
        if path == "/api/gamedata":
            return {"heroes": self.gamedata.heroes(), "items": self.gamedata.items()}
        if path == "/api/patches":
            return self.patches.patch_list(force=query.get("refresh") == "1")
        if path.startswith("/api/patch/"):
            version = path.removeprefix("/api/patch/")
            try:
                return self.patches.patch(version)
            except KeyError:
                raise ApiError(404, f"There are no patch notes for version '{version}'.") from None
        if path == "/api/history":
            kind = query.get("kind")
            if kind not in ("hero", "item"):
                raise ApiError(400, "'kind' must be 'hero' or 'item'.")
            return {"entries": self.patches.history(kind, _one_id(query, "id"))}
        if path == "/api/recommend":
            try:
                return self.recommend.recommend(*self._draft(query), self._role(query))
            except self.recommend.NotReady:
                raise ApiError(503, "Match data is still being prepared.",
                               status=self.stats.status()) from None
        if path == "/api/draft":
            return self.recommend.draft_chance(*self._draft(query), self._rank(query))
        if path == "/api/ranked":
            hero = _one_id(query, "hero")
            if not self.gamedata.hero(hero):
                raise ApiError(400, f"There is no hero with id {hero}.")
            return self.ranked.items(hero, self._rank(query), self._role(query))
        raise ApiError(404, "Unknown address.")

    def post(self, path: str) -> Any:
        if path == "/api/refresh":
            self.stats.refresh()
            return self.stats.status()
        raise ApiError(404, "Unknown address.")

    def status(self) -> dict:
        try:
            listing = self.patches.patch_list()
            patch = {key: listing[key] for key in ("current", "stale", "error")}
        except FetchError as exc:
            patch = {"current": None, "stale": True, "error": str(exc)}
        return {"stats": self.stats.status(), "patch": patch, "ranked": self.ranked.status()}

    @staticmethod
    def _role(query: dict[str, str]) -> str:
        role = query.get("role", "any")
        if role not in ("any", "core", "support"):
            raise ApiError(400, "'role' must be 'any', 'core' or 'support'.")
        return role

    def _rank(self, query: dict[str, str]) -> str:
        rank = query.get("rank", "all")
        if rank not in self.ranked.RANKS:
            raise ApiError(400, f"'rank' must be one of: {', '.join(self.ranked.RANKS)}.")
        return rank

    @staticmethod
    def _draft(query: dict[str, str]) -> tuple[int, list[int], list[int]]:
        return _one_id(query, "hero"), _ids(query, "allies"), _ids(query, "enemies")

    def keep_fresh(self, stop: threading.Event) -> None:
        """Check for a new patch and outdated match data now, then every CHECK_EVERY seconds."""
        while True:
            try:
                self.patches.patch_list()
                status = self.stats.status()
                if status["state"] == "missing" or status["stale"]:
                    self.stats.refresh()
                self.ranked.forget_old()
            except Exception:  # keep checking; the page shows the error from status()
                traceback.print_exc()
            if stop.wait(CHECK_EVERY):
                return


class Handler(BaseHTTPRequestHandler):
    server_version = "DotaDraftTool"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    def do_GET(self) -> None:
        self._respond(self._get)

    def do_POST(self) -> None:
        self._respond(self._post)

    def _get(self) -> tuple[int, str, bytes]:
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        if path.startswith("/api/"):
            return self._json(200, self.server.api.get(path, dict(urllib.parse.parse_qsl(url.query))))
        return self._static(path)

    def _post(self) -> tuple[int, str, bytes]:
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
            raise ApiError(403, "Requests from other sites are not allowed.")
        return self._json(200, self.server.api.post(urllib.parse.urlsplit(self.path).path))

    def _static(self, path: str) -> tuple[int, str, bytes]:
        file = (WEB_DIR / (path.lstrip("/") or "index.html")).resolve()
        content_type = CONTENT_TYPES.get(file.suffix.lower())
        if not file.is_relative_to(WEB_DIR) or not content_type or not file.is_file():
            raise ApiError(404, "There is no such page.")
        return 200, content_type, file.read_bytes()

    @staticmethod
    def _json(status: int, data: Any) -> tuple[int, str, bytes]:
        return status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode()

    def _respond(self, action) -> None:
        # A POST body is never used, so close instead of reading it.
        self.close_connection = self.command == "POST"
        try:
            host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
            if host not in ("127.0.0.1", "localhost"):
                raise ApiError(403, "This tool only answers on this computer.")
            status, content_type, body = action()
        except ApiError as exc:
            status, content_type, body = self._json(exc.status, exc.body)
        except ValueError as exc:
            status, content_type, body = self._json(400, {"error": str(exc)})
        except FetchError as exc:
            status, content_type, body = self._json(502, {"error": f"A data source did not answer ({exc})."})
        except Exception:
            traceback.print_exc()
            status, content_type, body = self._json(500, {"error": "Something went wrong. The details are in the console window."})
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            self.close_connection = True  # the page moved on before the answer was ready

    def log_message(self, *args) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let two copies share one port silently.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, port: int, api: Api):
        self.api = api
        super().__init__(("127.0.0.1", port), Handler)

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exception(), ConnectionError):  # browsers drop idle connections
            super().handle_error(request, client_address)
