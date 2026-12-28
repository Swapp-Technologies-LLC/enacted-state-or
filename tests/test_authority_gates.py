"""
tests/test_authority_gates.py — Rule 11 Fixture Tests for Authority Contacts Verification (Oregon)
"""

import os
import sys
import hashlib
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from verify_corpus_integrity import validate_authority_data, validate_authority_file

FIXTURE_HTML = (
    b"<!DOCTYPE html>\n"
    b"<html>\n"
    b"<head><title>Testville Zoning</title></head>\n"
    b"<body>\n"
    b"<h1>Testville Zoning Division</h1>\n"
    b"<p>For questions regarding zoning compliance, please call the Testville Zoning Division at 555-0199 or email zoning@example.invalid.</p>\n"
    b"<p>Call 555-0199 to reach the Testville Zoning Division or email first.last@example.invalid.</p>\n"
    b"</body>\n"
    b"</html>\n"
)
FIXTURE_SHA256 = hashlib.sha256(FIXTURE_HTML).hexdigest()


@pytest.fixture
def fixture_env(tmp_path):
    cache_dir = tmp_path / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_file = cache_dir / f"{FIXTURE_SHA256}.html"
    cached_file.write_bytes(FIXTURE_HTML)
    jur_dir = tmp_path / "xx" / "testville"
    jur_dir.mkdir(parents=True, exist_ok=True)
    base_auth = {
        "zoning_office": {
            "office": "Testville Zoning Division",
            "phone": "555-0199",
            "email": "zoning@example.invalid",
            "web": "https://example.invalid/zoning",
            "source_url": "https://example.invalid/zoning",
            "source_sha256": FIXTURE_SHA256,
            "source_fetched_at": "2026-10-16T00:00:00Z",
            "quoted_sentence": "For questions regarding zoning compliance, please call the Testville Zoning Division at 555-0199 or email zoning@example.invalid.",
        }
    }
    return {"cache_dir": str(cache_dir), "jur_dir": str(jur_dir), "base_auth": base_auth, "cached_file": str(cached_file)}


def test_valid_authority_passes(fixture_env):
    assert validate_authority_data(fixture_env["base_auth"], "xx/testville", fixture_env["cache_dir"]) == []


def test_missing_file_failure(fixture_env):
    errors = validate_authority_file(os.path.join(fixture_env["jur_dir"], "authority.yaml"), fixture_env["cache_dir"])
    assert len(errors) == 1 and "file does not exist" in errors[0]


def test_sha256_mismatch_failure(fixture_env):
    with open(fixture_env["cached_file"], "wb") as f:
        f.write(b"<html>tampered content</html>")
    errors = validate_authority_data(fixture_env["base_auth"], "xx/testville", fixture_env["cache_dir"])
    assert any("sha256 mismatch" in e for e in errors)


def test_office_after_phone_in_quoted_sentence_failure(fixture_env):
    auth = dict(fixture_env["base_auth"])
    auth["zoning_office"] = dict(auth["zoning_office"])
    auth["zoning_office"]["quoted_sentence"] = "Call 555-0199 to reach the Testville Zoning Division"
    errors = validate_authority_data(auth, "xx/testville", fixture_env["cache_dir"])
    assert any("must appear before phone" in e for e in errors)


def test_email_person_local_part_failure(fixture_env):
    auth = dict(fixture_env["base_auth"])
    auth["zoning_office"] = dict(auth["zoning_office"])
    auth["zoning_office"]["email"] = "first.last@example.invalid"
    errors = validate_authority_data(auth, "xx/testville", fixture_env["cache_dir"])
    assert any("local part looks like a person name" in e for e in errors)


def test_split_quoted_office_and_quoted_sentence_passes_and_fails_when_tampered(fixture_env):
    auth = dict(fixture_env["base_auth"])
    auth["zoning_office"] = dict(auth["zoning_office"])
    auth["zoning_office"]["quoted_office"] = "Testville Zoning Division"
    auth["zoning_office"]["quoted_sentence"] = "at 555-0199 or email zoning@example.invalid."
    assert validate_authority_data(auth, "xx/testville", fixture_env["cache_dir"]) == []

    bad = dict(auth)
    bad["zoning_office"] = dict(auth["zoning_office"])
    bad["zoning_office"]["quoted_office"] = "Nonexistent Office"
    errs = validate_authority_data(bad, "xx/testville", fixture_env["cache_dir"])
    assert any("quoted_office" in e for e in errs)
