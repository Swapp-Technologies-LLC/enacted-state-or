#!/usr/bin/env python3
"""
verify_corpus_integrity.py — Unified Corpus Record Integrity Verification Suite
Swapp Technologies LLC (Oregon Corpus: enacted-state-or)

Deterministic verification suite enforcing:
1.  Gate 1:  Quarantine Resolution & Zero Unverified
2.  Gate 2:  Banned Phrases, Advocacy Terms & Null/None Leakage
3.  Gate 3:  Sourcing Blocklist (Municode/AmLegal/eCode360/EnCodePlus) & HTTP 200 Liveness
4.  Gate 4:  Cryptographic SHA-256 Source Re-Hash Gate
5.  Gate 5:  Date-Role Chronological Sanity
6.  Gate 6:  Frontmatter Schema Completeness
7.  Gate 7:  Corpus-First Backing & Jurisdiction Completeness
8.  Gate 8:  Publication Readiness & Staging Cleanliness (LICENSE, Posture Line, Zero Forbidden Strings)
9.  Gate 9:  Verified 'Who To Ask' Authority Contacts Gate
10. Gate 10: Field Accuracy Verification Audit (scripts/check_field_accuracy.py)
11. Gate 11: Policy & Robots Timeline Hash-Chain & Copy Integrity
12. Gate 12: Zero County Images in Repository
13. Gate 13: Git-Stored Blob Hash & .gitattributes -text Integrity
"""

import os
import sys
import re
import json
import time
import yaml
import html
import hashlib
import argparse
import subprocess
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scripts.crawler import EnactedCrawler

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

BANNED_PHRASES = [
    # Standing banned phrases
    "guarantee", "verified", "certified", "approved", "determination",
    "by-right", "may now",
    # Advocacy vocabulary outside verbatim quotes
    "threat", "loophole", "fight", "crackdown", "victory", "win/lose",
]

FORBIDDEN_PATTERNS = [
    (re.compile(r'C:[/\\]Users[/\\]', re.IGNORECASE), "Local filesystem path"),
    (re.compile(r'192\.168\.\d+\.\d+'), "LAN IP address"),
    (re.compile(r'10\.\d+\.\d+\.\d+'), "LAN IP address"),
    (re.compile(r'172\.(1[6-9]|2[0-9]|3[0-1])\.\d+\.\d+'), "LAN IP address"),
    (re.compile(r'\.local\b', re.IGNORECASE), "Internal dot-local domain"),
    (re.compile(r'(?:a' + r'i|o' + r'la)@', re.IGNORECASE), "Internal personal email alias"),
    (re.compile(r'@' + r'swapp\b', re.IGNORECASE), "Internal organization email domain"),
    (re.compile(r'\bAGENTS\.' + r'md\b'), "Internal standing rules mention"),
    (re.compile(r'enacted\.org', re.IGNORECASE), "Non-Swapp unowned domain enacted.org"),
    (re.compile(r'enacted\.law', re.IGNORECASE), "Non-Swapp unowned domain enacted.law"),
]

BLOCKLISTED_DOMAINS = [
    "municode.com", "amlegal.com", "ecode360.com", "encodeplus.com",
]

IGNORE_DIRS = (
    "docs", "scripts", "reports", "data", "feeds", "state_statutes",
    ".git", ".cache", "_quarantine_unverified", "node_modules", "dist", ".github", "__pycache__",
    "tests", ".pytest_cache", "status", "verification", "sources",
)

ALLOWED_README_SVGS = {
    "docs/readme/badge-license-code.svg",
    "docs/readme/badge-license-data.svg",
    "docs/readme/badge-models.svg",
    "docs/readme/badge-provenance.svg",
    "docs/readme/badge-python.svg",
    "docs/readme/badge-records.svg",
    "docs/readme/banner-dark.svg",
    "docs/readme/banner-light.svg",
}

RASTER_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tif", ".tiff")

COVERED_OR_JURISDICTIONS = ["clackamas"]


def validate_authority_data(auth_data: dict, jur_name: str, cache_dir: str) -> list:
    """
    Validates authority.yaml data dictionary according to Slice A1 rules:
    - Required key zoning_office must be present and have all non-optional fields.
    - If legislative_body is present, all non-optional fields must be present.
    - For each block present:
      - .cache/<source_sha256>.html must exist.
      - sha256 of saved file must match source_sha256.
      - office, phone, and quoted_sentence must each appear in the page text.
      - If email is present, it must appear in the normalized page text and not look like a person name.
      - quoted_sentence must contain office before phone.
    Returns list of error messages (empty if valid).
    """
    errors = []
    REQUIRED_FIELDS = [
        "office", "phone", "web", "source_url", "source_sha256", "source_fetched_at", "quoted_sentence"
    ]
    if not isinstance(auth_data, dict):
        return [f"{jur_name}: authority.yaml content is not a mapping"]

    if "zoning_office" not in auth_data:
        errors.append(f"{jur_name}: missing required section 'zoning_office'")

    blocks = []
    if "zoning_office" in auth_data:
        blocks.append(("zoning_office", auth_data.get("zoning_office")))
    if "legislative_body" in auth_data:
        blocks.append(("legislative_body", auth_data.get("legislative_body")))

    for block_name, block_data in blocks:
        if not isinstance(block_data, dict):
            errors.append(f"{jur_name}.{block_name}: section is not a mapping")
            continue
        for field in REQUIRED_FIELDS:
            val = block_data.get(field)
            if val is None or str(val).strip() == "":
                errors.append(f"{jur_name}.{block_name}: missing required field '{field}'")

        sha = str(block_data.get("source_sha256", "")).strip()
        if not sha:
            continue
        cached_file = os.path.join(cache_dir, f"{sha}.html")
        if not os.path.isfile(cached_file):
            errors.append(f"{jur_name}.{block_name}: cached file .cache/{sha}.html does not exist")
            continue
        try:
            with open(cached_file, "rb") as cf:
                raw_bytes = cf.read()
        except Exception as e:
            errors.append(f"{jur_name}.{block_name}: could not read .cache/{sha}.html: {e}")
            continue

        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha.lower() != sha.lower():
            errors.append(f"{jur_name}.{block_name}: sha256 mismatch for .cache/{sha}.html (expected {sha}, got {actual_sha})")
            continue

        raw_text = raw_bytes.decode("utf-8", errors="ignore")
        norm_raw = html.unescape(raw_text).replace('\u2011', '-').replace('\xa0', ' ')
        clean_raw = ' '.join(re.sub(r'<[^>]+>', ' ', norm_raw).split())

        def _appears(target_str):
            if not target_str:
                return True
            norm_target = str(target_str).replace('\u2011', '-').replace('\xa0', ' ')
            clean_target = ' '.join(norm_target.split())
            return clean_target in clean_raw

        office = block_data.get("office")
        if office and not _appears(office):
            errors.append(f"{jur_name}.{block_name}.office: '{office}' does not appear in cached page text")

        phone = block_data.get("phone")
        if phone and not _appears(phone):
            errors.append(f"{jur_name}.{block_name}.phone: '{phone}' does not appear in cached page text")

        quoted = block_data.get("quoted_sentence")
        quoted_office = block_data.get("quoted_office")
        if quoted and not _appears(quoted):
            errors.append(f"{jur_name}.{block_name}.quoted_sentence: '{quoted}' does not appear in cached page text")
        if quoted_office is not None:
            if not str(quoted_office).strip():
                errors.append(f"{jur_name}.{block_name}.quoted_office: present but empty")
            elif not _appears(quoted_office):
                errors.append(f"{jur_name}.{block_name}.quoted_office: '{quoted_office}' does not appear in cached page text")

        if quoted:
            clean_quoted = ' '.join(str(quoted).replace('\u2011', '-').replace('\xa0', ' ').split())
            clean_office = ' '.join(str(office).replace('\u2011', '-').replace('\xa0', ' ').split()) if office else ""
            clean_phone = ' '.join(str(phone).replace('\u2011', '-').replace('\xa0', ' ').split()) if phone else ""
            if quoted_office:
                clean_qoffice = ' '.join(str(quoted_office).replace('\u2011', '-').replace('\xa0', ' ').split())
                if office and clean_office not in clean_qoffice:
                    errors.append(f"{jur_name}.{block_name}.quoted_office: does not contain office '{office}'")
                if phone and clean_phone not in clean_quoted:
                    errors.append(f"{jur_name}.{block_name}.quoted_sentence: does not contain phone '{phone}'")
            else:
                if office and clean_office not in clean_quoted:
                    errors.append(f"{jur_name}.{block_name}.quoted_sentence: does not contain office '{office}'")
                if phone and clean_phone not in clean_quoted:
                    errors.append(f"{jur_name}.{block_name}.quoted_sentence: does not contain phone '{phone}'")
                if office and phone and (clean_office in clean_quoted) and (clean_phone in clean_quoted):
                    if clean_quoted.find(clean_office) >= clean_quoted.find(clean_phone):
                        errors.append(f"{jur_name}.{block_name}.quoted_sentence: office '{office}' must appear before phone '{phone}'")

        email = block_data.get("email")
        if email:
            if not _appears(email):
                errors.append(f"{jur_name}.{block_name}.email: '{email}' does not appear in cached page text")
            local_part = str(email).strip().split("@", 1)[0]
            if re.search(r'[A-Za-z]+\.[A-Za-z]+', local_part):
                errors.append(f"{jur_name}.{block_name}.email: '{email}' local part looks like a person name (contains '.' between alphabetic runs)")

    return errors


def validate_authority_file(file_path: str, cache_dir: str) -> list:
    if not os.path.isfile(file_path):
        return [f"{file_path}: file does not exist"]
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:
        return [f"{file_path}: YAML parse error: {e}"]
    jur_name = os.path.basename(os.path.dirname(os.path.abspath(file_path)))
    return validate_authority_data(data, jur_name, cache_dir)


def validate_timeline_integrity(repo_root: str) -> list:
    """
    Gate 11: Verifies every sources/*/*/timeline/ directory:
    - timeline.jsonl exists and is valid JSONL
    - prev_row_sha256 hash chain is intact (null on row 1; sha256(prev_line_utf8) on subsequent rows)
    - every referenced copy_in_force exists inside repo_root and its sha256 matches row.sha256
    - every file under timeline/robots/*.txt and timeline/policy/*.txt matches its _<sha8>.txt suffix
    - TIMELINE.md exists
    """
    errors = []
    sources_dir = Path(repo_root) / "sources"
    if not sources_dir.exists():
        errors.append("sources/ directory missing")
        return errors

    timeline_dirs = sorted(sources_dir.glob("*/*/timeline"))
    if not timeline_dirs:
        errors.append("no sources/*/*/timeline/ directories found")
        return errors

    for tdir in timeline_dirs:
        rel_tdir = tdir.relative_to(repo_root).as_posix()
        jsonl_path = tdir / "timeline.jsonl"
        head_path = tdir / "timeline.head.json"
        md_path = tdir / "TIMELINE.md"

        if not jsonl_path.is_file():
            errors.append(f"{rel_tdir}: timeline.jsonl missing")
            continue
        if not md_path.is_file():
            errors.append(f"{rel_tdir}: TIMELINE.md missing")

        raw_lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not raw_lines:
            errors.append(f"{rel_tdir}: timeline.jsonl is empty")
            continue

        if not head_path.is_file():
            errors.append(f"{rel_tdir}: timeline.head.json missing")
        else:
            try:
                head_data = json.loads(head_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as je:
                errors.append(f"{rel_tdir}/timeline.head.json: invalid JSON: {je}")
            else:
                if not isinstance(head_data, dict):
                    errors.append(f"{rel_tdir}/timeline.head.json: expected JSON object")
                else:
                    exp_count = head_data.get("row_count")
                    exp_last = head_data.get("last_row_sha256")
                    actual_count = len(raw_lines)
                    actual_last = hashlib.sha256(raw_lines[-1].encode("utf-8")).hexdigest()
                    if isinstance(exp_count, bool) or not isinstance(exp_count, int) or exp_count != actual_count:
                        errors.append(
                            f"{rel_tdir}/timeline.head.json: row_count mismatch "
                            f"(head={exp_count}, timeline={actual_count})"
                        )
                    if not isinstance(exp_last, str) or exp_last.lower() != actual_last.lower():
                        errors.append(
                            f"{rel_tdir}/timeline.head.json: last_row_sha256 mismatch "
                            f"(head={exp_last}, timeline={actual_last})"
                        )

        prev_line = None
        for idx, line in enumerate(raw_lines, 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as je:
                errors.append(f"{rel_tdir}/timeline.jsonl:{idx}: invalid JSON: {je}")
                break

            expected_prev = None if prev_line is None else hashlib.sha256(prev_line.encode("utf-8")).hexdigest()
            actual_prev = row.get("prev_row_sha256")
            if actual_prev != expected_prev:
                errors.append(
                    f"{rel_tdir}/timeline.jsonl:{idx}: hash chain broken "
                    f"(expected prev_row_sha256={expected_prev}, got {actual_prev})"
                )
            prev_line = line

            copy_rel = row.get("copy_in_force")
            row_sha = row.get("public_copy_sha256") or row.get("sha256")
            if copy_rel:
                copy_path = Path(repo_root) / copy_rel
                if not copy_path.is_file():
                    errors.append(f"{rel_tdir}/timeline.jsonl:{idx}: copy_in_force does not exist: {copy_rel}")
                elif row_sha:
                    actual_sha = hashlib.sha256(copy_path.read_bytes()).hexdigest()
                    if actual_sha.lower() != str(row_sha).lower():
                        errors.append(
                            f"{rel_tdir}/timeline.jsonl:{idx}: copy_in_force sha256 mismatch for {copy_rel} "
                            f"(expected {row_sha}, got {actual_sha})"
                        )

        for sub in ("robots", "policy"):
            subdir = tdir / sub
            if not subdir.is_dir():
                continue
            for copy_file in sorted(subdir.glob("*.txt")):
                actual_sha = hashlib.sha256(copy_file.read_bytes()).hexdigest()
                m = re.search(r"_([0-9a-fA-F]{8})\.txt$", copy_file.name)
                if not m:
                    errors.append(f"{copy_file.relative_to(repo_root).as_posix()}: filename missing _<sha8>.txt suffix")
                elif m.group(1).lower() != actual_sha[:8].lower():
                    errors.append(
                        f"{copy_file.relative_to(repo_root).as_posix()}: filename hash prefix {m.group(1)} "
                        f"does not match file sha256 {actual_sha[:8]}"
                    )

    return errors


def _git_read_blob(repo_root: str, rel_path: str):
    """Reads exact bytes stored in HEAD for rel_path (POSIX path). Returns (bytes, error)."""
    proc = subprocess.run(
        ["git", "-C", repo_root, "cat-file", "blob", f"HEAD:{rel_path}"],
        capture_output=True,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip()
        return None, err or f"missing blob HEAD:{rel_path}"
    return proc.stdout, ""


def _git_check_text_unset(repo_root: str, rel_path: str) -> bool:
    """Returns True if git check-attr reports text: unset (-text) for rel_path."""
    proc = subprocess.run(
        ["git", "-C", repo_root, "check-attr", "text", "--", rel_path],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return False
    return proc.stdout.strip().endswith(": text: unset")


def validate_git_blob_hashes(repo_root: str) -> list:
    """
    Gate 13: Compares every recorded hash against the exact bytes stored in git HEAD
    (not only the working tree), and confirms every hashed file is marked -text in
    .gitattributes so line endings are never altered on commit or checkout.
    """
    errors = []
    head_proc = subprocess.run(
        ["git", "-C", repo_root, "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
    )
    if head_proc.returncode != 0:
        errors.append("repository is not a git repo with a valid HEAD commit")
        return errors

    checked_attrs = set()

    def _check_attr(rel: str):
        if rel in checked_attrs:
            return
        checked_attrs.add(rel)
        if not _git_check_text_unset(repo_root, rel):
            errors.append(f"gitattributes missing '-text' for hashed file: {rel}")

    sources_dir = Path(repo_root) / "sources"
    if not sources_dir.exists():
        errors.append("sources/ directory missing")
        return errors

    # 1. Timeline JSONL chain, timeline.head.json, and referenced copy_in_force blobs
    for tdir in sorted(sources_dir.glob("*/*/timeline")):
        rel_jsonl = (tdir / "timeline.jsonl").relative_to(repo_root).as_posix()
        rel_head = (tdir / "timeline.head.json").relative_to(repo_root).as_posix()
        _check_attr(rel_jsonl)
        _check_attr(rel_head)
        jsonl_bytes, err = _git_read_blob(repo_root, rel_jsonl)
        if err:
            errors.append(f"{rel_jsonl}: {err}")
            continue
        raw_lines = [ln for ln in jsonl_bytes.decode("utf-8").splitlines() if ln.strip()]
        head_bytes, herr = _git_read_blob(repo_root, rel_head)
        if herr:
            errors.append(f"{rel_head}: {herr}")
        elif not raw_lines:
            errors.append(f"{rel_jsonl}: git blob timeline is empty")
        else:
            try:
                head_data = json.loads(head_bytes.decode("utf-8"))
            except json.JSONDecodeError as je:
                errors.append(f"{rel_head}: invalid JSON in git blob: {je}")
            else:
                if not isinstance(head_data, dict):
                    errors.append(f"{rel_head}: git blob is not a JSON object")
                else:
                    exp_count = head_data.get("row_count")
                    exp_last = head_data.get("last_row_sha256")
                    actual_count = len(raw_lines)
                    actual_last = hashlib.sha256(raw_lines[-1].encode("utf-8")).hexdigest()
                    if isinstance(exp_count, bool) or not isinstance(exp_count, int) or exp_count != actual_count:
                        errors.append(
                            f"{rel_head}: git blob row_count mismatch "
                            f"(head={exp_count}, timeline={actual_count})"
                        )
                    if not isinstance(exp_last, str) or exp_last.lower() != actual_last.lower():
                        errors.append(
                            f"{rel_head}: git blob last_row_sha256 mismatch "
                            f"(head={exp_last}, timeline={actual_last})"
                        )
        prev_line = None
        for idx, line in enumerate(raw_lines, 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as je:
                errors.append(f"{rel_jsonl}:{idx}: invalid JSON in git blob: {je}")
                break
            expected_prev = None if prev_line is None else hashlib.sha256(prev_line.encode("utf-8")).hexdigest()
            if row.get("prev_row_sha256") != expected_prev:
                errors.append(
                    f"{rel_jsonl}:{idx}: git blob hash chain broken "
                    f"(expected {expected_prev}, got {row.get('prev_row_sha256')})"
                )
            prev_line = line

            copy_rel = row.get("copy_in_force")
            row_sha = row.get("public_copy_sha256") or row.get("sha256")
            if copy_rel:
                _check_attr(copy_rel)
                cbytes, cerr = _git_read_blob(repo_root, copy_rel)
                if cerr:
                    errors.append(f"{rel_jsonl}:{idx}: git blob missing for copy_in_force {copy_rel}: {cerr}")
                elif row_sha:
                    actual_sha = hashlib.sha256(cbytes).hexdigest()
                    if actual_sha.lower() != str(row_sha).lower():
                        errors.append(
                            f"{rel_jsonl}:{idx}: git blob sha256 mismatch for {copy_rel} "
                            f"(expected {row_sha}, got {actual_sha})"
                        )

        # 2. All timeline robots/policy copy blobs match _<sha8>.txt suffix
        for sub in ("robots", "policy"):
            subdir = tdir / sub
            if not subdir.is_dir():
                continue
            for copy_file in sorted(subdir.glob("*.txt")):
                rel_copy = copy_file.relative_to(repo_root).as_posix()
                _check_attr(rel_copy)
                cbytes, cerr = _git_read_blob(repo_root, rel_copy)
                if cerr:
                    errors.append(f"{rel_copy}: {cerr}")
                    continue
                actual_sha = hashlib.sha256(cbytes).hexdigest()
                m = re.search(r"_([0-9a-fA-F]{8})\.txt$", copy_file.name)
                if not m:
                    errors.append(f"{rel_copy}: filename missing _<sha8>.txt suffix")
                elif m.group(1).lower() != actual_sha[:8].lower():
                    errors.append(
                        f"{rel_copy}: git blob hash prefix {actual_sha[:8]} "
                        f"does not match filename suffix {m.group(1)}"
                    )

    # 3. authority.yaml cached HTML blobs
    for auth_file in sorted(Path(repo_root).glob("*/authority.yaml")):
        rel_auth = auth_file.relative_to(repo_root).as_posix()
        try:
            auth_data = yaml.safe_load(auth_file.read_text(encoding="utf-8")) or {}
        except Exception as e:
            errors.append(f"{rel_auth}: YAML parse error: {e}")
            continue
        for blk_name in ("zoning_office", "legislative_body"):
            blk = auth_data.get(blk_name)
            if not isinstance(blk, dict):
                continue
            sha = str(blk.get("source_sha256") or "").strip()
            if not sha:
                continue
            rel_cached = f".cache/{sha}.html"
            _check_attr(rel_cached)
            cbytes, cerr = _git_read_blob(repo_root, rel_cached)
            if cerr:
                errors.append(f"{rel_auth}.{blk_name}: git blob missing for {rel_cached}: {cerr}")
                continue
            actual_sha = hashlib.sha256(cbytes).hexdigest()
            if actual_sha.lower() != sha.lower():
                errors.append(
                    f"{rel_auth}.{blk_name}: git blob sha256 mismatch for {rel_cached} "
                    f"(expected {sha}, got {actual_sha})"
                )

    # 4. ZDO index.json section text blobs
    for idx_file in sorted(sources_dir.glob("*/*/zdo/index.json")):
        rel_idx = idx_file.relative_to(repo_root).as_posix()
        try:
            idx_data = json.loads(idx_file.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"{rel_idx}: JSON parse error: {e}")
            continue
        st_code = idx_file.parents[2].name
        jur_slug = idx_file.parents[1].name
        for sec in idx_data.get("sections", []):
            if not isinstance(sec, dict):
                continue
            num = str(sec.get("number") or "").strip()
            sha = str(sec.get("sha256") or "").strip()
            if not num or not sha:
                continue
            rel_sec = f"sources/{st_code}/{jur_slug}/zdo/sections/{num}.txt"
            _check_attr(rel_sec)
            cbytes, cerr = _git_read_blob(repo_root, rel_sec)
            if cerr:
                errors.append(f"{rel_idx}: git blob missing for {rel_sec}: {cerr}")
                continue
            actual_sha = hashlib.sha256(cbytes).hexdigest()
            if actual_sha.lower() != sha.lower():
                errors.append(
                    f"{rel_idx}: git blob sha256 mismatch for {rel_sec} "
                    f"(expected {sha}, got {actual_sha})"
                )

    # 5. Committed source_captures/*.txt match git blobs byte-for-byte
    for cap_file in sorted(sources_dir.glob("*/*/zdo/source_captures/*.txt")):
        rel_cap = cap_file.relative_to(repo_root).as_posix()
        _check_attr(rel_cap)
        cbytes, cerr = _git_read_blob(repo_root, rel_cap)
        if cerr:
            errors.append(f"{rel_cap}: {cerr}")
            continue
        if cbytes != cap_file.read_bytes():
            errors.append(f"{rel_cap}: working-tree bytes differ from git blob HEAD:{rel_cap}")

    # 6. Health watch terms copy and SHA-256 file carry -text and match HEAD blob + working tree
    rel_hwt = "sources/health_watch_terms.yaml"
    rel_hwt_sha = "sources/health_watch_terms.sha256"
    _check_attr(rel_hwt)
    _check_attr(rel_hwt_sha)
    hwt_blob, hwt_err = _git_read_blob(repo_root, rel_hwt)
    hwt_sha_blob, hwt_sha_err = _git_read_blob(repo_root, rel_hwt_sha)
    if hwt_err:
        errors.append(f"{rel_hwt}: {hwt_err}")
    if hwt_sha_err:
        errors.append(f"{rel_hwt_sha}: {hwt_sha_err}")
    if not hwt_err and not hwt_sha_err:
        m_sha = re.match(r"^([0-9a-fA-F]{64})\b", hwt_sha_blob.decode("utf-8", errors="ignore").strip())
        if not m_sha:
            errors.append(f"{rel_hwt_sha}: invalid SHA-256 format in git blob")
        else:
            exp_hwt_sha = m_sha.group(1).lower()
            actual_hwt_blob_sha = hashlib.sha256(hwt_blob).hexdigest().lower()
            if actual_hwt_blob_sha != exp_hwt_sha:
                errors.append(f"{rel_hwt}: git blob sha256 mismatch (expected {exp_hwt_sha}, got {actual_hwt_blob_sha})")
            hwt_wt = Path(repo_root) / rel_hwt
            if hwt_wt.is_file():
                actual_hwt_wt_sha = hashlib.sha256(hwt_wt.read_bytes()).hexdigest().lower()
                if actual_hwt_wt_sha != exp_hwt_sha:
                    errors.append(f"{rel_hwt}: working-tree sha256 mismatch (expected {exp_hwt_sha}, got {actual_hwt_wt_sha})")

    return errors


def validate_no_county_images(repo_root: str) -> list:
    """
    Gate 12: Fails if any raster image exists in the repository (outside .git/.cache)
    or if any SVG exists outside the allowed Enacted docs/readme/ assets or mentions 'clackamas'.
    """
    errors = []
    skip_dirs = {".git", ".cache", "node_modules", "dist", "__pycache__", ".pytest_cache"}
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in files:
            fpath = Path(root) / fname
            rel = fpath.relative_to(repo_root).as_posix()
            low = fname.lower()
            if low.endswith(RASTER_IMAGE_EXTS):
                errors.append(f"disallowed raster image in repo: {rel}")
            elif low.endswith(".svg"):
                if rel not in ALLOWED_README_SVGS:
                    errors.append(f"disallowed SVG outside docs/readme/: {rel}")
                else:
                    try:
                        txt = fpath.read_text(encoding="utf-8", errors="ignore").lower()
                        if "clackamas" in txt:
                            errors.append(f"SVG mentions county name 'clackamas': {rel}")
                    except Exception as exc:
                        errors.append(f"could not read SVG {rel}: {exc}")
    return errors


def get_verify_crawler() -> EnactedCrawler:
    """Return EnactedCrawler for verification suite."""
    if "VERIFY_CRAWLER_INTERVAL" in os.environ:
        return EnactedCrawler(min_interval=float(os.environ["VERIFY_CRAWLER_INTERVAL"]))
    return EnactedCrawler()


def fetch_corpus_url(crawler: EnactedCrawler, url: str, timeout: int = 25, retries: int = 1):
    """
    On a timeout, connection error (status_code == 0 or exception) or 5xx, retry once.
    If still failing, return ('unreachable', status_code, b"", err).
    For client errors (404, 410, etc.) or unfollowed 3xx, return ('http_error', status_code, b"", err) immediately.
    For 200, return ('ok', status_code, body, "").
    If robots.txt disallows, return ('robots_disallowed', status_code, b"", err).
    """
    for attempt in range(retries + 1):
        try:
            allowed, status_code, data, err = crawler.fetch(url, timeout=timeout)
            if not allowed:
                return "robots_disallowed", status_code, data, err
            if status_code == 200:
                return "ok", status_code, data, err
            if 200 < status_code < 500:
                return "http_error", status_code, data, err
            if attempt < retries:
                time.sleep(1.0)
                continue
            return "unreachable", status_code, data, err
        except Exception as exc:
            if attempt < retries:
                time.sleep(1.0)
                continue
            return "unreachable", 0, b"", str(exc)


def _load_capture_index(capture_dir: str) -> dict:
    """Loads URL -> {status_code, body_path, sha256} map from a capture folder."""
    manifest_path = Path(capture_dir) / "manifest.json"
    if not manifest_path.is_file():
        return {}
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    out = {}
    for url, meta in data.get("responses", {}).items():
        out[url] = meta
    return out


def run_verification(
    repo_root: str = REPO_ROOT,
    mode: str = "offline",
    from_capture: str = None,
    crawler: EnactedCrawler = None,
) -> int:
    """
    Runs the corpus integrity verification suite.
    Modes:
      - 'offline' (default): uses only files inside repo_root; makes zero network requests
        and never reads any private capture folder. Gates requiring live fetches or raw
        source payloads not stored in the repository are explicitly listed as 'not run offline'.
      - 'capture': checks Gate 3/4 against an explicit --from-capture directory (zero network).
      - 'live': explicitly fetches cited source URLs; unreachable/robots-disallowed fails (exit 1).
    """
    if mode not in ("offline", "capture", "live"):
        raise ValueError(f"Unsupported verification mode: {mode}")

    capture_index = _load_capture_index(from_capture) if (mode == "capture" and from_capture) else {}
    repo_name = os.path.basename(os.path.abspath(repo_root))

    print("===============================================================")
    print("  ENACTED / CORPUS RECORD INTEGRITY VERIFICATION SUITE")
    print(f"  Target Repository: {repo_name}")
    if mode == "offline":
        print("  Mode: offline (default; repository files only, zero network)")
    elif mode == "capture":
        print("  Mode: offline (--from-capture)")
    else:
        print("  Mode: live (--live; network access enabled)")
    print("===============================================================\n")

    failed_checks = 0
    gates_run_offline = []
    gates_not_run_offline = []
    if mode == "live":
        crawler = crawler if crawler is not None else get_verify_crawler()
    else:
        crawler = None
    robots_skipped_by_host = {}

    # Discover all records
    records = []
    jurisdiction_dirs = set()

    for root, dirs, files in os.walk(repo_root):
        parts = os.path.relpath(root, repo_root).split(os.sep)
        if any(p in (".git", ".cache", "_quarantine_unverified", "node_modules", "dist", ".github", "__pycache__", "tests", ".pytest_cache", "status", "sources", "verification") for p in parts):
            continue

        if root != repo_root:
            rel = os.path.relpath(root, repo_root)
            top_dir = rel.split(os.sep)[0]
            if top_dir not in IGNORE_DIRS:
                jurisdiction_dirs.add(top_dir)

        for f in files:
            if f.endswith(".md") and f not in ("README.md", "README-dev.md", "PROVENANCE.md", "SUMMARY.md", "SOURCING_BLOCKED.md"):
                fpath = os.path.join(root, f)
                with open(fpath, "r", encoding="utf-8") as rf:
                    content = rf.read()
                parts_content = content.split("---", 2)
                if len(parts_content) >= 3:
                    try:
                        fm = yaml.safe_load(parts_content[1])
                        records.append({
                            "path": fpath,
                            "rel_path": os.path.relpath(fpath, repo_root).replace(os.sep, "/"),
                            "fm": fm or {},
                            "body": parts_content[2].strip(),
                        })
                    except Exception as e:
                        print(f"FAIL parsing frontmatter in {fpath}: {e}")
                        failed_checks += 1

    print(f"Loaded {len(records)} records across {len(jurisdiction_dirs)} jurisdictions in {repo_name}.")
    if len(records) == 0:
        print("FAIL: Zero records found in repository!")
        return 1

    # -------------------------------------------------------------
    # GATE 1: Quarantine Resolution & Zero Unverified
    # -------------------------------------------------------------
    print("\n[GATE 1] Quarantine Resolution & Zero Unverified:")
    q_dir = os.path.join(repo_root, "_quarantine_unverified")
    if os.path.exists(q_dir) and os.listdir(q_dir):
        print("  FAIL: _quarantine_unverified directory present and not empty.")
        failed_checks += 1
    else:
        print("  PASS: Quarantine directory absent or completely resolved.")
    gates_run_offline.append("Gate 1 (Quarantine Resolution & Zero Unverified)")

    # -------------------------------------------------------------
    # GATE 2: Banned Phrases, Advocacy Terms & Null Leakage
    # -------------------------------------------------------------
    print("\n[GATE 2] Banned Phrases, Advocacy Terms & Null Leakage:")
    banned_hits = 0
    for r in records:
        content = open(r["path"], "r", encoding="utf-8").read()
        clean = re.sub(r"```(?:diff|text)?\s*\n.*?\n```", "", content, flags=re.DOTALL)
        clean = clean.replace("This repository records the enacted law. It does not advise, approve, determine, or certify anything.", "")
        clean_lower = clean.lower()

        for bp in BANNED_PHRASES:
            if re.search(r"\b" + re.escape(bp) + r"\b", clean_lower):
                print(f"  FAIL: {r['rel_path']} contains banned phrase '{bp}'")
                banned_hits += 1

        for idx, line in enumerate(clean.splitlines(), 1):
            if re.search(r":\s*None\b", line):
                print(f"  FAIL: {r['rel_path']}:{idx} contains unhandled 'None'")
                banned_hits += 1

    if banned_hits > 0:
        failed_checks += banned_hits
    else:
        print("  PASS: Zero banned phrases, advocacy terms, or unhandled 'None' values detected.")
    gates_run_offline.append("Gate 2 (Banned Phrases, Advocacy Terms & Null Leakage)")

    # -------------------------------------------------------------
    # GATE 3: Sourcing Blocklist & Primary Source Liveness
    # -------------------------------------------------------------
    print("\n[GATE 3] Sourcing Blocklist & Primary Source Liveness:")
    checked_urls = set()
    gate3_blocklist_errs = 0
    for r in records:
        fm = r["fm"]
        url = fm.get("primary_source_url") or fm.get("source_pdf")
        if not url:
            print(f"  FAIL: {r['rel_path']} missing primary_source_url")
            failed_checks += 1
            gate3_blocklist_errs += 1
            continue

        for bl in BLOCKLISTED_DOMAINS:
            if bl in url.lower():
                print(f"  FAIL: {r['rel_path']} uses blocklisted aggregator {bl}")
                failed_checks += 1
                gate3_blocklist_errs += 1

        if url not in checked_urls:
            checked_urls.add(url)
            if mode == "offline":
                continue

            if mode == "capture":
                meta = capture_index.get(url)
                if not meta:
                    print(f"  FAIL: {url} missing from capture manifest")
                    failed_checks += 1
                elif meta.get("status_code") == 200:
                    print(f"  PASS (capture): HTTP 200 OK: {url}")
                else:
                    print(f"  FAIL (capture): {url} status {meta.get('status_code')}")
                    failed_checks += 1
                continue

            # mode == "live": unreachable or robots_disallowed MUST fail (never exit 0)
            if not crawler.can_fetch(url):
                host = urlparse(url).netloc.lower()
                robots_skipped_by_host[host] = robots_skipped_by_host.get(host, 0) + 1
                print(f"  FAIL: not fetched: robots ({url})")
                failed_checks += 1
                continue

            status, status_code, body, err = fetch_corpus_url(crawler, url, timeout=25)
            if status == "robots_disallowed":
                host = urlparse(url).netloc.lower()
                robots_skipped_by_host[host] = robots_skipped_by_host.get(host, 0) + 1
                print(f"  FAIL: not fetched: robots ({url})")
                failed_checks += 1
                continue
            elif status == "unreachable":
                print(f"  FAIL: source unreachable at gate time ({status_code}): {url} ({err})")
                failed_checks += 1
                continue
            elif status == "ok":
                print(f"  PASS: HTTP {status_code} OK: {url}")
            else:
                print(f"  FAIL: {url} returned {status_code} ({err})")
                failed_checks += 1

    if gate3_blocklist_errs == 0:
        print(f"  PASS (offline): Sourcing blocklist check clean across {len(checked_urls)} unique URL(s).")
    gates_run_offline.append("Gate 3 (Sourcing Blocklist)")
    if mode == "offline":
        print("  NOT RUN OFFLINE: Gate 3 (Primary Source HTTP 200 Liveness) — live HTTP check requires --live.")
        gates_not_run_offline.append("Gate 3 (Primary Source HTTP 200 Liveness)")

    # -------------------------------------------------------------
    # GATE 4: Cryptographic SHA-256 Source Re-Hash
    # -------------------------------------------------------------
    print("\n[GATE 4] Cryptographic SHA-256 Source Re-Hash:")
    cache_dir = os.path.join(repo_root, ".cache", "pdf_cache")
    if mode != "offline":
        os.makedirs(cache_dir, exist_ok=True)
    gate4_unchecked_offline = 0

    for r in records:
        fm = r["fm"]
        expected_sha = fm.get("source_sha256")
        src_url = fm.get("source_pdf") or fm.get("primary_source_url")

        if not expected_sha or not src_url:
            print(f"  FAIL: {r['rel_path']} missing source_sha256 or primary_source_url")
            failed_checks += 1
            continue

        if not re.fullmatch(r"[0-9a-fA-F]{64}", str(expected_sha).strip()):
            print(f"  FAIL: {r['rel_path']} has invalid source_sha256 format: {expected_sha}")
            failed_checks += 1
            continue

        cache_file = os.path.join(cache_dir, f"{expected_sha}.bin")
        data = None
        if mode == "offline":
            gate4_unchecked_offline += 1
            continue
        if os.path.exists(cache_file):
            with open(cache_file, "rb") as cf:
                data = cf.read()
        elif mode == "capture":
            meta = capture_index.get(src_url)
            if meta and meta.get("body_file"):
                cap_file = os.path.join(from_capture, meta["body_file"])
                if os.path.isfile(cap_file):
                    data = Path(cap_file).read_bytes()
            if data is None:
                print(f"  FAIL: {r['rel_path']} source bytes not found in .cache or capture")
                failed_checks += 1
                continue
        else:
            # mode == "live": unreachable or robots_disallowed MUST fail (never exit 0)
            if not crawler.can_fetch(src_url):
                host = urlparse(src_url).netloc.lower()
                robots_skipped_by_host[host] = robots_skipped_by_host.get(host, 0) + 1
                print(f"  FAIL: not fetched: robots ({src_url})")
                failed_checks += 1
                continue
            status, status_code, body, err = fetch_corpus_url(crawler, src_url, timeout=30)
            if status == "robots_disallowed":
                host = urlparse(src_url).netloc.lower()
                robots_skipped_by_host[host] = robots_skipped_by_host.get(host, 0) + 1
                print(f"  FAIL: not fetched: robots ({src_url})")
                failed_checks += 1
                continue
            if status == "unreachable":
                print(f"  FAIL: source unreachable at gate time ({status_code}): {src_url} ({err})")
                failed_checks += 1
                continue
            if status != "ok":
                print(f"  FAIL: Could not download {src_url}: HTTP {status_code} ({err})")
                failed_checks += 1
                continue
            data = body
            with open(cache_file, "wb") as cf:
                cf.write(data)

        if data is not None:
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                print(f"  FAIL: {r['rel_path']} hash mismatch! Expected {expected_sha}, got {actual_sha}")
                failed_checks += 1
            else:
                print(f"  PASS: SHA-256 match ({expected_sha[:12]}...): {r['rel_path']}")

    if mode == "offline":
        print(
            f"  NOT RUN OFFLINE: Gate 4 (Cryptographic SHA-256 Source Re-Hash) — "
            f"{gate4_unchecked_offline} record(s) lack raw cached payload in repo; requires --live or --from-capture."
        )
        gates_not_run_offline.append("Gate 4 (Cryptographic SHA-256 Source Re-Hash)")

    # -------------------------------------------------------------
    # GATE 5: Date-Role Chronological Sanity
    # -------------------------------------------------------------
    print("\n[GATE 5] Date-Role Chronological Sanity:")
    for r in records:
        fm = r["fm"]
        intro = fm.get("introduced_date")
        enact = fm.get("enacted_date")
        if intro and enact and str(intro) > str(enact):
            print(f"  FAIL: {r['rel_path']} introduced ({intro}) after enacted ({enact})")
            failed_checks += 1
        else:
            print(f"  PASS: Date chronology sound: {r['rel_path']}")
    gates_run_offline.append("Gate 5 (Date-Role Chronological Sanity)")

    # -------------------------------------------------------------
    # GATE 6: Frontmatter Schema Completeness
    # -------------------------------------------------------------
    print("\n[GATE 6] Frontmatter Schema Completeness:")
    schema_errs = 0
    for r in records:
        fm = r["fm"]
        rel = r["rel_path"]
        for field in (
            "record_type", "instrument_type", "topic", "jurisdiction",
            "jurisdiction_name", "legislative_body", "title", "action_status",
            "primary_source_url", "source_sha256", "source_fetched_at",
            "source_credit", "official_text_note",
        ):
            if not fm.get(field):
                print(f"  FAIL: {rel} missing required field '{field}'")
                schema_errs += 1

        has_ident = any(fm.get(k) for k in ("bill_number", "act_number", "zta_number", "ordinance_number", "instrument_number", "code_section"))
        if not has_ident:
            print(f"  FAIL: {rel} missing legislative identifier")
            schema_errs += 1

    # Part 1.B.5: Zero records from needs_review.json may exist as published ordinance records
    nr_path = os.path.join(repo_root, "sources", "or", "clackamas", "zdo", "needs_review.json")
    if os.path.isfile(nr_path):
        nr_data = json.loads(Path(nr_path).read_text(encoding="utf-8"))
        nr_ords = {
            str(item.get("ordinance_number")).upper()
            for item in nr_data.get("items", [])
            if item.get("ordinance_number")
        }
        for r in records:
            onum = str(r["fm"].get("ordinance_number") or "").upper()
            if onum and onum in nr_ords:
                print(f"  FAIL: {r['rel_path']} corresponds to needs_review.json ordinance {onum}")
                schema_errs += 1

    # Health watch terms gate: no published record may carry an unreviewed health watch term
    try:
        from scripts.poll_clackamas import load_health_watch_terms, find_health_watch_hits
        watch_terms = load_health_watch_terms(Path(repo_root))
        for r in records:
            fm = r["fm"]
            rel = r["rel_path"]
            hr = fm.get("health_related_record")
            if isinstance(hr, dict):
                if hr.get("value") is not True:
                    print(f"  FAIL: {rel} has invalid health_related_record (only value: true is valid)")
                    schema_errs += 1
                continue
            hwr = fm.get("health_watch_reviewed")
            reviewed_terms = set()
            if isinstance(hwr, dict) and hwr.get("decision") == "not_health_related":
                reviewed_terms = {str(t).lower() for t in hwr.get("terms", [])}
            raw_md = Path(r["path"]).read_text(encoding="utf-8", errors="ignore")
            hits = find_health_watch_hits(fm, raw_md, watch_terms)
            uncovered = [(t, lno, ltxt) for t, lno, ltxt in hits if t.lower() not in reviewed_terms]
            for term, lno, _ltxt in uncovered:
                print(f"  FAIL: {rel}:{lno} matches unreviewed health watch term '{term}'")
                schema_errs += 1
    except Exception as exc:
        print(f"  FAIL: health watch terms check error: {exc}")
        schema_errs += 1

    if schema_errs > 0:
        failed_checks += schema_errs
    else:
        print(f"  PASS: 100% of {len(records)} records comply with frontmatter schema.")
    gates_run_offline.append("Gate 6 (Frontmatter Schema Completeness)")

    # -------------------------------------------------------------
    # GATE 7: Corpus-First Backing & Jurisdiction Completeness
    # -------------------------------------------------------------
    print("\n[GATE 7] Corpus-First Backing & Jurisdiction Completeness:")
    for jdir in sorted(jurisdiction_dirs):
        jpath = os.path.join(repo_root, jdir)
        md_files = []
        for root, _, files in os.walk(jpath):
            for f in files:
                if f.endswith(".md"):
                    md_files.append(f)

        if not md_files:
            print(f"  FAIL: Jurisdiction directory '{jdir}' is completely empty!")
            failed_checks += 1
        elif "SOURCING_BLOCKED.md" in md_files:
            sb_path = os.path.join(jpath, "SOURCING_BLOCKED.md")
            with open(sb_path, "r", encoding="utf-8") as sbf:
                sbc = sbf.read()
            if "Evaluation Timestamp:" in sbc and "BLOCKED" in sbc:
                print(f"  PASS: Jurisdiction '{jdir}': Valid documented SOURCING_BLOCKED state.")
            else:
                print(f"  FAIL: Jurisdiction '{jdir}' SOURCING_BLOCKED.md missing evaluation timestamp or status.")
                failed_checks += 1
        else:
            rec_count = len([f for f in md_files if f not in ("README.md", "README-dev.md", "PROVENANCE.md", "SUMMARY.md")])
            print(f"  PASS: Jurisdiction '{jdir}': Populated with {rec_count} record(s).")
    gates_run_offline.append("Gate 7 (Corpus-First Backing & Jurisdiction Completeness)")

    # -------------------------------------------------------------
    # GATE 8: Publication Readiness & Staging Cleanliness
    # -------------------------------------------------------------
    print("\n[GATE 8] Publication Readiness & Staging Cleanliness:")
    lic_path = os.path.join(repo_root, "LICENSE")
    lic_data_path = os.path.join(repo_root, "LICENSE-DATA")
    if not os.path.exists(lic_path) or not os.path.exists(lic_data_path):
        print("  FAIL: LICENSE (MIT, code) or LICENSE-DATA (CC0 1.0, records) missing.")
        failed_checks += 1
    else:
        with open(lic_path, "r", encoding="utf-8") as f:
            lic = f.read()
        with open(lic_data_path, "r", encoding="utf-8") as f:
            lic_data = f.read()
        if not lic.startswith("MIT License") or "Copyright (c) 2026 Swapp Technologies LLC" not in lic:
            print("  FAIL: LICENSE is not the MIT licence with the Swapp Technologies LLC notice.")
            failed_checks += 1
        elif "CC0 1.0 Universal" not in lic_data:
            print("  FAIL: LICENSE-DATA is not the CC0 1.0 Universal legal code.")
            failed_checks += 1
        else:
            print("  PASS: LICENSE is MIT (code) and LICENSE-DATA is CC0 1.0 (records).")

    readme_path = os.path.join(repo_root, "README.md")
    if not os.path.exists(readme_path):
        print("  FAIL: README.md missing.")
        failed_checks += 1
    else:
        with open(readme_path, "r", encoding="utf-8") as f:
            readme = f.read()
        expected_posture = "This repository records the enacted law. It does not advise, approve, determine, or certify anything."
        if expected_posture not in readme:
            print("  FAIL: README.md missing required statutory posture line.")
            failed_checks += 1
        else:
            print("  PASS: README.md carries exact statutory posture line.")
        if "LICENSE-DATA" not in readme or "CC0 1.0" not in readme or "MIT" not in readme:
            print("  FAIL: README.md does not say which files are CC0 1.0 and which are MIT.")
            failed_checks += 1
        else:
            print("  PASS: README.md names both licences and what each covers.")

    forbidden_hits = 0
    binary_extensions = ('.pdf', '.bin', '.png', '.jpg', '.jpeg', '.gif', '.ico', '.woff', '.woff2', '.ttf', '.pyc')
    for root, dirs, files in os.walk(repo_root):
        if any(p in (".git", ".cache", "node_modules", "dist", "__pycache__", ".pytest_cache") for p in root.split(os.sep)):
            continue
        for f in files:
            if f in (".git", "verify_corpus_integrity.py") or f.lower().endswith(binary_extensions):
                continue
            fpath = os.path.join(root, f)
            relpath = os.path.relpath(fpath, repo_root).replace(os.sep, "/")
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as tf:
                    lines = tf.readlines()
                for line_idx, line in enumerate(lines, 1):
                    for pat, desc in FORBIDDEN_PATTERNS:
                        if pat.search(line):
                            print(f"  FAIL: Forbidden string '{desc}' in {relpath}:{line_idx}")
                            forbidden_hits += 1
            except Exception:
                pass

    if forbidden_hits > 0:
        failed_checks += forbidden_hits
    else:
        print("  PASS: Zero forbidden strings found across all staged files.")
    gates_run_offline.append("Gate 8 (Publication Readiness & Staging Cleanliness)")

    # -------------------------------------------------------------
    # GATE 9: Verified "Who To Ask" Authority Contacts Gate
    # -------------------------------------------------------------
    print("\n[GATE 9] Verified 'Who To Ask' Authority Contacts Gate:")
    auth_cache_dir = os.path.join(repo_root, ".cache")
    for jur in COVERED_OR_JURISDICTIONS:
        auth_file = os.path.join(repo_root, jur, "authority.yaml")
        if not os.path.isfile(auth_file):
            print(f"  FAIL: Covered jurisdiction '{jur}' is missing authority.yaml!")
            failed_checks += 1
            continue
        errs = validate_authority_file(auth_file, auth_cache_dir)
        if errs:
            for err in errs:
                print(f"  FAIL: {err}")
                failed_checks += 1
        else:
            print(f"  PASS: {jur}: authority.yaml contact integrity ok.")
    gates_run_offline.append("Gate 9 (Verified 'Who To Ask' Authority Contacts)")

    # -------------------------------------------------------------
    # CHECK 10: Field Accuracy Verification Audit
    # -------------------------------------------------------------
    print("\n[CHECK 10] Field Accuracy Verification Audit:")
    try:
        from scripts.check_field_accuracy import run_field_accuracy_check
        fa_res = run_field_accuracy_check(repo_root)
        if fa_res != 0:
            print("  FAIL: Field accuracy check failed!")
            failed_checks += 1
        else:
            print("  PASS: Field accuracy audit completed.")
    except Exception as e:
        print(f"  FAIL: Error executing field accuracy check: {e}")
        failed_checks += 1
    gates_run_offline.append("Gate 10 (Field Accuracy Verification Audit)")

    # -------------------------------------------------------------
    # GATE 11: Timeline Hash Chain & Copy Hash Verification
    # -------------------------------------------------------------
    print("\n[GATE 11] Timeline Hash Chain & Copy Integrity:")
    tl_errors = validate_timeline_integrity(repo_root)
    if tl_errors:
        for err in tl_errors:
            print(f"  FAIL: {err}")
            failed_checks += 1
    else:
        print("  PASS: Timeline hash chain, head file, and every copy match SHA-256.")
    gates_run_offline.append("Gate 11 (Timeline Hash Chain, Head File & Copy Integrity)")

    # -------------------------------------------------------------
    # GATE 12: Zero County Images in Repo
    # -------------------------------------------------------------
    print("\n[GATE 12] Zero County Images in Repository:")
    img_errors = validate_no_county_images(repo_root)
    if img_errors:
        for err in img_errors:
            print(f"  FAIL: {err}")
            failed_checks += 1
    else:
        print("  PASS: Zero county images or disallowed SVGs in repository.")
    gates_run_offline.append("Gate 12 (Zero County Images in Repository)")

    # -------------------------------------------------------------
    # GATE 13: Git-Stored Blob Hash & .gitattributes -text Integrity
    # -------------------------------------------------------------
    print("\n[GATE 13] Git-Stored Blob Hash & .gitattributes -text Integrity:")
    git_errors = validate_git_blob_hashes(repo_root)
    if git_errors:
        for err in git_errors:
            print(f"  FAIL: {err}")
            failed_checks += 1
    else:
        print("  PASS: All recorded hashes match git-stored HEAD blobs and carry -text.")
    gates_run_offline.append("Gate 13 (Git-Stored Blob Hash & .gitattributes -text Integrity)")

    if robots_skipped_by_host:
        print("\nRobots.txt Skipped URLs by Host:")
        for host, count in sorted(robots_skipped_by_host.items()):
            print(f"  - {host}: {count} URL(s) skipped")

    if mode == "offline":
        print("\nGates run offline:")
        for g in gates_run_offline:
            print(f"  - {g}")
        print("\nNot run offline:")
        for g in gates_not_run_offline:
            print(f"  - {g}: not run offline")

    print("\n===============================================================")
    if failed_checks == 0:
        if mode == "offline":
            summary = (
                f"13-gate suite (offline): {len(gates_run_offline)} checks ran offline "
                f"(Gates 1, 2, 3 blocklist, 5-13); {len(gates_not_run_offline)} live-only "
                f"check(s) not run offline (Gate 3 HTTP liveness, Gate 4 raw source SHA-256 re-hash)"
            )
            print(f"  GATE_SUMMARY: {summary}")
            print(f"  OFFLINE VERIFICATION PASSED ({len(gates_not_run_offline)} live-only check(s) not run offline) ({repo_name})")
        else:
            summary = "13-gate suite: all 13 verification gates passed"
            print(f"  GATE_SUMMARY: {summary}")
            print(f"  ALL 13 CORPUS INTEGRITY VERIFICATION GATES PASSED! ({repo_name})")
        print("===============================================================\n")
        return 0
    else:
        print(f"  VERIFICATION FAILED: {failed_checks} CHECK(S) FAILED! ({repo_name})")
        print("===============================================================\n")
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Enacted Oregon Corpus Integrity Verification Suite")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--offline",
        action="store_true",
        help="Validate using only files in the repository with zero network requests (default).",
    )
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Explicitly fetch cited source URLs live (no automatic workflow uses this flag).",
    )
    mode_group.add_argument(
        "--from-capture",
        dest="from_capture",
        default=None,
        help="Validate Gate 3/4 against a local capture folder without network calls.",
    )
    args = parser.parse_args(argv)

    if args.live:
        mode = "live"
    elif args.from_capture:
        mode = "capture"
    else:
        mode = "offline"

    sys.exit(run_verification(repo_root=REPO_ROOT, mode=mode, from_capture=args.from_capture))


if __name__ == "__main__":
    main()
