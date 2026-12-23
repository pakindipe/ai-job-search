#!/usr/bin/env python3
"""Deadline check for drafted applications: what closes soon and was never sent.

/apply records a posting's deadline in job_search_tracker.csv and /outcome marks
urgency on drafted rows, but only when someone runs it. Documents that are
written and then forgotten are exactly the case where nobody does. This is the
same check as a standalone command, so a scheduler can call it.

Only `drafted` rows count: every other status in /outcome's vocabulary means the
application was sent or closed. Rows are sorted into four groups:

  closing       deadline today or within --days, soonest first
  past          deadline already gone, oldest first
  no_deadline   nothing recorded (including legacy rows without the column)
  unparseable   a value that is not YYYY-MM-DD - shown as is, never guessed at

The tracker is only ever read.

Usage:
  python3 tools/deadline_watch.py [--days N] [--json] [--tracker PATH]

Exit 0 when nothing is closing, 3 when at least one drafted application closes
within the window, 1 when the tracker is missing or unreadable, 2 on a usage
error. `past` alone does not raise 3: those rows can no longer be sent, and one
left in the tracker would otherwise trip a notifier on every run.
"""

import argparse
import csv
import json
import sys
from datetime import date
from pathlib import Path

from rank_state import TRACKER, URGENT_DAYS, parse_iso

EXIT_URGENT = 3


def load_rows(path: Path) -> list[dict]:
    """A missing or unreadable tracker is an error, not an empty result: a
    schedule pointed at the wrong path must not report that all is well."""
    if not path.is_file():
        sys.exit(f"{path} not found - run /apply first, or pass --tracker")
    try:
        # utf-8-sig: spreadsheet apps prepend a BOM when they save a CSV.
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if "status" not in (reader.fieldnames or []):
                sys.exit(f"{path}: no `status` column - expected the comma-separated tracker /apply writes")
            return list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        sys.exit(f"cannot read {path}: {exc}")


def classify(rows: list[dict], today: date, days: int) -> dict[str, list[dict]]:
    groups = {"closing": [], "past": [], "no_deadline": [], "unparseable": []}
    for row in rows:
        if (row.get("status") or "").strip().lower() != "drafted":
            continue
        raw = (row.get("deadline") or "").strip()
        item = {
            "company": row.get("company"),
            "role": row.get("role"),
            "source": row.get("source"),
            "deadline": raw or None,
        }
        parsed = parse_iso(raw)
        if not raw:
            groups["no_deadline"].append(item)
        elif parsed is None:
            groups["unparseable"].append(item)
        else:
            item["days_left"] = (parsed - today).days
            if item["days_left"] < 0:
                groups["past"].append(item)
            elif item["days_left"] <= days:
                groups["closing"].append(item)
    for name in ("closing", "past"):
        groups[name].sort(key=lambda r: r["days_left"])
    return groups


def when(days_left: int) -> str:
    if days_left == 0:
        return "today"
    count = abs(days_left)
    unit = "day" if count == 1 else "days"
    return f"in {count} {unit}" if days_left > 0 else f"{count} {unit} ago"


def render(groups: dict[str, list[dict]], days: int) -> str:
    titles = {
        "closing": f"Closing within {days} days",
        "past": "Deadline passed, never submitted",
        "no_deadline": "No deadline recorded",
        "unparseable": "Deadline not in YYYY-MM-DD form, check by hand",
    }
    blocks = []
    for name, title in titles.items():
        if not groups[name]:
            continue
        lines = [f"{title} ({len(groups[name])}):"]
        for item in groups[name]:
            line = f"  {item['company'] or '?'} - {item['role'] or '?'}"
            if "days_left" in item:
                line = f"  {item['deadline']} ({when(item['days_left'])}){line}"
            elif item["deadline"]:
                line += f": {item['deadline']}"
            lines.append(line)
        blocks.append("\n".join(lines))
    if not groups["closing"]:
        blocks.insert(0, f"No drafted application closes within {days} days.")
    return "\n\n".join(blocks)


def day_count(value: str) -> int:
    days = int(value)
    if days < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return days


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tracker", type=Path, default=TRACKER)
    ap.add_argument("--days", type=day_count, default=URGENT_DAYS, help="window in days (default: %(default)s)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of text")
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = ap.parse_args()

    groups = classify(load_rows(args.tracker), args.today, args.days)
    # A scheduler's stdout may use a narrow encoding; a company name must not crash it.
    sys.stdout.reconfigure(errors="replace")
    if args.json:
        print(
            json.dumps(
                {"today": args.today.isoformat(), "days": args.days, "urgent": bool(groups["closing"]), **groups},
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(render(groups, args.days))
    return EXIT_URGENT if groups["closing"] else 0


if __name__ == "__main__":
    sys.exit(main())
