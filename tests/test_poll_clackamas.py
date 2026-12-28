"""
tests/test_poll_clackamas.py
Offline tests for scripts/poll_clackamas.py using real sanitized Clackamas fixtures
(index, 1105, table section 315, proposed index, proposed amendment ZDO-296, policy,
robots.txt, planning contact page — zero county images/SVGs, zero network).
"""

import json
import sys
import shutil
import hashlib
from pathlib import Path

import pytest
import yaml

REPO_DIR = Path(__file__).resolve().parent.parent
FIXTURES = REPO_DIR / "tests" / "fixtures" / "clackamas"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.poll_clackamas import (
    load_contract,
    extract_main_text,
    discover_zdo_section_links,
    discover_proposed_links,
    parse_history_entries,
    group_history_by_ordinance,
    extract_index_notes,
    strip_staff_contact_lines,
    extract_hearing_dates_as_printed,
    SchemaChangedError,
    run_poll,
    UNATTRIBUTED_EXIT_CODE,
)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _seed_capture(cap_dir: Path, responses: dict) -> None:
    (cap_dir / "files").mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": "2026-12-28T05:00:00Z", "responses": {}, "request_log": []}
    for url, (body, ct) in responses.items():
        sha = _sha(body)
        rel = f"files/{sha}.bin"
        (cap_dir / rel).write_bytes(body)
        manifest["responses"][url] = {
            "url": url,
            "final_url": url,
            "status_code": 200,
            "allowed": True,
            "content_type": ct,
            "body_file": rel,
            "sha256": sha,
            "fetched_at": "2026-12-28T05:00:00Z",
            "error": "",
        }
    (cap_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _setup_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "sources" / "or" / "clackamas").mkdir(parents=True)
    (repo / "sources" / "contracts").mkdir(parents=True)
    shutil.copy(REPO_DIR / "sources" / "or" / "clackamas" / "source.yaml", repo / "sources" / "or" / "clackamas" / "source.yaml")
    shutil.copy(REPO_DIR / "sources" / "or" / "clackamas" / "health_rulings.yaml", repo / "sources" / "or" / "clackamas" / "health_rulings.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.yaml", repo / "sources" / "health_watch_terms.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.sha256", repo / "sources" / "health_watch_terms.sha256")
    shutil.copy(REPO_DIR / "sources" / "contracts" / "clackamas_zdo.yaml", repo / "sources" / "contracts" / "clackamas_zdo.yaml")
    return repo


def test_real_fixtures_index_1105_table_315_proposed_296():
    contract = load_contract(REPO_DIR)

    # Index has 93 sections and official notes
    idx_raw = (FIXTURES / "zdo_index.html").read_bytes()
    links = discover_zdo_section_links(idx_raw, "https://www.clackamas.us/planning/zdo", contract)
    assert len(links) == 93
    idx_txt, _ = extract_main_text(idx_raw, contract)
    hs, on, dfn = extract_index_notes(idx_txt)
    assert "ZDO-226" in hs
    assert "is the final authority" in on
    assert dfn == "history_date_as_printed"

    # Section 1105 main text clean (no sidebar/events) and history parses
    t1105, title1105 = extract_main_text((FIXTURES / "zdo1105.html").read_bytes(), contract)
    assert "1105" in title1105
    assert "Related Events" not in t1105
    h1105 = parse_history_entries(t1105, "1105")
    assert any(e["ordinance_number"] == "ZDO-293" and e["date_as_printed"] == "09/08/2026" for e in h1105)

    # Section 315 preserves Markdown table
    t315, title315 = extract_main_text((FIXTURES / "zdo315.html").read_bytes(), contract)
    assert "315" in title315
    assert any(ln.startswith("| Use |") for ln in t315.splitlines())
    assert "| --- |" in t315

    # Proposed index discovers ZDO-294, ZDO-296, ZDO-297 (no PDF links)
    plinks = discover_proposed_links((FIXTURES / "zdoproposed.html").read_bytes(), "https://www.clackamas.us/planning/zdoproposed.html", contract)
    assert [p["ordinance_number"] for p in plinks] == ["ZDO-294", "ZDO-296", "ZDO-297"]
    assert all(not p["url"].lower().endswith(".pdf") for p in plinks)

    # Proposed amendment ZDO-296 replaces staff contact lines with [contact details left out]
    t296, title296 = extract_main_text((FIXTURES / "zdo_296.html").read_bytes(), contract)
    assert "Test Planner" in t296
    assert "planner@example.org" in t296
    assert "503-555-0100" in t296
    cleaned296 = strip_staff_contact_lines(t296)
    assert "[contact details left out]" in cleaned296
    assert "Test Planner" not in cleaned296
    assert "planner@example.org" not in cleaned296
    assert "503-555-0100" not in cleaned296
    assert "OAR 660-018-0021" in cleaned296
    assert extract_hearing_dates_as_printed(t296) == ["November 9, 2026", "December 1, 2026"]
    # Confirm 7-digit 555-dddd special case is removed (not treated as a phone line on its own)
    assert strip_staff_contact_lines("Reference code 555-0100 stays.") == "Reference code 555-0100 stays."


def test_multi_date_ordinance_keeps_all_dates():
    e1 = {"ordinance_number": "ZDO-900", "action_as_printed": "Amended", "date_as_printed": "01/10/2026", "date_iso": "2026-01-10", "section": "101", "raw_bracket": "[Amended by Ord. ZDO-900, 01/10/2026]"}
    e2 = {"ordinance_number": "ZDO-900", "action_as_printed": "Amended", "date_as_printed": "02/15/2026", "date_iso": "2026-02-15", "section": "102", "raw_bracket": "[Amended by Ord. ZDO-900, 02/15/2026]"}
    ords, multi = group_history_by_ordinance([e1, e2])
    assert len(multi) == 1
    assert multi[0]["dates_as_printed"] == ["01/10/2026", "02/15/2026"]


def test_schema_changed_fails_loudly():
    contract = load_contract(REPO_DIR)
    with pytest.raises(SchemaChangedError, match="schema changed: main_content"):
        extract_main_text(b"<html><body></body></html>", contract)


def test_later_runs_diff_unattributed_exit4_never_overwrite_and_removed_proposed(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    robots = (FIXTURES / "robots.txt").read_bytes()
    policy = (FIXTURES / "liability.html").read_bytes()
    planning = (FIXTURES / "planning.html").read_bytes()

    idx_html = (
        b"<html><body><div class='region-content'><h1>ZDO</h1>"
        b"<p>The legislative history begins with TEST-0001.</p>"
        b"<p>Version on file is the final authority.</p>"
        b"<a href='/planning/zdo101'>101</a><a href='/planning/zdo102'>102</a>"
        b"</div></body></html>"
    )
    sec101_v1 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>Original 101 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    sec102_v1 = b"<html><body><div class='region-content'><h1>ZDO 102</h1><p>Original 102 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    prop_idx_v1 = b"<html><body><div class='region-content'><h1>Proposed</h1><a href='/planning/zdo-998'>ZDO-998</a></div></body></html>"
    prop_998 = b"<html><body><div class='region-content'><h1>ZDO-998</h1><p>Proposal overview.</p></div></body></html>"

    cap1 = tmp_path / "cap1"
    _seed_capture(cap1, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_html, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec101_v1, "text/html"),
        "https://www.clackamas.us/planning/zdo102": (sec102_v1, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx_v1, "text/html"),
        "https://www.clackamas.us/planning/zdo-998": (prop_998, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })

    # Dry-run writes nothing and stops with exit 3 when approved_terms.yaml does not exist
    r_dry = run_poll(repo_root=repo, from_capture_dir=cap1, dry_run=True, skip_screenshot=True)
    assert r_dry["exit_code"] == 3
    assert not (repo / "clackamas" / "ordinances").exists()

    # First run writes proposed approved_terms.yaml and stops at exit 3
    r_stop = run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True)
    assert r_stop["exit_code"] == 3
    at_path = repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    assert at_path.is_file()
    at = yaml.safe_load(at_path.read_text(encoding="utf-8"))
    at["accepted_by"] = "tester"
    at["accepted_at"] = "2026-12-28T05:05:00Z"
    at_path.write_text(yaml.safe_dump(at, sort_keys=False), encoding="utf-8")

    # Baseline run (ZDO-200 is older than 2026-01-01 -> stays in history.json only)
    r1 = run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True)
    assert r1["exit_code"] == 0
    assert not (repo / "clackamas" / "ordinances" / "zdo_200.md").exists()
    assert (repo / "clackamas" / "ordinances" / "zdo_998.md").exists()

    # Run 2: sec101 changed WITH new ordinance ZDO-999 -> diff record; sec102 changed WITHOUT new ordinance -> unattributed exit 4; ZDO-998 left proposed list
    sec101_v2 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>Updated 101 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020; Amended by Ord. ZDO-999, 03/01/2026]</p></div></body></html>"
    sec102_v2 = b"<html><body><div class='region-content'><h1>ZDO 102</h1><p>Silently changed 102 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    prop_idx_v2 = b"<html><body><div class='region-content'><h1>Proposed</h1><p>None right now.</p></div></body></html>"

    cap2 = tmp_path / "cap2"
    _seed_capture(cap2, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_html, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec101_v2, "text/html"),
        "https://www.clackamas.us/planning/zdo102": (sec102_v2, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx_v2, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })
    r2 = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True)
    assert r2["exit_code"] == UNATTRIBUTED_EXIT_CODE
    assert len(r2["unattributed_changes"]) == 1
    assert r2["unattributed_changes"][0]["section"] == "102"
    assert "Silently changed 102 text." in r2["unattributed_changes"][0]["new_text"]
    # Old section 102 text MUST remain in force (not overwritten)
    sec102_kept = (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "102.txt").read_text(encoding="utf-8")
    assert "Original 102 text." in sec102_kept
    assert "Silently changed 102 text." not in sec102_kept
    assert (repo / "status" / "unattributed_changes.json").exists()
    assert r2["removed_proposed"] == ["ZDO-998"]

    # Attributed change wrote verbatim diff
    z999 = (repo / "clackamas" / "ordinances" / "zdo_999.md").read_text(encoding="utf-8")
    assert "```diff" in z999
    assert "-Original 101 text." in z999
    assert "+Updated 101 text." in z999

    # Never overwrite existing record on metadata/content difference
    rec_path = repo / "clackamas" / "ordinances" / "zdo_999.md"
    rec_path.write_text(z999 + "\n<!-- manual note -->\n", encoding="utf-8")
    r3 = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True)
    assert len(r3["record_differences"]) == 1
    assert "<!-- manual note -->" in rec_path.read_text(encoding="utf-8")


def test_disappeared_section_and_two_new_ordinances_and_proposed_to_adopted(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    robots = (FIXTURES / "robots.txt").read_bytes()
    policy = (FIXTURES / "liability.html").read_bytes()
    planning = (FIXTURES / "planning.html").read_bytes()

    idx_v1 = (
        b"<html><body><div class='region-content'><h1>ZDO</h1>"
        b"<p>The legislative history begins with TEST-0001.</p>"
        b"<p>Version on file is the final authority.</p>"
        b"<a href='/planning/zdo101'>101</a><a href='/planning/zdo102'>102</a>"
        b"</div></body></html>"
    )
    sec101_v1 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>V1 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    sec102_v1 = b"<html><body><div class='region-content'><h1>ZDO 102</h1><p>Keep me.</p></div></body></html>"
    prop_idx_v1 = b"<html><body><div class='region-content'><h1>Proposed</h1><a href='/planning/zdo-990'>ZDO-990</a></div></body></html>"
    prop_990 = b"<html><body><div class='region-content'><h1>ZDO-990</h1><p>Subject: ZDO-990 Test Proposal</p><p>Proposal details here.</p></div></body></html>"

    cap1 = tmp_path / "cap1"
    _seed_capture(cap1, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_v1, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec101_v1, "text/html"),
        "https://www.clackamas.us/planning/zdo102": (sec102_v1, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx_v1, "text/html"),
        "https://www.clackamas.us/planning/zdo-990": (prop_990, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })
    run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True)
    at_path = repo / "sources" / "or" / "clackamas" / "approved_terms.yaml"
    at = yaml.safe_load(at_path.read_text(encoding="utf-8"))
    at["accepted_by"] = "tester"
    at["accepted_at"] = "2026-12-28T05:05:00Z"
    at_path.write_text(yaml.safe_dump(at, sort_keys=False), encoding="utf-8")
    assert run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True)["exit_code"] == 0

    # Run 2: sec102 disappeared; sec101 changed with TWO new ordinances (ZDO-990 was Proposed, ZDO-991 is new)
    idx_v2 = (
        b"<html><body><div class='region-content'><h1>ZDO</h1>"
        b"<p>The legislative history begins with TEST-0001.</p>"
        b"<p>Version on file is the final authority.</p>"
        b"<a href='/planning/zdo101'>101</a>"
        b"</div></body></html>"
    )
    sec101_v2 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>V2 text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020; Amended by Ord. ZDO-990, 03/01/2026; Amended by Ord. ZDO-991, 03/01/2026]</p></div></body></html>"
    prop_idx_v2 = b"<html><body><div class='region-content'><h1>Proposed</h1><p>None.</p></div></body></html>"

    cap2 = tmp_path / "cap2"
    _seed_capture(cap2, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_v2, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec101_v2, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx_v2, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })
    r2 = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True)
    assert r2["exit_code"] == UNATTRIBUTED_EXIT_CODE
    assert r2["removed_sections"] == ["102"]

    z990 = (repo / "clackamas" / "ordinances" / "zdo_990.md").read_text(encoding="utf-8")
    z991 = (repo / "clackamas" / "ordinances" / "zdo_991.md").read_text(encoding="utf-8")
    assert "## As proposed" in z990
    assert "Proposal details here." in z990
    assert "ZDO-990, ZDO-991" in z990 and "ZDO-990, ZDO-991" in z991


def test_real_capture_lists_inline_coverage_history_and_missing_final_authority():
    contract = load_contract(REPO_DIR)
    # List labels + inline Hazards to Safety in 1105
    und = []
    t1105, _ = extract_main_text((FIXTURES / "zdo1105.html").read_bytes(), contract, "1105", und)
    assert "\nA. In the EFU, TBR, and AG/F Districts" in t1105
    assert "\n  1. Source of domestic water" in t1105
    assert "pursuant to Section 1003, Hazards to Safety;" in t1105
    assert "Return to the Zoning and Development Ordinance main page" not in t1105

    # History edge cases
    assert any(e["ordinance_number"] == "ZDO-273" and "on remand" in (e["action_as_printed"] or "")
               for e in parse_history_entries("[Amended by Ord. ZDO-273, on remand, 05/30/2023]", "315"))
    assert any(e["ordinance_number"] == "ZDO-248" and e["date_as_printed"] == "10/13/2014"
               for e in parse_history_entries("[Amended by Ord. ZDO-248; 10/13/2014]", "1205"))
    two_d = parse_history_entries("[Amended by Ord. ZDO-254, 01/04/2016 and 03/01/2016]", "202")
    assert [e["date_iso"] for e in two_d] == ["2016-01-04", "2016-03-01"]
    unnum = parse_history_entries("[Amended by 09/08/2026]", "202")
    assert len(unnum) == 1 and unnum[0]["ordinance_number"] is None and unnum[0]["date_iso"] == "2026-09-08"
    assert len(parse_history_entries("[Amended byOrd. ZDO-253, 6/1/15]", "1202")) == 1
    assert len(parse_history_entries("[Added by Ord. ZDO-285, 9/3/2024", "846")) == 1
    with pytest.raises(ValueError, match="ended up in no entry"):
        parse_history_entries("[Amended by Ord. ZDO-200, 01/01/2020; stray note 04/01/2026]", "999")

    # multi_date ignores same date written two ways
    _, md = group_history_by_ordinance([
        {"ordinance_number": "ZDO-224", "date_as_printed": "5/31/2011", "date_iso": "2011-05-31", "action_as_printed": "Amended", "section": "101", "raw_bracket": "x"},
        {"ordinance_number": "ZDO-224", "date_as_printed": "05/31/2011", "date_iso": "2011-05-31", "action_as_printed": "Amended", "section": "102", "raw_bracket": "x"},
    ])
    assert md == []
