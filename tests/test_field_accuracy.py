"""
tests/test_field_accuracy.py — Adapted for Oregon legislative records.
"""

import json
import sys
import hashlib
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

from scripts.check_field_accuracy import (
    generate_date_renderings,
    generate_identifier_renderings,
    find_needle_in_pages,
    check_body_narratives,
    run_field_accuracy_check,
)


def test_zdo_identifier_and_date_renderings():
    assert "Ord. ZDO-293" in generate_identifier_renderings("ZDO-293", "ordinance_number")
    assert "09/08/2026" in generate_date_renderings("2026-09-08")
    assert "November 9, 2026" in generate_date_renderings("November 9, 2026")


def test_narrative_detection():
    findings = check_body_narratives("The ordinance was unanimously adopted by the board.")
    assert any("unanimously adopted" in f["pattern_desc"] for f in findings)


def test_sidecar_runs_on_fixture_repo(tmp_path: Path):
    jur_dir = tmp_path / "xx_testville" / "ordinances"
    jur_dir.mkdir(parents=True)
    pdf_cache = tmp_path / ".cache" / "pdf_cache"
    pdf_cache.mkdir(parents=True)
    src = b"Ord. TEST-0001 Adopted on 03/01/2026. " * 15
    sha = hashlib.sha256(src).hexdigest()
    (pdf_cache / f"{sha}.bin").write_bytes(src)
    (jur_dir / "test_0001.md").write_text(
        f"""---
record_type: legislative
title: Ord. TEST-0001
ordinance_number: TEST-0001
action_status: Adopted
history_date_as_printed: 03/01/2026
primary_source_url: https://example.invalid/test
source_sha256: {sha}
---
## Text
Sample.
""",
        encoding="utf-8",
    )
    assert run_field_accuracy_check(str(tmp_path)) == 0
    sidecar = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert sidecar["summary"]["total_records"] == 1
    assert sidecar["summary"]["failed"] == 0
    assert sidecar["records"][0]["fields"]["history_date_as_printed"]["result"] == "matched"


def test_derived_status_counted_separately_and_unmatched_fails(tmp_path: Path):
    jur_dir = tmp_path / "xx_testville" / "ordinances"
    jur_dir.mkdir(parents=True)
    pdf_cache = tmp_path / ".cache" / "pdf_cache"
    pdf_cache.mkdir(parents=True)
    src = b"Notice of Hearing for TEST-0002: Test Subject. " * 12
    sha = hashlib.sha256(src).hexdigest()
    (pdf_cache / f"{sha}.bin").write_bytes(src)
    (jur_dir / "test_0002.md").write_text(
        f"""---
record_type: legislative
title: 'TEST-0002: Test Subject'
ordinance_number: TEST-0002
action_status: Proposed
status_as_of: '2026-01-01'
primary_source_url: https://example.invalid/test2
source_sha256: {sha}
---
## Text
Sample.
""",
        encoding="utf-8",
    )
    assert run_field_accuracy_check(str(tmp_path)) == 0
    sidecar = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert sidecar["summary"]["checked"] == 3
    assert sidecar["summary"]["matched"] == 2
    assert sidecar["summary"]["derived"] == 1
    assert sidecar["summary"]["failed"] == 0
    assert sidecar["records"][0]["fields"]["action_status"]["result"] == "derived"

    # Now add a field that is neither matched nor derived -> MUST fail with exit code 1
    (jur_dir / "test_0003.md").write_text(
        f"""---
record_type: legislative
title: 'Nonexistent Title Phrase'
ordinance_number: TEST-0002
action_status: Proposed
status_as_of: '2026-01-01'
primary_source_url: https://example.invalid/test3
source_sha256: {sha}
---
## Text
Sample.
""",
        encoding="utf-8",
    )
    assert run_field_accuracy_check(str(tmp_path)) == 1
    sidecar2 = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert sidecar2["summary"]["failed"] == 1


def test_text_capture_passes_without_pdf_cache_and_missing_capture_fails(tmp_path: Path):
    jur_dir = tmp_path / "xx" / "ordinances"
    jur_dir.mkdir(parents=True)
    cap_dir = tmp_path / "sources" / "xx" / "testville" / "zdo" / "source_captures"
    cap_dir.mkdir(parents=True)
    raw = b"<html><body>TEST-0004</body></html>"
    sha = hashlib.sha256(raw).hexdigest()
    url = "https://example.invalid/test4"
    fetched_at = "2026-01-01T00:00:00Z"
    cap_file = cap_dir / f"{sha}.txt"
    cap_file.write_text(
        f"source_url: {url}\n"
        f"source_fetched_at: {fetched_at}\n"
        f"source_sha256: {sha}\n"
        "---\n"
        + ("Notice for TEST-0004: Sample Text Capture. Hearing January 10, 2026. " * 6)
        + "\n",
        encoding="utf-8",
    )
    (jur_dir / "test_0004.md").write_text(
        f"""---
record_type: legislative
jurisdiction: xx/testville
title: 'TEST-0004: Sample Text Capture'
ordinance_number: TEST-0004
action_status: Proposed
status_as_of: '2026-01-01'
hearings:
- body: Planning Commission
  date: '2026-01-10'
primary_source_url: {url}
source_sha256: {sha}
source_fetched_at: '{fetched_at}'
---
## Text
Sample.
""",
        encoding="utf-8",
    )
    assert not (tmp_path / ".cache").exists()
    assert run_field_accuracy_check(str(tmp_path)) == 0
    sc = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert sc["summary"]["failed"] == 0
    assert sc["summary"]["matched"] == 3
    assert sc["summary"]["derived"] == 1

    # Mismatched source_sha256 inside header -> MUST fail
    cap_file.write_text(
        f"source_url: {url}\n"
        f"source_fetched_at: {fetched_at}\n"
        f"source_sha256: {'0' * 64}\n"
        "---\n"
        + ("Notice for TEST-0004: Sample Text Capture. Hearing January 10, 2026. " * 6)
        + "\n",
        encoding="utf-8",
    )
    assert run_field_accuracy_check(str(tmp_path)) == 1
    sc_bad = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert "_source_capture" in sc_bad["records"][0]["fields"]

    # Missing capture (even with a section text file present) -> MUST fail (not skip)
    cap_file.unlink()
    sec_dir = tmp_path / "sources" / "xx" / "testville" / "zdo" / "sections"
    sec_dir.mkdir(parents=True)
    (sec_dir / "101.txt").write_text("TEST-0004: Sample Text Capture. 01/10/2026. " * 8, encoding="utf-8")
    (jur_dir / "test_0004.md").write_text(
        f"""---
record_type: legislative
jurisdiction: xx/testville
title: 'TEST-0004: Sample Text Capture'
ordinance_number: TEST-0004
action_status: Proposed
status_as_of: '2026-01-01'
sections:
- section: '101'
primary_source_url: {url}
source_sha256: {sha}
source_fetched_at: '{fetched_at}'
---
## Text
Sample.
""",
        encoding="utf-8",
    )
    assert run_field_accuracy_check(str(tmp_path)) == 1
    sc_miss = json.loads((tmp_path / "verification" / "field_accuracy.json").read_text(encoding="utf-8"))
    assert sc_miss["summary"]["source_not_available"] == 1
    assert sc_miss["records"][0]["fields"]["_source_capture"]["result"] == "failed"


def test_field_accuracy_fails_with_zero_records(tmp_path: Path, capsys):
    import subprocess
    assert run_field_accuracy_check(str(tmp_path)) == 1
    assert "0 legislative record files" in capsys.readouterr().err

    # Docs-only directory with no legislative records must also fail
    (tmp_path / "README.md").write_text("# Readme\n", encoding="utf-8")
    (tmp_path / "PROVENANCE.md").write_text("# Provenance\n", encoding="utf-8")
    tl_dir = tmp_path / "sources" / "xx" / "testville" / "timeline"
    tl_dir.mkdir(parents=True)
    (tl_dir / "TIMELINE.md").write_text("# Timeline\n", encoding="utf-8")
    assert run_field_accuracy_check(str(tmp_path)) == 1

    script = REPO_DIR / "scripts" / "check_field_accuracy.py"
    proc = subprocess.run([sys.executable, str(script), str(tmp_path)], capture_output=True, text=True)
    assert proc.returncode == 1
    assert "0 legislative record files" in proc.stderr
