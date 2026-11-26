"""Small HTTP client helpers on the standard library: retries, backoff, https only."""

import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _request(url: str, user_agent: str) -> urllib.request.Request:
    if not url.startswith("https://"):
        raise ValueError(f"Only https URLs are allowed, got: {url}")
    return urllib.request.Request(url, headers={"User-Agent": user_agent})  # noqa: S310


def http_get(
    url: str,
    *,
    user_agent: str,
    timeout_s: float = 30.0,
    retries: int = 5,
    backoff_s: float = 2.0,
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes | None:
    """GET a URL. Returns None on 404. Retries rate limits and server errors with backoff."""
    request = _request(url, user_agent)
    for attempt in range(retries + 1):
        try:
            with opener(request, timeout=timeout_s) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code not in RETRY_STATUS or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries:
                raise
        sleep(backoff_s * 2**attempt)
    raise AssertionError("unreachable")


def download_file(url: str, dest: Path, *, user_agent: str, timeout_s: float = 60.0) -> bool:
    """Stream a URL to a file. Returns False when the file is already there."""
    if dest.exists():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    with (
        urllib.request.urlopen(_request(url, user_agent), timeout=timeout_s) as response,  # noqa: S310
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out)
    partial.replace(dest)
    return True
