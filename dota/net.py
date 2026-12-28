"""HTTP JSON fetching with a disk cache, per-host rate limiting and stale fallback.

Every module that needs remote data goes through fetch_json(). Nothing about the
user is ever sent: requests carry a generic User-Agent and no cookies.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "cache"
USER_AGENT = "dota-draft-tool/1.0"

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR

# Minimum seconds between two requests to the same host.
MIN_INTERVAL = {"api.opendota.com": 1.1, "www.dota2.com": 0.25, "api.stratz.com": 0.5}
DEFAULT_INTERVAL = 0.25


class FetchError(RuntimeError):
    """The remote source failed and there was no cached copy to fall back on."""


@dataclass
class Fetched:
    data: Any
    fetched_at: float
    stale: bool = False      # True: the source failed, this is an expired copy
    error: str | None = None  # why the refresh failed, when stale

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.fetched_at)


_locks_guard = threading.Lock()
_url_locks: dict[str, threading.Lock] = {}
_host_locks: dict[str, threading.Lock] = {}
_host_last: dict[str, float] = {}


def _named_lock(table: dict[str, threading.Lock], key: str) -> threading.Lock:
    with _locks_guard:
        return table.setdefault(key, threading.Lock())


def cache_path(url: str) -> Path:
    host = urllib.parse.urlsplit(url).netloc.replace(":", "_")
    return CACHE_DIR / host / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")


def _read_cache(url: str) -> Fetched | None:
    try:
        with open(cache_path(url), encoding="utf-8") as fh:
            entry = json.load(fh)
        return Fetched(entry["data"], float(entry["fetched_at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None  # missing or damaged: treat as a miss


def _write_cache(url: str, data: Any, fetched_at: float) -> None:
    path = cache_path(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"url": url, "fetched_at": fetched_at, "data": data}, fh)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)  # an unwritable cache must not break a lookup


def prune(host: str, max_age: float) -> None:
    """Delete cached answers of one host that nobody refreshed for max_age seconds."""
    for path in (CACHE_DIR / host).glob("*.json"):
        try:
            if time.time() - path.stat().st_mtime > max_age:
                path.unlink()
        except OSError:
            pass  # in use or already gone


def _wait_turn(host: str) -> None:
    with _named_lock(_host_locks, host):
        gap = MIN_INTERVAL.get(host, DEFAULT_INTERVAL)
        wait = _host_last.get(host, 0.0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _host_last[host] = time.monotonic()


def _download(url: str, timeout: float, retries: int, post: Any, agent: str, token: str | None) -> Any:
    host = urllib.parse.urlsplit(url).netloc
    request = urllib.request.Request(url, headers={
        "User-Agent": agent,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    })
    if post is not None:
        request.data = json.dumps(post).encode()
        request.add_header("Content-Type", "application/json")
    if token:  # unredirected: never passed on if the server redirects to another address
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    for attempt in range(retries + 1):
        _wait_turn(host)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            return json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            if not retryable or attempt == retries:
                raise
            try:
                delay = float(exc.headers.get("Retry-After") or 0)
            except ValueError:
                delay = 0.0
            time.sleep(min(max(delay, 2.0 * (attempt + 1)), 20.0))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries:
                raise
            time.sleep(1.5 * (attempt + 1))
    raise AssertionError("unreachable")


def fetch_json(url: str, ttl: float, *, timeout: float = 30, retries: int = 2,
               force: bool = False, validate=None, post: Any = None,
               agent: str = USER_AGENT, token: str | None = None) -> Fetched:
    """Return JSON from url, reusing a cached copy younger than ttl seconds.

    post is sent as a JSON body and is part of the cache key. token is sent as a bearer
    token; it is never written to the cache or put into an error message.
    When the source fails, an expired copy is returned with stale=True so the
    caller can say so. FetchError is raised only when there is no copy at all.
    validate(data) may raise ValueError to reject a response (for example an
    error body sent with status 200); a rejected response is never cached.
    """
    key = url if post is None else f"{url}#{json.dumps(post, sort_keys=True)}"
    with _named_lock(_url_locks, key):  # one download per request at a time
        cached = _read_cache(key)
        if cached and not force and cached.age < ttl:
            return cached
        try:
            data = _download(url, timeout, retries, post, agent, token)
            if validate:
                validate(data)
        except (OSError, ValueError) as exc:  # URLError and HTTPError are OSErrors
            reason = f"{type(exc).__name__}: {exc}"
            if cached:
                return Fetched(cached.data, cached.fetched_at, stale=True, error=reason)
            raise FetchError(f"{urllib.parse.urlsplit(url).netloc}: {reason}") from exc
        now = time.time()
        _write_cache(key, data, now)
        return Fetched(data, now)
