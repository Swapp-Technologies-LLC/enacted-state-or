"""
tests/test_unattributed_and_titles.py — Tests for ig56 Part 1.C and Part 1.D:
- repeated unattributed change does not duplicate status/unattributed_changes.json
- human acceptance via accepted_unattributed_changes.yaml accepts only on matching
  section + new_sha256 + non-blank accepted_by + non-blank accepted_at
- wrong hash or blank accepted_by keeps old text in force (exit 4)
- section titles use printed index title when section <h1> repeats only the number,
  and stay empty ("") if neither prints a descriptive title
"""

import json
import shutil
import sys
from pathlib import Path

import yaml

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

from scripts.poll_clackamas import (
    _resolve_section_title,
    discover_zdo_section_links,
    load_contract,
    run_poll,
    sha256_bytes,
)

FIXTURES = REPO_DIR / "tests" / "fixtures" / "clackamas"


def _seed_capture(cap_dir: Path, mapping: dict) -> None:
    bodies = cap_dir / "bodies"
    bodies.mkdir(parents=True, exist_ok=True)
    responses = {}
    for url, (body, ct) in mapping.items():
        h = sha256_bytes(body)
        fn = f"{h}.bin"
        (bodies / fn).write_bytes(body)
        responses[url] = {
            "url": url,
            "final_url": url,
            "status_code": 200,
            "allowed": True,
            "content_type": ct,
            "error": "",
            "fetched_at": "2026-12-28T05:00:00Z",
            "body_file": f"bodies/{fn}",
            "sha256": h,
        }
    (cap_dir / "manifest.json").write_text(json.dumps({"responses": responses, "request_log": []}), encoding="utf-8")


def _setup_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "sources" / "contracts").mkdir(parents=True)
    (repo / "sources" / "or" / "clackamas" / "zdo").mkdir(parents=True)
    contract = (REPO_DIR / "sources" / "contracts" / "clackamas_zdo.yaml").read_text(encoding="utf-8")
    (repo / "sources" / "contracts" / "clackamas_zdo.yaml").write_text(contract, encoding="utf-8")
    src_yaml = (REPO_DIR / "sources" / "or" / "clackamas" / "source.yaml").read_text(encoding="utf-8")
    (repo / "sources" / "or" / "clackamas" / "source.yaml").write_text(src_yaml, encoding="utf-8")
    shutil.copy(REPO_DIR / "sources" / "or" / "clackamas" / "health_rulings.yaml", repo / "sources" / "or" / "clackamas" / "health_rulings.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.yaml", repo / "sources" / "health_watch_terms.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.sha256", repo / "sources" / "health_watch_terms.sha256")
    return repo


def test_section_title_resolution_from_index_or_empty():
    contract = load_contract(REPO_DIR)
    idx_html = (
        b"<html><body><div class='region-content'><table>"
        b"<tr><td><a href='/planning/zdo315'>315</a></td><td>Urban Residential Districts</td></tr>"
        b"<tr><td><a href='/planning/zdo999'>999</a></td><td>ZDO 999</td></tr>"
        b"</table></div></body></html>"
    )
    links = {l["number"]: l for l in discover_zdo_section_links(idx_html, "https://www.clackamas.us/planning/zdo", contract)}
    assert _resolve_section_title("315", "ZDO 315", links["315"]["index_title"]) == "Urban Residential Districts"
    assert _resolve_section_title("999", "ZDO 999", links["999"]["index_title"]) == ""
    assert _resolve_section_title("999", "Section 999", "") == ""
    assert _resolve_section_title("401", "ZDO 401: Exclusive Farm Use", "EFU") == "Exclusive Farm Use"
    assert _resolve_section_title("602", "ZDO 602: Business Park (BP), And General Industrial (GI) Districts", "") == "Business Park (BP), And General Industrial (GI) Districts"


def test_zdo_293_uniform_titles_and_section_202_wording():
    import re
    z293 = (REPO_DIR / "clackamas" / "ordinances" / "zdo_293.md").read_text(encoding="utf-8")
    fm = yaml.safe_load(z293.split("---", 2)[1])
    for sec in fm["sections"]:
        assert not re.match(r"^(?:ZDO|Section)\s+\d+\s*:", sec["title"], re.IGNORECASE), (
            f"Unexpected ZDO prefix on section {sec['section']}: {sec['title']!r}"
        )
    assert "- Section 202, dated 09/08/2026. The county page prints no ordinance number." in z293
    assert "Section 202: `Amended by 09/08/2026` (no ordinance number printed)." not in z293


def test_unattributed_dedup_wrong_hash_blank_name_and_accepted(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ENACTED_PRIVATE_DIR", raising=False)
    repo = _setup_repo(tmp_path)
    robots = (FIXTURES / "robots.txt").read_bytes()
    policy = (FIXTURES / "liability.html").read_bytes()
    planning = (FIXTURES / "planning.html").read_bytes()
    idx_html = (
        b"<html><body><div class='region-content'><h1>ZDO</h1>"
        b"<p>The legislative history begins with TEST-0001.</p>"
        b"<p>Version on file is the final authority.</p>"
        b"<table><tr><td><a href='/planning/zdo101'>101</a></td><td>General Rules</td></tr></table>"
        b"</div></body></html>"
    )
    sec_v1 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>Original text.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    sec_v2 = b"<html><body><div class='region-content'><h1>ZDO 101</h1><p>Changed without ordinance.</p><p>[Amended by Ord. ZDO-200, 01/01/2020]</p></div></body></html>"
    prop_idx = b"<html><body><div class='region-content'><h1>Proposed</h1></div></body></html>"

    cap1 = tmp_path / "cap1"
    _seed_capture(cap1, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_html, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec_v1, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })
    r1 = run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r1["exit_code"] == 0
    old_text = (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "101.txt").read_text(encoding="utf-8")

    # Run 2 with changed text & NO new ordinance -> exit 4, keeps old text
    cap2 = tmp_path / "cap2"
    _seed_capture(cap2, {
        "https://www.clackamas.us/robots.txt": (robots, "text/plain"),
        "https://www.clackamas.us/liability.html": (policy, "text/html"),
        "https://www.clackamas.us/planning/zdo": (idx_html, "text/html"),
        "https://www.clackamas.us/planning/zdo101": (sec_v2, "text/html"),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_idx, "text/html"),
        "https://www.clackamas.us/planning": (planning, "text/html"),
    })
    r2 = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r2["exit_code"] == 4
    uc_path = repo / "status" / "unattributed_changes.json"
    uc = json.loads(uc_path.read_text(encoding="utf-8"))["changes"]
    assert len(uc) == 1
    new_sha = uc[0]["new_sha256"]
    assert (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "101.txt").read_text(encoding="utf-8") == old_text

    # Repeated run (same section, same new hash) -> MUST NOT duplicate entry
    r3 = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r3["exit_code"] == 4
    uc = json.loads(uc_path.read_text(encoding="utf-8"))["changes"]
    assert len(uc) == 1

    acc_path = repo / "sources" / "or" / "clackamas" / "zdo" / "accepted_unattributed_changes.yaml"

    # Wrong hash -> stays exit 4, old text kept
    acc_path.write_text(yaml.safe_dump({
        "accepted": [{
            "section": "101",
            "new_sha256": "0" * 64,
            "accepted_by": "Reviewer Name",
            "accepted_at": "2026-12-28T06:00:00Z",
        }]
    }), encoding="utf-8")
    r_wrong = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r_wrong["exit_code"] == 4
    assert (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "101.txt").read_text(encoding="utf-8") == old_text

    # Blank accepted_by -> stays exit 4, old text kept
    acc_path.write_text(yaml.safe_dump({
        "accepted": [{
            "section": "101",
            "new_sha256": new_sha,
            "accepted_by": "   ",
            "accepted_at": "2026-12-28T06:00:00Z",
        }]
    }), encoding="utf-8")
    r_blank = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r_blank["exit_code"] == 4
    assert (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "101.txt").read_text(encoding="utf-8") == old_text

    # Accepted (matching section + matching hash + both person fields filled) -> exit 0, new text written
    acc_path.write_text(yaml.safe_dump({
        "accepted": [{
            "section": "101",
            "new_sha256": new_sha,
            "accepted_by": "Reviewer Name",
            "accepted_at": "2026-12-28T06:00:00Z",
        }]
    }), encoding="utf-8")
    r_acc = run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r_acc["exit_code"] == 0
    updated_text = (repo / "sources" / "or" / "clackamas" / "zdo" / "sections" / "101.txt").read_text(encoding="utf-8")
    assert "Changed without ordinance." in updated_text
    uc_after = json.loads(uc_path.read_text(encoding="utf-8"))["changes"]
    assert uc_after[0]["status"] == "accepted"
    assert uc_after[0]["accepted_by"] == "Reviewer Name"
