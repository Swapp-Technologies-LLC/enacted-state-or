"""
tests/test_timeline_and_image_gates.py
Tests for Gate 11 (timeline hash chain and copy SHA-256) and Gate 12 (zero county images).
"""

import json
import sys
import hashlib
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from verify_corpus_integrity import (
    validate_timeline_integrity,
    validate_no_county_images,
    validate_git_blob_hashes,
)
from scripts.source_timeline import write_timeline_head


def test_real_repo_timeline_and_images_pass():
    assert validate_timeline_integrity(str(REPO_DIR)) == []
    assert validate_no_county_images(str(REPO_DIR)) == []


def test_real_repo_git_blob_hashes_pass():
    assert validate_git_blob_hashes(str(REPO_DIR)) == []


def test_gate13_catches_crlf_normalized_blob(tmp_path: Path):
    import subprocess
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "core.autocrlf", "true"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.invalid"], check=True)

    tdir = tmp_path / "sources" / "xx" / "testville" / "timeline"
    rdir = tdir / "robots"
    rdir.mkdir(parents=True)
    orig = b"User-agent: *\r\nAllow: /\r\n"
    sha = hashlib.sha256(orig).hexdigest()
    copy_file = rdir / f"20261228T000000Z_{sha[:8]}.txt"
    copy_file.write_bytes(orig)
    row = {
        "checked_at": "2026-12-28T00:00:00Z",
        "item": "robots",
        "sha256": sha,
        "copy_in_force": f"sources/xx/testville/timeline/robots/{copy_file.name}",
        "prev_row_sha256": None,
    }
    (tdir / "timeline.jsonl").write_bytes((json.dumps(row) + "\n").encode("utf-8"))
    write_timeline_head(tdir / "timeline.jsonl")
    (tdir / "TIMELINE.md").write_text("# Timeline\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "fixture"], check=True)

    # Working tree still has CRLF so Gate 11 passes, while git blob was normalized to LF -> Gate 13 MUST catch it!
    assert validate_timeline_integrity(str(tmp_path)) == []
    errs = validate_git_blob_hashes(str(tmp_path))
    assert any("git blob sha256 mismatch" in e for e in errs)
    assert any("missing '-text'" in e for e in errs)


def test_gate11_catches_tampered_copy(tmp_path: Path):
    tdir = tmp_path / "sources" / "xx" / "testville" / "timeline"
    rdir = tdir / "robots"
    rdir.mkdir(parents=True)
    orig = b"User-agent: *\nAllow: /\n"
    sha = hashlib.sha256(orig).hexdigest()
    copy_file = rdir / f"20261228T000000Z_{sha[:8]}.txt"
    copy_file.write_bytes(b"tampered bytes")
    row = {
        "checked_at": "2026-12-28T00:00:00Z",
        "item": "robots",
        "sha256": sha,
        "copy_in_force": f"sources/xx/testville/timeline/robots/{copy_file.name}",
        "prev_row_sha256": None,
    }
    (tdir / "timeline.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    write_timeline_head(tdir / "timeline.jsonl")
    (tdir / "TIMELINE.md").write_text("# Timeline\n", encoding="utf-8")

    errs = validate_timeline_integrity(str(tmp_path))
    assert any("sha256 mismatch" in e for e in errs)
    assert any("filename hash prefix" in e for e in errs)


def _make_two_row_timeline(tmp_path: Path):
    tdir = tmp_path / "sources" / "xx" / "testville" / "timeline"
    rdir = tdir / "robots"
    rdir.mkdir(parents=True)
    orig = b"User-agent: *\nAllow: /\n"
    sha = hashlib.sha256(orig).hexdigest()
    copy_file = rdir / f"20261228T000000Z_{sha[:8]}.txt"
    copy_file.write_bytes(orig)
    row1 = {
        "checked_at": "2026-12-27T00:00:00Z",
        "item": "robots",
        "sha256": sha,
        "copy_in_force": f"sources/xx/testville/timeline/robots/{copy_file.name}",
        "prev_row_sha256": None,
    }
    line1 = json.dumps(row1)
    row2 = {
        "checked_at": "2026-12-28T00:00:00Z",
        "item": "robots",
        "sha256": sha,
        "copy_in_force": f"sources/xx/testville/timeline/robots/{copy_file.name}",
        "prev_row_sha256": hashlib.sha256(line1.encode("utf-8")).hexdigest(),
    }
    line2 = json.dumps(row2)
    jsonl = tdir / "timeline.jsonl"
    jsonl.write_text(line1 + "\n" + line2 + "\n", encoding="utf-8")
    write_timeline_head(jsonl)
    (tdir / "TIMELINE.md").write_text("# Timeline\n", encoding="utf-8")
    return tdir, jsonl, sha, copy_file.name


def test_gate11_head_catches_tail_edit_delete_append_and_missing(tmp_path: Path):
    tdir, jsonl, sha, copy_name = _make_two_row_timeline(tmp_path)
    assert validate_timeline_integrity(str(tmp_path)) == []
    orig_text = jsonl.read_text(encoding="utf-8")
    orig_lines = orig_text.splitlines()

    # 1. Change one digit of the newest (last) row's date
    tampered_row = json.loads(orig_lines[-1])
    tampered_row["checked_at"] = "2026-12-29T00:00:00Z"
    jsonl.write_text(orig_lines[0] + "\n" + json.dumps(tampered_row) + "\n", encoding="utf-8")
    errs_edit = validate_timeline_integrity(str(tmp_path))
    assert any("last_row_sha256 mismatch" in e for e in errs_edit)

    # 2. Remove the last row
    jsonl.write_text(orig_lines[0] + "\n", encoding="utf-8")
    errs_rm = validate_timeline_integrity(str(tmp_path))
    assert any("row_count mismatch" in e for e in errs_rm)
    assert any("last_row_sha256 mismatch" in e for e in errs_rm)

    # 3. Add a valid hash-chained row by hand without updating timeline.head.json
    extra_row = {
        "checked_at": "2026-12-29T00:00:00Z",
        "item": "robots",
        "sha256": sha,
        "copy_in_force": f"sources/xx/testville/timeline/robots/{copy_name}",
        "prev_row_sha256": hashlib.sha256(orig_lines[-1].encode("utf-8")).hexdigest(),
    }
    jsonl.write_text(orig_text + json.dumps(extra_row) + "\n", encoding="utf-8")
    errs_add = validate_timeline_integrity(str(tmp_path))
    assert any("row_count mismatch" in e for e in errs_add)
    assert any("last_row_sha256 mismatch" in e for e in errs_add)

    # 4. Missing timeline.head.json
    jsonl.write_text(orig_text, encoding="utf-8")
    (tdir / "timeline.head.json").unlink()
    errs_miss = validate_timeline_integrity(str(tmp_path))
    assert any("timeline.head.json missing" in e for e in errs_miss)


def test_gate12_catches_raster_image_and_disallowed_svg(tmp_path: Path):
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "seal.svg").write_text("<svg></svg>", encoding="utf-8")
    errs = validate_no_county_images(str(tmp_path))
    assert any("disallowed raster image" in e and "logo.png" in e for e in errs)
    assert any("disallowed SVG" in e and "seal.svg" in e for e in errs)
