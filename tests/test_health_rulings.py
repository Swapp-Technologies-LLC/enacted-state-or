"""
tests/test_health_rulings.py
Tests for health watch term checking and sources/or/clackamas/health_rulings.yaml.
Synthetic fixtures use non-real identifiers (TEST-0001 / ZDO-991 / https://example.invalid/...).
"""

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO_DIR = Path(__file__).resolve().parent.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.poll_clackamas import (
    load_health_watch_terms,
    run_poll,
)
from scripts.wording_gate import scan_wording_gate


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _seed_capture(cap_dir: Path, responses: dict) -> None:
    (cap_dir / "files").mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": "2026-12-28T05:00:00Z", "responses": {}, "request_log": []}
    for url, (body, ct, fetched_at) in responses.items():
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
            "fetched_at": fetched_at,
            "error": "",
        }
    (cap_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _setup_repo(tmp_path: Path, rulings: list | None = None) -> Path:
    repo = tmp_path / "repo"
    (repo / "sources" / "or" / "clackamas").mkdir(parents=True)
    (repo / "sources" / "contracts").mkdir(parents=True)
    shutil.copy(REPO_DIR / "sources" / "or" / "clackamas" / "source.yaml", repo / "sources" / "or" / "clackamas" / "source.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.yaml", repo / "sources" / "health_watch_terms.yaml")
    shutil.copy(REPO_DIR / "sources" / "health_watch_terms.sha256", repo / "sources" / "health_watch_terms.sha256")
    shutil.copy(REPO_DIR / "sources" / "contracts" / "clackamas_zdo.yaml", repo / "sources" / "contracts" / "clackamas_zdo.yaml")
    (repo / "sources" / "or" / "clackamas" / "health_rulings.yaml").write_text(
        yaml.safe_dump({"rulings": rulings or []}, sort_keys=False),
        encoding="utf-8",
    )
    return repo


def _base_responses(proposed_body: str, sec_history: str = "[Amended by Ord. ZDO-200, 01/01/2020]"):
    zdo_index = (
        b"<html><body><div class='region-content'><h1>ZDO Index</h1>"
        b"<p>The legislative history begins with Ord. ZDO-226.</p>"
        b"<p>Every effort is made to keep this site accurate and up to date, "
        b"however the current version on file at the offices of the Department "
        b"of Transportation and Development is the final authority.</p>"
        b"<table><tr><td><a href='/planning/zdo101'>101</a></td><td>General</td></tr></table>"
        b"</div></body></html>"
    )
    sec101 = (
        f"<html><body><div class='region-content'><h1>ZDO 101: General</h1>"
        f"<p>General rules. {sec_history}</p>"
        f"</div></body></html>"
    ).encode("utf-8")
    prop_index = (
        b"<html><body><div class='region-content'><h1>Proposed Amendments</h1>"
        b"<p><a href='/planning/zdo991'>ZDO-991 Test Amendment</a></p>"
        b"</div></body></html>"
    )
    prop_991 = (
        f"<html><body><div class='region-content'><h1>ZDO-991</h1>"
        f"<p>Subject: Ordinance ZDO-991: Test Amendment</p>"
        f"{proposed_body}"
        f"</div></body></html>"
    ).encode("utf-8")
    planning = (
        b"<html><body><div class='region-content'><h1>Planning</h1>"
        b"<p>Contact Planning and Zoning at 503-742-4500 or zoninginfo@clackamas.us.</p>"
        b"</div></body></html>"
    )
    ts = "2026-12-28T05:00:00Z"
    return {
        "https://www.clackamas.us/planning/zdo": (zdo_index, "text/html", ts),
        "https://www.clackamas.us/planning/zdo101": (sec101, "text/html", ts),
        "https://www.clackamas.us/planning/zdoproposed.html": (prop_index, "text/html", ts),
        "https://www.clackamas.us/planning/zdo991": (prop_991, "text/html", ts),
        "https://www.clackamas.us/planning": (planning, "text/html", ts),
    }


def _read_fm(path: Path) -> dict:
    parts = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(parts[1]) or {}


def test_no_ruling_holds_record_in_needs_review_and_removes_stale_copy(tmp_path: Path):
    repo = _setup_repo(tmp_path, rulings=[])
    cap = tmp_path / "cap"
    _seed_capture(cap, _base_responses("<p>3. Noise management;</p>"))

    # Seed a stale file to confirm importer removes it when unreviewed
    ord_dir = repo / "clackamas" / "ordinances"
    ord_dir.mkdir(parents=True)
    stale = ord_dir / "zdo_991.md"
    stale.write_text("---\nordinance_number: ZDO-991\ntitle: Old\n---\nOld.\n", encoding="utf-8")

    res = run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert res["exit_code"] == 0
    assert not stale.exists()

    nr = json.loads((repo / "sources" / "or" / "clackamas" / "zdo" / "needs_review.json").read_text(encoding="utf-8"))
    hits = [it for it in nr["items"] if it.get("ordinance_number") == "ZDO-991"]
    assert len(hits) == 1
    assert hits[0]["term"] == "noise"
    assert hits[0]["line"] == "3. Noise management;"
    assert isinstance(hits[0]["line_number"], int) and hits[0]["line_number"] > 0


def test_ruling_not_health_related_writes_record_and_persists_on_second_import(tmp_path: Path):
    rulings = [{
        "ordinance": "ZDO-991",
        "terms": ["noise"],
        "decision": "not_health_related",
        "decided_by": "founder",
        "decided_at": "2026-12-28",
    }]
    repo = _setup_repo(tmp_path, rulings=rulings)
    cap = tmp_path / "cap"
    _seed_capture(cap, _base_responses("<p>3. Noise management;</p>"))

    r1 = run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r1["exit_code"] == 0
    rec = repo / "clackamas" / "ordinances" / "zdo_991.md"
    assert rec.is_file()
    fm1 = _read_fm(rec)
    assert fm1["health_watch_reviewed"] == {
        "terms": ["noise"],
        "decision": "not_health_related",
        "decided_by": "founder",
        "decided_on": "2026-12-28",
    }
    assert "health_related_record" not in fm1
    nr = json.loads((repo / "sources" / "or" / "clackamas" / "zdo" / "needs_review.json").read_text(encoding="utf-8"))
    assert not any(it.get("ordinance_number") == "ZDO-991" for it in nr["items"])

    # Second import preserves health field with zero record differences
    r2 = run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r2["exit_code"] == 0
    assert r2["record_differences"] == []
    fm2 = _read_fm(rec)
    assert fm2["health_watch_reviewed"] == fm1["health_watch_reviewed"]

    # If a file lost the health field, the next import re-applies it
    stripped_txt = rec.read_text(encoding="utf-8")
    stripped_parts = stripped_txt.split("---", 2)
    stripped_fm = yaml.safe_load(stripped_parts[1])
    stripped_fm.pop("health_watch_reviewed")
    rec.write_text(f"---\n{yaml.safe_dump(stripped_fm, sort_keys=False).strip()}\n---\n{stripped_parts[2]}", encoding="utf-8")
    run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert _read_fm(rec)["health_watch_reviewed"] == fm1["health_watch_reviewed"]


def test_ruling_health_related_writes_record_persists_and_passes_wording_gate(tmp_path: Path):
    rulings = [{
        "ordinance": "ZDO-991",
        "terms": ["toxic"],
        "decision": "health_related",
        "decided_by": "founder",
        "decided_at": "2026-12-28",
    }]
    repo = _setup_repo(tmp_path, rulings=rulings)
    cap = tmp_path / "cap"
    _seed_capture(cap, _base_responses("<p>Handles toxic storage rules.</p>"))

    r1 = run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r1["exit_code"] == 0
    rec = repo / "clackamas" / "ordinances" / "zdo_991.md"
    assert rec.is_file()
    fm1 = _read_fm(rec)
    assert fm1["health_related_record"]["value"] is True
    assert fm1["health_related_record"]["quote"] == "Handles toxic storage rules."
    assert fm1["health_related_record"]["decided_by"] == "founder"
    assert fm1["health_related_record"]["decided_on"] == "2026-12-28"
    assert "health_watch_reviewed" not in fm1
    passed, violations = scan_wording_gate(rec.read_text(encoding="utf-8"))
    assert passed, f"wording gate failed: {violations}"

    # Second import keeps health_related_record with zero diffs
    r2 = run_poll(repo_root=repo, from_capture_dir=cap, skip_screenshot=True, allow_unaccepted_replay=True)
    assert r2["exit_code"] == 0
    assert r2["record_differences"] == []
    assert _read_fm(rec)["health_related_record"] == fm1["health_related_record"]


def test_ruling_for_different_term_and_new_term_in_later_version(tmp_path: Path):
    # Ruling covers only 'odor', record matches 'noise'
    repo = _setup_repo(
        tmp_path,
        rulings=[{
            "ordinance": "ZDO-991",
            "terms": ["odor"],
            "decision": "not_health_related",
            "decided_by": "founder",
            "decided_at": "2026-12-28",
        }],
    )
    cap1 = tmp_path / "cap1"
    _seed_capture(cap1, _base_responses("<p>3. Noise management;</p>"))
    run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True, allow_unaccepted_replay=True)
    assert not (repo / "clackamas" / "ordinances" / "zdo_991.md").exists()
    nr1 = json.loads((repo / "sources" / "or" / "clackamas" / "zdo" / "needs_review.json").read_text(encoding="utf-8"))
    assert any(it.get("ordinance_number") == "ZDO-991" and it.get("term") == "noise" for it in nr1["items"])

    # Update ruling to cover 'noise': v1 passes, then v2 introduces 'stormwater' + 'runoff' and is held
    (repo / "sources" / "or" / "clackamas" / "health_rulings.yaml").write_text(
        yaml.safe_dump({"rulings": [{
            "ordinance": "ZDO-991",
            "terms": ["noise"],
            "decision": "not_health_related",
            "decided_by": "founder",
            "decided_at": "2026-12-28",
        }]}, sort_keys=False),
        encoding="utf-8",
    )
    run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True, allow_unaccepted_replay=True)
    assert (repo / "clackamas" / "ordinances" / "zdo_991.md").is_file()

    cap2 = tmp_path / "cap2"
    _seed_capture(cap2, _base_responses("<p>3. Noise management;</p><p>4. Stormwater runoff controls.</p>"))
    run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    assert not (repo / "clackamas" / "ordinances" / "zdo_991.md").exists()
    nr2 = json.loads((repo / "sources" / "or" / "clackamas" / "zdo" / "needs_review.json").read_text(encoding="utf-8"))
    z_terms = {it.get("term") for it in nr2["items"] if it.get("ordinance_number") == "ZDO-991"}
    assert "stormwater" in z_terms and "runoff" in z_terms
    assert "noise" not in z_terms


def test_proposed_to_adopted_preserves_health_ruling(tmp_path: Path):
    rulings = [{
        "ordinance": "ZDO-991",
        "terms": ["noise"],
        "decision": "not_health_related",
        "decided_by": "founder",
        "decided_at": "2026-12-28",
    }]
    repo = _setup_repo(tmp_path, rulings=rulings)
    cap1 = tmp_path / "cap1"
    _seed_capture(cap1, _base_responses("<p>3. Noise management;</p>"))
    run_poll(repo_root=repo, from_capture_dir=cap1, skip_screenshot=True, allow_unaccepted_replay=True)
    assert _read_fm(repo / "clackamas" / "ordinances" / "zdo_991.md")["action_status"] == "Proposed"

    cap2 = tmp_path / "cap2"
    _seed_capture(
        cap2,
        _base_responses(
            "<p>3. Noise management;</p>",
            sec_history="[Amended by Ord. ZDO-200, 01/01/2020; Amended by Ord. ZDO-991, 12/28/2026]",
        ),
    )
    run_poll(repo_root=repo, from_capture_dir=cap2, skip_screenshot=True, allow_unaccepted_replay=True)
    fm = _read_fm(repo / "clackamas" / "ordinances" / "zdo_991.md")
    assert fm["action_status"] == "Adopted"
    assert fm["health_watch_reviewed"]["decision"] == "not_health_related"
    assert fm["health_watch_reviewed"]["terms"] == ["noise"]


def test_tampered_health_watch_terms_fails_sha256_check(tmp_path: Path):
    repo = _setup_repo(tmp_path)
    terms_path = repo / "sources" / "health_watch_terms.yaml"
    terms_path.write_bytes(terms_path.read_bytes() + b"\n# tampered\n")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_health_watch_terms(repo)


def test_repo_state_ships_empty_rulings_and_holds_zdo_294():
    rulings_data = yaml.safe_load(
        (REPO_DIR / "sources" / "or" / "clackamas" / "health_rulings.yaml").read_text(encoding="utf-8")
    )
    assert rulings_data == {"rulings": []}
    assert not (REPO_DIR / "clackamas" / "ordinances" / "zdo_294.md").exists()
    nr = json.loads((REPO_DIR / "sources" / "or" / "clackamas" / "zdo" / "needs_review.json").read_text(encoding="utf-8"))
    z294 = [it for it in nr["items"] if it.get("ordinance_number") == "ZDO-294"]
    assert len(z294) == 1
    assert z294[0]["term"] == "noise"
    assert z294[0]["line"] == "3. Noise management;"
