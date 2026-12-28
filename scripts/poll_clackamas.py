#!/usr/bin/env python3
"""
scripts/poll_clackamas.py
Deterministic Clackamas County, Oregon Zoning and Development Ordinance (ZDO) Importer.
Swapp Technologies LLC. Runs without calling any AI model anywhere in the pipeline.

Runs sources/or/clackamas/source.yaml timeline FIRST via scripts/source_timeline.py.
- Exit code 3: policy/robots stop rule triggered (before reading any other page).
- Exit code 4: section text changed with no new ordinance in history (unattributed change).
"""

import os
import re
import sys
import json
import yaml
import difflib
import hashlib
import html as html_mod
import argparse
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Set

from bs4 import BeautifulSoup, Tag, NavigableString

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_DIR = SCRIPT_DIR.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.crawler import EnactedCrawler, RequestCapExceededError
from scripts.source_timeline import (
    CaptureStore,
    run_source_timeline,
    sha256_bytes,
    format_iso_utc,
    utc_now,
    detect_bot_check,
    load_source_config,
    STOP_EXIT_CODE,
)
from scripts.source_health import load_source_health, record_source_check, save_source_health

UNATTRIBUTED_EXIT_CODE = 4
DEFAULT_CONTRACT_REL = "sources/contracts/clackamas_zdo.yaml"
DEFAULT_SOURCE_KEY = "or/clackamas"
DEFAULT_HEALTH_WATCH_TERMS_REL = "sources/health_watch_terms.yaml"
DEFAULT_HEALTH_WATCH_SHA256_REL = "sources/health_watch_terms.sha256"
DEFAULT_HEALTH_RULINGS_REL = "sources/or/clackamas/health_rulings.yaml"

TOPIC_HEALTH_RELATED = {
    "zoning": False,
    "water": True,
    "pfas": True,
    "housing": False,
    "commercial": False,
    "planning": False,
    "industrial": False,
    "hoa": False,
}


def load_health_watch_terms(repo_root: Path) -> List[str]:
    """
    Loads sources/health_watch_terms.yaml after checking its SHA-256 against
    sources/health_watch_terms.sha256. Raises ValueError on missing, empty, or mismatched file.
    """
    terms_path = repo_root / DEFAULT_HEALTH_WATCH_TERMS_REL
    sha_path = repo_root / DEFAULT_HEALTH_WATCH_SHA256_REL
    if not terms_path.is_file():
        raise ValueError(f"health watch terms file not found: {terms_path}")
    if not sha_path.is_file():
        raise ValueError(f"health watch terms SHA-256 file not found: {sha_path}")

    raw_bytes = terms_path.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
    sha_text = sha_path.read_text(encoding="utf-8").strip()
    m_sha = re.match(r"^([0-9a-fA-F]{64})\b", sha_text)
    if not m_sha:
        raise ValueError(f"invalid SHA-256 format in {sha_path}: {sha_text!r}")
    expected_sha = m_sha.group(1).lower()
    if actual_sha != expected_sha:
        raise ValueError(
            f"health watch terms SHA-256 mismatch for {terms_path}: "
            f"expected {expected_sha}, got {actual_sha}"
        )

    data = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
    terms = data.get("terms", []) if isinstance(data, dict) else []
    if not isinstance(terms, list) or not terms:
        raise ValueError(f"health watch terms file is empty or defines no terms: {terms_path}")
    return [str(t) for t in terms]


def load_health_rulings(repo_root: Path, rel_path: str = DEFAULT_HEALTH_RULINGS_REL) -> Dict[str, Dict[str, Any]]:
    """
    Loads founder health-watch rulings from sources/or/clackamas/health_rulings.yaml.
    Each entry requires: ordinance, terms (non-empty list), decision
    ('not_health_related' or 'health_related'), decided_by, decided_at.
    Returns mapping of uppercased ordinance number -> normalized ruling dict.
    """
    rulings_path = repo_root / rel_path
    if not rulings_path.is_file():
        return {}
    data = yaml.safe_load(rulings_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"health rulings file must be a YAML mapping: {rulings_path}")
    raw_rulings = data.get("rulings", [])
    if raw_rulings is None:
        return {}
    if not isinstance(raw_rulings, list):
        raise ValueError(f"health rulings 'rulings' field must be a list: {rulings_path}")

    out: Dict[str, Dict[str, Any]] = {}
    for idx, entry in enumerate(raw_rulings):
        if not isinstance(entry, dict):
            raise ValueError(f"health ruling #{idx + 1} in {rulings_path} must be a mapping")
        ordinance = str(entry.get("ordinance") or "").strip().upper()
        if not ordinance:
            raise ValueError(f"health ruling #{idx + 1} missing 'ordinance'")
        if ordinance in out:
            raise ValueError(f"duplicate health ruling for ordinance '{ordinance}' in {rulings_path}")

        raw_terms = entry.get("terms")
        if not isinstance(raw_terms, list) or not raw_terms:
            raise ValueError(f"health ruling '{ordinance}' must define a non-empty 'terms' list")
        terms = [str(t).strip() for t in raw_terms if str(t).strip()]
        if len(terms) != len(raw_terms):
            raise ValueError(f"health ruling '{ordinance}' contains an empty term")

        decision = str(entry.get("decision") or "").strip()
        if decision not in ("not_health_related", "health_related"):
            raise ValueError(
                f"health ruling '{ordinance}' has invalid decision {decision!r}; "
                "expected 'not_health_related' or 'health_related'"
            )

        decided_by = str(entry.get("decided_by") or "").strip()
        if not decided_by:
            raise ValueError(f"health ruling '{ordinance}' missing 'decided_by'")

        raw_decided_at = entry.get("decided_at")
        if hasattr(raw_decided_at, "isoformat"):
            decided_at = raw_decided_at.isoformat()
        else:
            decided_at = str(raw_decided_at or "").strip()
        if not decided_at:
            raise ValueError(f"health ruling '{ordinance}' missing 'decided_at'")

        parsed: Dict[str, Any] = {
            "ordinance": ordinance,
            "terms": terms,
            "terms_set": {t.lower() for t in terms},
            "decision": decision,
            "decided_by": decided_by,
            "decided_at": decided_at,
        }
        if entry.get("quote"):
            parsed["quote"] = str(entry["quote"]).strip()
        if entry.get("source_page"):
            parsed["source_page"] = str(entry["source_page"]).strip()
        out[ordinance] = parsed
    return out


def _make_health_term_pattern(term: str) -> re.Pattern:
    t_clean = term.strip()
    if t_clean.lower().endswith("s"):
        return re.compile(r"\b" + re.escape(t_clean) + r"\b", re.IGNORECASE)
    return re.compile(r"\b(?:" + re.escape(t_clean) + r"(?:es|s)?)\b", re.IGNORECASE)


def find_health_watch_hits(
    fm: Dict[str, Any],
    rendered_md: str,
    watch_terms: List[str],
) -> List[Tuple[str, int, str]]:
    """
    Applies the same matching rules as enacted-site's validate_health_overlap:
    - Only checks records whose topics are all False in TOPIC_HEALTH_RELATED.
    - Matches whole words (case-insensitive, simple plural s/es) in title and body lines.
    Returns list of (term, line_number_1_based, exact_line_text).
    """
    topics = fm.get("topics") or [fm.get("topic", "zoning")]
    if any(TOPIC_HEALTH_RELATED.get(t, False) is True for t in topics):
        return []
    if not watch_terms:
        return []

    lines = rendered_md.splitlines()
    fm_end_line = 0
    in_fm = False
    title_line_num = None
    title_line_text = ""
    for idx, line in enumerate(lines, start=1):
        if line.strip() == "---":
            if not in_fm:
                in_fm = True
            else:
                fm_end_line = idx
                break
        elif in_fm and line.strip().startswith("title:"):
            title_line_num = idx
            title_line_text = line

    patterns = {t: _make_health_term_pattern(t) for t in watch_terms}
    hits: List[Tuple[str, int, str]] = []
    seen_keys: Set[Tuple[str, int]] = set()

    # 1. Title matching
    title = str(fm.get("title", "")).strip()
    if title:
        for t, pat in patterns.items():
            if pat.search(title):
                lno = title_line_num or 1
                if (t, lno) not in seen_keys:
                    seen_keys.add((t, lno))
                    hits.append((t, lno, title_line_text or f"title: {title}"))

    # 2. Body lines matching
    body_lines = lines[fm_end_line:] if fm_end_line else lines
    body_start_line = fm_end_line + 1 if fm_end_line else 1
    for idx_offset, line in enumerate(body_lines):
        line_num = body_start_line + idx_offset
        for t, pat in patterns.items():
            if pat.search(line):
                if (t, line_num) not in seen_keys:
                    seen_keys.add((t, line_num))
                    hits.append((t, line_num, line))

    return hits


def apply_health_watch_check(
    onum: str,
    fm: Dict[str, Any],
    body: str,
    watch_terms: List[str],
    rulings: Dict[str, Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any], str, List[Dict[str, Any]]]:
    """
    Checks a rendered record against watch_terms and health_rulings.yaml.
    Returns (allowed_to_write, final_fm, final_rendered_md, needs_review_items).
    - No watch term hits: allowed, no health field added.
    - Hits present and ruling covers every matched term: allowed, attaches
      health_watch_reviewed or health_related_record in the form enacted-site accepts.
    - Hits present without a ruling covering every matched term: held (not allowed),
      returns needs_review entries with ordinance_number, term, line_number, and exact line.
    """
    clean_fm = {k: v for k, v in fm.items() if k not in ("health_watch_reviewed", "health_related_record")}
    base_rendered = _format_record_md(clean_fm, body)
    hits = find_health_watch_hits(clean_fm, base_rendered, watch_terms)
    if not hits:
        return True, clean_fm, base_rendered, []

    ruling = rulings.get(onum.strip().upper())
    matched_terms = {t.lower() for t, _, _ in hits}
    if ruling is not None and matched_terms.issubset(ruling["terms_set"]):
        if ruling["decision"] == "not_health_related":
            clean_fm["health_watch_reviewed"] = {
                "terms": list(ruling["terms"]),
                "decision": "not_health_related",
                "decided_by": ruling["decided_by"],
                "decided_on": ruling["decided_at"],
            }
        else:
            _first_term, first_line_no, first_line_text = hits[0]
            clean_fm["health_related_record"] = {
                "value": True,
                "quote": ruling.get("quote") or first_line_text.strip(),
                "source_page": ruling.get("source_page") or f"line {first_line_no}",
                "decided_by": ruling["decided_by"],
                "decided_on": ruling["decided_at"],
            }
        final_md = _format_record_md(clean_fm, body)
        return True, clean_fm, final_md, []

    covered = ruling["terms_set"] if ruling is not None else set()
    review_items: List[Dict[str, Any]] = []
    for term, line_no, line_text in hits:
        if term.lower() in covered:
            continue
        review_items.append({
            "ordinance_number": onum,
            "term": term,
            "line_number": line_no,
            "line": line_text,
            "why": "unreviewed health watch term",
            "status": "open",
        })
    return False, clean_fm, base_rendered, review_items


def _only_health_field_differs(existing_md: str, rendered_md: str) -> bool:
    """Returns True if existing_md and rendered_md are identical except for health ruling frontmatter fields."""
    ex_parts = existing_md.split("---", 2)
    rd_parts = rendered_md.split("---", 2)
    if len(ex_parts) < 3 or len(rd_parts) < 3:
        return False
    if ex_parts[2].strip() != rd_parts[2].strip():
        return False
    ex_fm = yaml.safe_load(ex_parts[1]) or {}
    rd_fm = yaml.safe_load(rd_parts[1]) or {}
    if not isinstance(ex_fm, dict) or not isinstance(rd_fm, dict):
        return False
    ex_stripped = {k: v for k, v in ex_fm.items() if k not in ("health_watch_reviewed", "health_related_record")}
    rd_stripped = {k: v for k, v in rd_fm.items() if k not in ("health_watch_reviewed", "health_related_record")}
    return ex_stripped == rd_stripped


class SchemaChangedError(RuntimeError):
    """Raised when a required selector or expected structure is missing."""
    def __init__(self, selector: str, detail: str = ""):
        self.selector = selector
        msg = f"schema changed: {selector}" + (f" ({detail})" if detail else "")
        super().__init__(msg)


def load_contract(repo_root: Path, contract_rel: str = DEFAULT_CONTRACT_REL) -> Dict[str, Any]:
    path = repo_root / contract_rel
    if not path.is_file():
        raise FileNotFoundError(f"contract not found: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def _select_main_container(soup: BeautifulSoup, contract: Dict[str, Any]) -> Tag:
    sels = contract.get("selectors", {}).get("main_content", ["main", "article"])
    for sel in sels:
        el = soup.select_one(sel)
        if el is not None and el.get_text(" ", strip=True):
            return el
    raise SchemaChangedError("main_content", f"none of {sels} matched")


def _strip_chrome(container: Tag, contract: Dict[str, Any]) -> None:
    for sel in contract.get("selectors", {}).get("remove_elements", []):
        for el in container.select(sel):
            el.decompose()
    for el in list(container.find_all(True)):
        if el.attrs is None:
            continue
        classes = " ".join(el.get("class", [])) if isinstance(el.get("class"), list) else str(el.get("class", ""))
        el_id = str(el.get("id", ""))
        combined = f"{classes} {el_id}".lower()
        if re.search(r"\b(sidebar|site-footer|site-header|main-menu|breadcrumbs?|upcoming-events|events-widget|social-share|feedback-widget)\b", combined):
            el.decompose()


def _int_to_alpha(n: int, upper: bool = True) -> str:
    """Converts 1-based positive integer to Excel/HTML alphabetical label (A..Z, AA..)."""
    if n < 1:
        return str(n)
    chars: List[str] = []
    cur = n
    while cur > 0:
        cur, rem = divmod(cur - 1, 26)
        chars.append(chr((65 if upper else 97) + rem))
    return "".join(reversed(chars))


def _int_to_roman(n: int, upper: bool = True) -> str:
    """Converts 1-based positive integer to Roman numeral label."""
    if n < 1:
        return str(n)
    vals = [
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
        (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    ]
    out: List[str] = []
    cur = n
    for v, sym in vals:
        while cur >= v:
            out.append(sym)
            cur -= v
    res = "".join(out)
    return res if upper else res.lower()


def _parse_inline_list_style(style_attr: str) -> Optional[str]:
    if not style_attr:
        return None
    m = re.search(r"list-style(?:-type)?\s*:\s*([a-zA-Z-]+)", style_attr, re.IGNORECASE)
    return m.group(1).lower() if m else None


def _resolve_list_scheme(list_tag: Tag) -> Tuple[Optional[str], int, Optional[str]]:
    """
    Determines the list label scheme from HTML type, start, and inline CSS list-style-type.
    Site CSS note (captured stylesheets):
      - `ul { list-style: none; }` (no CSS override for `<ol>`).
    Returns (scheme, start_index, error_reason).
      scheme in {'decimal', 'upper-alpha', 'lower-alpha', 'upper-roman', 'lower-roman', 'bullet'}
      If scheme is None, the label cannot be determined cleanly and caller emits '- '.
    """
    name = list_tag.name.lower()
    raw_type = list_tag.get("type")
    raw_start = list_tag.get("start")
    inline_style = _parse_inline_list_style(str(list_tag.get("style", "") or ""))

    if name == "ul":
        if raw_type is not None or raw_start is not None:
            return None, 1, f"ul has unexpected type={raw_type!r}/start={raw_start!r}"
        return "bullet", 1, None

    # <ol>
    start_val = 1
    if raw_start is not None and str(raw_start).strip() != "":
        try:
            start_val = int(str(raw_start).strip())
        except ValueError:
            return None, 1, f"ol has non-integer start={raw_start!r}"

    if inline_style:
        style_map = {
            "decimal": "decimal",
            "upper-alpha": "upper-alpha",
            "upper-latin": "upper-alpha",
            "lower-alpha": "lower-alpha",
            "lower-latin": "lower-alpha",
            "upper-roman": "upper-roman",
            "lower-roman": "lower-roman",
            "none": "bullet",
            "disc": "bullet",
            "circle": "bullet",
            "square": "bullet",
        }
        if inline_style in style_map:
            return style_map[inline_style], start_val, None
        return None, start_val, f"ol has unrecognized list-style-type={inline_style!r}"

    if raw_type is None:
        # Check for stray empty/letter attribute such as <ol type="" a="">
        stray_attrs = [k for k in list_tag.attrs.keys() if k.lower() not in ("type", "start", "reversed", "class", "id", "style", "data-list-item-id", "role", "aria-label")]
        if stray_attrs:
            return None, start_val, f"ol has unrecognized attribute(s) {stray_attrs}"
        return "decimal", start_val, None

    type_str = str(raw_type)
    type_map = {
        "1": "decimal",
        "A": "upper-alpha",
        "a": "lower-alpha",
        "I": "upper-roman",
        "i": "lower-roman",
    }
    if type_str in type_map:
        stray_attrs = [k for k in list_tag.attrs.keys() if k.lower() not in ("type", "start", "reversed", "class", "id", "style", "data-list-item-id", "role", "aria-label")]
        if stray_attrs:
            return None, start_val, f"ol has stray attribute(s) {stray_attrs} alongside type={type_str!r}"
        return type_map[type_str], start_val, None

    return None, start_val, f"ol has invalid type={type_str!r}"


def _format_list_marker(scheme: Optional[str], value: int) -> str:
    if scheme == "decimal":
        return f"{value}. "
    if scheme == "upper-alpha":
        return f"{_int_to_alpha(value, upper=True)}. "
    if scheme == "lower-alpha":
        return f"{_int_to_alpha(value, upper=False)}. "
    if scheme == "upper-roman":
        return f"{_int_to_roman(value, upper=True)}. "
    if scheme == "lower-roman":
        return f"{_int_to_roman(value, upper=False)}. "
    return "- "


_INLINE_TAGS = {
    "a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "del", "dfn",
    "em", "font", "i", "ins", "kbd", "label", "mark", "q", "s", "samp",
    "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr",
}
_SKIP_TAGS = {"script", "style", "noscript", "svg", "img", "picture", "iframe"}


def _append_inline_text(buf: List[str], frag: str) -> None:
    if not frag:
        return
    frag_norm = frag.replace("\u00a0", " ")
    if not frag_norm.strip():
        if buf and not buf[-1].endswith((" ", "\n", "\t")):
            buf.append(" ")
        return
    # Collapse internal newlines/tabs/multiple spaces while preserving leading/trailing single space
    has_lead = frag_norm[0].isspace()
    has_trail = frag_norm[-1].isspace()
    core = re.sub(r"\s+", " ", frag_norm).strip()
    if not core:
        return
    if buf:
        prev = buf[-1]
        if prev.endswith(" "):
            pass
        elif has_lead:
            buf.append(" ")
        elif core[0] in ".,;:!?)]":
            pass
        elif prev.endswith(("(", "[", "“", "'", '"', "-", "/")):
            pass
        else:
            # Separate adjacent inline elements only when the previous ends with word char
            # and next starts with word char (prevents gluing without adding stray spaces before ;)
            if prev and prev[-1].isalnum() and core[0].isalnum():
                buf.append(" ")
    buf.append(core)
    if has_trail:
        buf.append(" ")


def _collect_inline(node, buf: List[str]) -> None:
    if isinstance(node, NavigableString):
        _append_inline_text(buf, str(node))
        return
    if not isinstance(node, Tag):
        return
    name = node.name.lower()
    if name in _SKIP_TAGS:
        return
    if name == "br":
        buf.append("\n")
        return
    for ch in node.children:
        _collect_inline(ch, buf)


def _flush_inline_buf(buf: List[str], out: List[str], indent: str = "", prefix: str = "") -> bool:
    if not buf:
        return False
    joined = "".join(buf)
    buf.clear()
    emitted = False
    for raw_part in joined.split("\n"):
        line = _clean_ws(raw_part)
        # Clean stray space before closing punctuation caused by HTML like `<em>foo</em> ;`
        line = re.sub(r"\s+([,;:!?.)])", r"\1", line)
        if line:
            if not emitted and prefix:
                out.append(f"{indent}{prefix}{line}")
            else:
                out.append(f"{indent}{line}")
            emitted = True
    return emitted


def _table_to_markdown(table: Tag) -> str:
    rows: List[List[str]] = []
    for tr in table.find_all("tr"):
        cells = [_clean_ws(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"], recursive=False)]
        if not cells:
            cells = [_clean_ws(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append([c.replace("|", "\\|") for c in cells])
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm_rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(norm_rows[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * width) + " |")
    for r in norm_rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _render_list(
    list_tag: Tag,
    out: List[str],
    list_depth: int = 0,
    undetermined_lists: Optional[List[Dict[str, Any]]] = None,
    section_number: Optional[str] = None,
) -> None:
    scheme, cur_val, err_reason = _resolve_list_scheme(list_tag)
    lis = list_tag.find_all("li", recursive=False)
    if scheme is None and undetermined_lists is not None:
        first_txt = _clean_ws(lis[0].get_text(" ", strip=True))[:100] if lis else ""
        undetermined_lists.append({
            "section": section_number,
            "tag": list_tag.name.lower(),
            "attrs": {k: (v if isinstance(v, (str, int, float)) else str(v)) for k, v in list_tag.attrs.items()},
            "reason": err_reason,
            "item_count": len(lis),
            "first_item_preview": first_txt,
        })

    indent = "  " * list_depth
    for li in lis:
        raw_val = li.get("value")
        if raw_val is not None and str(raw_val).strip() != "":
            try:
                cur_val = int(str(raw_val).strip())
            except ValueError:
                pass
        prefix = _format_list_marker(scheme, cur_val)
        cur_val += 1

        inline_buf: List[str] = []
        wrote_prefix = False
        for li_child in li.children:
            if isinstance(li_child, NavigableString):
                _append_inline_text(inline_buf, str(li_child))
            elif isinstance(li_child, Tag):
                cname = li_child.name.lower()
                if cname in _SKIP_TAGS:
                    continue
                if cname in _INLINE_TAGS:
                    _collect_inline(li_child, inline_buf)
                elif cname == "br":
                    inline_buf.append("\n")
                elif cname in ("ol", "ul"):
                    if inline_buf:
                        if _flush_inline_buf(inline_buf, out, indent=indent, prefix=("" if wrote_prefix else prefix)):
                            wrote_prefix = True
                    if not wrote_prefix:
                        out.append(f"{indent}{prefix}".rstrip())
                        wrote_prefix = True
                    _render_list(li_child, out, list_depth + 1, undetermined_lists, section_number)
                elif cname == "table":
                    if inline_buf:
                        if _flush_inline_buf(inline_buf, out, indent=indent, prefix=("" if wrote_prefix else prefix)):
                            wrote_prefix = True
                    tbl = _table_to_markdown(li_child)
                    if tbl:
                        out.append(tbl)
                else:
                    if inline_buf:
                        if _flush_inline_buf(inline_buf, out, indent=indent, prefix=("" if wrote_prefix else prefix)):
                            wrote_prefix = True
                    sub_lines: List[str] = []
                    _render_element_lines(li_child, sub_lines, list_depth, undetermined_lists, section_number)
                    for sl in sub_lines:
                        if not wrote_prefix:
                            out.append(f"{indent}{prefix}{sl.lstrip()}")
                            wrote_prefix = True
                        else:
                            out.append(f"{indent}{sl}")
        if inline_buf:
            _flush_inline_buf(inline_buf, out, indent=indent, prefix=("" if wrote_prefix else prefix))


def _render_element_lines(
    node: Tag,
    out: List[str],
    list_depth: int = 0,
    undetermined_lists: Optional[List[Dict[str, Any]]] = None,
    section_number: Optional[str] = None,
) -> None:
    inline_buf: List[str] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            _append_inline_text(inline_buf, str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name.lower()
        if name in _SKIP_TAGS:
            continue
        if name in _INLINE_TAGS:
            _collect_inline(child, inline_buf)
            continue
        if name == "br":
            _flush_inline_buf(inline_buf, out)
            continue

        _flush_inline_buf(inline_buf, out)
        if name in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
            txt_buf: List[str] = []
            _collect_inline(child, txt_buf)
            _flush_inline_buf(txt_buf, out)
        elif name == "table":
            tbl = _table_to_markdown(child)
            if tbl:
                out.append(tbl)
        elif name in ("ul", "ol"):
            _render_list(child, out, list_depth, undetermined_lists, section_number)
        elif name == "blockquote":
            q_buf: List[str] = []
            _collect_inline(child, q_buf)
            q_lines: List[str] = []
            _flush_inline_buf(q_buf, q_lines)
            for ql in q_lines:
                out.append(f"> {ql}")
        else:
            _render_element_lines(child, out, list_depth, undetermined_lists, section_number)
    _flush_inline_buf(inline_buf, out)


_CLOSING_BOILERPLATE_RE = re.compile(
    r'^Return to the\s+Zoning and Development Ordinance\s+main page\.\s*'
    r'Contact\s+zoninginfo@clackamas\.us\s+for additional information\.?\s*"?$',
    re.IGNORECASE,
)


def strip_closing_boilerplate_lines(lines: List[str]) -> Tuple[List[str], List[str]]:
    """
    Removes the county's closing 'Return to the Zoning and Development Ordinance main page...'
    line ONLY from the tail of a section's lines. Leaves '202-22' and 'Last Amended ...' alone.
    Returns (kept_lines, removed_lines).
    """
    removed: List[str] = []
    out = list(lines)
    while out and _CLOSING_BOILERPLATE_RE.match(out[-1].strip()):
        removed.insert(0, out.pop())
    return out, removed


def extract_main_text(
    raw_html: bytes,
    contract: Dict[str, Any],
    section_number: Optional[str] = None,
    undetermined_lists: Optional[List[Dict[str, Any]]] = None,
    strip_closing_line: bool = True,
) -> Tuple[str, str]:
    """Returns (main_text, page_title). Does NOT drop consecutive duplicate lines."""
    soup = BeautifulSoup(raw_html, "html.parser")
    container = _select_main_container(soup, contract)
    _strip_chrome(container, contract)

    title = ""
    for sel in contract.get("selectors", {}).get("section_title_selectors", ["h1", "h2"]):
        h = container.select_one(sel) or soup.select_one(sel)
        if h and _clean_ws(h.get_text(" ", strip=True)):
            title = _clean_ws(h.get_text(" ", strip=True))
            break

    lines: List[str] = []
    _render_element_lines(container, lines, 0, undetermined_lists, section_number)
    if strip_closing_line:
        lines, _removed = strip_closing_boilerplate_lines(lines)
    text = "\n".join(lines).strip() + "\n"
    return text, title


def check_text_coverage(
    raw_html: bytes,
    saved_text: str,
    contract: Dict[str, Any],
    allowed_removed_lines: Optional[List[str]] = None,
) -> List[str]:
    """
    Verifies that every visible word token in the stripped main container appears in saved_text
    (excluding only intentionally removed boilerplate lines). Returns list of missing tokens.
    """
    soup = BeautifulSoup(raw_html, "html.parser")
    container = _select_main_container(soup, contract)
    _strip_chrome(container, contract)
    for tag in container.find_all(list(_SKIP_TAGS)):
        tag.decompose()
    raw_visible = container.get_text(" ", strip=True)
    for rem in (allowed_removed_lines or []):
        raw_visible = raw_visible.replace(rem, " ")
    # Also allow stripping the exact closing boilerplate pattern
    raw_visible = _CLOSING_BOILERPLATE_RE.sub(" ", raw_visible)
    raw_visible = re.sub(
        r'Return to the\s+Zoning and Development Ordinance\s+main page\.\s*'
        r'Contact\s+zoninginfo@clackamas\.us\s+for additional information\.?\s*"?',
        " ",
        raw_visible,
        flags=re.IGNORECASE,
    )
    tok_re = re.compile(r"[A-Za-z0-9]+")
    src_tokens = tok_re.findall(raw_visible)
    dst_tokens = set(tok_re.findall(saved_text))
    missing: List[str] = []
    seen = set()
    for t in src_tokens:
        if t not in dst_tokens and t not in seen:
            seen.add(t)
            missing.append(t)
    return missing


def _normalize_date_to_iso(date_str: str) -> Optional[str]:
    if not date_str:
        return None
    s = date_str.strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y", "%b. %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


_DATE_TOKEN_RE = re.compile(
    r"\b(?:\d{1,2}/\d{1,2}/\d{2,4}|"
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan\.?|Feb\.?|Mar\.?|Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Sept\.?|Oct\.?|Nov\.?|Dec\.?)\s+\d{1,2},\s*\d{4})\b"
)


def parse_history_entries(text: str, section_number: str) -> List[Dict[str, Any]]:
    """
    Parses bracketed legislative history lines, including:
    - closed `[...]` and unclosed `[...$` brackets (sections 805, 846)
    - 'on remand' entries (ZDO-273, 7 places) and LUBA Remand / automatic repeal entries
    - '; ' in place of ', ' before a date (ZDO-248; 10/13/2014 in section 1205)
    - two dates in one entry ('01/04/2016 and 03/01/2016' in section 202, both kept)
    - unnumbered entries ('Amended by 09/08/2026' in section 202, ordinance_number=None)
    - missing space after 'by' ('Amended byOrd.' in sections 1202, 317)
    Raises ValueError if a history bracket contains a date that ends up in no entry.
    """
    entries: List[Dict[str, Any]] = []
    bracket_re = re.compile(
        r"\[([^\[\]\n]*(?:ZDO-\d+|Ord\.?|Ordinance|Amended\s+by|Added\s+by|Repealed\s+by)[^\[\]\n]*)(\]|$)",
        re.IGNORECASE,
    )
    ord_clause_re = re.compile(
        r"^(?:(?P<action>(?:Amended|Adopted|Repealed|Added|Enacted|Revised|Renumbered|Recodified|Superseded|Effective)(?:\s+and\s+[A-Za-z]+)?)\s+by\s*)?"
        r"(?:(?P<qual>(?:Land\s+Use\s+Board\s+of\s+Appeals\s+Remand\s+of|automatic\s+repeal\s+of))\s+)?"
        r"(?:Ord\.?|Ordinance)\s*(?P<number>ZDO-\d+[A-Za-z0-9-]*)"
        r"(?P<rest>.*)$",
        re.IGNORECASE,
    )
    unnum_clause_re = re.compile(
        r"^(?P<action>(?:Amended|Adopted|Repealed|Added|Enacted|Revised|Renumbered|Recodified|Superseded|Effective))\s+by\s+(?P<rest>.*)$",
        re.IGNORECASE,
    )
    date_only_re = re.compile(r"^[\s,]*(" + _DATE_TOKEN_RE.pattern + r")[\s.]*$")

    for m in bracket_re.finditer(text):
        inner = m.group(1)
        is_closed = m.group(2) == "]"
        raw_bracket = f"[{_clean_ws(inner)}{']' if is_closed else ''}"
        raw_clauses = [c.strip() for c in re.split(r";", inner) if c.strip()]

        # Merge stray date-only clause (e.g. "Amended by Ord. ZDO-248; 10/13/2014") onto preceding clause
        clauses: List[str] = []
        for rc in raw_clauses:
            if clauses and date_only_re.match(rc):
                clauses[-1] = f"{clauses[-1]}; {rc}"
            else:
                clauses.append(rc)

        captured_dates: Set[str] = set()
        for clause in clauses:
            c_clean = _clean_ws(clause)
            m_ord = ord_clause_re.match(c_clean)
            if m_ord:
                action = _clean_ws(m_ord.group("action") or "") or None
                qual = _clean_ws(m_ord.group("qual") or "") or None
                if qual and action:
                    action = f"{action} by {qual}"
                elif qual:
                    action = qual
                number = m_ord.group("number").upper()
                rest = m_ord.group("rest") or ""
                if re.search(r"\bon\s+remand\b", rest, re.IGNORECASE):
                    action = f"{action} (on remand)" if action else "on remand"
                dates = [_clean_ws(d) for d in _DATE_TOKEN_RE.findall(rest)]
                if not dates:
                    entries.append({
                        "ordinance_number": number,
                        "action_as_printed": action,
                        "date_as_printed": None,
                        "date_iso": None,
                        "section": section_number,
                        "raw_entry": c_clean,
                        "raw_bracket": raw_bracket,
                    })
                else:
                    for dp in dates:
                        captured_dates.add(dp)
                        entries.append({
                            "ordinance_number": number,
                            "action_as_printed": action,
                            "date_as_printed": dp,
                            "date_iso": _normalize_date_to_iso(dp),
                            "section": section_number,
                            "raw_entry": c_clean,
                            "raw_bracket": raw_bracket,
                        })
                continue

            m_un = unnum_clause_re.match(c_clean)
            if m_un:
                action = _clean_ws(m_un.group("action"))
                rest = m_un.group("rest") or ""
                dates = [_clean_ws(d) for d in _DATE_TOKEN_RE.findall(rest)]
                if dates:
                    for dp in dates:
                        captured_dates.add(dp)
                        entries.append({
                            "ordinance_number": None,
                            "action_as_printed": action,
                            "date_as_printed": dp,
                            "date_iso": _normalize_date_to_iso(dp),
                            "section": section_number,
                            "raw_entry": c_clean,
                            "raw_bracket": raw_bracket,
                        })
                continue

        # Hard fail if any date token in the bracket ended up in no entry
        all_bracket_dates = [_clean_ws(d) for d in _DATE_TOKEN_RE.findall(inner)]
        uncaptured = [d for d in all_bracket_dates if d not in captured_dates]
        if uncaptured:
            raise ValueError(
                f"history parse failed in section {section_number}: date(s) {uncaptured} "
                f"in bracket {raw_bracket!r} ended up in no entry"
            )

    return entries


def _section_sort_key(sec_num: str) -> Tuple[int, str]:
    m = re.match(r"^(\d+)(.*)$", str(sec_num))
    return (int(m.group(1)), m.group(2)) if m else (999999, str(sec_num))


def group_history_by_ordinance(
    section_histories: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Groups numbered history entries by ordinance_number.
    - Unnumbered entries (ordinance_number is None) are skipped here (routed to needs_review.json).
    - multi_date means DIFFERENT normalized ISO dates (not the same date written two ways).
    """
    grouped: Dict[str, Dict[str, Any]] = {}
    for e in section_histories:
        num = e.get("ordinance_number")
        if not num:
            continue
        g = grouped.setdefault(num, {
            "ordinance_number": num,
            "dates_as_printed": [],
            "dates_iso": [],
            "actions_as_printed": [],
            "sections": [],
            "entries": [],
        })
        if e.get("date_as_printed") and e["date_as_printed"] not in g["dates_as_printed"]:
            g["dates_as_printed"].append(e["date_as_printed"])
        if e.get("date_iso") and e["date_iso"] not in g["dates_iso"]:
            g["dates_iso"].append(e["date_iso"])
        if e.get("action_as_printed") and e["action_as_printed"] not in g["actions_as_printed"]:
            g["actions_as_printed"].append(e["action_as_printed"])
        if e["section"] not in g["sections"]:
            g["sections"].append(e["section"])
        g["entries"].append(e)

    for g in grouped.values():
        g["dates_iso"].sort()
        g["sections"].sort(key=_section_sort_key)

    ordinances = sorted(grouped.values(), key=lambda x: x["ordinance_number"])
    multi_date = [o for o in ordinances if len(o["dates_iso"]) > 1]
    return ordinances, multi_date


def build_needs_review(
    all_history_entries: List[Dict[str, Any]],
    grouped_ordinances: List[Dict[str, Any]],
    min_date: str = "2026-01-01",
) -> List[Dict[str, Any]]:
    """
    Implements Part 1.B.4 ruling:
    - Unnumbered entry (ordinance_number is None) -> needs_review.json.
    - Older ordinance (earliest ISO date < min_date) carrying an entry >= min_date -> needs_review.json.
    """
    earliest_by_ord: Dict[str, Optional[str]] = {}
    for o in grouped_ordinances:
        earliest_by_ord[o["ordinance_number"]] = min(o["dates_iso"]) if o["dates_iso"] else None

    items: List[Dict[str, Any]] = []
    for e in all_history_entries:
        num = e.get("ordinance_number")
        d_iso = e.get("date_iso")
        raw_entry = e.get("raw_entry") or e.get("raw_bracket", "")
        if num is None:
            items.append({
                "section": e["section"],
                "ordinance_number": None,
                "date_as_printed": e.get("date_as_printed"),
                "date_iso": d_iso,
                "exact_words": raw_entry,
                "why": "no ordinance number printed",
                "status": "open",
            })
        elif d_iso and d_iso >= min_date:
            earliest = earliest_by_ord.get(num)
            if earliest and earliest < min_date:
                items.append({
                    "section": e["section"],
                    "ordinance_number": num,
                    "date_as_printed": e.get("date_as_printed"),
                    "date_iso": d_iso,
                    "exact_words": raw_entry,
                    "why": f"ordinance earliest printed date is {earliest} (before {min_date}), but section {e['section']} prints {e.get('date_as_printed')}",
                    "status": "open",
                })
    items.sort(key=lambda x: (_section_sort_key(x["section"]), str(x.get("ordinance_number") or "")))
    return items


def extract_index_notes(index_text: str) -> Tuple[Optional[str], Optional[str], str]:
    """
    Extracts from the ZDO index page:
    - legislative_history_sentence (sentence describing what the bracketed history dates mean)
    - official_text_note (sentence stating the copy on file at DTD 'is the final authority')
    - date_field_name ('effective_date' ONLY if county states those are effective dates,
      else 'history_date_as_printed')
    """
    sentences = re.split(r"(?<=[.!?])\s+", _clean_ws(index_text))
    history_sentence = None
    official_note = None

    for s in sentences:
        sl = s.lower()
        if official_note is None and "final authority" in sl:
            official_note = s.strip()
        if history_sentence is None and ("legislative history" in sl or ("bracket" in sl and "ordinance" in sl) or ("amended by ord" in sl)):
            history_sentence = s.strip()

    date_field_name = "history_date_as_printed"
    if history_sentence:
        hsl = history_sentence.lower()
        if "effective date" in hsl or "dates are effective" in hsl or "date shown is the effective" in hsl:
            date_field_name = "effective_date"

    return history_sentence, official_note, date_field_name


def discover_zdo_section_links(raw_html: bytes, base_url: str, contract: Dict[str, Any]) -> List[Dict[str, str]]:
    soup = BeautifulSoup(raw_html, "html.parser")
    container = _select_main_container(soup, contract)
    _strip_chrome(container, contract)

    allowed_hosts = {h.lower() for h in contract.get("hosts_allowed", [])}
    pat = re.compile(contract["selectors"]["zdo_section_link_pattern"], re.IGNORECASE)

    found: Dict[str, Dict[str, str]] = {}
    for a in container.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx")):
            continue
        full = urllib.parse.urljoin(base_url, href).split("#")[0]
        parsed = urllib.parse.urlparse(full)
        if parsed.netloc.lower() not in allowed_hosts:
            continue
        m = pat.match(parsed.path.rstrip("/"))
        if not m:
            continue
        sec_num = m.group(1)
        if sec_num not in found:
            index_title = ""
            tr = a.find_parent("tr")
            if tr is not None:
                cells = [_clean_ws(td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
                if len(cells) >= 2:
                    # Prefer the cell immediately after the link cell, else the second cell
                    link_txt = _clean_ws(a.get_text(" ", strip=True))
                    cand = ""
                    for idx_c, cval in enumerate(cells):
                        if cval == link_txt and idx_c + 1 < len(cells):
                            cand = cells[idx_c + 1]
                            break
                    if not cand:
                        cand = cells[1]
                    index_title = cand
            found[sec_num] = {
                "number": sec_num,
                "url": full,
                "link_text": _clean_ws(a.get_text(" ", strip=True)),
                "index_title": index_title,
            }

    if not found:
        raise SchemaChangedError("zdo_section_links", "no ZDO section links found on index page")

    def _sort_key(item: Dict[str, str]):
        m = re.match(r"^(\d+)(.*)$", item["number"])
        return (int(m.group(1)), m.group(2)) if m else (999999, item["number"])

    return sorted(found.values(), key=_sort_key)


def discover_proposed_links(raw_html: bytes, base_url: str, contract: Dict[str, Any]) -> List[Dict[str, str]]:
    soup = BeautifulSoup(raw_html, "html.parser")
    container = _select_main_container(soup, contract)
    _strip_chrome(container, contract)

    allowed_hosts = {h.lower() for h in contract.get("hosts_allowed", [])}
    link_re = re.compile(r"zdo[-_]?(2\d\d|\d{3,4}[a-zA-Z0-9-]*)", re.IGNORECASE)

    found: Dict[str, Dict[str, str]] = {}
    for a in container.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:")):
            continue
        if re.search(r"\.(pdf|docx?|xlsx?|zip)$", href.split("?")[0], re.IGNORECASE):
            continue
        full = urllib.parse.urljoin(base_url, href).split("#")[0]
        parsed = urllib.parse.urlparse(full)
        if parsed.netloc.lower() not in allowed_hosts:
            continue
        path_low = parsed.path.lower().rstrip("/")
        if path_low in ("/planning/zdo", "/planning/zdoproposed.html", "/planning/zdoproposed"):
            continue
        # Match proposed amendment pages under /planning/ mentioning zdo-<num> in URL or link text
        link_text = _clean_ws(a.get_text(" ", strip=True))
        m = link_re.search(parsed.path) or link_re.search(link_text)
        if not m:
            continue
        if "/planning/" not in path_low:
            continue
        code = f"ZDO-{m.group(1).upper()}"
        if code not in found:
            found[code] = {
                "ordinance_number": code,
                "url": full,
                "link_text": link_text,
            }

    return sorted(found.values(), key=lambda x: x["ordinance_number"])


_PERSONAL_STAFF_LINE_RE = re.compile(
    r"^(?:contact|staff\s+contact|for\s+(?:more\s+)?information|questions\?|project\s+manager|"
    r"assigned\s+planner|planner|lead\s+staff|county\s+contact)\s*:",
    re.IGNORECASE,
)


_CONTACT_SUBLINE_RE = re.compile(
    r"^(?:phone|tel|telephone|direct|fax|email)\s*:",
    re.IGNORECASE,
)


def _is_number_only_title(title: str, sec_num: str) -> bool:
    t = _clean_ws(title or "")
    if not t:
        return True
    return bool(re.fullmatch(rf"(?:ZDO\s+|Section\s+)?{re.escape(str(sec_num))}[:\s-]*", t, re.IGNORECASE))


def _strip_section_number_prefix(title: str, sec_num: str) -> str:
    """Strips leading 'ZDO <num>:' / 'Section <num>:' prefix, keeping county words and capitals."""
    t = _clean_ws(title or "")
    return re.sub(rf"^(?:ZDO|Section)\s+{re.escape(str(sec_num))}\s*[:\-\u2013\u2014]\s*", "", t, flags=re.IGNORECASE).strip()


def _resolve_section_title(sec_num: str, page_title: str, index_title: str) -> str:
    """
    Returns the printed section title from the section page or the index page,
    without any leading 'ZDO <num>:' prefix (since the section has its own column).
    If neither prints a descriptive title (only repeating the number), returns "".
    """
    if not _is_number_only_title(page_title, sec_num):
        return _strip_section_number_prefix(page_title, sec_num)
    if not _is_number_only_title(index_title, sec_num):
        return _strip_section_number_prefix(index_title, sec_num)
    return ""


def _load_accepted_unattributed_changes(repo_root: Path) -> Dict[Tuple[str, str], Dict[str, str]]:
    """
    Loads human-accepted unattributed section text changes from
    sources/or/clackamas/zdo/accepted_unattributed_changes.yaml.
    An entry is valid ONLY when section, new_sha256, accepted_by, and accepted_at
    are all present and non-blank.
    """
    acc_path = repo_root / "sources" / "or" / "clackamas" / "zdo" / "accepted_unattributed_changes.yaml"
    if not acc_path.is_file():
        return {}
    data = yaml.safe_load(acc_path.read_text(encoding="utf-8")) or {}
    items = data.get("accepted") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return {}
    accepted: Dict[Tuple[str, str], Dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        sec = str(item.get("section") or "").strip()
        sha = str(item.get("new_sha256") or "").strip().lower()
        by = str(item.get("accepted_by") or "").strip()
        at = str(item.get("accepted_at") or "").strip()
        if sec and sha and by and at:
            accepted[(sec, sha)] = {"accepted_by": by, "accepted_at": at}
    return accepted


def strip_staff_contact_lines(text: str) -> str:
    """
    Replaces lines naming staff, personal emails, or direct staff phone numbers with
    '[contact details left out]'. Also collapses multi-line 'Contact:' blocks
    (name/title + street address + phone/email) into a single '[contact details left out]'.
    Preserves Oregon Administrative Rule citations (e.g. OAR 660-018-0021) and general
    Planning & Zoning office phone/email when not mixed with personal staff details.
    """
    email_re = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
    phone_re = re.compile(r"(?<!OAR\s)\b(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}\b")
    address_re = re.compile(r"^\d+\s+[A-Za-z0-9.\s]+,\s*Oregon City,\s*OR\s+\d{5}\.?$", re.IGNORECASE)
    planner_title_re = re.compile(r",\s*(?:Principal|Senior|Associate|Assistant|Lead|County)\s+Planner\b", re.IGNORECASE)
    out_lines: List[str] = []
    in_contact_block = False
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            in_contact_block = False
            continue
        is_staff_label = bool(_PERSONAL_STAFF_LINE_RE.match(ln))
        is_subline = bool(in_contact_block and _CONTACT_SUBLINE_RE.match(ln))
        has_email = bool(email_re.search(ln))
        has_phone = bool(phone_re.search(ln))
        has_planner_title = bool(planner_title_re.search(ln))
        is_staff_addr = bool(in_contact_block and address_re.match(ln))
        if is_staff_label:
            in_contact_block = True
        if is_staff_label or is_subline or has_email or has_phone or has_planner_title or is_staff_addr:
            # Keep pure general office line only if no personal email/staff label/title/contact block
            if not is_staff_label and not is_subline and not has_planner_title and not is_staff_addr:
                emails = [e.lower() for e in email_re.findall(ln)]
                if emails and all(e == "zoninginfo@clackamas.us" for e in emails):
                    in_contact_block = False
                    out_lines.append(ln)
                    continue
                if not emails and "503-742-4500" in ln:
                    in_contact_block = False
                    out_lines.append(ln)
                    continue
            if not out_lines or out_lines[-1] != "[contact details left out]":
                out_lines.append("[contact details left out]")
            if has_email or (has_phone and not is_staff_label and not is_subline):
                in_contact_block = False
            continue
        in_contact_block = False
        out_lines.append(ln)
    return "\n".join(out_lines).strip()


def deduplicate_repeated_notice_intro(text: str) -> str:
    """
    On pages like ZDO-294 where the county repeats the opening overview paragraphs both
    before 'Notice of Land Use Public Hearings' and inside it, quote the overview ONCE
    starting from 'Notice of Land Use Public Hearings'.
    """
    lines = text.splitlines()
    notice_idx = None
    for i, ln in enumerate(lines):
        if ln.strip() == "Notice of Land Use Public Hearings":
            notice_idx = i
            break
    if notice_idx is None or notice_idx < 3:
        return text
    before = {ln.strip() for ln in lines[:notice_idx] if len(ln.strip()) > 60}
    after = {ln.strip() for ln in lines[notice_idx + 1:] if len(ln.strip()) > 60}
    if before and len(before & after) >= 2:
        return "\n".join(lines[notice_idx:]).strip()
    return text


def extract_proposed_title(text: str, fallback_title: str) -> str:
    """
    Extracts the county's own Subject line as the proposed record title, normalizing
    extra spacing around ':' and ',' and stripping 'Planning file #s:' prefix.
    Plain '&' is preserved (never '&amp;').
    """
    for ln in text.splitlines():
        s = _clean_ws(html_mod.unescape(ln))
        m = re.match(r"^Subject\s*:\s*(?:Planning\s+file\s+#?s?\s*:\s*)?(.+)$", s, re.IGNORECASE)
        if m:
            subj = m.group(1).strip()
            subj = re.sub(r"\s*:\s*", ": ", subj)
            subj = re.sub(r"\s*,\s*", ", ", subj)
            return subj
    return _clean_ws(html_mod.unescape(fallback_title))


def extract_hearings(text: str) -> List[Dict[str, str]]:
    """
    Extracts structured hearings: [{body, date (ISO YYYY-MM-DD), time_as_printed}].
    """
    date_pat = re.compile(
        r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan\.?|Feb\.?|Mar\.?|Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Sept\.?|Oct\.?|Nov\.?|Dec\.?)\s+\d{1,2},\s*\d{4}\b"
        r"|\b\d{1,2}/\d{1,2}/\d{4}\b"
    )
    hearings: List[Dict[str, str]] = []
    for raw_ln in text.splitlines():
        ln = re.sub(r"^\s*[-*]\s*", "", raw_ln.strip())
        m = re.match(r"^(Planning Commission|Board of County Commissioners)\s*:\s*(.+)$", ln, re.IGNORECASE)
        if not m:
            continue
        body = _clean_ws(m.group(1))
        rest = _clean_ws(m.group(2))
        dm = date_pat.search(rest)
        if not dm:
            continue
        date_printed = _clean_ws(dm.group(0))
        date_iso = _normalize_date_to_iso(date_printed) or date_printed
        hearings.append({
            "body": body,
            "date": date_iso,
            "time_as_printed": rest,
        })
    return hearings


def extract_hearing_dates_as_printed(text: str) -> List[str]:
    """
    Extracts public hearing dates only as printed (no inferred dates).
    """
    date_pat = re.compile(
        r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan\.?|Feb\.?|Mar\.?|Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Sept\.?|Oct\.?|Nov\.?|Dec\.?)\s+\d{1,2},\s*\d{4}\b"
        r"|\b\d{1,2}/\d{1,2}/\d{4}\b"
    )
    dates: List[str] = []
    for ln in text.splitlines():
        if re.search(r"^\s*[-*]?\s*(?:Planning Commission|Board of County Commissioners)\s*:", ln, re.IGNORECASE):
            m = date_pat.search(ln)
            if m:
                val = _clean_ws(m.group(0))
                if val not in dates:
                    dates.append(val)
    if dates:
        return dates

    pat = re.compile(
        r"(?:public\s+)?hearing[^.\n]{0,80}?(" + date_pat.pattern + r")",
        re.IGNORECASE,
    )
    for m in pat.finditer(text):
        snippet = m.group(0)
        if "staff report available" in snippet.lower():
            continue
        val = _clean_ws(m.group(1))
        if val not in dates:
            dates.append(val)
    return dates


def extract_authority_from_planning_page(raw_html: bytes, url: str, fetched_at: str, contract: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    Extracts zoning_office block for clackamas/authority.yaml with a short verbatim
    quoted_sentence (contact line) and separate quoted_office (heading/office name).
    Raises SchemaChangedError if either cannot be found verbatim on the page (no fallback).
    """
    expected = contract.get("expected_authority", {})
    raw_text = raw_html.decode("utf-8", errors="ignore")
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    flat = _clean_ws(soup.get_text(" ", strip=True))
    notes: List[str] = []

    office_cand = expected.get("office", "Planning and Zoning")
    phone_cand = expected.get("phone", "503-742-4500")
    email_cand = expected.get("email", "zoninginfo@clackamas.us")

    if office_cand not in flat:
        m_off = re.search(r"(Planning\s+(?:and|&)\s+Zoning(?:\s+Division)?)", flat, re.IGNORECASE)
        if m_off:
            notes.append(f"office differed: expected '{office_cand}', page shows '{m_off.group(1)}'")
            office_cand = m_off.group(1)
        else:
            raise SchemaChangedError("authority_office", f"office '{office_cand}' not found verbatim on {url}")

    if phone_cand not in flat:
        m_ph = re.search(r"\b(503[-.\s]742[-.\s]\d{4})\b", flat)
        if m_ph:
            notes.append(f"phone differed: expected '{phone_cand}', page shows '{m_ph.group(1)}'")
            phone_cand = m_ph.group(1)
        else:
            raise SchemaChangedError("authority_phone", f"phone '{phone_cand}' not found verbatim on {url}")

    found_email = email_cand if email_cand in flat else None
    if found_email is None:
        m_em = re.search(r"\b([A-Za-z0-9._%+-]+@clackamas\.us)\b", flat, re.IGNORECASE)
        if m_em:
            found_email = m_em.group(1)
            notes.append(f"email differed: expected '{email_cand}', page shows '{found_email}'")

    norm_html = html_mod.unescape(raw_text).replace("\u2011", "-").replace("\xa0", " ")
    raw_norm = " ".join(re.sub(r"<[^>]+>", " ", norm_html).split())

    # 1. Separate short quoted_office from page heading/text (must appear verbatim)
    quoted_office = None
    for h in soup.find_all(["h1", "h2", "h3"]):
        ht = _clean_ws(h.get_text(" ", strip=True))
        if office_cand in ht and ht in raw_norm and len(ht) <= 120:
            quoted_office = ht
            break
    if not quoted_office and office_cand in raw_norm:
        quoted_office = office_cand
    if not quoted_office or quoted_office not in raw_norm:
        raise SchemaChangedError("authority_quoted_office", f"office '{office_cand}' not found verbatim in stripped HTML of {url}")

    # 2. Short contact line quoted_sentence (prefer single <p>/<li> containing phone + email, else tight span)
    quoted_sentence = None
    for el in soup.find_all(["p", "li", "div"]):
        if el.name == "div" and el.find(["p", "div", "li"]):
            continue
        et = _clean_ws(el.get_text(" ", strip=True).replace("\u2011", "-").replace("\xa0", " "))
        if phone_cand in et and len(et) <= 220 and et in raw_norm:
            if not found_email or found_email in et:
                quoted_sentence = et
                break
    if not quoted_sentence:
        # Tight verbatim match containing office before phone (<= 220 chars)
        pat_q = re.compile(re.escape(office_cand) + r".{0,160}?" + re.escape(phone_cand))
        m_q = pat_q.search(raw_norm)
        if m_q:
            end_idx = m_q.end()
            if found_email:
                em_pos = raw_norm.find(found_email, end_idx, end_idx + 80)
                if em_pos != -1:
                    end_idx = em_pos + len(found_email)
            quoted_sentence = raw_norm[m_q.start():end_idx].strip()
    if not quoted_sentence or quoted_sentence not in raw_norm:
        raise SchemaChangedError("authority_quoted_sentence", f"short contact line containing '{phone_cand}' not found verbatim on {url}")

    sha = sha256_bytes(raw_html)
    block: Dict[str, Any] = {
        "office": office_cand,
        "phone": phone_cand,
    }
    if found_email:
        block["email"] = found_email
    block.update({
        "web": url,
        "source_url": url,
        "source_sha256": sha,
        "source_fetched_at": fetched_at,
        "quoted_office": quoted_office,
        "quoted_sentence": quoted_sentence,
    })
    return {"zoning_office": block}, notes


def _format_record_md(frontmatter: Dict[str, Any], body: str) -> str:
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{fm_yaml}\n---\n\n{body.strip()}\n"


def _ord_filename(ord_num: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", ord_num.lower()).strip("_")
    return f"{slug}.md"


def _cache_source_bytes(repo_root: Path, sha: str, data: bytes) -> None:
    cache_dir = repo_root / ".cache" / "pdf_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    p = cache_dir / f"{sha}.bin"
    if not p.exists():
        p.write_bytes(data)


def _write_source_text_capture(
    repo_root: Path,
    url: str,
    fetched_at: str,
    raw_sha256: str,
    raw_html: bytes,
    contract: Dict[str, Any],
) -> Path:
    """
    Writes a small committed plain-text capture of a source page's main text
    (staff contact details removed, zero logos/images/HTML) with source_url,
    source_fetched_at, and source_sha256 header for offline field-accuracy checks.
    """
    main_text, _ = extract_main_text(raw_html, contract, strip_closing_line=True)
    clean_text = strip_staff_contact_lines(main_text)
    jur_parts = str(contract.get("jurisdiction", "or/clackamas")).split("/", 1)
    cap_dir = repo_root / "sources" / jur_parts[0] / jur_parts[1] / "zdo" / "source_captures"
    cap_dir.mkdir(parents=True, exist_ok=True)
    out_path = cap_dir / f"{raw_sha256}.txt"
    payload = (
        f"source_url: {url}\n"
        f"source_fetched_at: {fetched_at}\n"
        f"source_sha256: {raw_sha256}\n"
        "---\n"
        f"{clean_text.rstrip()}\n"
    )
    out_path.write_text(payload, encoding="utf-8", newline="\n")
    return out_path


def _fetch_or_replay(
    url: str,
    crawler: EnactedCrawler,
    capture_store: Optional[CaptureStore],
    offline_replay: bool,
) -> Tuple[bool, int, str, bytes, str, str, str]:
    """Returns (allowed, status_code, final_url, body, content_type, fetched_at, err)."""
    if offline_replay and capture_store is not None:
        meta = capture_store.manifest.get("responses", {}).get(url)
        hit = capture_store.lookup(url)
        if hit is None:
            return False, 0, url, b"", "", format_iso_utc(utc_now()), "missing from capture"
        allowed, status, final_url, body, ct, err = hit
        fetched_at = meta.get("fetched_at") if meta else format_iso_utc(utc_now())
        return allowed, status, final_url, body, ct, fetched_at, err

    fetched_at = format_iso_utc(utc_now())
    allowed, status, final_url, body, ct, err = crawler.fetch_detailed(url, timeout=25)
    if capture_store is not None:
        capture_store.record(url, final_url, status, allowed, body, ct, err, fetched_at)
        capture_store.flush(crawler.request_log)
    return allowed, status, final_url, body, ct, fetched_at, err


def _render_adopted_record_md(
    ord_info: Dict[str, Any],
    sections_by_num: Dict[str, Dict[str, Any]],
    section_bytes_by_num: Dict[str, bytes],
    index_url: str,
    index_bytes: bytes,
    index_fetched_at: str,
    contract: Dict[str, Any],
    official_text_note: str,
    date_field_name: str,
    needs_review_items: List[Dict[str, Any]],
    attributed_diffs_for_ord: Optional[List[Dict[str, Any]]] = None,
    co_listed_notes: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], str, str, bytes]:
    onum = ord_info["ordinance_number"]
    sec_nums = sorted(ord_info["sections"], key=_section_sort_key)

    if len(sec_nums) == 1:
        sec0 = sec_nums[0]
        sec_meta = sections_by_num[sec0]
        prim_url = sec_meta["url"]
        prim_sha = sec_meta["raw_sha256"]
        prim_bytes = section_bytes_by_num[sec0]
        prim_fetched = sec_meta["fetched_at"]
    else:
        prim_url = index_url
        prim_sha = sha256_bytes(index_bytes)
        prim_bytes = index_bytes
        prim_fetched = index_fetched_at

    # Build per-section entries strictly for THIS ordinance
    sec_fm_list: List[Dict[str, Any]] = []
    table_rows: List[str] = []
    date_counts: Dict[str, List[str]] = {}
    for sn in sec_nums:
        smeta = sections_by_num.get(sn, {})
        stitle = smeta.get("title", "")
        ord_entries = [e for e in ord_info["entries"] if e["section"] == sn]
        for oe in ord_entries:
            dp = oe.get("date_as_printed") or ""
            act = oe.get("action_as_printed") or ""
            raw_entry = oe.get("raw_entry") or oe.get("raw_bracket", "")
            sec_fm_list.append({
                "section": str(sn),
                "title": stitle,
                "action": act,
                "date_as_printed": dp,
            })
            if dp:
                date_counts.setdefault(dp, []).append(str(sn))
            safe_title = stitle.replace("|", "\\|")
            safe_entry = raw_entry.replace("|", "\\|")
            table_rows.append(f"| {sn} | {safe_title} | {safe_entry} |")

    # Modal date printed on majority of sections (e.g. '09/08/2026' on 38 of 39 sections)
    modal_date = None
    if date_counts:
        modal_date = sorted(date_counts.items(), key=lambda kv: (-len(kv[1]), kv[0]))[0][0]

    fm: Dict[str, Any] = {
        "record_type": "legislative",
        "instrument_type": "Ordinance",
        "ordinance_number": onum,
        "topic": "zoning",
        "jurisdiction": contract["jurisdiction"],
        "jurisdiction_name": contract["jurisdiction_name"],
        "legislative_body": contract["legislative_body"],
        "title": f"Ord. {onum}",
        "action_status": "Adopted",
        "sections": sec_fm_list,
    }
    if modal_date:
        fm[date_field_name] = modal_date
    fm.update({
        "primary_source_url": prim_url,
        "source_sha256": prim_sha,
        "source_fetched_at": prim_fetched,
        "source_credit": contract["source_credit"],
        "official_text_note": official_text_note,
    })

    # Body
    table_md = (
        "| Section | Title | History entry (as printed) |\n"
        "| :--- | :--- | :--- |\n"
        + "\n".join(table_rows)
    )
    parts: List[str] = [f"## Amended Sections\n\n{table_md}"]

    if date_counts:
        date_bullets = []
        for dp, secs in sorted(date_counts.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if len(secs) == 1:
                date_bullets.append(f"- Section {secs[0]} shows {dp}.")
            else:
                date_bullets.append(f"- {len(secs)} sections show {dp}.")
        date_bullets.append("- The county page does not say what these dates mean.")
        parts.append("## Dates as the county prints them\n\n" + "\n".join(date_bullets))

    # Match open needs_review items that share any printed date with this ordinance
    ord_dates = set(date_counts.keys())
    unmatched = [
        nr for nr in needs_review_items
        if nr.get("status") == "open" and nr.get("date_as_printed") is not None and nr.get("date_as_printed") in ord_dates
    ]
    if unmatched:
        um_lines = []
        for nr in unmatched:
            if nr.get("ordinance_number") is None:
                if nr.get("date_as_printed"):
                    um_lines.append(
                        f'- Section {nr["section"]}, dated {nr["date_as_printed"]}. The county page prints no ordinance number.'
                    )
                else:
                    um_lines.append(
                        f'- Section {nr["section"]}. The county page prints no ordinance number.'
                    )
            else:
                um_lines.append(
                    f'- Section {nr["section"]}: `{nr["exact_words"]}`.'
                )
        parts.append("## Unmatched entries\n\n" + "\n".join(um_lines))

    if co_listed_notes:
        parts.append("## Multiple Ordinances Listed for a Section Change\n\n" + "\n".join(f"- {n}" for n in co_listed_notes))

    if attributed_diffs_for_ord:
        diff_blocks = "\n\n".join(
            f"### Section {d['section']}\n\n```diff\n{d['diff']}\n```"
            for d in attributed_diffs_for_ord
        )
        parts.append(f"## Text Comparison\n\n{diff_blocks}")
    else:
        parts.append(
            "## Comparison Note\n\n"
            "The earlier text of the amended sections was not captured before this baseline run, "
            "so no line-by-line comparison is shown."
        )

    return fm, "\n\n".join(parts) + "\n", prim_sha, prim_bytes


def _merge_proposed_into_adopted_parts(existing_md: str, adopted_fm: Dict[str, Any], adopted_body: str) -> Tuple[Dict[str, Any], str]:
    """
    Additive update when a Proposed record becomes Adopted:
    keeps the proposal's text and hearings under '## As proposed'.
    Returns (merged_fm, merged_body).
    """
    old_parts = existing_md.split("---", 2)
    old_fm: Dict[str, Any] = {}
    old_body = existing_md
    if len(old_parts) >= 3:
        old_fm = yaml.safe_load(old_parts[1]) or {}
        old_body = old_parts[2].strip()

    merged_fm = dict(adopted_fm)
    if old_fm.get("title") and merged_fm.get("title") == f"Ord. {merged_fm.get('ordinance_number')}":
        merged_fm["title"] = old_fm["title"]
    if old_fm.get("hearings"):
        merged_fm["hearings"] = old_fm["hearings"]
    if old_fm.get("status_as_of"):
        merged_fm["proposed_status_as_of"] = old_fm["status_as_of"]

    as_proposed_section = "## As proposed\n\n" + old_body.strip()
    merged_body = adopted_body.strip() + "\n\n" + as_proposed_section + "\n"
    return merged_fm, merged_body


def _merge_proposed_into_adopted(existing_md: str, adopted_fm: Dict[str, Any], adopted_body: str) -> str:
    merged_fm, merged_body = _merge_proposed_into_adopted_parts(existing_md, adopted_fm, adopted_body)
    return _format_record_md(merged_fm, merged_body)


def run_poll(
    repo_root: Path,
    source_key: str = DEFAULT_SOURCE_KEY,
    contract_rel: str = DEFAULT_CONTRACT_REL,
    dry_run: bool = False,
    capture_dir: Optional[Path] = None,
    from_capture_dir: Optional[Path] = None,
    crawler: Optional[EnactedCrawler] = None,
    skip_screenshot: bool = False,
    allow_unaccepted_replay: bool = False,
) -> Dict[str, Any]:
    if allow_unaccepted_replay and from_capture_dir is None:
        raise ValueError("allow_unaccepted_replay is only permitted with --from-capture")

    contract = load_contract(repo_root, contract_rel)
    allowed_hosts = {h.lower() for h in contract.get("hosts_allowed", [])}
    if crawler is None:
        crawler = EnactedCrawler(allowed_hosts=allowed_hosts)
    elif crawler.allowed_hosts is None:
        crawler.allowed_hosts = allowed_hosts

    offline_replay = from_capture_dir is not None
    capture_store = None
    if offline_replay:
        capture_store = CaptureStore(from_capture_dir=from_capture_dir)
    elif capture_dir is not None:
        capture_store = CaptureStore(capture_dir=capture_dir)

    # 1. Always run source_timeline FIRST (unless offline rebuild explicitly skipping terms gate)
    if allow_unaccepted_replay:
        tl_res = {"exit_code": 0, "stop_reason": None, "rows": [], "skipped_for_replay": True}
    else:
        tl_res = run_source_timeline(
            source_key=source_key,
            repo_root=repo_root,
            crawler=crawler,
            capture_store=capture_store,
            offline_replay=offline_replay,
            dry_run=dry_run,
            skip_screenshot=skip_screenshot,
        )
    if tl_res["exit_code"] != 0:
        if capture_store and not offline_replay:
            capture_store.flush(crawler.request_log)
        return {
            "exit_code": tl_res["exit_code"],
            "stop_reason": tl_res["stop_reason"],
            "timeline": tl_res,
            "sections_count": 0,
            "adopted_records": [],
            "proposed_records": [],
            "unattributed_changes": [],
            "record_differences": [],
            "removed_proposed": [],
            "removed_sections": [],
            "multi_date_ordinances": [],
            "undetermined_lists": [],
            "needs_review": [],
        }

    urls = contract["urls"]
    zdo_index_url = urls["zdo_index"]
    proposed_index_url = urls["proposed_index"]
    authority_url = urls["authority_page"]

    # 2. Fetch ZDO index
    allowed, status, final_url, index_bytes, _ct, index_fetched_at, err = _fetch_or_replay(
        zdo_index_url, crawler, capture_store, offline_replay
    )
    if not allowed or status != 200:
        raise RuntimeError(f"failed to fetch ZDO index {zdo_index_url}: status={status} err={err}")

    index_text, _index_title = extract_main_text(index_bytes, contract)
    history_sentence, official_text_note, date_field_name = extract_index_notes(index_text)
    if not official_text_note:
        raise SchemaChangedError("official_text_note", "final authority wording missing on ZDO index")

    section_links = discover_zdo_section_links(index_bytes, final_url, contract)
    print(f"[poll_clackamas] Found {len(section_links)} ZDO section link(s) on index page (expected {contract.get('expected_counts', {}).get('sections')}).")
    print(f"[poll_clackamas] History date field selected: {date_field_name}")
    if history_sentence:
        print(f"[poll_clackamas] Index history sentence: {history_sentence}")

    # Load previous baseline for change comparison
    zdo_dir = repo_root / "sources" / "or" / "clackamas" / "zdo"
    sections_dir = zdo_dir / "sections"
    prev_index_path = zdo_dir / "index.json"
    prev_index: Dict[str, Dict[str, Any]] = {}
    if prev_index_path.is_file():
        old_data = json.loads(prev_index_path.read_text(encoding="utf-8"))
        for sec in old_data.get("sections", []):
            prev_index[str(sec["number"])] = sec

    prev_proposed_path = zdo_dir / "proposed.json"
    prev_proposed: Dict[str, Dict[str, Any]] = {}
    if prev_proposed_path.is_file():
        for p in json.loads(prev_proposed_path.read_text(encoding="utf-8")).get("proposed", []):
            prev_proposed[str(p["ordinance_number"])] = p

    accepted_unattributed = _load_accepted_unattributed_changes(repo_root)
    accepted_now: Dict[Tuple[str, str], Dict[str, str]] = {}

    # 3. Fetch every section page
    sections_data: List[Dict[str, Any]] = []
    sections_by_num: Dict[str, Dict[str, Any]] = {}
    all_history_entries: List[Dict[str, Any]] = []
    section_texts_by_num: Dict[str, str] = {}
    section_bytes_by_num: Dict[str, bytes] = {}
    unattributed_changes: List[Dict[str, Any]] = []
    unattributed_sections: Set[str] = set()
    attributed_diffs: Dict[str, List[Dict[str, Any]]] = {}
    co_listed_by_ord: Dict[str, List[str]] = {}
    undetermined_lists: List[Dict[str, Any]] = []

    current_sec_nums: Set[str] = set()
    for slink in section_links:
        sec_num = str(slink["number"])
        current_sec_nums.add(sec_num)
        sec_url = slink["url"]
        s_allowed, s_status, s_final, s_bytes, _s_ct, s_fetched_at, s_err = _fetch_or_replay(
            sec_url, crawler, capture_store, offline_replay
        )
        if not s_allowed or s_status != 200:
            raise RuntimeError(f"failed to fetch section {sec_num} ({sec_url}): status={s_status} err={s_err}")

        s_text, s_title = extract_main_text(
            s_bytes,
            contract,
            section_number=sec_num,
            undetermined_lists=undetermined_lists,
            strip_closing_line=True,
        )
        if not s_title:
            raise SchemaChangedError("section_title", f"missing title on section {sec_num}")

        resolved_title = _resolve_section_title(sec_num, s_title, slink.get("index_title", ""))
        s_sha = sha256_bytes(s_text.encode("utf-8"))
        s_raw_sha = sha256_bytes(s_bytes)
        s_hist = parse_history_entries(s_text, sec_num)
        section_bytes_by_num[sec_num] = s_bytes

        # Compare against previous baseline if present
        keep_old_in_force = False
        if sec_num in prev_index:
            old_sec = prev_index[sec_num]
            old_text_path = sections_dir / f"{sec_num}.txt"
            if old_sec.get("sha256") != s_sha and old_text_path.is_file():
                old_text = old_text_path.read_text(encoding="utf-8")
                old_ords = {h["ordinance_number"] for h in old_sec.get("history_entries", []) if h.get("ordinance_number")}
                new_ords = sorted({h["ordinance_number"] for h in s_hist if h.get("ordinance_number")} - old_ords)
                diff_lines = list(
                    difflib.unified_diff(
                        old_text.splitlines(),
                        s_text.splitlines(),
                        fromfile=f"a/sources/or/clackamas/zdo/sections/{sec_num}.txt",
                        tofile=f"b/sources/or/clackamas/zdo/sections/{sec_num}.txt",
                        lineterm="",
                    )
                )
                if new_ords:
                    if len(new_ords) >= 2:
                        joined_ords = ", ".join(new_ords)
                        note_txt = f"Section {sec_num}: the county's history lists all of these new ordinances for this change ({joined_ords})."
                        for nord in new_ords:
                            co_listed_by_ord.setdefault(nord, []).append(note_txt)
                    for nord in new_ords:
                        attributed_diffs.setdefault(nord, []).append({
                            "section": sec_num,
                            "url": s_final,
                            "fetched_at": s_fetched_at,
                            "raw_sha256": s_raw_sha,
                            "diff": "\n".join(diff_lines),
                        })
                else:
                    acc_key = (sec_num, s_sha.lower())
                    if acc_key in accepted_unattributed:
                        accepted_now[acc_key] = accepted_unattributed[acc_key]
                        print(f"[poll_clackamas] Unattributed change accepted for section {sec_num} (hash {s_sha[:12]}... by {accepted_unattributed[acc_key]['accepted_by']}).")
                    else:
                        # Part 1.D.1: do NOT replace saved section text, index, or history for this section!
                        keep_old_in_force = True
                        unattributed_sections.add(sec_num)
                        unattributed_changes.append({
                            "change_type": "text_changed_no_new_ordinance",
                            "section": sec_num,
                            "url": s_final,
                            "detected_at": s_fetched_at,
                            "old_sha256": old_sec.get("sha256"),
                            "new_sha256": s_sha,
                            "new_raw_sha256": s_raw_sha,
                            "new_text": s_text,
                            "diff_preview": "\n".join(diff_lines[:40]),
                            "status": "open",
                        })

        if keep_old_in_force:
            old_sec = prev_index[sec_num]
            old_text_path = sections_dir / f"{sec_num}.txt"
            kept_text = old_text_path.read_text(encoding="utf-8")
            section_texts_by_num[sec_num] = kept_text
            all_history_entries.extend(old_sec.get("history_entries", []))
            sections_data.append(old_sec)
            sections_by_num[sec_num] = old_sec
        else:
            sec_entry = {
                "number": sec_num,
                "title": resolved_title,
                "url": s_final,
                "sha256": s_sha,
                "raw_sha256": s_raw_sha,
                "fetched_at": s_fetched_at,
                "history_entries": s_hist,
            }
            section_texts_by_num[sec_num] = s_text
            all_history_entries.extend(s_hist)
            sections_data.append(sec_entry)
            sections_by_num[sec_num] = sec_entry

    # Part 1.D.2: Report any section that disappeared from the index (exit 4), keeping old data intact
    removed_sections = sorted(set(prev_index.keys()) - current_sec_nums, key=_section_sort_key)
    for rsec in removed_sections:
        old_sec = prev_index[rsec]
        unattributed_sections.add(rsec)
        unattributed_changes.append({
            "change_type": "section_removed",
            "section": rsec,
            "url": old_sec.get("url"),
            "detected_at": index_fetched_at,
            "old_sha256": old_sec.get("sha256"),
            "new_sha256": None,
            "status": "open",
        })
        old_text_path = sections_dir / f"{rsec}.txt"
        if old_text_path.is_file():
            section_texts_by_num[rsec] = old_text_path.read_text(encoding="utf-8")
        all_history_entries.extend(old_sec.get("history_entries", []))
        sections_data.append(old_sec)
        sections_by_num[rsec] = old_sec
        print(f"[poll_clackamas] Section disappeared from index (exit 4): {rsec}")

    if undetermined_lists:
        print(f"[poll_clackamas] Undetermined list label(s) rendered as '- ': {len(undetermined_lists)}")
        for ul in undetermined_lists:
            print(f"  - section {ul['section']}: <{ul['tag']} {ul['attrs']}> ({ul['reason']})")

    sections_data.sort(key=lambda s: _section_sort_key(s["number"]))
    grouped_ordinances, multi_date_ordinances = group_history_by_ordinance(all_history_entries)
    if multi_date_ordinances:
        print(f"[poll_clackamas] Multi-date ordinance(s) found: {[m['ordinance_number'] for m in multi_date_ordinances]}")

    min_date = contract.get("adopted_record_min_date", "2026-01-01")
    needs_review_items = build_needs_review(all_history_entries, grouped_ordinances, min_date=min_date)
    if needs_review_items:
        print(f"[poll_clackamas] Entries sent to needs_review.json: {len(needs_review_items)}")

    # 4. Fetch proposed amendments index & pages (never PDFs!)
    p_allowed, p_status, p_final, prop_idx_bytes, _p_ct, prop_idx_fetched_at, p_err = _fetch_or_replay(
        proposed_index_url, crawler, capture_store, offline_replay
    )
    if not p_allowed or p_status != 200:
        raise RuntimeError(f"failed to fetch proposed index {proposed_index_url}: status={p_status} err={p_err}")

    proposed_links = discover_proposed_links(prop_idx_bytes, p_final, contract)
    print(f"[poll_clackamas] Found {len(proposed_links)} proposed amendment link(s) (expected {contract.get('expected_counts', {}).get('proposed_amendments')}).")

    proposed_items: List[Dict[str, Any]] = []
    proposed_bytes_by_num: Dict[str, bytes] = {}
    for plink in proposed_links:
        pnum = plink["ordinance_number"]
        purl = plink["url"]
        pa_allowed, pa_status, pa_final, pa_bytes, _pa_ct, pa_fetched_at, pa_err = _fetch_or_replay(
            purl, crawler, capture_store, offline_replay
        )
        if not pa_allowed or pa_status != 200:
            raise RuntimeError(f"failed to fetch proposed page {pnum} ({purl}): status={pa_status} err={pa_err}")

        pa_text, pa_heading = extract_main_text(
            pa_bytes,
            contract,
            section_number=pnum,
            undetermined_lists=undetermined_lists,
            strip_closing_line=True,
        )
        if not pa_heading:
            raise SchemaChangedError("proposed_title", f"missing title on proposed page {pnum}")

        pa_title = extract_proposed_title(pa_text, pa_heading)
        deduped_text = deduplicate_repeated_notice_intro(pa_text)
        overview_clean = strip_staff_contact_lines(deduped_text)
        hearings = extract_hearings(pa_text)
        hearing_dates = extract_hearing_dates_as_printed(pa_text)
        status_as_of = pa_fetched_at[:10]
        proposed_bytes_by_num[pnum] = pa_bytes
        proposed_items.append({
            "ordinance_number": pnum,
            "title": pa_title,
            "url": pa_final,
            "raw_sha256": sha256_bytes(pa_bytes),
            "fetched_at": pa_fetched_at,
            "status_as_of": status_as_of,
            "overview_text": overview_clean,
            "hearings": hearings,
            "hearing_dates_as_printed": hearing_dates,
        })

    current_proposed_nums = {p["ordinance_number"] for p in proposed_items}
    removed_proposed = sorted(set(prev_proposed.keys()) - current_proposed_nums)
    for rp in removed_proposed:
        print(f"[poll_clackamas] Proposed amendment no longer listed (outcome not inferred): {rp}")

    # 5. Fetch planning contact page for authority.yaml
    a_allowed, a_status, a_final, auth_bytes, _a_ct, auth_fetched_at, a_err = _fetch_or_replay(
        authority_url, crawler, capture_store, offline_replay
    )
    if not a_allowed or a_status != 200:
        raise RuntimeError(f"failed to fetch authority page {authority_url}: status={a_status} err={a_err}")
    auth_dict, auth_notes = extract_authority_from_planning_page(auth_bytes, a_final, auth_fetched_at, contract)
    for note in auth_notes:
        print(f"[poll_clackamas] Authority note: {note}")

    if capture_store and not offline_replay:
        capture_store.flush(crawler.request_log)

    # 6. Prepare Adopted records: ONLY if EARLIEST printed ISO date >= min_date (2026-01-01) OR new attributed diff
    watch_terms = load_health_watch_terms(repo_root)
    health_rulings = load_health_rulings(repo_root)
    health_review_held: List[Dict[str, Any]] = []

    ord_dir = repo_root / "clackamas" / "ordinances"
    adopted_records_written: List[Dict[str, Any]] = []
    proposed_records_written: List[Dict[str, Any]] = []
    record_differences: List[Dict[str, Any]] = []

    for ord_info in grouped_ordinances:
        onum = ord_info["ordinance_number"]
        has_new_diff = onum in attributed_diffs
        earliest_iso = min(ord_info["dates_iso"]) if ord_info["dates_iso"] else None
        is_new_by_earliest_date = bool(earliest_iso and earliest_iso >= min_date)
        if not (is_new_by_earliest_date or has_new_diff):
            continue

        fm, body, prim_sha, prim_bytes = _render_adopted_record_md(
            ord_info=ord_info,
            sections_by_num=sections_by_num,
            section_bytes_by_num=section_bytes_by_num,
            index_url=final_url,
            index_bytes=index_bytes,
            index_fetched_at=index_fetched_at,
            contract=contract,
            official_text_note=official_text_note,
            date_field_name=date_field_name,
            needs_review_items=needs_review_items,
            attributed_diffs_for_ord=attributed_diffs.get(onum),
            co_listed_notes=co_listed_by_ord.get(onum),
        )
        rec_path = ord_dir / _ord_filename(onum)
        rec_rel = rec_path.relative_to(repo_root).as_posix()

        if rec_path.is_file():
            existing = rec_path.read_text(encoding="utf-8")
            old_parts = existing.split("---", 2)
            old_fm = (yaml.safe_load(old_parts[1]) or {}) if len(old_parts) >= 3 else {}
            is_existing_proposed = str(old_fm.get("action_status", "")).strip().lower() == "proposed"
            if is_existing_proposed:
                merged_fm, merged_body = _merge_proposed_into_adopted_parts(existing, fm, body)
                allowed_hw, final_fm, merged_md, hw_items = apply_health_watch_check(
                    onum, merged_fm, merged_body, watch_terms, health_rulings
                )
                if not allowed_hw:
                    needs_review_items.extend(hw_items)
                    health_review_held.extend(hw_items)
                    print(f"[poll_clackamas] Health watch term(s) without covering ruling; held in needs_review.json: {onum}")
                    if not dry_run:
                        rec_path.unlink()
                    continue
                rec_info = {
                    "path": rec_rel,
                    "ordinance_number": onum,
                    "title": final_fm["title"],
                    "action_status": final_fm["action_status"],
                    date_field_name: final_fm.get(date_field_name),
                }
                diff = "\n".join(
                    difflib.unified_diff(
                        existing.splitlines(),
                        merged_md.splitlines(),
                        fromfile=f"existing/{rec_info['path']}",
                        tofile=f"adopted/{rec_info['path']}",
                        lineterm="",
                    )
                )
                record_differences.append({"path": rec_info["path"], "transition": "proposed_to_adopted", "diff": diff})
                adopted_records_written.append(rec_info)
                if not dry_run:
                    rec_path.write_text(merged_md, encoding="utf-8", newline="\n")
                    _cache_source_bytes(repo_root, prim_sha, prim_bytes)
                    _write_source_text_capture(repo_root, final_fm["primary_source_url"], final_fm["source_fetched_at"], prim_sha, prim_bytes, contract)
                continue

            allowed_hw, final_fm, rendered, hw_items = apply_health_watch_check(
                onum, fm, body, watch_terms, health_rulings
            )
            if not allowed_hw:
                needs_review_items.extend(hw_items)
                health_review_held.extend(hw_items)
                print(f"[poll_clackamas] Health watch term(s) without covering ruling; removed from ordinances/ and listed in needs_review.json: {onum}")
                if not dry_run:
                    rec_path.unlink()
                continue
            rec_info = {
                "path": rec_rel,
                "ordinance_number": onum,
                "title": final_fm["title"],
                "action_status": final_fm["action_status"],
                date_field_name: final_fm.get(date_field_name),
            }
            if existing != rendered:
                if _only_health_field_differs(existing, rendered):
                    if not dry_run:
                        rec_path.write_text(rendered, encoding="utf-8", newline="\n")
                    print(f"[poll_clackamas] Re-applied health ruling field on {rec_info['path']}")
                else:
                    diff = "\n".join(
                        difflib.unified_diff(
                            existing.splitlines(),
                            rendered.splitlines(),
                            fromfile=f"existing/{rec_info['path']}",
                            tofile=f"new/{rec_info['path']}",
                            lineterm="",
                        )
                    )
                    record_differences.append({"path": rec_info["path"], "diff": diff})
                    print(f"[poll_clackamas] Existing record differs (not overwritten): {rec_info['path']}")
        else:
            allowed_hw, final_fm, rendered, hw_items = apply_health_watch_check(
                onum, fm, body, watch_terms, health_rulings
            )
            if not allowed_hw:
                needs_review_items.extend(hw_items)
                health_review_held.extend(hw_items)
                print(f"[poll_clackamas] Health watch term(s) without covering ruling; held in needs_review.json: {onum}")
                continue
            rec_info = {
                "path": rec_rel,
                "ordinance_number": onum,
                "title": final_fm["title"],
                "action_status": final_fm["action_status"],
                date_field_name: final_fm.get(date_field_name),
            }
            adopted_records_written.append(rec_info)
            if not dry_run:
                ord_dir.mkdir(parents=True, exist_ok=True)
                rec_path.write_text(rendered, encoding="utf-8", newline="\n")
                _cache_source_bytes(repo_root, prim_sha, prim_bytes)
                _write_source_text_capture(repo_root, final_fm["primary_source_url"], final_fm["source_fetched_at"], prim_sha, prim_bytes, contract)

    # 7. Prepare Proposed records
    for pitem in proposed_items:
        pnum = pitem["ordinance_number"]
        status_as_of = pitem["status_as_of"]
        hearings = pitem["hearings"]
        all_hearings_past = bool(hearings) and all(h["date"] < status_as_of for h in hearings)

        fm_p: Dict[str, Any] = {
            "record_type": "legislative",
            "instrument_type": "Ordinance",
            "ordinance_number": pnum,
            "topic": "zoning",
            "jurisdiction": contract["jurisdiction"],
            "jurisdiction_name": contract["jurisdiction_name"],
            "legislative_body": contract["legislative_body"],
            "title": pitem["title"],
            "action_status": "Proposed",
            "status_as_of": status_as_of,
        }
        if hearings:
            fm_p["hearings"] = hearings
        fm_p.update({
            "primary_source_url": pitem["url"],
            "source_sha256": pitem["raw_sha256"],
            "source_fetched_at": pitem["fetched_at"],
            "source_credit": contract["source_credit"],
            "official_text_note": official_text_note,
        })

        body_sections: List[str] = [
            f"## Overview (quoted from county page)\n\n```text\n{pitem['overview_text']}\n```"
        ]
        if hearings:
            hearing_lines = "\n".join(f"- {h['body']}: {h['date']} ({h['time_as_printed']})" for h in hearings)
            body_sections.append(f"## Hearings\n\n{hearing_lines}")
        if all_hearings_past:
            body_sections.append(
                f"On {status_as_of}, the county page listed this as proposed. It does not state an outcome."
            )
        body_sections.append(
            f"## County Page\n\nLinked documents are not downloaded here. Read the county page at {pitem['url']}."
        )
        body_p = "\n\n".join(body_sections) + "\n"

        rec_path = ord_dir / _ord_filename(pnum)
        allowed_hw, final_fm_p, rendered_p, hw_items = apply_health_watch_check(
            pnum, fm_p, body_p, watch_terms, health_rulings
        )
        if not allowed_hw:
            needs_review_items.extend(hw_items)
            health_review_held.extend(hw_items)
            print(f"[poll_clackamas] Health watch term(s) without covering ruling; held in needs_review.json: {pnum}")
            if not dry_run and rec_path.is_file():
                rec_path.unlink()
            continue

        p_info = {
            "path": rec_path.relative_to(repo_root).as_posix(),
            "ordinance_number": pnum,
            "title": final_fm_p["title"],
            "action_status": final_fm_p["action_status"],
            "status_as_of": status_as_of,
            "hearings": hearings,
        }

        if rec_path.is_file():
            existing = rec_path.read_text(encoding="utf-8")
            if existing != rendered_p:
                if _only_health_field_differs(existing, rendered_p):
                    if not dry_run:
                        rec_path.write_text(rendered_p, encoding="utf-8", newline="\n")
                    print(f"[poll_clackamas] Re-applied health ruling field on {p_info['path']}")
                else:
                    diff = "\n".join(
                        difflib.unified_diff(
                            existing.splitlines(),
                            rendered_p.splitlines(),
                            fromfile=f"existing/{p_info['path']}",
                            tofile=f"new/{p_info['path']}",
                            lineterm="",
                        )
                    )
                    record_differences.append({"path": p_info["path"], "diff": diff})
                    print(f"[poll_clackamas] Existing proposed record differs (not overwritten): {p_info['path']}")
        else:
            proposed_records_written.append(p_info)
            if not dry_run:
                ord_dir.mkdir(parents=True, exist_ok=True)
                rec_path.write_text(rendered_p, encoding="utf-8", newline="\n")
                _cache_source_bytes(repo_root, pitem["raw_sha256"], proposed_bytes_by_num[pnum])
                _write_source_text_capture(repo_root, pitem["url"], pitem["fetched_at"], pitem["raw_sha256"], proposed_bytes_by_num[pnum], contract)

    # 8. Persist baseline, history, needs_review, proposed, authority, unattributed changes, record_differences, health
    if not dry_run:
        sections_dir.mkdir(parents=True, exist_ok=True)
        for sec_num, s_text in section_texts_by_num.items():
            if sec_num in unattributed_sections:
                continue  # preserve old file in force untouched
            (sections_dir / f"{sec_num}.txt").write_text(s_text, encoding="utf-8", newline="\n")

        index_out = {
            "source_url": final_url,
            "raw_sha256": sha256_bytes(index_bytes),
            "fetched_at": index_fetched_at,
            "legislative_history_sentence": history_sentence,
            "official_text_note": official_text_note,
            "date_field_used": date_field_name,
            "section_count": len(sections_data),
            "sections": sections_data,
        }
        (zdo_dir / "index.json").write_text(json.dumps(index_out, indent=2) + "\n", encoding="utf-8", newline="\n")

        history_out = {
            "source_url": final_url,
            "legislative_history_sentence": history_sentence,
            "date_field_used": date_field_name,
            "ordinance_count": len(grouped_ordinances),
            "multi_date_ordinances": [m["ordinance_number"] for m in multi_date_ordinances],
            "ordinances": grouped_ordinances,
        }
        (zdo_dir / "history.json").write_text(json.dumps(history_out, indent=2) + "\n", encoding="utf-8", newline="\n")

        nr_out = {
            "source_url": final_url,
            "min_adopted_date": min_date,
            "items": needs_review_items,
        }
        (zdo_dir / "needs_review.json").write_text(json.dumps(nr_out, indent=2) + "\n", encoding="utf-8", newline="\n")

        proposed_out = {
            "source_url": p_final,
            "fetched_at": prop_idx_fetched_at,
            "removed_since_previous": removed_proposed,
            "proposed": [
                {
                    "ordinance_number": p["ordinance_number"],
                    "title": p["title"],
                    "url": p["url"],
                    "raw_sha256": p["raw_sha256"],
                    "fetched_at": p["fetched_at"],
                    "status_as_of": p["status_as_of"],
                    "hearings": p["hearings"],
                }
                for p in proposed_items
            ],
        }
        (zdo_dir / "proposed.json").write_text(json.dumps(proposed_out, indent=2) + "\n", encoding="utf-8", newline="\n")

        # Authority file + cached raw HTML
        auth_sha = auth_dict["zoning_office"]["source_sha256"]
        auth_cache_path = repo_root / ".cache" / f"{auth_sha}.html"
        auth_cache_path.parent.mkdir(parents=True, exist_ok=True)
        auth_cache_path.write_bytes(auth_bytes)
        auth_path = repo_root / "clackamas" / "authority.yaml"
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        auth_path.write_text(yaml.safe_dump(auth_dict, sort_keys=False), encoding="utf-8", newline="\n")

        if unattributed_changes or accepted_now:
            uc_path = repo_root / "status" / "unattributed_changes.json"
            uc_path.parent.mkdir(parents=True, exist_ok=True)
            uc_existing: List[Dict[str, Any]] = []
            if uc_path.is_file():
                uc_existing = json.loads(uc_path.read_text(encoding="utf-8")).get("changes", [])
            changed_uc = False
            for existing_item in uc_existing:
                ekey = (str(existing_item.get("section") or "").strip(), str(existing_item.get("new_sha256") or "").strip().lower())
                if existing_item.get("status") == "open" and ekey in accepted_now:
                    existing_item["status"] = "accepted"
                    existing_item["accepted_by"] = accepted_now[ekey]["accepted_by"]
                    existing_item["accepted_at"] = accepted_now[ekey]["accepted_at"]
                    changed_uc = True
            seen_open_keys = {
                (str(c.get("section") or "").strip(), str(c.get("new_sha256") or "").strip().lower(), c.get("change_type"))
                for c in uc_existing
                if c.get("status") == "open"
            }
            for item in unattributed_changes:
                ikey = (str(item.get("section") or "").strip(), str(item.get("new_sha256") or "").strip().lower(), item.get("change_type"))
                if ikey not in seen_open_keys:
                    uc_existing.append(item)
                    seen_open_keys.add(ikey)
                    changed_uc = True
            if changed_uc or not uc_path.is_file():
                uc_path.write_text(
                    json.dumps({"changes": uc_existing}, indent=2) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )

        if record_differences:
            rd_path = repo_root / "status" / "record_differences.json"
            rd_path.parent.mkdir(parents=True, exist_ok=True)
            rd_path.write_text(
                json.dumps({"differences": record_differences}, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )

        status_path = repo_root / "status" / "sources.json"
        health = load_source_health(status_path)
        record_source_check(
            source_id="clackamas_zdo",
            url=zdo_index_url,
            success=True,
            changed=bool(adopted_records_written or proposed_records_written or attributed_diffs),
            health_data=health,
            now_iso=index_fetched_at,
        )
        record_source_check(
            source_id="clackamas_zdo_proposed",
            url=proposed_index_url,
            success=True,
            changed=bool(proposed_records_written or removed_proposed),
            health_data=health,
            now_iso=prop_idx_fetched_at,
        )
        save_source_health(
            health,
            status_path=status_path,
            only_if_meaningful=True,
            artifact_path=repo_root / "sources-health.json",
        )

    exit_code = UNATTRIBUTED_EXIT_CODE if unattributed_changes else 0
    return {
        "exit_code": exit_code,
        "stop_reason": "unattributed section change or removed section detected" if unattributed_changes else None,
        "timeline": tl_res,
        "sections_count": len(sections_data),
        "ordinance_count": len(grouped_ordinances),
        "multi_date_ordinances": multi_date_ordinances,
        "needs_review": needs_review_items,
        "health_review_held": health_review_held,
        "undetermined_lists": undetermined_lists,
        "history_sentence": history_sentence,
        "official_text_note": official_text_note,
        "date_field_name": date_field_name,
        "adopted_records": adopted_records_written,
        "proposed_records": proposed_records_written,
        "unattributed_changes": unattributed_changes,
        "record_differences": record_differences,
        "removed_proposed": removed_proposed,
        "removed_sections": removed_sections,
        "authority_notes": auth_notes,
        "authority": auth_dict,
    }


def _is_captured_ok(capture_dir: Path, manifest: Dict[str, Any], url: str) -> bool:
    meta = manifest.get("responses", {}).get(url)
    if not meta:
        return False
    if int(meta.get("status_code", 0)) != 200 or not meta.get("allowed", True):
        return False
    bf = meta.get("body_file")
    if not bf:
        return False
    return (capture_dir / bf).is_file()


def _min_spacing(req_log: List[Dict[str, Any]]) -> Optional[float]:
    vals = [r["host_spacing_s"] for r in req_log if r.get("host_spacing_s") is not None]
    return min(vals) if vals else None


def run_resume_capture(
    repo_root: Path,
    capture_dir: Path,
    max_requests: int = 100,
    source_key: str = DEFAULT_SOURCE_KEY,
    contract_rel: str = DEFAULT_CONTRACT_REL,
    crawler: Optional[EnactedCrawler] = None,
) -> Dict[str, Any]:
    """
    Resumes a partial capture with a live robots.txt re-check, a hard request cap, and zero retries:
    1. Preserves Session 1 log as session_1_request_log.json (never overwrites Session 1 fetched_at).
    2. Re-reads robots.txt live FIRST; stops (exit 3) if unreadable or sha256 differs from Session 1.
    3. Skips already-captured HTTP 200 URLs.
    4. Fetches in order: missing ZDO sections -> zdoproposed.html -> proposed pages -> /planning.
    5. Hard cap: max_requests live requests total in Session 2 (robots.txt included); zero retries.
    6. Stops immediately on first block, challenge page, non-200, cross-host redirect, timeout, or error.
    7. Saves each HTTP 200 page as it arrives and logs Session 1 and Session 2 separately in sessions.json.
    """
    contract = load_contract(repo_root, contract_rel)
    src_cfg = load_source_config(repo_root, source_key)
    allowed_hosts = {h.lower() for h in contract.get("hosts_allowed", [])}
    capture_store = CaptureStore(capture_dir=capture_dir)

    # Preserve Session 1 request log intact
    s1_backup = capture_dir / "session_1_request_log.json"
    orig_log_path = capture_dir / "request_log.json"
    if not s1_backup.is_file() and orig_log_path.is_file():
        s1_backup.write_text(orig_log_path.read_text(encoding="utf-8"), encoding="utf-8")
    s1_log = json.loads(s1_backup.read_text(encoding="utf-8")) if s1_backup.is_file() else []

    sessions_path = capture_dir / "sessions.json"
    sessions_data: Dict[str, Any] = {"sessions": []}
    if sessions_path.is_file():
        sessions_data = json.loads(sessions_path.read_text(encoding="utf-8"))
    if not any(s.get("session") == 1 for s in sessions_data["sessions"]):
        sessions_data["sessions"].append({
            "session": 1,
            "started_at": s1_log[0]["timestamp"] if s1_log else None,
            "ended_at": s1_log[-1]["timestamp"] if s1_log else None,
            "requests": len(s1_log),
            "smallest_gap_s": _min_spacing(s1_log),
            "log_file": "session_1_request_log.json",
            "stop_reason": (
                "Code bug in scripts/poll_clackamas.py (NameError: sec_final instead of s_final) "
                "immediately after fetching /planning/zdo101; Playwright goto also timed out at 60 s "
                "while fetching 16 same-host assets spaced 5 s apart."
            ),
        })

    if crawler is None:
        crawler = EnactedCrawler(allowed_hosts=allowed_hosts, max_requests=max_requests)
    else:
        crawler.allowed_hosts = allowed_hosts
        crawler.max_requests = max_requests

    s2_started_at = format_iso_utc(utc_now())
    s2_stop_reason: Optional[str] = None
    s2_exit_code = 0
    s2_saved_urls: List[str] = []
    skipped_already_captured: List[str] = []
    skipped_due_to_cap: List[str] = []
    robots_url = src_cfg["items"]["robots"]["url"]
    robots_matched: Optional[bool] = None

    def _save_session_2() -> None:
        s2_ended_at = format_iso_utc(utc_now())
        (capture_dir / "session_2_request_log.json").write_text(
            json.dumps(crawler.request_log, indent=2) + "\n", encoding="utf-8"
        )
        # Keep combined request_log.json synced without losing Session 1
        combined = list(s1_log) + list(crawler.request_log)
        capture_store.manifest["request_log"] = combined
        capture_store.flush(combined)
        entry = {
            "session": 2,
            "started_at": s2_started_at,
            "ended_at": s2_ended_at,
            "requests": len(crawler.request_log),
            "live_requests_made": crawler.live_requests_made,
            "max_requests": max_requests,
            "smallest_gap_s": _min_spacing(crawler.request_log),
            "robots_matched_session_1": robots_matched,
            "saved_new_urls": len(s2_saved_urls),
            "skipped_already_captured": len(skipped_already_captured),
            "skipped_due_to_cap": skipped_due_to_cap,
            "log_file": "session_2_request_log.json",
            "stop_reason": s2_stop_reason,
            "exit_code": s2_exit_code,
        }
        sessions_data["sessions"] = [s for s in sessions_data["sessions"] if s.get("session") != 2]
        sessions_data["sessions"].append(entry)
        sessions_path.write_text(json.dumps(sessions_data, indent=2) + "\n", encoding="utf-8")

    # Condition 2: Re-read robots.txt live FIRST and verify identical SHA-256
    saved_robots = capture_store.lookup(robots_url)
    if saved_robots is None or saved_robots[1] != 200:
        s2_stop_reason = "Session 1 robots.txt missing from capture manifest"
        s2_exit_code = STOP_EXIT_CODE
        _save_session_2()
        return {"exit_code": s2_exit_code, "stop_reason": s2_stop_reason, "requests": len(crawler.request_log), "skipped_due_to_cap": skipped_due_to_cap}

    saved_robots_sha = sha256_bytes(saved_robots[3])
    try:
        r_status, r_final, r_bytes, r_err = crawler.fetch_robots_txt(robots_url, timeout=15)
    except RequestCapExceededError as rce:
        s2_stop_reason = str(rce)
        s2_exit_code = STOP_EXIT_CODE
        _save_session_2()
        return {"exit_code": s2_exit_code, "stop_reason": s2_stop_reason, "requests": len(crawler.request_log), "skipped_due_to_cap": skipped_due_to_cap}

    r_host_ok = urllib.parse.urlparse(r_final).netloc.lower() in allowed_hosts
    r_sha = sha256_bytes(r_bytes) if r_bytes else None
    if r_status != 200 or not r_host_ok or detect_bot_check(r_bytes):
        robots_matched = False
        s2_stop_reason = f"robots.txt re-read failed (status={r_status}, final_url={r_final}, err={r_err})"
        s2_exit_code = STOP_EXIT_CODE
        _save_session_2()
        return {"exit_code": s2_exit_code, "stop_reason": s2_stop_reason, "requests": len(crawler.request_log), "skipped_due_to_cap": skipped_due_to_cap}
    if r_sha != saved_robots_sha:
        robots_matched = False
        s2_stop_reason = f"robots.txt changed since Session 1 (saved={saved_robots_sha}, current={r_sha})"
        s2_exit_code = STOP_EXIT_CODE
        _save_session_2()
        return {"exit_code": s2_exit_code, "stop_reason": s2_stop_reason, "requests": len(crawler.request_log), "skipped_due_to_cap": skipped_due_to_cap}

    robots_matched = True
    print(f"[resume_capture] robots.txt re-read OK and matched Session 1 (sha256={r_sha[:16]}...).")
    _save_session_2()

    # Build ordered URL queue from saved ZDO index:
    # 1) Missing ZDO sections FIRST
    # 2) zdoproposed.html -> discovered proposed amendment pages
    # 3) /planning
    urls = contract["urls"]
    zdo_index_url = urls["zdo_index"]
    proposed_index_url = urls["proposed_index"]
    authority_url = urls["authority_page"]

    saved_index = capture_store.lookup(zdo_index_url)
    if saved_index is None or saved_index[1] != 200:
        s2_stop_reason = "Saved ZDO index missing from capture manifest"
        s2_exit_code = 1
        _save_session_2()
        return {"exit_code": s2_exit_code, "stop_reason": s2_stop_reason, "requests": len(crawler.request_log), "skipped_due_to_cap": skipped_due_to_cap}

    section_links = discover_zdo_section_links(saved_index[3], saved_index[2], contract)
    missing_sections = []
    for sl in section_links:
        if _is_captured_ok(capture_dir, capture_store.manifest, sl["url"]):
            skipped_already_captured.append(sl["url"])
        else:
            missing_sections.append(sl["url"])

    print(f"[resume_capture] ZDO sections: {len(section_links)} total, {len(skipped_already_captured)} already captured, {len(missing_sections)} to fetch.")

    def _fetch_one(target_url: str) -> Tuple[bool, Optional[bytes], Optional[str]]:
        nonlocal s2_stop_reason, s2_exit_code
        if _is_captured_ok(capture_dir, capture_store.manifest, target_url):
            skipped_already_captured.append(target_url)
            meta = capture_store.manifest["responses"][target_url]
            return True, (capture_dir / meta["body_file"]).read_bytes(), meta.get("final_url", target_url)
        try:
            fetched_at = format_iso_utc(utc_now())
            allowed, status, final_url, body, ct, err = crawler.fetch_detailed(target_url, timeout=25)
        except RequestCapExceededError:
            skipped_due_to_cap.append(target_url)
            return False, None, None

        host_ok = urllib.parse.urlparse(final_url).netloc.lower() in allowed_hosts
        if not allowed or status != 200 or not host_ok or detect_bot_check(body):
            s2_stop_reason = (
                f"stopped on {target_url} (allowed={allowed}, status={status}, "
                f"final_url={final_url}, bot_check={bool(status == 200 and detect_bot_check(body))}, err={err})"
            )
            s2_exit_code = STOP_EXIT_CODE
            _save_session_2()
            return False, None, None

        capture_store.record(target_url, final_url, status, allowed, body, ct, err, fetched_at)
        s2_saved_urls.append(target_url)
        _save_session_2()
        return True, body, final_url

    # Phase 1: missing ZDO sections FIRST
    stopped_hard = False
    for sec_url in missing_sections:
        ok, _body, _final = _fetch_one(sec_url)
        if not ok:
            if s2_stop_reason:
                stopped_hard = True
                break
            # Hit cap; record remaining items cleanly without any further requests
            idx = missing_sections.index(sec_url)
            skipped_due_to_cap.extend(missing_sections[idx + 1:])
            break

    # Phase 2: zdoproposed.html
    proposed_bytes = None
    proposed_final = proposed_index_url
    if not stopped_hard:
        if skipped_due_to_cap:
            if not _is_captured_ok(capture_dir, capture_store.manifest, proposed_index_url):
                skipped_due_to_cap.append(proposed_index_url)
        else:
            ok, proposed_bytes, proposed_final = _fetch_one(proposed_index_url)
            if not ok and s2_stop_reason:
                stopped_hard = True

    # Phase 3: linked proposed amendment pages (never PDFs)
    if not stopped_hard and proposed_bytes:
        prop_links = discover_proposed_links(proposed_bytes, proposed_final or proposed_index_url, contract)
        print(f"[resume_capture] Discovered {len(prop_links)} proposed amendment link(s).")
        for pl in prop_links:
            if skipped_due_to_cap:
                if not _is_captured_ok(capture_dir, capture_store.manifest, pl["url"]):
                    skipped_due_to_cap.append(pl["url"])
                continue
            ok, _pb, _pf = _fetch_one(pl["url"])
            if not ok and s2_stop_reason:
                stopped_hard = True
                break

    # Phase 4: /planning (authority page)
    if not stopped_hard:
        if skipped_due_to_cap:
            if not _is_captured_ok(capture_dir, capture_store.manifest, authority_url):
                skipped_due_to_cap.append(authority_url)
        else:
            ok, _ab, _af = _fetch_one(authority_url)
            if not ok and s2_stop_reason:
                stopped_hard = True

    if not stopped_hard and skipped_due_to_cap:
        s2_stop_reason = f"request cap ({max_requests}) reached; skipped {len(skipped_due_to_cap)} URL(s)"
        print(f"[resume_capture] {s2_stop_reason}")
    _save_session_2()
    return {
        "exit_code": s2_exit_code,
        "stop_reason": s2_stop_reason,
        "requests": len(crawler.request_log),
        "saved_new_urls": len(s2_saved_urls),
        "skipped_already_captured": len(skipped_already_captured),
        "skipped_due_to_cap": skipped_due_to_cap,
        "smallest_gap_s": _min_spacing(crawler.request_log),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Deterministic Clackamas County ZDO importer.")
    parser.add_argument("--dry-run", action="store_true", help="Do not write records or baseline files")
    parser.add_argument("--capture", default=None, help="Capture folder to save live responses")
    parser.add_argument("--resume-capture", default=None, help="Resume a partial capture folder under cap/rules")
    parser.add_argument("--max-requests", type=int, default=100, help="Hard live request cap for --resume-capture")
    parser.add_argument("--from-capture", default=None, help="Capture folder for offline replay (no network)")
    parser.add_argument("--allow-unaccepted-replay", action="store_true", help="Offline rebuild only (requires --from-capture); never for live runs")
    parser.add_argument("--repo-root", default=str(REPO_DIR), help="Repository root path")
    parser.add_argument("--skip-screenshot", action="store_true", help="Skip Playwright screenshot (unit tests)")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    if args.allow_unaccepted_replay and not args.from_capture:
        print("[poll_clackamas] ERROR: --allow-unaccepted-replay requires --from-capture", file=sys.stderr)
        return 2
    if args.resume_capture:
        res = run_resume_capture(
            repo_root=repo_root,
            capture_dir=Path(args.resume_capture),
            max_requests=args.max_requests,
        )
        print(
            f"[resume_capture] exit_code={res['exit_code']} requests={res['requests']} "
            f"saved_new={res.get('saved_new_urls', 0)} skipped_existing={res.get('skipped_already_captured', 0)} "
            f"skipped_cap={len(res.get('skipped_due_to_cap', []))} smallest_gap_s={res.get('smallest_gap_s')}"
        )
        if res.get("stop_reason"):
            print(f"[resume_capture] NOTE/STOP: {res['stop_reason']}", file=sys.stderr)
        return res["exit_code"]

    res = run_poll(
        repo_root=repo_root,
        dry_run=args.dry_run,
        capture_dir=Path(args.capture) if args.capture else None,
        from_capture_dir=Path(args.from_capture) if args.from_capture else None,
        skip_screenshot=args.skip_screenshot,
        allow_unaccepted_replay=args.allow_unaccepted_replay,
    )
    print(f"[poll_clackamas] exit_code={res['exit_code']} sections={res['sections_count']} adopted_written={len(res['adopted_records'])} proposed_written={len(res['proposed_records'])} unattributed={len(res['unattributed_changes'])}")
    if res.get("stop_reason"):
        print(f"[poll_clackamas] STOP: {res['stop_reason']}", file=sys.stderr)
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
