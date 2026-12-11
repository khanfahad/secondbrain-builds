"""Polite HTTP fetching: user agent, timeouts, per-host delay, robots.txt, retries.

Never raises for HTTP/network problems: every call returns a `FetchResult` whose
`error` says what went wrong, so one broken source can't crash a run.
"""

from __future__ import annotations

import json
import time
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

RETRY_STATUSES = {500, 502, 503, 504}
BLOCKED_STATUSES = {401, 403, 429, 451}


@dataclass(slots=True)
class FetchResult:
    url: str
    status: int | None
    text: str = ""
    error: str = ""
    final_url: str = ""

    @property
    def ok(self) -> bool:
        return self.error == "" and self.status is not None and 200 <= self.status < 300

    def json(self) -> Any:
        return json.loads(self.text)


def classify_status(status: int) -> str:
    if status in (403, 401, 451):
        return f"blocked (HTTP {status})"
    if status == 429:
        return "rate-limited (HTTP 429)"
    if status == 404:
        return "not found (HTTP 404): page moved?"
    if status >= 500:
        return f"server error (HTTP {status})"
    return f"HTTP {status}"


class PoliteFetcher:
    def __init__(
        self,
        user_agent: str,
        timeout: float = 25.0,
        min_delay: float = 3.0,
        max_retries: int = 2,
        respect_robots: bool = True,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent
        self.min_delay = min_delay
        self.max_retries = max_retries
        self.respect_robots = respect_robots
        self._sleep = sleep
        self._clock = clock
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.client = httpx.Client(
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml,application/json;"
                "q=0.9,*/*;q=0.8",
                "Accept-Language": "en",
            },
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> PoliteFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ helpers
    def _throttle(self, host: str) -> None:
        last = self._last_hit.get(host)
        if last is not None:
            wait = self.min_delay - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_hit[host] = self._clock()

    def robots_allows(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                self._throttle(parts.netloc)
                resp = self.client.get(f"{base}/robots.txt")
                if resp.status_code == 200:
                    assert rp is not None
                    rp.parse(resp.text.splitlines())
                else:
                    rp = None  # no robots.txt (or unreadable): allowed
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        parser = self._robots[base]
        return True if parser is None else parser.can_fetch(self.user_agent, url)

    # --------------------------------------------------------------------- API
    def request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        check_robots: bool = True,
    ) -> FetchResult:
        if not url.startswith(("https://", "http://")):
            return FetchResult(url, None, error="invalid URL (must start with https://)")
        if check_robots and not self.robots_allows(url):
            return FetchResult(url, None, error="disallowed by robots.txt")
        host = urlsplit(url).netloc
        attempt = 0
        while True:
            attempt += 1
            self._throttle(host)
            try:
                resp = self.client.request(method, url, json=json_body)
            except httpx.TimeoutException:
                err = "timeout"
            except httpx.HTTPError as exc:
                err = f"network error: {type(exc).__name__}"
            else:
                if 200 <= resp.status_code < 300:
                    return FetchResult(url, resp.status_code, resp.text, final_url=str(resp.url))
                if resp.status_code in RETRY_STATUSES and attempt <= self.max_retries:
                    self._sleep(min(30.0, 2.0**attempt))
                    continue
                return FetchResult(
                    url,
                    resp.status_code,
                    error=classify_status(resp.status_code),
                    final_url=str(resp.url),
                )
            if attempt <= self.max_retries:
                self._sleep(min(30.0, 2.0**attempt))
                continue
            return FetchResult(url, None, error=err)

    def get(self, url: str, *, check_robots: bool = True) -> FetchResult:
        return self.request("GET", url, check_robots=check_robots)

    def post_json(self, url: str, body: dict[str, Any]) -> FetchResult:
        # APIs (grants.gov) are meant for programmatic access; robots.txt targets crawlers.
        return self.request("POST", url, json_body=body, check_robots=False)
