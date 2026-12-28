"""
tests/test_source_timeline.py
Offline tests for scripts/source_timeline.py and scripts/policy_on.py using real sanitized
Clackamas fixtures (zero network):
- first, unchanged, changed, unreachable, and refused runs
- STOP RULE: accepted_by: null on later runs exits 3; hash change exits 3; off-host redirect exits 3
- hash chain catches an edited row
- policy_on.py for a week with no change, and for a date before the first check
- ENACTED_PRIVATE_DIR unset warns and records screenshot_sha256: null
- Playwright screenshot footer strip appended below the image (zero overlap)
"""

import io
import json
import sys
import shutil
import hashlib
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from PIL import Image

REPO_DIR = Path(__file__).resolve().parent.parent
FIXTURES = REPO_DIR / "tests" / "fixtures" / "clackamas"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.crawler import EnactedCrawler, CrossHostRedirectError
from scripts.source_timeline import (
    run_source_timeline,
    _add_screenshot_footer_strip,
    STOP_EXIT_CODE,
)
from scripts.policy_on import query_policy_on, format_report, load_timeline_rows
from verify_corpus_integrity import validate_timeline_integrity


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200, url: str = "", ct: str = "text/html; charset=utf-8"):
        self._body = body
        self._status = status
        self._url = url
        self.headers = {"Content-Type": ct}

    def getcode(self):
        return self._status

    def geturl(self):
        return self._url

    def read(self):
        return self._body


def _setup_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "sources" / "or" / "clackamas").mkdir(parents=True)
    shutil.copy(
        REPO_DIR / "sources" / "or" / "clackamas" / "source.yaml",
        repo / "sources" / "or" / "clackamas" / "source.yaml",
    )
    return repo


def _robots_bytes() -> bytes:
    return (FIXTURES / "robots.txt").read_bytes()


def _policy_bytes() -> bytes:
    return (FIXTURES / "liability.html").read_bytes()


def _make_crawler(robots_body, policy_body, robots_url="https://www.clackamas.us/robots.txt", policy_url="https://www.clackamas.us/liability.html"):
    opener = MagicMock()
    responses = []
    if isinstance(robots_body, Exception):
        responses.append(robots_body)
    else:
        responses.append(_FakeResp(robots_body, 200, robots_url, "text/plain"))
    if policy_body is not None:
        if isinstance(policy_body, Exception):
            responses.append(policy_body)
        else:
            responses.append(_FakeResp(policy_body, 200, policy_url, "text/html; charset=utf-8"))
    opener.open.side_effect = responses
    return EnactedCrawler(min_interval=0.0, obey_robots=True, opener=opener, allowed_hosts={"www.clackamas.us"})


def test_first_run_creates_copies_and_exits_3_without_private_dir(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    c1 = _make_crawler(_robots_bytes(), _policy_bytes())
    res = run_source_timeline(
        "or/clackamas", repo, crawler=c1, skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res["exit_code"] == STOP_EXIT_CODE
    assert "approved_terms.yaml missing" in res["stop_reason"]
    assert res["rows"][0]["result"] == "first"
    assert res["rows"][1]["result"] == "first"
    assert res["rows"][1]["screenshot_sha256"] is None
    err = capsys.readouterr().err
    assert "ENACTED_PRIVATE_DIR is not set" in err
    assert "private screenshot must be taken the same day" in err
    assert validate_timeline_integrity(str(repo)) == []
    head = json.loads((repo / "sources" / "or" / "clackamas" / "timeline" / "timeline.head.json").read_text(encoding="utf-8"))
    tl_lines = (repo / "sources" / "or" / "clackamas" / "timeline" / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
    assert head["row_count"] == len(tl_lines) == 2
    assert head["last_row_sha256"] == hashlib.sha256(tl_lines[-1].encode("utf-8")).hexdigest()
    approved = yaml.safe_load((repo / "sources" / "or" / "clackamas" / "approved_terms.yaml").read_text(encoding="utf-8"))
    assert approved["accepted_by"] is None


def test_later_run_with_accepted_by_null_exits_3_and_unchanged_adds_rows_only(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    robots_dir = repo / "sources" / "or" / "clackamas" / "timeline" / "robots"
    policy_dir = repo / "sources" / "or" / "clackamas" / "timeline" / "policy"
    assert len(list(robots_dir.glob("*.txt"))) == 1
    assert len(list(policy_dir.glob("*.txt"))) == 1

    # Second run with accepted_by still null -> exit 3, unchanged adds rows only (no new copies)
    res2 = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res2["exit_code"] == STOP_EXIT_CODE
    assert "accepted_by: null" in res2["stop_reason"]
    assert res2["rows"][0]["result"] == "unchanged"
    assert res2["rows"][1]["result"] == "unchanged"
    assert len(list(robots_dir.glob("*.txt"))) == 1
    assert len(list(policy_dir.glob("*.txt"))) == 1
    assert validate_timeline_integrity(str(repo)) == []


def test_changed_policy_writes_new_copy_and_exits_3_even_after_acceptance(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    # Human accepts terms
    at_path = repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    at = yaml.safe_load(at_path.read_text(encoding="utf-8"))
    at["accepted_by"] = "tester"
    at["accepted_at"] = "2026-12-20T12:05:00Z"
    at_path.write_text(yaml.safe_dump(at, sort_keys=False), encoding="utf-8")

    # Accepted unchanged run -> exit 0
    res_ok = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res_ok["exit_code"] == 0
    assert res_ok["rows"][0]["result"] == "unchanged"
    assert res_ok["rows"][1]["result"] == "unchanged"

    # Changed policy -> new copy created and exits 3
    changed_policy = _policy_bytes().replace(b"Website Policy", b"Website Policy Updated")
    res_chg = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), changed_policy), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res_chg["exit_code"] == STOP_EXIT_CODE
    assert res_chg["rows"][1]["result"] == "changed"
    policy_dir = repo / "sources" / "or" / "clackamas" / "timeline" / "policy"
    assert len(list(policy_dir.glob("*.txt"))) == 2
    assert validate_timeline_integrity(str(repo)) == []


def test_unreachable_and_refused_timeline_runs_exit_3(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)

    # Unreachable robots.txt (network error)
    c_unreach = _make_crawler(urllib.error.URLError("down"), None)
    r_u = run_source_timeline(
        "or/clackamas", repo, crawler=c_unreach, skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert r_u["exit_code"] == STOP_EXIT_CODE
    assert r_u["rows"][0]["result"] == "unreachable"

    # Refused policy page (403)
    c_ref = _make_crawler(
        _robots_bytes(),
        urllib.error.HTTPError("https://www.clackamas.us/liability.html", 403, "Forbidden", {}, io.BytesIO(b"")),
    )
    r_r = run_source_timeline(
        "or/clackamas", repo, crawler=c_ref, skip_screenshot=True,
        now_dt=datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert r_r["exit_code"] == STOP_EXIT_CODE
    assert r_r["rows"][1]["result"] == "refused"

    # Redirected off allowed host
    c_red = _make_crawler(_robots_bytes(), CrossHostRedirectError("https://other.invalid/liability.html", 302))
    r_x = run_source_timeline(
        "or/clackamas", repo, crawler=c_red, skip_screenshot=True,
        now_dt=datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert r_x["exit_code"] == STOP_EXIT_CODE
    assert r_x["rows"][1]["result"] == "refused"
    assert validate_timeline_integrity(str(repo)) == []


def test_hash_chain_catches_edited_row(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert validate_timeline_integrity(str(repo)) == []

    # Tamper with row 1 in timeline.jsonl
    jpath = repo / "sources" / "or" / "clackamas" / "timeline" / "timeline.jsonl"
    lines = jpath.read_text(encoding="utf-8").splitlines()
    row0 = json.loads(lines[0])
    row0["http_status"] = 418
    lines[0] = json.dumps(row0)
    jpath.write_text("\n".join(lines) + "\n", encoding="utf-8")

    errs = validate_timeline_integrity(str(repo))
    assert any("hash chain broken" in e for e in errs)


def test_policy_on_week_no_change_and_before_first_check(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc),
    )
    rows = load_timeline_rows(repo, "or/clackamas")

    before = query_policy_on(rows, "2026-12-19")
    assert before["before_first"] is True
    assert "before the first check" in format_report("or/clackamas", before)

    mid = query_policy_on(rows, "2026-12-23")
    assert mid["before_first"] is False
    assert mid["items"]["policy"]["last_check"] == "2026-12-20T12:00:00Z"
    assert mid["items"]["policy"]["next_check"] == "2026-12-27T12:00:00Z"
    assert mid["items"]["policy"]["copy_in_force"] == mid["items"]["policy"]["copy_in_force"]


def test_screenshot_footer_strip_is_below_image_not_over_it():
    base = Image.new("RGB", (400, 200), (20, 60, 90))
    buf = io.BytesIO()
    base.save(buf, format="PNG")
    out_bytes = _add_screenshot_footer_strip(buf.getvalue(), "Captured: 2026-12-28 05:00:00 UTC | https://example.invalid/policy")
    out_img = Image.open(io.BytesIO(out_bytes))
    assert out_img.width == 400
    assert out_img.height == 244  # 44px strip appended BELOW image
    # Top pixel inside original image remains untouched
    assert out_img.getpixel((10, 10)) == (20, 60, 90)
    # Strip area is paper background (not original image blue)
    assert out_img.getpixel((2, 220)) == (247, 244, 238)


def test_timeline_md_shows_one_row_per_check_same_day(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 4, 43, 3, tzinfo=timezone.utc),
    )
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 4, 50, 6, tzinfo=timezone.utc),
    )
    md = (repo / "sources" / "or" / "clackamas" / "timeline" / "TIMELINE.md").read_text(encoding="utf-8")
    assert "2026-12-28T04:43:03Z | robots | first" in md
    assert "2026-12-28T04:50:06Z | robots | unchanged" in md


def test_missing_required_phrase_exits_3_even_after_acceptance(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    bad_policy = _policy_bytes().replace(b"public domain", b"copyrighted")
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), bad_policy), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    at_path = repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    at = yaml.safe_load(at_path.read_text(encoding="utf-8"))
    at["accepted_by"] = "tester"
    at["accepted_at"] = "2026-12-20T12:05:00Z"
    at_path.write_text(yaml.safe_dump(at, sort_keys=False), encoding="utf-8")

    res = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), bad_policy), skip_screenshot=True,
        now_dt=datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res["exit_code"] == STOP_EXIT_CODE
    assert "missing required phrases" in res["stop_reason"]


def test_missing_screenshot_retries_on_next_run_and_records_new_row(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    # Now provide ENACTED_PRIVATE_DIR and mock capture_policy_screenshot
    priv = tmp_path / "priv"
    monkeypatch.setenv("ENACTED_PRIVATE_DIR", str(priv))
    import scripts.source_timeline as st_mod
    monkeypatch.setattr(st_mod, "capture_policy_screenshot", lambda **kwargs: b"\x89PNGfake")
    res2 = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), _policy_bytes()), skip_screenshot=False,
        now_dt=datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert res2["rows"][1]["result"] == "unchanged"
    assert res2["rows"][1]["screenshot_sha256"] == hashlib.sha256(b"\x89PNGfake").hexdigest()
    assert validate_timeline_integrity(str(repo)) == []


def test_policy_redaction_preserves_exact_hash_and_records_public_copy_sha256(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    raw_with_staff = _policy_bytes().replace(
        b"Contact [staff contact left out].",
        b"Contact Jane Example at jexample@example.invalid or 555-010-0100.",
    )
    res = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(_robots_bytes(), raw_with_staff), skip_screenshot=True,
        now_dt=datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc),
    )
    p_row = res["rows"][1]
    assert p_row["sha256"] != p_row["public_copy_sha256"]
    pub_txt = (repo / p_row["copy_in_force"]).read_text(encoding="utf-8")
    assert "Jane Example" not in pub_txt
    assert "jexample@example.invalid" not in pub_txt
    assert "[staff contact left out]" in pub_txt
    assert validate_timeline_integrity(str(repo)) == []


def test_committed_approved_terms_hash_passes_and_other_hash_exits_3(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    real_terms_path = REPO_DIR / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    terms = yaml.safe_load(real_terms_path.read_text(encoding="utf-8"))
    assert terms["policy_sha256"].startswith("84f6352081b9")
    assert terms["accepted_by"] == "Founder, Swapp Technologies LLC"
    assert terms["accepted_at"] == "2026-12-28T08:58:40Z"

    # Copy into temp repo and confirm matching hashes pass (exit 0)
    repo = _setup_repo(tmp_path)
    robots_b = _robots_bytes()
    policy_b = _policy_bytes()
    res1 = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(robots_b, policy_b), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 8, 58, 40, tzinfo=timezone.utc),
    )
    assert res1["exit_code"] == 3
    at_path = repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    at = yaml.safe_load(at_path.read_text(encoding="utf-8"))
    at["accepted_by"] = terms["accepted_by"]
    at["accepted_at"] = terms["accepted_at"]
    at_path.write_text(yaml.safe_dump(at, sort_keys=False), encoding="utf-8")

    # Accepted hash passes
    res_ok = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(robots_b, policy_b), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 9, 0, 0, tzinfo=timezone.utc),
    )
    assert res_ok["exit_code"] == 0

    # Any other policy hash exits 3
    changed_policy = policy_b.replace(b"Website Policy", b"Website Policy Updated")
    assert changed_policy != policy_b
    res_bad = run_source_timeline(
        "or/clackamas", repo, crawler=_make_crawler(robots_b, changed_policy), skip_screenshot=True,
        now_dt=datetime(2026, 12, 28, 9, 5, 0, tzinfo=timezone.utc),
    )
    assert res_bad["exit_code"] == 3
    assert "changed" in (res_bad["stop_reason"] or "").lower()

    # Also check the real committed approved_terms.yaml against the saved capture (offline, temp copy)
    cap_dir = REPO_DIR.parent / "capture"
    if cap_dir.is_dir():
        import shutil
        from scripts.source_timeline import CaptureStore
        cap_repo = tmp_path / "real_terms_cap"
        shutil.copytree(REPO_DIR / "sources", cap_repo / "sources")
        store = CaptureStore(from_capture_dir=cap_dir)
        res_cap_ok = run_source_timeline(
            "or/clackamas", cap_repo, crawler=_make_crawler(b"", b""),
            capture_store=store, offline_replay=True, skip_screenshot=True,
        )
        assert res_cap_ok["exit_code"] == 0

        # Mutate policy_sha256 in temp copy -> must exit 3
        bad_at_path = cap_repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
        bad_at = yaml.safe_load(bad_at_path.read_text(encoding="utf-8"))
        bad_at["policy_sha256"] = "0" * 64
        bad_at_path.write_text(yaml.safe_dump(bad_at, sort_keys=False), encoding="utf-8")
        res_cap_bad = run_source_timeline(
            "or/clackamas", cap_repo, crawler=_make_crawler(b"", b""),
            capture_store=store, offline_replay=True, skip_screenshot=True,
        )
        assert res_cap_bad["exit_code"] == 3
