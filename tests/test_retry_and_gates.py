"""
tests/test_retry_and_gates.py — Adapted for Oregon (zero network, mocked crawler).
"""

import os
import sys
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from verify_corpus_integrity import fetch_corpus_url, run_verification

FIXTURE_URL = "https://example.invalid/document.html"


def test_retry_once_on_timeout_and_succeeds():
    crawler = MagicMock()
    crawler.fetch.side_effect = [
        (True, 0, b"", "Fetch error: The read operation timed out"),
        (True, 200, b"valid content", ""),
    ]
    with patch("time.sleep"):
        status, status_code, data, err = fetch_corpus_url(crawler, FIXTURE_URL, timeout=10, retries=1)
    assert status == "ok" and status_code == 200 and data == b"valid content"
    assert crawler.fetch.call_count == 2


def test_5xx_server_error_persists_returns_unreachable():
    crawler = MagicMock()
    crawler.fetch.side_effect = [
        (True, 503, b"", "Service Unavailable"),
        (True, 500, b"", "Internal Server Error"),
    ]
    with patch("time.sleep"):
        status, status_code, data, err = fetch_corpus_url(crawler, FIXTURE_URL, timeout=10, retries=1)
    assert status == "unreachable" and status_code == 500
    assert crawler.fetch.call_count == 2


def test_404_and_3xx_return_http_error_no_retry():
    for code in (301, 302, 307, 404, 410):
        crawler = MagicMock()
        crawler.fetch.side_effect = [(True, code, b"", f"HTTP {code}")]
        with patch("time.sleep") as mock_sleep:
            status, status_code, data, err = fetch_corpus_url(crawler, FIXTURE_URL, timeout=10, retries=1)
        assert status == "http_error" and status_code == code
        assert crawler.fetch.call_count == 1
        mock_sleep.assert_not_called()


def test_verify_offline_default_makes_zero_network_calls_and_lists_skipped_gates(capsys):
    with patch("verify_corpus_integrity.get_verify_crawler") as mock_get_crawler:
        rc = run_verification(repo_root=REPO_ROOT, mode="offline")
    assert rc == 0
    mock_get_crawler.assert_not_called()
    out = capsys.readouterr().out
    assert "ALL 13" not in out
    assert "Gate 3 (Primary Source HTTP 200 Liveness): not run offline" in out
    assert "Gate 4 (Cryptographic SHA-256 Source Re-Hash): not run offline" in out
    assert "GATE_SUMMARY:" in out


def test_verify_live_mode_unreachable_exits_nonzero(capsys):
    crawler = MagicMock()
    crawler.can_fetch.return_value = True
    crawler.fetch.return_value = (True, 0, b"", "connection refused")
    with patch("time.sleep"):
        rc = run_verification(repo_root=REPO_ROOT, mode="live", crawler=crawler)
    assert rc == 1
    out = capsys.readouterr().out
    assert "source unreachable at gate time" in out
    assert "VERIFICATION FAILED" in out
