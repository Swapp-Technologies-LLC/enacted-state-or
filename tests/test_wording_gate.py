"""
tests/test_wording_gate.py — Subprocess CLI tests for scripts/wording_gate.py.
"""

import subprocess
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
SCRIPT = REPO_DIR / "scripts" / "wording_gate.py"


def test_cli_fails_on_bad_record(tmp_path: Path):
    rec_dir = tmp_path / "xx_testville" / "ordinances"
    rec_dir.mkdir(parents=True)
    (rec_dir / "test_0001.md").write_text(
        """---
record_type: legislative
title: Ord. TEST-0001
---

The board still must act on this item.
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "Read 1 file(s)" in proc.stdout
    assert "FAIL: xx_testville/ordinances/test_0001.md" in proc.stdout
    assert "still" in proc.stdout
    assert "must" in proc.stdout


def test_cli_fails_when_no_files_found(tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "0 files" in proc.stderr


def test_cli_fails_when_only_readme_and_no_records(tmp_path: Path):
    (tmp_path / "README.md").write_text("This repository records the enacted law.\n", encoding="utf-8")
    (tmp_path / "PROVENANCE.md").write_text("Source records are listed below.\n", encoding="utf-8")
    tl_dir = tmp_path / "sources" / "xx" / "testville" / "timeline"
    tl_dir.mkdir(parents=True)
    (tl_dir / "TIMELINE.md").write_text("# Timeline\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "0 record files" in proc.stderr


def test_official_text_note_and_source_credit_only_exempt_exact_approved_sentences(tmp_path: Path):
    rec_dir = tmp_path / "xx_testville" / "ordinances"
    rec_dir.mkdir(parents=True)
    approved_credit = "Source: Clackamas County, Oregon, Zoning and Development Ordinance"
    approved_note = (
        "Every effort is made to keep this site accurate and up to date, "
        "however the current version on file at the offices of the Department "
        "of Transportation and Development is the final authority."
    )
    rec = rec_dir / "test_0001.md"

    # Exact approved sentences pass
    rec.write_text(
        f"""---
record_type: legislative
title: Ord. TEST-0001
source_credit: '{approved_credit}'
official_text_note: {approved_note}
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
        encoding="utf-8",
    )
    proc_ok = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert proc_ok.returncode == 0

    # Extra banned text on official_text_note line MUST fail
    rec.write_text(
        f"""---
record_type: legislative
title: Ord. TEST-0001
source_credit: '{approved_credit}'
official_text_note: {approved_note} You must check with us.
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
        encoding="utf-8",
    )
    proc_bad_note = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert proc_bad_note.returncode == 1
    assert "must" in proc_bad_note.stdout
    assert "you" in proc_bad_note.stdout

    # Extra banned text on source_credit line MUST fail
    rec.write_text(
        f"""---
record_type: legislative
title: Ord. TEST-0001
source_credit: 'Source: Testville County — we must note this'
official_text_note: {approved_note}
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
        encoding="utf-8",
    )
    proc_bad_credit = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert proc_bad_credit.returncode == 1
    assert "we" in proc_bad_credit.stdout
    assert "must" in proc_bad_credit.stdout


def test_cli_passes_on_clean_record(tmp_path: Path):
    rec_dir = tmp_path / "xx_testville" / "ordinances"
    rec_dir.mkdir(parents=True)
    (rec_dir / "test_0001.md").write_text(
        """---
record_type: legislative
title: Ord. TEST-0001
source_credit: 'Source: Clackamas County, Oregon, Zoning and Development Ordinance'
official_text_note: Every effort is made to keep this site accurate and up to date,
  however the current version on file at the offices of the Department of Transportation
  and Development is the final authority.
primary_source_url: https://example.invalid/test
---

## Overview (quoted from county page)

```text
Because the proposal may affect your community, we are giving notice.
```

On 2026-01-01, the county page listed this as proposed. It does not state an outcome.
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "Read 1 file(s): 0 violations." in proc.stdout


def test_frontmatter_quotes_do_not_hide_banned_words(tmp_path: Path):
    rec_dir = tmp_path / "xx_testville" / "ordinances"
    rec_dir.mkdir(parents=True)
    rec = rec_dir / "test_0001.md"
    approved_credit = "Source: Clackamas County, Oregon, Zoning and Development Ordinance"
    approved_note = (
        "Every effort is made to keep this site accurate and up to date, "
        "however the current version on file at the offices of the Department "
        "of Transportation and Development is the final authority."
    )

    # Banned words in source_credit with double quotes, single quotes, and no quotes MUST ALL FAIL
    bad_credit_forms = [
        ("double", 'source_credit: "Source: Testville County — we must note this"'),
        ("single", "source_credit: 'Source: Testville County — we must note this'"),
        ("none", "source_credit: Testville County — we must note this"),
    ]
    for label, line in bad_credit_forms:
        rec.write_text(
            f"""---
record_type: legislative
title: Ord. TEST-0001
{line}
official_text_note: {approved_note}
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
            encoding="utf-8",
        )
        proc = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
        assert proc.returncode == 1, f"expected fail for source_credit ({label} quotes)"
        assert "frontmatter 'source_credit'" in proc.stdout
        assert "we" in proc.stdout
        assert "must" in proc.stdout

    # Banned words in official_text_note with double quotes, single quotes, and no quotes MUST ALL FAIL
    bad_note_forms = [
        ("double", f'official_text_note: "{approved_note} You must check with us."'),
        ("single", f"official_text_note: '{approved_note} You must check with us.'"),
        ("none", f"official_text_note: {approved_note} You must check with us."),
    ]
    for label, line in bad_note_forms:
        rec.write_text(
            f"""---
record_type: legislative
title: Ord. TEST-0001
source_credit: "{approved_credit}"
{line}
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
            encoding="utf-8",
        )
        proc = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
        assert proc.returncode == 1, f"expected fail for official_text_note ({label} quotes)"
        assert "frontmatter 'official_text_note'" in proc.stdout
        assert "you" in proc.stdout
        assert "must" in proc.stdout

    # Non-exempt title with double-quoted banned word MUST FAIL
    rec.write_text(
        f"""---
record_type: legislative
title: "We must update Ord. TEST-0001"
source_credit: "{approved_credit}"
official_text_note: "{approved_note}"
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
        encoding="utf-8",
    )
    proc_title = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert proc_title.returncode == 1
    assert "frontmatter 'title'" in proc_title.stdout

    # Exact approved sentences (double/single quotes) + exempt county-words fields PASS
    rec.write_text(
        f"""---
record_type: legislative
title: Ord. TEST-0001
source_credit: "{approved_credit}"
official_text_note: '{approved_note}'
quoted_sentence: "You must keep this clean and safe?"
sections:
- section: '101'
  title: Clean Water Within Limits
hearings:
- body: Board
  date: '2026-01-01'
  time_as_printed: "Will begin later, still pending!"
primary_source_url: https://example.invalid/test
---

On 2026-01-01, the county page listed this as proposed.
""",
        encoding="utf-8",
    )
    proc_ok = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert proc_ok.returncode == 0, proc_ok.stdout + proc_ok.stderr
