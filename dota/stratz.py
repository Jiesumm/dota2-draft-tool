"""STRATZ API: item results from ranked public games.

It needs the user's own free token, kept in stratz_token.txt next to app.py. The token is
sent to api.stratz.com only. It is a secret: never print, log, cache or return it.

    python -m dota.stratz     checks the token
"""

from __future__ import annotations

import re
import time

from . import net

URL = "https://api.stratz.com/graphql"
AGENT = "STRATZ_API"  # required by STRATZ
TOKEN_FILE = net.ROOT / "stratz_token.txt"
REJECTED = "STRATZ did not accept the token. Copy it again from stratz.com/api."
RETRY_AFTER = (2, 5)  # seconds; STRATZ now and then refuses a good token for a moment


class TokenError(Exception):
    """There is no usable token. The message is a plain sentence for the user."""


def _token() -> str:
    try:
        text = TOKEN_FILE.read_text("utf-8-sig")
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeDecodeError):
        raise TokenError(f"{TOKEN_FILE.name} could not be read. Save it as plain text.") from None
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if not lines:
        raise TokenError(f"There is no STRATZ token in {TOKEN_FILE.name} yet.")
    token = lines[0].strip("\"'").removeprefix("Bearer ").strip()
    if len(lines) > 1 or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,}", token):
        raise TokenError(f"{TOKEN_FILE.name} does not hold a valid token. "
                         "Paste only the token, on one line.")
    return token


def problem() -> str | None:
    """Why no request can be made, or None when there is a token to try."""
    try:
        _token()
    except TokenError as exc:
        return str(exc)
    return None


def _check(answer) -> None:
    """GraphQL reports errors with status 200."""
    if not isinstance(answer, dict):
        raise ValueError("unexpected answer")
    if errors := answer.get("errors"):
        raise ValueError("; ".join(str(error.get("message")) for error in errors)[:300])
    if not isinstance(answer.get("data"), dict):
        raise ValueError("no data")


def query(text: str, variables: dict | None = None, ttl: float = net.DAY) -> net.Fetched:
    """Run one GraphQL query; data holds the part below "data".

    Raises TokenError without a working token and FetchError when STRATZ fails.
    """
    token = _token()
    for pause in (*RETRY_AFTER, None):
        try:
            fetched = net.fetch_json(URL, ttl, post={"query": text, "variables": variables or {}},
                                     agent=AGENT, token=token, validate=_check)
        except net.FetchError as exc:
            if not _rejected(str(exc)):
                raise
            if pause is None:
                raise TokenError(REJECTED) from None
        else:
            if pause is None or not (fetched.stale and _rejected(fetched.error)):
                fetched.data = fetched.data["data"]
                return fetched
        time.sleep(pause)
    raise AssertionError("unreachable")


def _rejected(error: str) -> bool:
    return re.search(r"HTTP Error 40[13]\b", error) is not None


def main() -> int:
    try:
        versions = query("{ constants { gameVersions { id name } } }", ttl=0)
    except (TokenError, net.FetchError) as exc:
        print(exc)
        return 1
    if versions.stale:  # an older answer is all there is
        print(REJECTED if _rejected(versions.error)
              else f"STRATZ did not answer just now ({versions.error}).")
        return 1
    print("The STRATZ token works.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
