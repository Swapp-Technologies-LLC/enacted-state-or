#!/usr/bin/env python3
"""
crawler.py
Canonical Enacted Crawler with Robots.txt Compliance, TLS Verification & Host Rate Limiting.
Swapp Technologies LLC

Rules:
1. User-Agent: EnactedBot/1.0 (+https://enacted.app/bot/)
2. Every fetch honours robots.txt: a disallowed path is skipped and reported, never fetched.
   If robots.txt is unreachable (network error, timeout, TLS error, or 5xx), nothing on that
   host is read (fail closed). Same-host redirects are also re-checked against robots.txt
   and spaced by min_interval seconds.
3. TLS certificates are verified on every request (ssl.create_default_context()).
4. One request at a time per host, with at least 5 s between requests, including robots.txt.
5. When allowed_hosts is configured, redirects off allowed hosts are blocked before connecting.
"""

import os
import sys
import time
import ssl
import logging
import urllib.request
import urllib.parse
import urllib.error
from urllib.robotparser import RobotFileParser
from typing import Tuple, Dict, Optional, List, Any, Set, Callable

logger = logging.getLogger("enacted.crawler")

ENACTED_USER_AGENT = "EnactedBot/1.0 (+https://enacted.app/bot/)"


class RobotsDisallowedError(Exception):
    """Raised when an attempt is made to fetch a URL prohibited by robots.txt."""
    pass


class RateLimitedError(Exception):
    """Raised when robots.txt returns HTTP 401/403/429 with X-RateLimit-Remaining: 0."""
    pass


class CrossHostRedirectError(Exception):
    """Raised before following a redirect to a host outside allowed_hosts."""
    def __init__(self, target_url: str, status_code: int = 302):
        self.target_url = target_url
        self.status_code = status_code
        super().__init__(f"redirected to disallowed host: {target_url}")


class RequestCapExceededError(Exception):
    """Raised before opening a connection once max_requests live requests have been made."""
    def __init__(self, cap: int, url: str):
        self.cap = cap
        self.url = url
        super().__init__(f"request cap reached ({cap}) before fetching {url}")


class _AllowedHostsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """
    Blocks redirects to hosts outside allowed_hosts before opening any connection.
    When a crawler instance is attached, same-host redirects are re-checked against
    robots.txt and spaced by min_interval seconds before following.
    """
    def __init__(self, allowed_hosts: Optional[Set[str]] = None, crawler: Optional["EnactedCrawler"] = None):
        super().__init__()
        self.allowed_hosts = {h.lower() for h in allowed_hosts} if allowed_hosts else None
        self.crawler = crawler

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        target_host = urllib.parse.urlparse(resolved).netloc.lower()
        orig_host = urllib.parse.urlparse(req.full_url).netloc.lower()
        if self.allowed_hosts is not None and target_host not in self.allowed_hosts:
            raise CrossHostRedirectError(resolved, status_code=code)
        if self.crawler is not None and target_host == orig_host:
            if self.crawler.obey_robots and not resolved.lower().endswith("/robots.txt"):
                parser = self.crawler.robot_parsers.get(target_host)
                if parser is not None and not parser.can_fetch(self.crawler.user_agent, resolved):
                    entry = {
                        "url": resolved,
                        "host": target_host,
                        "user_agent": self.crawler.user_agent,
                        "reason": "disallowed_by_robots_txt_after_redirect",
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    self.crawler.disallowed_log.append(entry)
                    raise RobotsDisallowedError(f"redirect target disallowed by robots.txt: {resolved}")
            self.crawler._consume_request_budget(resolved)
            self.crawler.wait_if_needed(target_host)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _build_ssl_context() -> ssl.SSLContext:
    """Returns a default SSLContext with hostname checking and certificate verification enabled."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class EnactedCrawler:
    """
    Deterministic crawler respecting robots.txt, TLS certificate checks, and host rate limits.
    """
    DEFAULT_USER_AGENT = ENACTED_USER_AGENT
    DEFAULT_MIN_INTERVAL = 5.0  # seconds

    def __init__(
        self,
        user_agent: Optional[str] = None,
        min_interval: float = 5.0,
        obey_robots: bool = True,
        opener: Optional[urllib.request.OpenerDirector] = None,
        allowed_hosts: Optional[Set[str]] = None,
        max_requests: Optional[int] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ):
        self.user_agent = user_agent or os.environ.get("ENACTED_USER_AGENT", self.DEFAULT_USER_AGENT)
        self.min_interval = min_interval
        self.obey_robots = obey_robots
        self.opener = opener
        self.allowed_hosts: Optional[Set[str]] = (
            {h.lower() for h in allowed_hosts} if allowed_hosts is not None else None
        )
        self.max_requests = max_requests
        self._clock = clock
        self._sleep_fn = sleep_fn
        self.live_requests_made = 0
        self.last_request_time: Dict[str, float] = {}
        self.last_request_end_time: Dict[str, float] = {}
        self.robot_parsers: Dict[str, RobotFileParser] = {}
        self.robots_fetch_meta: Dict[str, Dict[str, Any]] = {}
        self.disallowed_log: List[Dict[str, str]] = []
        self.request_log: List[Dict[str, Any]] = []
        self.rate_limited_hosts: Dict[str, Dict[str, Any]] = {}

    def _now(self) -> float:
        return (self._clock or time.monotonic)()

    def _sleep(self, seconds: float) -> None:
        (self._sleep_fn or time.sleep)(seconds)

    def _consume_request_budget(self, url: str) -> None:
        if self.max_requests is not None and self.live_requests_made >= self.max_requests:
            raise RequestCapExceededError(self.max_requests, url)
        self.live_requests_made += 1

    def _open_request(self, req: urllib.request.Request, timeout: int):
        """Opens a request with TLS verification enabled, allowed_hosts guard, and same-host redirect robots/rate checks."""
        if self.opener is not None:
            return self.opener.open(req, timeout=timeout)
        ctx = _build_ssl_context()
        handlers = [
            urllib.request.HTTPSHandler(context=ctx),
            _AllowedHostsRedirectHandler(self.allowed_hosts, crawler=self),
        ]
        opener = urllib.request.build_opener(*handlers)
        return opener.open(req, timeout=timeout)

    def _is_host_allowed(self, url: str) -> bool:
        if self.allowed_hosts is None:
            return True
        host = urllib.parse.urlparse(url).netloc.lower()
        return host in self.allowed_hosts

    def register_robots_txt(self, host: str, content: str):
        """Allows injecting robots.txt content for testing fixtures."""
        host_key = host.lower()
        parser = RobotFileParser()
        parser.parse(content.splitlines())
        self.robot_parsers[host_key] = parser

    def wait_if_needed(self, host: str) -> Optional[float]:
        """
        Enforces at least min_interval seconds between consecutive requests to the same host.
        Returns the measured spacing in seconds since the previous request completion (or None on first request).
        """
        host_key = host.lower()
        if self.min_interval <= 0:
            now = self._now()
            prev = self.last_request_time.get(host_key)
            self.last_request_time[host_key] = now
            return round(now - prev, 3) if prev is not None else None

        last = self.last_request_time.get(host_key)
        spacing_s: Optional[float] = None
        if last is not None:
            for _ in range(5):
                elapsed = self._now() - last
                remaining = self.min_interval - elapsed
                if remaining <= 0:
                    break
                t0 = self._now()
                self._sleep(remaining)
                # Guard against mocked time.sleep where monotonic clock does not advance
                if self._now() - t0 < 0.0005 and remaining > 0.05:
                    break
            spacing_s = round(self._now() - last, 3)

        self.last_request_time[host_key] = self._now()
        return spacing_s

    def _extract_rate_limit_reset(self, headers) -> Optional[str]:
        if headers is None:
            return None
        rem = None
        reset = None
        for hk, hv in headers.items():
            hkl = hk.lower()
            if hkl == "x-ratelimit-remaining":
                rem = str(hv).strip()
            elif hkl == "x-ratelimit-reset":
                reset = str(hv).strip()
        if rem == "0":
            return reset or "unknown"
        return None

    def fetch_robots_txt(
        self,
        url: str,
        timeout: int = 15,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, str, bytes, str]:
        """
        Fetches robots.txt for the URL's host ONCE, caches the parsed RobotFileParser,
        counts the request toward min_interval spacing, fails closed on network error or 5xx,
        and verifies TLS certificates.
        Returns (status_code, final_url, raw_bytes, error_message).
        """
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"

        if not host:
            return 0, robots_url, b"", "missing_host"

        if not self._is_host_allowed(robots_url):
            self.request_log.append({
                "url": robots_url,
                "final_url": robots_url,
                "host": host,
                "status_code": 0,
                "allowed": False,
                "host_spacing_s": None,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": "host_not_allowed",
            })
            return 0, robots_url, b"", f"host not allowed: {host}"

        parser = RobotFileParser()
        parser.set_url(robots_url)

        self._consume_request_budget(robots_url)
        spacing_s = self.wait_if_needed(host)

        req_headers: Dict[str, str] = {}
        if headers:
            req_headers.update(headers)
        req_headers["User-Agent"] = self.user_agent

        r_status = 0
        final_url = robots_url
        raw_bytes = b""
        err_msg = ""
        r_headers = None
        content_type = ""

        try:
            req = urllib.request.Request(robots_url, headers=req_headers)
            resp = self._open_request(req, timeout=timeout)
            r_status = resp.getcode()
            final_url = getattr(resp, "geturl", lambda: robots_url)() or robots_url
            r_headers = getattr(resp, "headers", None)
            if r_headers is not None:
                content_type = r_headers.get("Content-Type", "")
            raw_bytes = resp.read()
            if r_status == 200:
                parser.parse(raw_bytes.decode("utf-8", errors="replace").splitlines())
            elif r_status in (401, 403, 429) or r_status >= 500:
                parser.disallow_all = True
                err_msg = f"HTTP {r_status}"
            elif r_status in (404, 410):
                parser.allow_all = True
            else:
                parser.disallow_all = True
                err_msg = f"unexpected HTTP {r_status}"
        except RobotsDisallowedError as rde:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": final_url,
                "host": host,
                "status_code": 403,
                "allowed": False,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": "disallowed_by_robots_txt_after_redirect",
            })
            return False, 403, final_url, b"", "", str(rde)
        except CrossHostRedirectError as cre:
            r_status = cre.status_code
            final_url = cre.target_url
            parser.disallow_all = True
            err_msg = str(cre)
        except urllib.error.HTTPError as he:
            r_status = he.code
            final_url = getattr(he, "geturl", lambda: robots_url)() or robots_url
            r_headers = getattr(he, "headers", None)
            err_msg = f"HTTPError {he.code}: {he.reason}"
            if he.code in (401, 403, 429) or he.code >= 500:
                parser.disallow_all = True
            elif he.code in (404, 410):
                parser.allow_all = True
            else:
                parser.disallow_all = True
        except Exception as exc:
            # Fix 1: robots.txt unreachable (network error, timeout, TLS error) -> fail closed
            r_status = 0
            parser.disallow_all = True
            err_msg = f"robots_unreachable: {exc}"

        # Mark completion time so the next request waits at least min_interval from completion too
        now_mono = self._now()
        self.last_request_time[host] = now_mono
        self.last_request_end_time[host] = now_mono

        log_entry: Dict[str, Any] = {
            "url": robots_url,
            "final_url": final_url,
            "host": host,
            "status_code": r_status,
            "allowed": True,
            "content_type": content_type,
            "host_spacing_s": spacing_s,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if err_msg:
            log_entry["error"] = err_msg

        if r_status in (401, 403, 429):
            reset_val = self._extract_rate_limit_reset(r_headers)
            if reset_val is not None:
                log_entry["reason"] = "rate_limited"
                self.request_log.append(log_entry)
                self.rate_limited_hosts[host] = {
                    "host": host,
                    "status_code": r_status,
                    "reset": reset_val,
                    "url": robots_url,
                    "reason": "rate_limited",
                    "timestamp": log_entry["timestamp"],
                }
                parser.disallow_all = True
                self.robot_parsers[host] = parser
                raise RateLimitedError(f"rate limited by {host}; retry after {reset_val}")

        self.request_log.append(log_entry)
        self.robot_parsers[host] = parser
        self.robots_fetch_meta[host] = {
            "url": robots_url,
            "final_url": final_url,
            "status_code": r_status,
            "raw_bytes": raw_bytes,
            "error": err_msg,
            "content_type": content_type,
        }
        return r_status, final_url, raw_bytes, err_msg

    def get_robots_parser(self, url: str, headers: Optional[Dict[str, str]] = None) -> Optional[RobotFileParser]:
        """Retrieves or fetches the RobotFileParser for a given URL's host."""
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()
        if not host:
            return None

        if host in self.robot_parsers:
            return self.robot_parsers[host]

        if not self.obey_robots:
            return None

        self.fetch_robots_txt(url, headers=headers)
        return self.robot_parsers.get(host)

    def can_fetch(self, url: str, headers: Optional[Dict[str, str]] = None) -> bool:
        """
        Evaluates whether the URL is permitted under robots.txt.
        If disallowed, records the incident in disallowed_log and returns False.
        If rate-limited (401/403/429 with X-RateLimit-Remaining: 0), raises RateLimitedError.
        """
        if not self._is_host_allowed(url):
            host = urllib.parse.urlparse(url).netloc.lower()
            entry = {
                "url": url,
                "host": host,
                "user_agent": self.user_agent,
                "reason": "host_not_allowed",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self.disallowed_log.append(entry)
            print(f"[Crawler] Host not allowed: {url}", file=sys.stderr)
            return False

        if not self.obey_robots:
            return True

        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()
        if host in self.rate_limited_hosts:
            reset_val = self.rate_limited_hosts[host]["reset"]
            raise RateLimitedError(f"rate limited by {host}; retry after {reset_val}")
        parser = self.get_robots_parser(url, headers=headers)

        if parser is None:
            return False

        allowed = parser.can_fetch(self.user_agent, url)
        if not allowed:
            entry = {
                "url": url,
                "host": host,
                "user_agent": self.user_agent,
                "reason": "disallowed_by_robots_txt",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self.disallowed_log.append(entry)
            print(f"[Crawler] Disallowed by robots.txt: {url}", file=sys.stderr)
            return False

        return True

    def fetch_detailed(
        self,
        url: str,
        timeout: int = 15,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, int, str, bytes, str, str]:
        """
        Fetches the URL respecting allowed_hosts, robots.txt, TLS verification, and host rate limits.
        Returns (is_allowed, status_code, final_url, content_bytes, content_type, error_message).
        """
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()

        if not self._is_host_allowed(url):
            self.request_log.append({
                "url": url,
                "final_url": url,
                "host": host,
                "status_code": 0,
                "allowed": False,
                "host_spacing_s": None,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": "host_not_allowed",
            })
            return False, 0, url, b"", "", f"host not allowed: {host}"

        if not self.can_fetch(url, headers=headers):
            meta = self.robots_fetch_meta.get(host, {})
            reason = "robots_unreachable" if meta.get("error", "").startswith("robots_unreachable") or (meta.get("status_code", 0) >= 500) else "disallowed_by_robots_txt"
            self.request_log.append({
                "url": url,
                "final_url": url,
                "host": host,
                "status_code": 403 if reason == "disallowed_by_robots_txt" else 0,
                "allowed": False,
                "host_spacing_s": None,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": reason,
            })
            return False, (403 if reason == "disallowed_by_robots_txt" else 0), url, b"", "", reason

        self._consume_request_budget(url)
        spacing_s = self.wait_if_needed(host)

        req_headers: Dict[str, str] = {}
        if headers:
            req_headers.update(headers)
        req_headers["User-Agent"] = self.user_agent

        req = urllib.request.Request(url, headers=req_headers)
        final_url = url
        content_type = ""

        try:
            resp = self._open_request(req, timeout=timeout)
            status_code = resp.getcode()
            final_url = getattr(resp, "geturl", lambda: url)() or url
            r_headers = getattr(resp, "headers", None)
            if r_headers is not None:
                content_type = r_headers.get("Content-Type", "")
            body = resp.read()
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": final_url,
                "host": host,
                "status_code": status_code,
                "allowed": True,
                "content_type": content_type,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            return True, status_code, final_url, body, content_type, ""
        except RobotsDisallowedError as rde:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": final_url,
                "host": host,
                "status_code": 403,
                "allowed": False,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": "disallowed_by_robots_txt_after_redirect",
            })
            return False, 403, final_url, b"", "", str(rde)
        except CrossHostRedirectError as cre:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": cre.target_url,
                "host": host,
                "status_code": cre.status_code,
                "allowed": False,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": "cross_host_redirect",
            })
            return False, cre.status_code, cre.target_url, b"", "", str(cre)
        except urllib.error.HTTPError as he:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            final_url = getattr(he, "geturl", lambda: url)() or url
            self.request_log.append({
                "url": url,
                "final_url": final_url,
                "host": host,
                "status_code": he.code,
                "allowed": True,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            return True, he.code, final_url, b"", "", f"HTTPError {he.code}: {he.reason}"
        except urllib.error.URLError as ue:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": url,
                "host": host,
                "status_code": 0,
                "allowed": True,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            return True, 0, url, b"", "", f"URLError: {ue.reason}"
        except Exception as exc:
            now_mono = self._now()
            self.last_request_time[host] = now_mono
            self.last_request_end_time[host] = now_mono
            self.request_log.append({
                "url": url,
                "final_url": url,
                "host": host,
                "status_code": 0,
                "allowed": True,
                "host_spacing_s": spacing_s,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            return True, 0, url, b"", "", f"Fetch error: {exc}"

    def fetch(
        self,
        url: str,
        timeout: int = 15,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, int, bytes, str]:
        """
        Backward-compatible wrapper returning (is_allowed, status_code, content_bytes, error_message).
        """
        allowed, status_code, _final_url, body, _ct, err = self.fetch_detailed(
            url, timeout=timeout, headers=headers
        )
        return allowed, status_code, body, err
