#!/usr/bin/env python3
"""
scripts/check_field_accuracy.py
Automated Field-Accuracy Verification Audit & Sidecar Generator for Oregon Legislative Records.
Swapp Technologies LLC (Maryland) - Enacted Project

Checks displayed fields of legislative records against their locally saved primary source documents
in report-only mode and generates verification/field_accuracy.json.
"""

import os
import sys
import json
import re
import html as html_mod
from urllib.parse import urlparse
from datetime import datetime, timezone, date
import yaml

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

MIN_TOTAL_CHARS = 200
MIN_CHARS_PER_PAGE = 50.0

DATE_RENDERINGS_LIST = [
    "YYYY-MM-DD",
    "MM/DD/YYYY",
    "M/D/YYYY",
    "M/DD/YYYY",
    "MM/D/YYYY",
    "Month D, YYYY",
    "Month DD, YYYY",
    "Mon D, YYYY",
    "Mon. D, YYYY",
    "Mon DD, YYYY",
    "Mon. DD, YYYY",
    "D Month YYYY",
    "DD Month YYYY",
    "D Mon YYYY",
    "D Mon. YYYY",
    "Month YYYY",
    "Mon YYYY",
    "Mon. YYYY",
]

NARRATIVE_PATTERNS = [
    (r"\b\d+\s+days\s+(?:from|after|following)[^.\n\)]*", "interval calculation (e.g. '45 days from...')"),
    (r"\bwithin\s+\d+\s+days\b[^.\n\)]*", "interval calculation (e.g. 'within X days')"),
    (r"\bunanimously\s+passed\b[^.\n\)]*", "voting characterisation ('unanimously passed')"),
    (r"\bunanimously\s+adopted\b[^.\n\)]*", "voting characterisation ('unanimously adopted')"),
    (r"\bpassed\s+unanimously\b[^.\n\)]*", "voting characterisation ('passed unanimously')"),
    (r"\badopted\s+unanimously\b[^.\n\)]*", "voting characterisation ('adopted unanimously')"),
    (r"\bby\s+a\s+vote\s+of\b[^.\n\)]*", "voting tally characterisation ('by a vote of')"),
    (r"\bwithout\s+amendment\b[^.\n\)]*", "amendment characterisation ('without amendment')"),
    (r"\bwith\s+(?:adopted\s+)?amendments?\b[^.\n\)]*", "amendment characterisation ('with amendments')"),
    (r"\bveto\s+overridden\b[^.\n\)]*", "legislative action ('veto overridden')"),
    (r"\bline[- ]item\s+veto\b[^.\n\)]*", "legislative action ('line-item veto')"),
    (r"\bnot\s+enacted\s+as\s+law\b[^.\n\)]*", "status characterisation ('not enacted as law')"),
    (r"\bpending\s+(?:council|committee)\s+review\b[^.\n\)]*", "status characterisation ('pending review')"),
]


def normalize_ws(s):
    """Collapses all whitespace sequences to a single space."""
    return " ".join(str(s).split())


def extract_sha_from_path(sf_path: str) -> str:
    """Extracts a 64-character hex sha256 from a cached file path or returns empty string."""
    if not sf_path:
        return ""
    base = os.path.basename(sf_path)
    name_without_ext = base.split('.')[0]
    if len(name_without_ext) == 64 and all(c in '0123456789abcdefABCDEF' for c in name_without_ext):
        return name_without_ext.lower()
    return ""


def get_host_for_sha(fm: dict, sha: str) -> str:
    """Pairs a cached file's sha256 with the corresponding record field URL."""
    if not sha or not isinstance(fm, dict):
        return "unmatched"
    target_sha = str(sha).strip().lower()

    if str(fm.get('source_sha256', '')).strip().lower() == target_sha:
        url = fm.get('source_pdf') or fm.get('primary_source_url')
        if url:
            host = urlparse(url).netloc
            if host:
                return host

    for k, v in fm.items():
        if k.endswith('_sha256') and str(v).strip().lower() == target_sha:
            prefix = k[:-7]
            url_key = f"{prefix}_url"
            url = fm.get(url_key)
            if url:
                host = urlparse(url).netloc
                if host:
                    return host

    return "unmatched"


def measure_source_text(pages):
    """Measures text extracted from pages after whitespace collapsing."""
    page_count = len(pages)
    if page_count == 0:
        return 0, 0, 0.0, False
    all_lines = []
    for _, lines in pages:
        all_lines.extend(lines)
    full_text = " ".join(" ".join(all_lines).split())
    total_chars = len(full_text)
    chars_per_page = (total_chars / page_count) if page_count > 0 else 0.0
    is_extractable = (total_chars >= MIN_TOTAL_CHARS) and (chars_per_page >= MIN_CHARS_PER_PAGE)
    return total_chars, page_count, chars_per_page, is_extractable


def generate_date_renderings(date_val):
    """Generates the fixed set of renderings for a given date value."""
    val_str = str(date_val).strip()
    renderings = [val_str]
    dt = None
    for fmt in ["%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%d-%b-%Y", "%B %d, %Y", "%b %d, %Y"]:
        try:
            dt = datetime.strptime(val_str, fmt)
            break
        except ValueError:
            pass

    if dt:
        year, month, day = dt.year, dt.month, dt.day
        month_name = dt.strftime("%B")
        month_abbr = dt.strftime("%b")
        candidates = [
            f"{year:04d}-{month:02d}-{day:02d}",
            f"{month:02d}/{day:02d}/{year:04d}",
            f"{month}/{day}/{year:04d}",
            f"{month}/{day:02d}/{year:04d}",
            f"{month:02d}/{day}/{year:04d}",
            f"{month_name} {day}, {year:04d}",
            f"{month_name} {day:02d}, {year:04d}",
            f"{month_abbr} {day}, {year:04d}",
            f"{month_abbr}. {day}, {year:04d}",
            f"{month_abbr} {day:02d}, {year:04d}",
            f"{month_abbr}. {day:02d}, {year:04d}",
            f"{day} {month_name} {year:04d}",
            f"{day:02d} {month_name} {year:04d}",
            f"{day} {month_abbr} {year:04d}",
            f"{day} {month_abbr}. {year:04d}",
            f"{month_name} {year:04d}",
            f"{month_abbr} {year:04d}",
            f"{month_abbr}. {year:04d}",
        ]
        for c in candidates:
            if c not in renderings:
                renderings.append(c)
    return renderings


def generate_identifier_renderings(ident_val, field_name):
    """Generates identifier renderings, including Oregon ZDO ordinance numbers."""
    val_str = str(ident_val).strip()
    renderings = [val_str]

    m_zdo = re.match(r"^(?:Ord\.?\s+)?ZDO[- ]?(\d+[A-Za-z0-9-]*)$", val_str, re.IGNORECASE)
    if m_zdo:
        num = m_zdo.group(1)
        renderings.extend([
            f"ZDO-{num}",
            f"ZDO {num}",
            f"Ord. ZDO-{num}",
            f"Ordinance ZDO-{num}",
            f"Ord. No. ZDO-{num}",
        ])

    m_ord = re.search(r"(\d+)[-_](\d+)", val_str)
    if m_ord:
        p1, p2 = m_ord.group(1), m_ord.group(2)
        renderings.extend([
            f"{p1}-{p2}",
            f"Ordinance No. {p1}-{p2}",
            f"Ordinance {p1}-{p2}",
            f"Ord. No. {p1}-{p2}",
            f"Ord. {p1}-{p2}",
        ])

    return list(dict.fromkeys(renderings))


INLINE_TAGS_RE = re.compile(r"</?(?:strong|em|b|i|u|span|a|small|sup|sub|code|abbr|mark)(?:\s[^>]*)?>", re.IGNORECASE)


def _load_text_capture(file_path, expected_url=None, expected_fetched_at=None, expected_sha=None):
    """
    Loads a committed plain-text source capture written by poll_clackamas.py.
    Verifies header metadata (source_url, source_fetched_at, source_sha256) against
    the record's frontmatter and returns ONLY the body lines after '---'.
    Returns (pages, error_message).
    """
    if not os.path.isfile(file_path):
        return [], f"text capture missing: {file_path}"
    try:
        raw = open(file_path, "r", encoding="utf-8").read()
    except Exception as e:
        return [], f"could not read text capture {file_path}: {e}"
    if "\n---\n" not in raw:
        return [], f"text capture missing '---' metadata separator: {file_path}"
    header_text, body_text = raw.split("\n---\n", 1)
    meta = {}
    for ln in header_text.splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            meta[k.strip()] = v.strip()
    for req in ("source_url", "source_fetched_at", "source_sha256"):
        if not meta.get(req):
            return [], f"text capture missing header '{req}': {file_path}"
    if expected_sha and meta["source_sha256"].lower() != str(expected_sha).strip().lower():
        return [], f"text capture source_sha256 mismatch (expected {expected_sha}, got {meta['source_sha256']})"
    if expected_url and meta["source_url"] != str(expected_url).strip():
        return [], f"text capture source_url mismatch (expected {expected_url}, got {meta['source_url']})"
    if expected_fetched_at and meta["source_fetched_at"] != str(expected_fetched_at).strip():
        return [], f"text capture source_fetched_at mismatch (expected {expected_fetched_at}, got {meta['source_fetched_at']})"
    body_lines = [line.rstrip() for line in body_text.splitlines()]
    return [(1, body_lines)], ""


def _find_text_capture_path(repo_root, jur, sha):
    """Finds committed text capture file for a given jurisdiction and sha256."""
    if not sha:
        return None
    if jur and "/" in str(jur):
        st_code, jur_slug = str(jur).split("/", 1)
        direct = os.path.join(repo_root, "sources", st_code, jur_slug, "zdo", "source_captures", f"{sha}.txt")
        if os.path.isfile(direct):
            return direct
    sources_dir = os.path.join(repo_root, "sources")
    if os.path.isdir(sources_dir):
        for root, _, files in os.walk(sources_dir):
            if os.path.basename(root) == "source_captures" and f"{sha}.txt" in files:
                return os.path.join(root, f"{sha}.txt")
    return None


def extract_text_from_file(file_path):
    """Deterministic text extractor for text, HTML, or XML source files."""
    pages = []
    if not os.path.exists(file_path):
        return pages

    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()
        if re.search(r"<html|<body|<div|<p[\s>]", content[:4096], re.IGNORECASE):
            content = re.sub(r"<script[\s\S]*?</script>", " ", content, flags=re.IGNORECASE)
            content = re.sub(r"<style[\s\S]*?</style>", " ", content, flags=re.IGNORECASE)
            # Remove inline formatting tags without inserting line breaks/spaces so
            # punctuation like ":" and "," stays attached to surrounding text.
            content = INLINE_TAGS_RE.sub("", content)
            content = html_mod.unescape(re.sub(r"<[^>]+>", "\n", content))
            content = content.replace("\xa0", " ")
        lines = [line.rstrip() for line in content.splitlines()]
        pages.append((1, lines))
    except Exception as e:
        print(f"[check_field_accuracy] Error reading text file {file_path}: {e}", file=sys.stderr)

    return pages


def find_needle_in_pages(pages, candidates):
    """Searches for candidates in extracted pages after whitespace collapsing."""
    for cand in candidates:
        norm_cand = normalize_ws(cand)
        if not norm_cand:
            continue
        for page_num, lines in pages:
            for line_idx, line in enumerate(lines):
                if norm_cand in normalize_ws(line):
                    return {
                        "status": "found",
                        "matched_string": cand,
                        "location": f"page {page_num}, line {line_idx + 1}",
                    }
            page_text = " ".join(normalize_ws(l) for l in lines if l.strip())
            if norm_cand in page_text:
                return {
                    "status": "found",
                    "matched_string": cand,
                    "location": f"page {page_num}",
                }
    return None


def check_body_narratives(body_text):
    """Detects unquoted narrative calculations or characterisations in record body."""
    body_unfenced = re.sub(r"```.*?```", "", body_text, flags=re.DOTALL)
    findings = []
    for pattern, desc in NARRATIVE_PATTERNS:
        for m in re.finditer(pattern, body_unfenced, re.IGNORECASE):
            findings.append({
                "pattern_desc": desc,
                "matched_text": m.group(0).strip(),
            })
    return findings


def run_field_accuracy_check(repo_root):
    pdf_cache = os.path.join(repo_root, ".cache", "pdf_cache")
    cache_dir = os.path.join(repo_root, ".cache")

    records = []
    skip_parts = {'_quarantine_unverified', 'tests', 'node_modules', '.git', 'dev', 'sources', 'docs', 'status', 'verification'}
    for root, dirs, files in os.walk(repo_root):
        parts = os.path.relpath(root, repo_root).split(os.sep)
        if any(p in skip_parts for p in parts):
            continue
        for f in files:
            if f.endswith('.md') and not f.startswith(('README', 'PROVENANCE', 'SOURCING_BLOCKED', 'TIMELINE')):
                fpath = os.path.join(root, f)
                with open(fpath, 'r', encoding='utf-8') as fh:
                    text = fh.read()
                if not text.startswith('---'):
                    continue
                parts_text = text.split('---', 2)
                if len(parts_text) < 3:
                    continue
                try:
                    fm = yaml.safe_load(parts_text[1])
                except Exception:
                    continue
                if isinstance(fm, dict):
                    records.append((fpath, fm, parts_text[2]))

    records.sort(key=lambda x: x[0])

    if len(records) == 0:
        print(
            f"[check_field_accuracy] FAIL: found 0 legislative record files to check in {repo_root}",
            file=sys.stderr,
        )
        return 1

    sidecar_data = {
        "repository": os.path.basename(os.path.abspath(repo_root)),
        "check_timestamp": datetime.now(timezone.utc).isoformat(),
        "date_renderings_rules": DATE_RENDERINGS_LIST,
        "records": [],
    }

    counts = {
        "total_records": len(records),
        "total_fields": 0,
        "found": 0,
        "derived": 0,
        "not_found": 0,
        "source_text_not_extractable": 0,
        "source_not_available": 0,
        "failed": 0,
        "by_jurisdiction": {},
    }
    source_file_metrics = {}
    unverified_fields = []
    derived_fields = []
    narrative_findings = []

    for fpath, fm, body in records:
        rel = os.path.relpath(fpath, repo_root).replace(os.sep, "/")
        rtype = fm.get('record_type', 'legislative')
        jur = fm.get('jurisdiction') or rel.split('/')[0]
        if jur not in counts["by_jurisdiction"]:
            counts["by_jurisdiction"][jur] = {
                "records": 0, "found": 0, "derived": 0, "not_found": 0,
                "source_text_not_extractable": 0, "source_not_available": 0, "failed": 0,
            }
        counts["by_jurisdiction"][jur]["records"] += 1

        for nf in check_body_narratives(body):
            narrative_findings.append({
                "record": rel,
                "pattern_desc": nf["pattern_desc"],
                "matched_text": nf["matched_text"],
            })

        url = fm.get('primary_source_url') or ""
        primary_host = get_host_for_sha(fm, fm.get('source_sha256'))
        if primary_host == "unmatched" and url:
            primary_host = urlparse(url).netloc
        source_host = primary_host

        source_shas = [fm.get('source_sha256')]
        for k, v in fm.items():
            if k.endswith('_sha256') and v and v not in source_shas:
                source_shas.append(v)

        loaded_sources = []
        primary_sha = fm.get('source_sha256')
        primary_source_loaded = False
        primary_capture_error = ""
        for s in source_shas:
            if not s:
                continue
            is_primary = (s == primary_sha)
            cap_path = _find_text_capture_path(repo_root, jur, s)
            if cap_path:
                exp_url = fm.get('primary_source_url') if is_primary else None
                exp_fa = fm.get('source_fetched_at') if is_primary else None
                pages, cap_err = _load_text_capture(cap_path, expected_url=exp_url, expected_fetched_at=exp_fa, expected_sha=s)
                if cap_err:
                    if is_primary:
                        primary_capture_error = cap_err
                    continue
                rel_src = os.path.relpath(cap_path, repo_root).replace(os.sep, "/")
                tot_c, p_c, cpp, is_e = measure_source_text(pages)
                sf_host = get_host_for_sha(fm, s)
                if sf_host == "unmatched":
                    sf_host = primary_host
                if rel_src not in source_file_metrics:
                    source_file_metrics[rel_src] = {
                        "source_file": rel_src,
                        "source_host": sf_host,
                        "page_count": p_c,
                        "total_chars": tot_c,
                        "chars_per_page": cpp,
                        "is_extractable": is_e,
                    }
                loaded_sources.append((rel_src, pages, is_e, sf_host))
                if is_primary:
                    primary_source_loaded = True
                continue

            candidates = [
                os.path.join(pdf_cache, f"{s}.bin"),
                os.path.join(cache_dir, f"{s}.html"),
                os.path.join(cache_dir, f"{s}.txt"),
                os.path.join(cache_dir, f"{s}.bin"),
                os.path.join(cache_dir, f"{s}"),
            ]
            for c in candidates:
                if os.path.exists(c) and os.path.getsize(c) > 0:
                    pages = extract_text_from_file(c)
                    if pages:
                        rel_src = os.path.relpath(c, repo_root).replace(os.sep, "/")
                        tot_c, p_c, cpp, is_e = measure_source_text(pages)
                        sf_host = get_host_for_sha(fm, s)
                        if sf_host == "unmatched":
                            sf_host = primary_host
                        if rel_src not in source_file_metrics:
                            source_file_metrics[rel_src] = {
                                "source_file": rel_src,
                                "source_host": sf_host,
                                "page_count": p_c,
                                "total_chars": tot_c,
                                "chars_per_page": cpp,
                                "is_extractable": is_e,
                            }
                        loaded_sources.append((rel_src, pages, is_e, sf_host))
                        if is_primary:
                            primary_source_loaded = True
                    break

        # For multi-section adopted records (e.g. ZDO-293), also check saved section text files
        # referenced by fm["sections"] since the ordinance number and history dates are printed there.
        if isinstance(fm.get("sections"), list) and "/" in str(jur):
            st_code, jur_slug = str(jur).split("/", 1)
            sec_base = os.path.join(repo_root, "sources", st_code, jur_slug, "zdo", "sections")
            for sec_item in fm["sections"]:
                if not isinstance(sec_item, dict):
                    continue
                sec_id = str(sec_item.get("section") or "").strip()
                if not sec_id:
                    continue
                sec_path = os.path.join(sec_base, f"{sec_id}.txt")
                if os.path.isfile(sec_path):
                    pages = extract_text_from_file(sec_path)
                    if pages:
                        rel_src = os.path.relpath(sec_path, repo_root).replace(os.sep, "/")
                        tot_c, p_c, cpp, is_e = measure_source_text(pages)
                        if rel_src not in source_file_metrics:
                            source_file_metrics[rel_src] = {
                                "source_file": rel_src,
                                "source_host": primary_host,
                                "page_count": p_c,
                                "total_chars": tot_c,
                                "chars_per_page": cpp,
                                "is_extractable": is_e,
                            }
                        loaded_sources.append((rel_src, pages, is_e, primary_host))

        fields_to_check = []
        if fm.get('title'):
            fields_to_check.append(('title', fm.get('title'), 'text'))
        if fm.get('action_status'):
            fields_to_check.append(('action_status', fm.get('action_status'), 'status'))
        for dfield in [
            'introduced_date', 'vote_date', 'passed_date', 'adopted_date',
            'enacted_date', 'signed_date', 'effective_date', 'history_date_as_printed',
            'public_hearing_date', 'published_date',
        ]:
            val = fm.get(dfield)
            if val:
                if isinstance(val, list):
                    for idx_d, item in enumerate(val):
                        fields_to_check.append((f"{dfield}[{idx_d}]", item, 'date'))
                else:
                    fields_to_check.append((dfield, val, 'date'))
        for idx_h, h in enumerate(fm.get('hearings') or []):
            if isinstance(h, dict) and h.get('date'):
                fields_to_check.append((f'hearings[{idx_h}].date', h['date'], 'date'))
        for ifield in ['bill_number', 'act_number', 'ordinance_number', 'zta_number']:
            if fm.get(ifield):
                fields_to_check.append((ifield, fm.get(ifield), 'identifier'))

        has_any_extractable_source = any(s[2] for s in loaded_sources)
        record_sidecar = {
            "record": rel,
            "record_type": rtype,
            "jurisdiction": jur,
            "source_host": source_host,
            "sources_available": [s[0] for s in loaded_sources],
            "source_metrics": [source_file_metrics[s[0]] for s in loaded_sources if s[0] in source_file_metrics],
            "fields": {},
        }

        if not primary_source_loaded:
            reason = primary_capture_error or f"primary source capture missing for source_sha256={primary_sha}"
            counts["source_not_available"] += 1
            counts["failed"] += 1
            counts["by_jurisdiction"][jur]["source_not_available"] += 1
            counts["by_jurisdiction"][jur]["failed"] += 1
            record_sidecar["fields"]["_source_capture"] = {
                "result": "failed",
                "reason": reason,
                "recorded_value": str(primary_sha or ""),
                "matched_string": None,
                "source_file": None,
                "source_host": source_host,
                "location": None,
            }
            unverified_fields.append((rel, "_source_capture", str(primary_sha or ""), "none", reason, source_host))

        for fname, val, ftype in fields_to_check:
            counts["total_fields"] += 1
            if not loaded_sources:
                res_status = "source not available locally"
                counts["source_not_available"] += 1
                counts["failed"] += 1
                counts["by_jurisdiction"][jur]["source_not_available"] += 1
                counts["by_jurisdiction"][jur]["failed"] += 1
                record_sidecar["fields"][fname] = {
                    "result": "failed",
                    "reason": res_status,
                    "recorded_value": str(val),
                    "matched_string": None,
                    "source_file": None,
                    "source_host": source_host,
                    "location": None,
                }
                unverified_fields.append((rel, fname, str(val), "none", res_status, source_host))
                continue

            if ftype == 'date':
                candidates = generate_date_renderings(val)
            elif ftype == 'identifier':
                candidates = generate_identifier_renderings(val, fname)
            elif fname == 'title':
                candidates = [str(val)]
                m_ord_title = re.match(r"^Ord\.?\s+(ZDO-\d+[A-Za-z0-9-]*)$", str(val).strip(), re.IGNORECASE)
                if m_ord_title:
                    candidates.append(f"Ord. {m_ord_title.group(1)}")
                    candidates.append(m_ord_title.group(1))
            else:
                candidates = [str(val)]

            match = None
            matched_src = None
            for src_path, pages, *rest in loaded_sources:
                match = find_needle_in_pages(pages, candidates)
                if match:
                    matched_src = src_path
                    break

            if match:
                res_status = "matched"
                counts["found"] += 1
                counts["by_jurisdiction"][jur]["found"] += 1
                m_sha = extract_sha_from_path(matched_src)
                m_host = get_host_for_sha(fm, m_sha)
                if m_host == "unmatched":
                    m_host = primary_host
                field_res = {
                    "result": res_status,
                    "recorded_value": str(val),
                    "matched_string": match["matched_string"],
                    "source_file": matched_src,
                    "source_host": m_host,
                    "location": match["location"],
                }
            elif fname == "action_status" and (
                (str(val).strip() == "Adopted" and bool(fm.get("sections")))
                or (str(val).strip() == "Proposed" and bool(fm.get("status_as_of")))
            ):
                derived_reason = (
                    "Enacted record status derived from presence of codified section history entries"
                    if str(val).strip() == "Adopted"
                    else "Enacted record status derived from listing on county proposed-amendments index"
                )
                counts["derived"] += 1
                counts["by_jurisdiction"][jur]["derived"] += 1
                field_res = {
                    "result": "derived",
                    "derived_reason": derived_reason,
                    "recorded_value": str(val),
                    "matched_string": None,
                    "source_file": loaded_sources[0][0],
                    "source_host": primary_host,
                    "location": None,
                }
                derived_fields.append((rel, fname, str(val), derived_reason))
            else:
                if not has_any_extractable_source:
                    res_status = "source text not extractable"
                    counts["source_text_not_extractable"] += 1
                    counts["by_jurisdiction"][jur]["source_text_not_extractable"] += 1
                else:
                    res_status = "not found"
                    counts["not_found"] += 1
                    counts["by_jurisdiction"][jur]["not_found"] += 1
                counts["failed"] += 1
                counts["by_jurisdiction"][jur]["failed"] += 1
                first_src = loaded_sources[0][0]
                f_sha = extract_sha_from_path(first_src)
                f_host = get_host_for_sha(fm, f_sha)
                if f_host == "unmatched":
                    f_host = primary_host
                field_res = {
                    "result": "failed",
                    "reason": res_status,
                    "recorded_value": str(val),
                    "matched_string": None,
                    "source_file": first_src,
                    "source_host": f_host,
                    "location": None,
                }
                unverified_fields.append((rel, fname, str(val), first_src, res_status, f_host))

            record_sidecar["fields"][fname] = field_res

        sidecar_data["records"].append(record_sidecar)

    sidecar_data["extraction_thresholds"] = {
        "min_total_chars": MIN_TOTAL_CHARS,
        "min_chars_per_page": MIN_CHARS_PER_PAGE,
    }
    sidecar_data["summary"] = {
        "total_records": counts["total_records"],
        "checked": counts["total_fields"],
        "matched": counts["found"],
        "derived": counts["derived"],
        "failed": counts["failed"],
        "total_fields": counts["total_fields"],
        "found_exact": counts["found"],
        "not_found": counts["not_found"],
        "source_text_not_extractable": counts["source_text_not_extractable"],
        "source_not_available": counts["source_not_available"],
    }
    sidecar_data["source_files"] = sorted(source_file_metrics.values(), key=lambda x: x["source_file"])

    sidecar_dir = os.path.join(repo_root, "verification")
    os.makedirs(sidecar_dir, exist_ok=True)
    sidecar_path = os.path.join(sidecar_dir, "field_accuracy.json")
    with open(sidecar_path, "w", encoding="utf-8") as sf:
        json.dump(sidecar_data, sf, indent=2)

    print("=" * 70)
    print("  FIELD-ACCURACY VERIFICATION AUDIT REPORT")
    print(f"  Repository: {sidecar_data['repository']}")
    print(f"  Timestamp:  {sidecar_data['check_timestamp']}")
    print("=" * 70)
    print(f"\n[SUMMARY COUNTS]")
    print(f"  checked:                          {counts['total_fields']}")
    print(f"  matched:                          {counts['found']}")
    print(f"  derived:                          {counts['derived']}")
    print(f"  failed:                           {counts['failed']}")
    print(f"  Total records checked:            {counts['total_records']}")
    print(f"  Source text not extractable:      {counts['source_text_not_extractable']}")
    print(f"  Source not available locally:     {counts['source_not_available']}")

    if derived_fields:
        print(f"\n[DERIVED FIELDS (ENACTED-OWNED)]")
        for r, fn, val, reason in derived_fields:
            print(f"  {r:<45} {fn:<24} {val:<12} ({reason})")

    if unverified_fields:
        print(f"\n[FAILED FIELDS]")
        for r, fn, val, src, st, host in unverified_fields:
            print(f"  {r:<45} {fn:<24} {st:<28} {val}")
    else:
        print("\n[OK] Zero failed fields!")

    if narrative_findings:
        print(f"\n[NARRATIVE CHECK FINDINGS]")
        for nf in narrative_findings:
            print(f"  - {nf['record']}: [{nf['pattern_desc']}] \"{nf['matched_text']}\"")
    else:
        print("[OK] Zero narrative characterisations detected.")

    print(f"\nSidecar generated: {os.path.relpath(sidecar_path, repo_root)}")
    print("=" * 70)
    return 1 if counts["failed"] > 0 else 0


if __name__ == "__main__":
    target_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.exit(run_field_accuracy_check(target_dir))
