"""
tests/test_crawler_fixes.py
Unit tests verifying the three crawler fixes + cross-host redirect guard (Rule 11 synthetic URLs).
"""

import io
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_DIR = Path(__file__).resolve().parent.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.crawler import (
    EnactedCrawler,
    CrossHostRedirectError,
    _build_ssl_context,
    _AllowedHostsRedirectHandler,
)


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200, url: str = "https://example.invalid/robots.txt"):
        self._body = body
        self._status = status
        self._url = url
        self.headers = {"Content-Type": "text/plain"}

    def getcode(self):
        return self._status

    def geturl(self):
        return self._url

    def read(self):
        return self._body


def test_fix1_robots_network_error_fails_closed():
    opener = MagicMock()
    opener.open.side_effect = urllib.error.URLError("connection refused")
    crawler = EnactedCrawler(min_interval=0.0, obey_robots=True, opener=opener)

    assert crawler.can_fetch("https://example.invalid/planning/zdo") is False
    allowed, status, body, err = crawler.fetch("https://example.invalid/planning/zdo")
    assert allowed is False
    assert opener.open.call_count == 1  # only robots.txt attempted, never the page


def test_fix1_robots_5xx_fails_closed():
    opener = MagicMock()
    opener.open.side_effect = urllib.error.HTTPError(
        "https://example.invalid/robots.txt", 503, "Service Unavailable", {}, io.BytesIO(b"")
    )
    crawler = EnactedCrawler(min_interval=0.0, obey_robots=True, opener=opener)

    assert crawler.can_fetch("https://example.invalid/planning/zdo") is False
    allowed, status, body, err = crawler.fetch("https://example.invalid/planning/zdo")
    assert allowed is False
    assert opener.open.call_count == 1


def test_fix1_robots_404_still_allows():
    opener = MagicMock()
    opener.open.side_effect = [
        urllib.error.HTTPError(
            "https://example.invalid/robots.txt", 404, "Not Found", {}, io.BytesIO(b"")
        ),
        _FakeResp(b"ok", 200, "https://example.invalid/page"),
    ]
    crawler = EnactedCrawler(min_interval=0.0, obey_robots=True, opener=opener)

    allowed, status, body, err = crawler.fetch("https://example.invalid/page")
    assert allowed is True
    assert status == 200
    assert body == b"ok"


def test_fix2_tls_certificate_verification_enabled():
    ctx = _build_ssl_context()
    assert ctx.check_hostname is True
    assert ctx.verify_mode == ssl.CERT_REQUIRED

    src = (REPO_DIR / "scripts" / "crawler.py").read_text(encoding="utf-8")
    assert "CERT_NONE" not in src
    assert "check_hostname = False" not in src


class _FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start
        self.sleeps = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_fix3_robots_request_counts_toward_spacing():
    opener = MagicMock()
    opener.open.side_effect = [
        _FakeResp(b"User-agent: *\nAllow: /\n", 200, "https://example.invalid/robots.txt"),
        _FakeResp(b"<html>ok</html>", 200, "https://example.invalid/page"),
    ]
    clock = _FakeClock(start=1000.0)
    crawler = EnactedCrawler(
        min_interval=5.0,
        obey_robots=True,
        opener=opener,
        clock=clock.monotonic,
        sleep_fn=clock.sleep,
    )

    allowed, status, body, err = crawler.fetch("https://example.invalid/page")

    assert allowed is True
    assert status == 200
    assert clock.sleeps == [5.0]
    assert clock.now == 1005.0
    assert len(crawler.request_log) == 2
    assert crawler.request_log[0]["url"].endswith("/robots.txt")
    assert crawler.request_log[1]["url"].endswith("/page")


def test_cross_host_redirect_blocked_before_connecting():
    handler = _AllowedHostsRedirectHandler(allowed_hosts={"example.invalid"})
    req = urllib.request.Request("https://example.invalid/start")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "https://other.invalid/target")
        assert False, "expected CrossHostRedirectError"
    except CrossHostRedirectError as exc:
        assert exc.target_url == "https://other.invalid/target"
        assert exc.status_code == 302


def test_same_host_redirect_rechecks_robots_and_waits():
    from scripts.crawler import RobotsDisallowedError
    clock = _FakeClock(start=1000.0)
    crawler = EnactedCrawler(
        min_interval=5.0,
        obey_robots=True,
        allowed_hosts={"example.invalid"},
        clock=clock.monotonic,
        sleep_fn=clock.sleep,
    )
    crawler.register_robots_txt("example.invalid", "User-agent: *\nDisallow: /blocked/\nAllow: /\n")
    handler = _AllowedHostsRedirectHandler(allowed_hosts={"example.invalid"}, crawler=crawler)

    # Disallowed redirect target raises RobotsDisallowedError
    req = urllib.request.Request("https://example.invalid/start")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "/blocked/page")
        assert False, "expected RobotsDisallowedError"
    except RobotsDisallowedError:
        pass
    assert any(d["reason"] == "disallowed_by_robots_txt_after_redirect" for d in crawler.disallowed_log)

    # Allowed same-host redirect waits remaining min_interval deterministically via fake clock
    crawler.wait_if_needed("example.invalid")
    clock.now += 0.25
    new_req = handler.redirect_request(req, None, 302, "Found", {}, "/allowed/page")
    assert new_req is not None and new_req.full_url == "https://example.invalid/allowed/page"
    assert clock.sleeps == [4.75]
    assert clock.now == 1005.0


def test_crawler_contains_no_county_or_state_names():
    src = (REPO_DIR / "scripts" / "crawler.py").read_text(encoding="utf-8").lower()
    for term in ("clackamas", "oregon", "montgomery", "maryland", "arlington", "virginia"):
        assert term not in src, f"crawler.py must stay generic (found {term!r})"
