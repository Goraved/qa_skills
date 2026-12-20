"""Polite HTTP: one process-wide per-host rate limit, bounded retries, stop on repeated 429."""

import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import certifi  # python builds without system CA certs (uv, some CI images) still verify TLS

# Generic on purpose: no personal contact or project name is sent to third-party sites.
USER_AGENT = "qa-skills-collector/0.1 (personal non-commercial research; RSS only)"
TIMEOUT = 30
RETRIES = 2
_TLS = ssl.create_default_context(cafile=certifi.where())


class RateLimited(Exception):
    """Source answered 429 twice: stop talking to it for this run."""


class Fetcher:
    def __init__(self, min_interval=3.0, sleep=time.sleep, clock=time.monotonic):
        self.min_interval = min_interval
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}

    def _wait(self, host):
        gap = self.min_interval - (self._clock() - self._last.get(host, -1e9))
        if gap > 0:
            self._sleep(gap)
        self._last[host] = self._clock()

    def get(self, url):
        """Return (http_status, body). Raises RateLimited on repeated 429, OSError after retries."""
        status, body, _ = self.request(url)
        return status, body

    def request(self, url, data=None, headers=None):
        """GET, or POST when `data` is bytes. Returns (http_status, body, response_headers)."""
        host = urlsplit(url).netloc
        limited = 0
        for attempt in range(RETRIES + 1):
            self._wait(host)
            req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT, context=_TLS) as resp:
                    if resp.geturl() != url:
                        resp.headers["X-Redirected-To"] = resp.geturl()
                    return resp.status, resp.read().decode("utf-8", errors="replace"), resp.headers
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    limited += 1
                    if limited >= 2:
                        raise RateLimited(url) from exc
                    self._sleep(float(exc.headers.get("Retry-After", 30)))
                elif exc.code < 500 or attempt == RETRIES:
                    return exc.code, "", exc.headers
            except OSError:
                if attempt == RETRIES:
                    raise
            self._sleep(2 ** (attempt + 1))
        raise OSError(f"unreachable: {url}")
