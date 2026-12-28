#!/usr/bin/env python3
"""
scripts/source_timeline.py
Config-driven Policy & robots.txt Timeline Tracker for Enacted state repositories.
Swapp Technologies LLC

Runs FIRST in every ingestion run, before any legislative page is read.
- Reads sources/<state>/<county>/source.yaml (no jurisdiction names hardcoded here).
- Checks robots.txt and policy page via EnactedCrawler (same UA, robots.txt, >= 5 s spacing).
- Saves exact robots.txt bytes and normalized main policy text only on first/changed runs.
- Appends a hash-chained row per item per run to timeline.jsonl (prev_row_sha256).
- Regenerates TIMELINE.md.
- Saves full-page Playwright Chromium screenshot (with bottom date/time/URL strip) and raw HTML
  under $ENACTED_PRIVATE_DIR/<state>/<county>/ when ENACTED_PRIVATE_DIR is set.
- Enforces STOP RULE via approved_terms.yaml (exit code 3 on any stop condition).
"""

import os
import re
import sys
import io
import json
import yaml
import hashlib
import argparse
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List, Set

from bs4 import BeautifulSoup

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_DIR = SCRIPT_DIR.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from scripts.crawler import EnactedCrawler, ENACTED_USER_AGENT

STOP_EXIT_CODE = 3
TIMELINE_HEAD_FILENAME = "timeline.head.json"

BOT_CHECK_PATTERNS = [
    re.compile(r"verify you are human", re.IGNORECASE),
    re.compile(r"cf-browser-verification|cf-challenge", re.IGNORECASE),
    re.compile(r"g-recaptcha|hcaptcha|turnstile", re.IGNORECASE),
    re.compile(r"access denied.*reference #", re.IGNORECASE),
    re.compile(r"checking your browser before accessing", re.IGNORECASE),
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_file_ts(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_quotes_and_spaces(text: str) -> str:
    t = text.replace("\u2018", "'").replace("\u2019", "'")
    t = t.replace("\u201c", '"').replace("\u201d", '"')
    t = t.replace("\u00a0", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def detect_bot_check(raw_bytes: bytes) -> bool:
    sample = raw_bytes[:16384].decode("utf-8", errors="ignore")
    for pat in BOT_CHECK_PATTERNS:
        if pat.search(sample):
            return True
    return False


def extract_policy_main_text(raw_html: bytes, policy_cfg: Dict[str, Any]) -> str:
    """
    Extracts main content text from a policy HTML page, removing menus, sidebars,
    events, headers, footers, scripts, and images, then normalizes whitespace.
    """
    soup = BeautifulSoup(raw_html, "html.parser")

    # Select main content container if available
    container = None
    for sel in policy_cfg.get("main_selectors", ["main", "article", "body"]):
        found = soup.select_one(sel)
        if found is not None and found.get_text(" ", strip=True):
            container = found
            break
    if container is None:
        container = soup.body or soup

    # Remove non-content elements inside the chosen container
    for sel in policy_cfg.get("remove_selectors", []):
        for el in container.select(sel):
            el.decompose()

    # Remove common sidebar/events/menu classes/ids by keyword if still nested
    for el in list(container.find_all(True)):
        if el.attrs is None:
            continue
        classes = " ".join(el.get("class", [])) if isinstance(el.get("class"), list) else str(el.get("class", ""))
        el_id = str(el.get("id", ""))
        combined = f"{classes} {el_id}".lower()
        if re.search(r"\b(sidebar|site-footer|site-header|main-menu|breadcrumbs?|upcoming-events|events-widget)\b", combined):
            el.decompose()

    # Extract readable text block-by-block with whitespace normalization (no consecutive dedup)
    blocks: List[str] = []
    block_tags = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "dt", "dd", "blockquote")
    for node in container.find_all(block_tags):
        # Skip if ancestor block tag already captured text
        if node.name == "p" and node.find_parent(("li", "blockquote")):
            continue
        txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if txt:
            blocks.append(txt)

    if blocks:
        return "\n".join(blocks).strip() + "\n"

    fallback = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
    return (fallback + "\n") if fallback else ""


def redact_policy_staff_contact(text: str) -> str:
    """
    Replaces a named staff contact (name + email + optional direct phone) in the
    public copy of the policy page with '[staff contact left out]'.
    Leaves the exact unredacted text untouched for sha256 comparison and private archives.
    """
    return re.sub(
        r"Contact\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\s+at\s+[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:\s+or\s+\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4})?\.",
        "Contact [staff contact left out].",
        text,
    )


class CaptureStore:
    """Saves/replays HTTP responses and request logs in a local capture folder."""
    def __init__(self, capture_dir: Optional[Path] = None, from_capture_dir: Optional[Path] = None):
        self.capture_dir = Path(capture_dir) if capture_dir else None
        self.from_capture_dir = Path(from_capture_dir) if from_capture_dir else None
        self.manifest: Dict[str, Any] = {"created_at": format_iso_utc(utc_now()), "responses": {}, "request_log": []}

        if self.from_capture_dir:
            mpath = self.from_capture_dir / "manifest.json"
            if mpath.is_file():
                self.manifest = json.loads(mpath.read_text(encoding="utf-8"))
        elif self.capture_dir:
            (self.capture_dir / "files").mkdir(parents=True, exist_ok=True)
            mpath = self.capture_dir / "manifest.json"
            if mpath.is_file():
                self.manifest = json.loads(mpath.read_text(encoding="utf-8"))

    def record(
        self,
        url: str,
        final_url: str,
        status_code: int,
        allowed: bool,
        body: bytes,
        content_type: str = "",
        error: str = "",
        fetched_at: Optional[str] = None,
    ) -> None:
        if not self.capture_dir:
            return
        body_bytes = body or b""
        sha = sha256_bytes(body_bytes)
        rel_file = f"files/{sha}.bin"
        out_file = self.capture_dir / rel_file
        out_file.parent.mkdir(parents=True, exist_ok=True)
        if not out_file.exists():
            out_file.write_bytes(body_bytes)
        self.manifest["responses"][url] = {
            "url": url,
            "final_url": final_url,
            "status_code": status_code,
            "allowed": allowed,
            "content_type": content_type,
            "body_file": rel_file,
            "sha256": sha,
            "fetched_at": fetched_at or format_iso_utc(utc_now()),
            "error": error,
        }
        self.flush()

    def flush(self, request_log: Optional[List[Dict[str, Any]]] = None) -> None:
        if not self.capture_dir:
            return
        if request_log is not None:
            self.manifest["request_log"] = request_log
            (self.capture_dir / "request_log.json").write_text(
                json.dumps(request_log, indent=2) + "\n", encoding="utf-8"
            )
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        (self.capture_dir / "manifest.json").write_text(
            json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8"
        )

    def lookup(self, url: str) -> Optional[Tuple[bool, int, str, bytes, str, str]]:
        meta = self.manifest.get("responses", {}).get(url)
        if meta is None:
            return None
        base_dir = self.from_capture_dir or self.capture_dir
        body = b""
        if base_dir and meta.get("body_file"):
            p = base_dir / meta["body_file"]
            if p.is_file():
                body = p.read_bytes()
        return (
            bool(meta.get("allowed", True)),
            int(meta.get("status_code", 0)),
            str(meta.get("final_url", url)),
            body,
            str(meta.get("content_type", "")),
            str(meta.get("error", "")),
        )


def load_source_config(repo_root: Path, source_key: str) -> Dict[str, Any]:
    parts = source_key.strip("/").split("/")
    cfg_path = repo_root / "sources" / Path(*parts) / "source.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"source config not found: {cfg_path}")
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


def read_timeline_rows(jsonl_path: Path) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    if not jsonl_path.is_file():
        return [], None
    lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    rows = [json.loads(ln) for ln in lines]
    last_raw = lines[-1] if lines else None
    return rows, last_raw


def last_copy_for_item(rows: List[Dict[str, Any]], item_name: str) -> Optional[Dict[str, Any]]:
    for row in reversed(rows):
        if row.get("item") == item_name and row.get("copy_in_force") and row.get("sha256"):
            return row
    return None


def write_timeline_head(jsonl_path: Path) -> Dict[str, Any]:
    """
    Writes timeline.head.json beside timeline.jsonl recording the row count and
    SHA-256 of the newest (last) non-empty row so edits, deletions, or hand-added
    rows at the tail are detected by integrity gates.
    """
    lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        raise ValueError(f"cannot write {TIMELINE_HEAD_FILENAME} for empty timeline: {jsonl_path}")
    head_data = {
        "row_count": len(lines),
        "last_row_sha256": sha256_bytes(lines[-1].encode("utf-8")),
    }
    head_path = jsonl_path.parent / TIMELINE_HEAD_FILENAME
    head_path.write_text(json.dumps(head_data, indent=2) + "\n", encoding="utf-8", newline="\n")
    return head_data


def append_timeline_row(jsonl_path: Path, row: Dict[str, Any], prev_raw_line: Optional[str]) -> str:
    row = dict(row)
    row["prev_row_sha256"] = (
        None if prev_raw_line is None else sha256_bytes(prev_raw_line.encode("utf-8"))
    )
    serialized = json.dumps(row, sort_keys=False)
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with open(jsonl_path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(serialized + "\n")
    write_timeline_head(jsonl_path)
    return serialized


def render_timeline_md(rows: List[Dict[str, Any]], source_key: str) -> str:
    """Generates TIMELINE.md: one row per check so same-day changes and unchanged checks are both visible."""
    lines = [
        f"# Source Policy and robots.txt Timeline: `{source_key}`",
        "",
        "Generated from `timeline.jsonl` (append-only, hash-chained; newest row anchored by `timeline.head.json`).",
        "",
        "Policy screenshots are archived privately outside this repository (only the SHA-256 prefix is listed here). Where a public policy copy omits a named staff contact, `Public copy SHA-256` records the hash of the committed public copy.",
        "",
        "| Checked at (UTC) | Item | Result | HTTP | SHA-256 (first 12) | Public copy SHA-256 (first 12) | Screenshot | Copy in force |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        copy_path = r.get("copy_in_force")
        if copy_path:
            marker = "/timeline/"
            rel = copy_path.split(marker, 1)[1] if marker in copy_path else copy_path
            link = f"[{rel}]({rel})"
        else:
            link = "none"
        sha_short = str(r.get("sha256") or "")[:12] or "none"
        pub_sha = r.get("public_copy_sha256")
        pub_short = f"`{str(pub_sha)[:12]}`" if pub_sha else "—"
        shot = r.get("screenshot_sha256")
        shot_short = f"`{str(shot)[:12]}`" if shot else "none"
        lines.append(
            f"| {r.get('checked_at', '')} | {r.get('item', '')} | {r.get('result')} | {r.get('http_status')} | `{sha_short}` | {pub_short} | {shot_short} | {link} |"
        )
    lines.append("")
    return "\n".join(lines)


def _add_screenshot_footer_strip(png_bytes: bytes, label_text: str) -> bytes:
    """Appends a plain strip BELOW the screenshot image printing date, time, and URL."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    strip_height = 44
    canvas = Image.new("RGB", (img.width, img.height + strip_height), (247, 244, 238))
    canvas.paste(img, (0, 0))

    draw = ImageDraw.Draw(canvas)
    draw.line([(0, img.height), (img.width, img.height)], fill=(11, 39, 50), width=2)
    font = ImageFont.load_default()
    draw.text((16, img.height + 14), label_text, fill=(11, 39, 50), font=font)

    out = io.BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def capture_policy_screenshot(
    policy_url: str,
    policy_html_bytes: bytes,
    policy_content_type: str,
    checked_at: datetime,
    allowed_hosts: Set[str],
    crawler: EnactedCrawler,
    capture_store: Optional[CaptureStore] = None,
    offline_replay: bool = False,
) -> bytes:
    """
    Renders policy_html_bytes in Playwright Chromium, routing every request through
    EnactedCrawler (or replaying from capture_store when offline_replay=True), aborting
    every disallowed host and robots-disallowed path. Appends UTC date/time/URL strip below.
    """
    from playwright.sync_api import sync_playwright

    allowed_lower = {h.lower() for h in allowed_hosts}
    norm_policy_url = policy_url.rstrip("/")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            user_agent=crawler.user_agent,
        )
        page = context.new_page()

        def _safe_abort(route):
            try:
                route.abort()
            except Exception:
                pass

        def _safe_fulfill(route, **kwargs):
            try:
                route.fulfill(**kwargs)
            except Exception:
                pass

        def handle_route(route):
            req_url = route.request.url
            parsed = urllib.parse.urlparse(req_url)
            if parsed.scheme in ("data", "about", "blob"):
                _safe_abort(route)
                return

            host = parsed.netloc.lower()
            if host not in allowed_lower:
                _safe_abort(route)
                return

            # Reuse already-fetched policy HTML (no second request)
            if req_url.rstrip("/") == norm_policy_url:
                _safe_fulfill(
                    route,
                    status=200,
                    content_type=policy_content_type or "text/html; charset=utf-8",
                    body=policy_html_bytes,
                )
                return

            if offline_replay and capture_store is not None:
                hit = capture_store.lookup(req_url)
                if hit is None:
                    _safe_abort(route)
                    return
                allowed, status_code, _final_url, body, ct, _err = hit
                if not allowed or status_code != 200:
                    _safe_abort(route)
                    return
                _safe_fulfill(route, status=status_code, content_type=ct or "application/octet-stream", body=body)
                return

            # Live route strictly through EnactedCrawler (same UA, robots.txt, 5 s spacing)
            try:
                allowed, status_code, final_url, body, ct, err = crawler.fetch_detailed(req_url, timeout=15)
            except Exception:
                _safe_abort(route)
                return

            if capture_store is not None:
                capture_store.record(req_url, final_url, status_code, allowed, body, ct, err)
                capture_store.flush(crawler.request_log)

            if not allowed or status_code != 200:
                _safe_abort(route)
                return

            _safe_fulfill(route, status=status_code, content_type=ct or "application/octet-stream", body=body)

        page.route("**/*", handle_route)
        page.goto(policy_url, wait_until="load", timeout=180000)
        page.wait_for_timeout(300)
        raw_png = page.screenshot(full_page=True)
        browser.close()

    if offline_replay:
        made_at = format_iso_utc(utc_now())
        label = f"Page read {format_iso_utc(checked_at)} | image made {made_at} from saved files | {policy_url}"
    else:
        label = f"Captured: {checked_at.strftime('%Y-%m-%d %H:%M:%S UTC')} | {policy_url}"
    return _add_screenshot_footer_strip(raw_png, label)


def run_source_timeline(
    source_key: str,
    repo_root: Path,
    crawler: Optional[EnactedCrawler] = None,
    capture_store: Optional[CaptureStore] = None,
    offline_replay: bool = False,
    dry_run: bool = False,
    skip_screenshot: bool = False,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Executes one timeline check and enforces the STOP RULE.
    Returns dict with keys: exit_code, stop_reason, rows, robots_bytes, robots_status,
    policy_bytes, policy_text, policy_status, approved_terms.
    """
    cfg = load_source_config(repo_root, source_key)
    allowed_hosts = {h.lower() for h in cfg.get("allowed_hosts", [])}
    timeline_rel = cfg["timeline_dir"].rstrip("/")
    timeline_dir = repo_root / timeline_rel
    approved_terms_path = repo_root / cfg["approved_terms_path"]

    if crawler is None:
        crawler = EnactedCrawler(allowed_hosts=allowed_hosts)
    elif crawler.allowed_hosts is None:
        crawler.allowed_hosts = allowed_hosts

    checked_dt = now_dt or utc_now()
    checked_at = format_iso_utc(checked_dt)
    file_ts = format_file_ts(checked_dt)

    jsonl_path = timeline_dir / "timeline.jsonl"
    existing_rows, prev_raw_line = read_timeline_rows(jsonl_path)

    robots_url = cfg["items"]["robots"]["url"]
    policy_url = cfg["items"]["policy"]["url"]
    policy_cfg = cfg["items"]["policy"]

    # Determine per-item checked_at (when offline_replay=True, use capture manifest fetched_at!)
    robots_checked_dt = checked_dt
    policy_checked_dt = checked_dt
    if offline_replay and capture_store is not None and now_dt is None:
        r_meta = capture_store.manifest.get("responses", {}).get(robots_url, {})
        p_meta = capture_store.manifest.get("responses", {}).get(policy_url, {})
        if r_meta.get("fetched_at"):
            robots_checked_dt = datetime.fromisoformat(r_meta["fetched_at"].replace("Z", "+00:00"))
        if p_meta.get("fetched_at"):
            policy_checked_dt = datetime.fromisoformat(p_meta["fetched_at"].replace("Z", "+00:00"))
    robots_checked_at = format_iso_utc(robots_checked_dt)
    robots_file_ts = format_file_ts(robots_checked_dt)
    policy_checked_at = format_iso_utc(policy_checked_dt)
    policy_file_ts = format_file_ts(policy_checked_dt)

    # 1. Fetch robots.txt FIRST
    robots_allowed = True
    robots_status = 0
    robots_final_url = robots_url
    robots_bytes = b""
    robots_err = ""
    robots_ct = "text/plain"

    if offline_replay and capture_store is not None:
        hit = capture_store.lookup(robots_url)
        if hit is not None:
            robots_allowed, robots_status, robots_final_url, robots_bytes, robots_ct, robots_err = hit
            if robots_status == 200 and robots_bytes:
                parsed_r = urllib.parse.urlparse(robots_url)
                crawler.register_robots_txt(parsed_r.netloc, robots_bytes.decode("utf-8", errors="replace"))
        else:
            robots_status = 0
            robots_err = "missing from capture"
    else:
        robots_status, robots_final_url, robots_bytes, robots_err = crawler.fetch_robots_txt(robots_url, timeout=15)
        robots_meta = crawler.robots_fetch_meta.get(urllib.parse.urlparse(robots_url).netloc.lower(), {})
        robots_ct = robots_meta.get("content_type", "text/plain")
        if capture_store is not None:
            capture_store.record(
                robots_url, robots_final_url, robots_status, robots_allowed,
                robots_bytes, robots_ct, robots_err, checked_at
            )
            capture_store.flush(crawler.request_log)

    robots_host_ok = urllib.parse.urlparse(robots_final_url).netloc.lower() in allowed_hosts
    robots_raw_sha = sha256_bytes(robots_bytes) if robots_bytes else None
    robots_prev = last_copy_for_item(existing_rows, "robots")
    robots_copy_in_force = robots_prev.get("copy_in_force") if robots_prev else None
    robots_sha = None

    if not robots_host_ok or robots_status in (401, 403, 429, 451) or (robots_status == 200 and detect_bot_check(robots_bytes)):
        robots_result = "refused"
    elif robots_status == 0 or robots_status >= 500 or robots_status != 200:
        robots_result = "unreachable"
    else:
        robots_sha = robots_raw_sha
        if robots_prev is None:
            robots_result = "first"
        elif robots_prev.get("sha256") == robots_sha:
            robots_result = "unchanged"
        else:
            robots_result = "changed"

        if robots_result in ("first", "changed"):
            robots_copy_rel = f"{timeline_rel}/robots/{robots_file_ts}_{robots_sha[:8]}.txt"
            robots_copy_in_force = robots_copy_rel
            if not dry_run:
                out_r = repo_root / robots_copy_rel
                out_r.parent.mkdir(parents=True, exist_ok=True)
                out_r.write_bytes(robots_bytes)

    robots_row = {
        "checked_at": robots_checked_at,
        "item": "robots",
        "url": robots_url,
        "final_url": robots_final_url,
        "http_status": robots_status,
        "sha256": robots_sha,
        "raw_sha256": robots_raw_sha,
        "result": robots_result,
        "copy_in_force": robots_copy_in_force,
        "screenshot_sha256": None,
        "prev_row_sha256": None,
    }

    # 2. Fetch policy page (only if robots did not fail/refuse — otherwise still record unreachable/refused)
    policy_allowed = False
    policy_status = 0
    policy_final_url = policy_url
    policy_bytes = b""
    policy_ct = ""
    policy_err = ""
    policy_text = ""

    if robots_result in ("first", "unchanged", "changed"):
        if offline_replay and capture_store is not None:
            hit = capture_store.lookup(policy_url)
            if hit is not None:
                policy_allowed, policy_status, policy_final_url, policy_bytes, policy_ct, policy_err = hit
            else:
                policy_allowed = False
                policy_status = 0
                policy_err = "missing from capture"
        else:
            policy_allowed, policy_status, policy_final_url, policy_bytes, policy_ct, policy_err = crawler.fetch_detailed(
                policy_url, timeout=20
            )
            if capture_store is not None:
                capture_store.record(
                    policy_url, policy_final_url, policy_status, policy_allowed,
                    policy_bytes, policy_ct, policy_err, checked_at
                )
                capture_store.flush(crawler.request_log)
    else:
        policy_err = f"skipped because robots result was {robots_result}"

    policy_host_ok = urllib.parse.urlparse(policy_final_url).netloc.lower() in allowed_hosts
    policy_raw_sha = sha256_bytes(policy_bytes) if policy_bytes else None
    policy_prev = last_copy_for_item(existing_rows, "policy")
    policy_copy_in_force = policy_prev.get("copy_in_force") if policy_prev else None
    policy_sha = None
    policy_public_sha = policy_prev.get("public_copy_sha256") if policy_prev else None
    screenshot_sha = None
    private_screenshot_needed = False

    if (
        not policy_host_ok
        or not policy_allowed
        or policy_status in (401, 403, 429, 451)
        or (policy_status == 200 and detect_bot_check(policy_bytes))
    ):
        policy_result = "refused" if (robots_result in ("first", "unchanged", "changed")) else robots_result
    elif policy_status == 0 or policy_status >= 500 or policy_status != 200:
        policy_result = "unreachable"
    else:
        policy_text = extract_policy_main_text(policy_bytes, policy_cfg)
        policy_text_bytes = policy_text.encode("utf-8")
        policy_sha = sha256_bytes(policy_text_bytes)
        public_policy_text = redact_policy_staff_contact(policy_text)
        public_policy_bytes = public_policy_text.encode("utf-8")
        policy_public_sha = sha256_bytes(public_policy_bytes)
        if policy_prev is None:
            policy_result = "first"
        elif policy_prev.get("sha256") == policy_sha:
            policy_result = "unchanged"
        else:
            policy_result = "changed"

        # Check whether the current copy in force already has a screenshot recorded
        prev_has_screenshot = False
        if policy_result == "unchanged" and policy_prev is not None:
            prev_copy = policy_prev.get("copy_in_force")
            prev_has_screenshot = any(
                r.get("item") == "policy"
                and r.get("copy_in_force") == prev_copy
                and bool(r.get("screenshot_sha256"))
                for r in existing_rows
            )

        need_screenshot = policy_result in ("first", "changed") or not prev_has_screenshot
        if policy_result in ("first", "changed"):
            policy_copy_rel = f"{timeline_rel}/policy/{policy_file_ts}_{policy_public_sha[:8]}.txt"
            policy_copy_in_force = policy_copy_rel
            if not dry_run:
                out_p = repo_root / policy_copy_rel
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(public_policy_bytes)

        if need_screenshot:
            private_root = os.environ.get("ENACTED_PRIVATE_DIR", "").strip()
            if not private_root:
                private_screenshot_needed = True
                print(
                    "[source_timeline] Warning: ENACTED_PRIVATE_DIR is not set; "
                    "a private screenshot must be taken the same day on a separate computer. "
                    "Recording screenshot_sha256 as null.",
                    file=sys.stderr,
                )
            elif not dry_run:
                priv_dir = Path(private_root) / cfg["state"] / cfg["county"]
                priv_dir.mkdir(parents=True, exist_ok=True)
                shot_ts = policy_file_ts if policy_result in ("first", "changed") else file_ts
                raw_html_path = priv_dir / f"{shot_ts}_{policy_sha[:8]}.html"
                raw_html_path.write_bytes(policy_bytes)

                if not skip_screenshot:
                    try:
                        png_bytes = capture_policy_screenshot(
                            policy_url=policy_url,
                            policy_html_bytes=policy_bytes,
                            policy_content_type=policy_ct,
                            checked_at=policy_checked_dt,
                            allowed_hosts=allowed_hosts,
                            crawler=crawler,
                            capture_store=capture_store,
                            offline_replay=offline_replay,
                        )
                        png_path = priv_dir / f"{shot_ts}_{policy_sha[:8]}.png"
                        png_path.write_bytes(png_bytes)
                        screenshot_sha = sha256_bytes(png_bytes)
                    except Exception as exc:
                        print(f"[source_timeline] Warning: screenshot failed: {exc}", file=sys.stderr)
                        screenshot_sha = None
            elif not skip_screenshot and capture_store is not None and not offline_replay:
                try:
                    capture_policy_screenshot(
                        policy_url=policy_url,
                        policy_html_bytes=policy_bytes,
                        policy_content_type=policy_ct,
                        checked_at=policy_checked_dt,
                        allowed_hosts=allowed_hosts,
                        crawler=crawler,
                        capture_store=capture_store,
                        offline_replay=False,
                    )
                except Exception as exc:
                    print(f"[source_timeline] Warning: capture screenshot warm failed: {exc}", file=sys.stderr)

    policy_row = {
        "checked_at": policy_checked_at,
        "item": "policy",
        "url": policy_url,
        "final_url": policy_final_url,
        "http_status": policy_status,
        "sha256": policy_sha,
        "public_copy_sha256": policy_public_sha,
        "raw_sha256": policy_raw_sha,
        "result": policy_result,
        "copy_in_force": policy_copy_in_force,
        "screenshot_sha256": screenshot_sha,
        "prev_row_sha256": None,
    }

    # Write timeline.jsonl and TIMELINE.md unless --dry-run
    if not dry_run:
        raw1 = append_timeline_row(jsonl_path, robots_row, prev_raw_line)
        append_timeline_row(jsonl_path, policy_row, raw1)
        all_rows, _ = read_timeline_rows(jsonl_path)
        (timeline_dir / "TIMELINE.md").write_text(
            render_timeline_md(all_rows, source_key), encoding="utf-8", newline="\n"
        )
        robots_row = all_rows[-2]
        policy_row = all_rows[-1]

    # 3. Evaluate STOP RULE
    stop_reason = None
    approved_terms_data = None

    if robots_result in ("unreachable", "refused"):
        stop_reason = f"robots item {robots_result}: {robots_err or robots_final_url}"
    elif policy_result in ("unreachable", "refused"):
        stop_reason = f"policy item {policy_result}: {policy_err or policy_final_url}"
    else:
        # Check required robots paths
        host = urllib.parse.urlparse(policy_url).netloc
        disallowed_req = []
        for rpath in cfg.get("required_robots_paths", []):
            test_url = f"https://{host}{rpath}"
            parser = crawler.robot_parsers.get(host.lower())
            if parser is None or not parser.can_fetch(crawler.user_agent, test_url):
                disallowed_req.append(rpath)

        norm_policy = normalize_quotes_and_spaces(policy_text)
        missing_phrases = []
        for phrase in cfg.get("required_policy_phrases", []):
            if normalize_quotes_and_spaces(phrase) not in norm_policy:
                missing_phrases.append(phrase)

        if not approved_terms_path.is_file():
            approved_terms_data = {
                "source_key": source_key,
                "robots_sha256": robots_sha,
                "policy_sha256": policy_sha,
                "accepted_by": None,
                "accepted_at": None,
            }
            if not dry_run:
                approved_terms_path.parent.mkdir(parents=True, exist_ok=True)
                approved_terms_path.write_text(
                    yaml.safe_dump(approved_terms_data, sort_keys=False),
                    encoding="utf-8",
                    newline="\n",
                )
            if missing_phrases:
                stop_reason = f"approved_terms.yaml missing (proposed file written); also policy page missing required phrases: {missing_phrases}"
            elif disallowed_req:
                stop_reason = f"approved_terms.yaml missing (proposed file written); also robots.txt disallows required paths: {disallowed_req}"
            else:
                stop_reason = "approved_terms.yaml missing (proposed file written; awaiting human acceptance)"
        else:
            approved_terms_data = yaml.safe_load(approved_terms_path.read_text(encoding="utf-8")) or {}
            accepted_by = approved_terms_data.get("accepted_by")
            acc_robots = approved_terms_data.get("robots_sha256")
            acc_policy = approved_terms_data.get("policy_sha256")
            if not accepted_by:
                stop_reason = "approved_terms.yaml has accepted_by: null (awaiting human acceptance)"
            elif acc_robots != robots_sha:
                stop_reason = f"robots.txt hash changed (accepted={acc_robots}, current={robots_sha})"
            elif acc_policy != policy_sha:
                stop_reason = f"policy text hash changed (accepted={acc_policy}, current={policy_sha})"
            elif missing_phrases:
                stop_reason = f"policy page missing required phrases: {missing_phrases}"
            elif disallowed_req:
                stop_reason = f"robots.txt disallows required paths: {disallowed_req}"

    exit_code = STOP_EXIT_CODE if stop_reason else 0
    return {
        "exit_code": exit_code,
        "stop_reason": stop_reason,
        "rows": [robots_row, policy_row],
        "robots_bytes": robots_bytes,
        "robots_status": robots_status,
        "policy_bytes": policy_bytes,
        "policy_text": policy_text,
        "policy_status": policy_status,
        "approved_terms": approved_terms_data,
        "checked_at": policy_checked_at,
        "private_screenshot_needed": private_screenshot_needed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check source robots.txt and policy page timeline.")
    parser.add_argument("--source", required=True, help="Source key, e.g. or/clackamas")
    parser.add_argument("--repo-root", default=str(REPO_DIR), help="Repository root path")
    parser.add_argument("--capture", default=None, help="Capture folder to save live responses")
    parser.add_argument("--from-capture", default=None, help="Capture folder for offline replay")
    parser.add_argument("--dry-run", action="store_true", help="Do not write timeline files or approved_terms.yaml")
    parser.add_argument("--skip-screenshot", action="store_true", help="Skip Playwright screenshot (for unit tests)")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    cfg = load_source_config(repo_root, args.source)
    crawler = EnactedCrawler(allowed_hosts=set(cfg.get("allowed_hosts", [])))
    capture_store = None
    offline_replay = False
    if args.from_capture:
        capture_store = CaptureStore(from_capture_dir=Path(args.from_capture))
        offline_replay = True
    elif args.capture:
        capture_store = CaptureStore(capture_dir=Path(args.capture))

    res = run_source_timeline(
        source_key=args.source,
        repo_root=repo_root,
        crawler=crawler,
        capture_store=capture_store,
        offline_replay=offline_replay,
        dry_run=args.dry_run,
        skip_screenshot=args.skip_screenshot,
    )
    for row in res["rows"]:
        print(f"[source_timeline] {row['item']}: result={row['result']} status={row['http_status']} sha256={row['sha256']} copy={row['copy_in_force']}")
    if res["stop_reason"]:
        print(f"[source_timeline] STOP (exit {STOP_EXIT_CODE}): {res['stop_reason']}", file=sys.stderr)
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
