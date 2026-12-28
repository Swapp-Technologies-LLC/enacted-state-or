#!/usr/bin/env python3
"""
scripts/policy_on.py
Prints the robots.txt and policy copies in force on a given date from timeline.jsonl.
Config-driven (no county names hardcoded).
"""

import sys
import json
import yaml
import argparse
from datetime import date
from pathlib import Path
from typing import Dict, Any, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_DIR = SCRIPT_DIR.parent


def load_timeline_rows(repo_root: Path, source_key: str) -> List[Dict[str, Any]]:
    parts = source_key.strip("/").split("/")
    cfg_path = repo_root / "sources" / Path(*parts) / "source.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"source config not found: {cfg_path}")
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    jsonl_path = repo_root / cfg["timeline_dir"] / "timeline.jsonl"
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"timeline not found: {jsonl_path}")
    lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def query_policy_on(rows: List[Dict[str, Any]], target_date_str: str) -> Dict[str, Any]:
    target = date.fromisoformat(target_date_str)
    if not rows:
        return {"before_first": True, "first_check_date": None, "items": {}}

    all_dates = sorted(str(r.get("checked_at", ""))[:10] for r in rows if r.get("checked_at"))
    first_date_str = all_dates[0] if all_dates else None
    if first_date_str and target < date.fromisoformat(first_date_str):
        return {
            "before_first": True,
            "target_date": target_date_str,
            "first_check_date": first_date_str,
            "items": {},
        }

    items: Dict[str, Dict[str, Any]] = {}
    for item_name in sorted({str(r.get("item", "")) for r in rows if r.get("item")}):
        item_rows = sorted(
            [r for r in rows if r.get("item") == item_name],
            key=lambda r: str(r.get("checked_at", "")),
        )
        on_or_before: List[Dict[str, Any]] = []
        after: List[Dict[str, Any]] = []
        for r in item_rows:
            r_day_str = str(r.get("checked_at", ""))[:10]
            if not r_day_str:
                continue
            r_day = date.fromisoformat(r_day_str)
            if r_day <= target:
                on_or_before.append(r)
            else:
                after.append(r)

        last_check = on_or_before[-1] if on_or_before else None
        next_check = after[0] if after else None
        in_force = None
        for r in reversed(on_or_before):
            if r.get("copy_in_force"):
                in_force = r
                break

        items[item_name] = {
            "copy_in_force": in_force.get("copy_in_force") if in_force else None,
            "sha256": in_force.get("sha256") if in_force else None,
            "last_check": last_check.get("checked_at") if last_check else None,
            "last_result": last_check.get("result") if last_check else None,
            "next_check": next_check.get("checked_at") if next_check else None,
        }

    return {
        "before_first": False,
        "target_date": target_date_str,
        "first_check_date": first_date_str,
        "items": items,
    }


def format_report(source_key: str, info: Dict[str, Any]) -> str:
    if info["before_first"]:
        if info["first_check_date"]:
            return (
                f"Source {source_key}: date {info['target_date']} is before the first check "
                f"({info['first_check_date']}). No copy was recorded on or before that date."
            )
        return f"Source {source_key}: no timeline checks recorded."

    lines = [f"Source: {source_key}", f"Date queried: {info['target_date']}"]
    for item_name, d in info["items"].items():
        lines.append(f"- {item_name}:")
        lines.append(f"    copy_in_force: {d['copy_in_force'] or 'none'}")
        lines.append(f"    sha256: {d['sha256'] or 'none'}")
        lines.append(f"    last_check: {d['last_check'] or 'none'} ({d['last_result'] or 'none'})")
        lines.append(f"    next_check: {d['next_check'] or 'none'}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Show policy and robots.txt copies in force on a date.")
    parser.add_argument("--source", required=True, help="Source key, e.g. or/clackamas")
    parser.add_argument("--date", required=True, help="Date in YYYY-MM-DD format")
    parser.add_argument("--repo-root", default=str(REPO_DIR), help="Repository root path")
    args = parser.parse_args()

    # Validate ISO date format
    date.fromisoformat(args.date)
    rows = load_timeline_rows(Path(args.repo_root).resolve(), args.source)
    info = query_policy_on(rows, args.date)
    print(format_report(args.source, info))
    return 0


if __name__ == "__main__":
    sys.exit(main())
