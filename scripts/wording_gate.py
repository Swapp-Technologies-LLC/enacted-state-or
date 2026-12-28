"""
wording_gate.py
Enacted Source-Check & Water Neutrality Wording Gate.
Enforces the copy invariants defined in docs/ENACTED_SOCIAL_VOICE_2026-10-02.md
and the absence-detection specification:
Never, outside a verbatim quote:
late, overdue, missed, missing, failed, fails, delayed, behind, still, yet, finally,
required to (unless inside the quoted rule), should, must, any second person, we, ?, !.
Zero model calls. Pure deterministic regex scan.
"""

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

import yaml

# Banned standalone tokens outside verbatim quotes
BANNED_WORDS = [
    "late",
    "overdue",
    "missed",
    "missing",
    "failed",
    "fails",
    "delayed",
    "behind",
    "still",
    "yet",
    "finally",
    "should",
    "must",
    # Second person pronouns
    "you",
    "your",
    "yours",
    "yourself",
    "yourselves",
    # First person plural pronouns (Enacted speaks as "Enacted", never "we")
    "we",
    "us",
    "our",
    "ours",
    "ourselves",
    # Health/safety evaluative terms (ratified Oct 4, 2026 water rules)
    "safe",
    "unsafe",
    "clean",
    "contaminated",
    "toxic",
    "dangerous",
    "healthy",
    "drinkable",
    # Evaluative comparison terms (computed comparisons forbidden outside quotes)
    "passed",
    "compliant",
    "within",
    "exceeds",
    "above",
    "below",
    "elevated",
    "concerning",
    "boil",
    "filter",
    "flush",
]

# Multi-word phrase outside quoted rules
BANNED_PHRASES = [
    r"\brequired\s+to\b",
    r"\bforever\s+chemicals\b",
    r"\bwithin\s+limits\b",
    r"\btest\s+your\s+water\b",
    r"\bdon't\s+drink\b",
]

BANNED_PUNCTUATION = ["?", "!"]

# Exact approved county-supplied sentences exempted in frontmatter/prose (ig57 1.D)
APPROVED_COUNTY_SENTENCES = (
    "Every effort is made to keep this site accurate and up to date, however the current version on file at the offices of the Department of Transportation and Development is the final authority.",
    "Source: Clackamas County, Oregon, Zoning and Development Ordinance",
)

# Exact approved repository status sentence allowed in README/prose (ig59 item 5)
APPROVED_REPO_SENTENCES = (
    "The Oregon pages are not live there yet",
)

# Frontmatter fields that hold the county's own verbatim words (exempt from wording gate)
COUNTY_VERBATIM_FRONTMATTER_FIELDS = (
    "quoted_text",
    "quoted_sentence",
    "quoted_office",
    "agency_statement",
    "rule",
    "basis",
    "citation",
    "sections[].title",
    "hearings[].time_as_printed",
    "health_related_record.quote",
)

_COUNTY_VERBATIM_LEAF_KEYS = {
    "quoted_text",
    "quoted_sentence",
    "quoted_office",
    "agency_statement",
    "rule",
    "basis",
    "citation",
}
_COUNTY_VERBATIM_PATHS = {
    "sections[].title",
    "hearings[].time_as_printed",
    "health_related_record.quote",
}


def strip_verbatim_quotes(text: str) -> str:
    """
    Strips verbatim quotes, code blocks, and markup syntax from markdown/HTML text
    so that only Enacted's original editorial prose is checked.
    """
    # 1. Remove fenced code blocks (```...```)
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)

    # 2. Remove inline code (`...`)
    cleaned = re.sub(r"`[^`]*`", " ", cleaned)

    # 3. Remove HTML head, style, and script tags
    cleaned = re.sub(r"<head[\s\S]*?</head>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<style[\s\S]*?</style>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<script[\s\S]*?</script>", " ", cleaned, flags=re.IGNORECASE)

    # 4. Remove HTML comments (<!-- ... -->) and DOCTYPE declarations (<!DOCTYPE ...>)
    cleaned = re.sub(r"<!--[\s\S]*?-->", " ", cleaned)
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", " ", cleaned, flags=re.IGNORECASE)

    # 5. Remove HTML blockquote and code tags
    cleaned = re.sub(r"<blockquote[\s\S]*?</blockquote>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<code[\s\S]*?</code>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<pre[\s\S]*?</pre>", " ", cleaned, flags=re.IGNORECASE)

    # 5b. Remove quoted substrings in straight, curly quotation marks, or HTML entities
    cleaned = re.sub(r'"[^"]*"', " ", cleaned)
    cleaned = re.sub(r'“[^”]*”', " ", cleaned)
    cleaned = re.sub(r'&ldquo;[\s\S]*?&rdquo;', " ", cleaned)
    cleaned = re.sub(r'&ldquo;[\s\S]*?&rdquo;', " ", cleaned)
    cleaned = re.sub(r'&quot;[^&]*&quot;', " ", cleaned)

    # 5c. Allow ratified glyph labels, rule status phrases, and exact approved county/repo sentences
    cleaned = re.sub(r'\bLimit not yet in force\b', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bProposed\.?\s+Not a rule yet\.?\b', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bThe compliance date is still ahead\b', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\babove AL\b', ' ', cleaned, flags=re.IGNORECASE)
    for approved in APPROVED_COUNTY_SENTENCES + APPROVED_REPO_SENTENCES:
        pattern = r"\s+".join(re.escape(tok) for tok in approved.split())
        cleaned = re.sub(pattern, " ", cleaned)

    # 5d. Remove URLs and mailto links so domains like .us do not match pronouns
    cleaned = re.sub(r'https?://[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'www\.[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'mailto:[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', ' ', cleaned)

    # 6. Remove remaining HTML tags (<tag ...>)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)

    # 7. Remove Markdown blockquote lines (lines beginning with optional whitespace and >)
    lines = cleaned.splitlines()
    non_quote_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        # Also strip YAML/quoted strings inside cadence_basis or verbatim quotes if in frontmatter
        if any(k in line for k in (
            'rule:', 'agency_statement:', 'basis:', 'quoted_text:', 'quoted_sentence:', 'citation:',
            'quoted_office:', 'primary_source_url:', 'source_url:', 'web:',
        )):
            continue
        non_quote_lines.append(line)

    return "\n".join(non_quote_lines)


def _split_frontmatter(text: str) -> Tuple[Optional[str], str]:
    """Splits YAML front matter from markdown body without modifying either."""
    if not (text.startswith("---\n") or text.startswith("---\r\n")):
        return None, text
    first_nl = text.find("\n")
    rest = text[first_nl + 1:]
    m = re.search(r"^---[ \t]*(?:\r?\n|$)", rest, flags=re.MULTILINE)
    if not m:
        return None, text
    fm_raw = rest[:m.start()]
    body = rest[m.end():]
    return fm_raw, body


def _scan_text_against_rules(text: str, prefix: str = "") -> List[str]:
    """Checks plain text (quotes NOT stripped) against banned words, phrases, and punctuation."""
    violations = []
    for word in BANNED_WORDS:
        pattern = rf"\b{re.escape(word)}\b"
        matches = list(re.finditer(pattern, text, flags=re.IGNORECASE))
        if matches:
            violations.append(f"{prefix}banned word '{word}' found ({len(matches)} time(s))")

    for phrase_pattern in BANNED_PHRASES:
        matches = list(re.finditer(phrase_pattern, text, flags=re.IGNORECASE))
        if matches:
            violations.append(f"{prefix}banned phrase matching '{phrase_pattern}' found ({len(matches)} time(s))")

    for punct in BANNED_PUNCTUATION:
        if punct in text:
            count = text.count(punct)
            violations.append(f"{prefix}banned punctuation '{punct}' found ({count} time(s))")
    return violations


def _is_exempt_frontmatter_field(leaf_key: str, norm_path: str) -> bool:
    return leaf_key in _COUNTY_VERBATIM_LEAF_KEYS or norm_path in _COUNTY_VERBATIM_PATHS


def _strip_urls_and_approved_county_sentences(val: str) -> str:
    cleaned = re.sub(r"\s+", " ", val).strip()
    for approved in APPROVED_COUNTY_SENTENCES:
        pattern = r"\s+".join(re.escape(tok) for tok in approved.split())
        cleaned = re.sub(pattern, " ", cleaned)
    cleaned = re.sub(r'https?://[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'www\.[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'mailto:[^\s\)\]>\]\'"]+', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', ' ', cleaned)
    return cleaned


def _scan_frontmatter(fm_raw: str) -> List[str]:
    """
    Parses YAML front matter first so single/double YAML quotes are never treated
    as verbatim quotations. Exempts only APPROVED_COUNTY_SENTENCES and fields in
    COUNTY_VERBATIM_FRONTMATTER_FIELDS.
    """
    try:
        data = yaml.safe_load(fm_raw)
    except yaml.YAMLError as exc:
        return [f"frontmatter YAML parse error: {exc}"]

    if data is None:
        return []
    if not isinstance(data, dict):
        return ["frontmatter is not a YAML mapping"]

    violations: List[str] = []

    def _walk(obj: Any, path: str, norm_path: str, leaf_key: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                ks = str(k)
                child_path = f"{path}.{ks}" if path else ks
                child_norm = f"{norm_path}.{ks}" if norm_path else ks
                _walk(v, child_path, child_norm, ks)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                child_path = f"{path}[{idx}]"
                child_norm = f"{norm_path}[]"
                _walk(item, child_path, child_norm, leaf_key)
        elif isinstance(obj, str):
            if _is_exempt_frontmatter_field(leaf_key, norm_path):
                return
            cleaned = _strip_urls_and_approved_county_sentences(obj)
            violations.extend(_scan_text_against_rules(cleaned, prefix=f"frontmatter '{path}': "))

    _walk(data, "", "", "")
    return violations


def scan_wording_gate(text: str) -> Tuple[bool, List[str]]:
    """
    Scans text against the wording gate.
    For markdown with YAML front matter, parses YAML values first so YAML quotation
    marks do not hide banned words.
    Returns (True, []) if clean, or (False, [violations]) if banned terms appear.
    """
    fm_raw, body = _split_frontmatter(text)
    violations: List[str] = []
    if fm_raw is not None:
        violations.extend(_scan_frontmatter(fm_raw))
    prose = strip_verbatim_quotes(body)
    violations.extend(_scan_text_against_rules(prose))
    passed = len(violations) == 0
    return passed, violations


class WordingGateViolationError(ValueError):
    """Raised when text violates the Enacted wording gate."""
    pass


def assert_wording_gate(text: str, context_label: str = "text") -> None:
    """Raises WordingGateViolationError if the text contains any banned words outside quotes."""
    passed, violations = scan_wording_gate(text)
    if not passed:
        raise WordingGateViolationError(
            f"Wording gate violation in {context_label}: " + "; ".join(violations)
        )


SKIP_DIRS = {".git", ".cache", "tests", "scripts", "verification", "status", "docs", ".github", "__pycache__", ".pytest_cache", "node_modules"}
RECORD_SUBDIRS = ("ordinances", "council_bills", "zta_amendments", "zoning_code")


def collect_public_files(repo_root: Path) -> List[Path]:
    """Collects every public text document and record markdown file under repo_root."""
    found: List[Path] = []
    seen = set()

    def _add(p: Path) -> None:
        if p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(p)

    for top in ("README.md", "PROVENANCE.md"):
        _add(repo_root / top)

    sources_dir = repo_root / "sources"
    if sources_dir.is_dir():
        for tl_md in sorted(sources_dir.glob("*/*/timeline/TIMELINE.md")):
            _add(tl_md)

    for entry in sorted(repo_root.iterdir()):
        if not entry.is_dir() or entry.name in SKIP_DIRS or entry.name.startswith("."):
            continue
        _add(entry / "SOURCING_BLOCKED.md")
        for sub in RECORD_SUBDIRS:
            sub_dir = entry / sub
            if sub_dir.is_dir():
                for md in sorted(sub_dir.glob("*.md")):
                    if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                        _add(md)
        cov_dir = entry / "recorded_covenants"
        if cov_dir.is_dir():
            for md in sorted(cov_dir.glob("*/*.md")):
                if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                    _add(md)

    water_dir = repo_root / "water" / "measurements"
    if water_dir.is_dir():
        for md in sorted(water_dir.glob("*/*.md")):
            if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                _add(md)

    return sorted(found, key=lambda p: p.relative_to(repo_root).as_posix())


def collect_record_files(repo_root: Path) -> List[Path]:
    """Collects only legislative, covenant, and water record markdown files under repo_root."""
    found: List[Path] = []
    seen = set()

    def _add(p: Path) -> None:
        if p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(p)

    for entry in sorted(repo_root.iterdir()):
        if not entry.is_dir() or entry.name in SKIP_DIRS or entry.name.startswith("."):
            continue
        for sub in RECORD_SUBDIRS:
            sub_dir = entry / sub
            if sub_dir.is_dir():
                for md in sorted(sub_dir.glob("*.md")):
                    if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                        _add(md)
        cov_dir = entry / "recorded_covenants"
        if cov_dir.is_dir():
            for md in sorted(cov_dir.glob("*/*.md")):
                if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                    _add(md)

    water_dir = repo_root / "water" / "measurements"
    if water_dir.is_dir():
        for md in sorted(water_dir.glob("*/*.md")):
            if md.name not in ("README.md", "SOURCING_BLOCKED.md"):
                _add(md)

    return sorted(found, key=lambda p: p.relative_to(repo_root).as_posix())


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Enacted Source-Check & Wording Gate CLI.")
    parser.add_argument(
        "target_dir",
        nargs="?",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory to scan.",
    )
    args = parser.parse_args(argv)
    repo_root = Path(args.target_dir).resolve()
    if not repo_root.is_dir():
        print(f"[wording_gate] ERROR: directory not found: {repo_root}", file=sys.stderr)
        return 1

    files = collect_public_files(repo_root)
    if not files:
        print(f"[wording_gate] ERROR: found 0 files to check in {repo_root}", file=sys.stderr)
        return 1

    record_files = collect_record_files(repo_root)
    if not record_files:
        print(f"[wording_gate] ERROR: found 0 record files to check in {repo_root}", file=sys.stderr)
        return 1

    failing = 0
    for fpath in files:
        rel = fpath.relative_to(repo_root).as_posix()
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        passed, violations = scan_wording_gate(text)
        if not passed:
            failing += 1
            print(f"[wording_gate] FAIL: {rel}: " + "; ".join(violations))

    if failing > 0:
        print(f"[wording_gate] Read {len(files)} file(s): {failing} file(s) failed.")
        return 1

    print(f"[wording_gate] Read {len(files)} file(s): 0 violations.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
