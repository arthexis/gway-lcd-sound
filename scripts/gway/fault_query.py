"""Local, bounded read-only view of the Remote fault recorder; never sent to MCP."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unicodedata

from lcd_engine.system_info.collectors import read_fault_summary

STORE = Path("/var/lib/gway-fault-retention/faults.sqlite3")
SUMMARY = Path("/run/gway-fault-retention/summary.json")


def bounded_integer(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("must be an integer") from exc
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return number
    return parse


def statement(start, end, limit):
    """Build a fixed SELECT; only bounded integers are interpolated."""
    if (any(type(v) is not int for v in (start, end, limit))
            or not 0 <= start <= end or not 1 <= limit <= 200):
        raise ValueError("invalid fault query bounds")
    return f"""
WITH window AS (
  SELECT epoch_us, unit, kind, detail
  FROM faults WHERE epoch_us BETWEEN {start} AND {end}
)
SELECT json_object(
  'count', (SELECT count(*) FROM window),
  'groups', json((SELECT json_group_array(json_object('unit', unit, 'kind', kind, 'count', n))
    FROM (SELECT CASE WHEN unit GLOB 'session-[0-9]*.scope' THEN 'session-*.scope' ELSE unit END AS unit,
                 kind, count(*) AS n FROM window GROUP BY 1,2
          ORDER BY n DESC, unit, kind LIMIT 100))),
  'entries', json((SELECT json_group_array(json_object('epoch_us', epoch_us, 'unit', unit, 'kind', kind, 'detail', detail))
    FROM (SELECT * FROM window ORDER BY epoch_us DESC, unit, kind, detail LIMIT {limit})))
);
"""


def read_records(path, start, end, limit):
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute(statement(start, end, limit)).fetchone()
    return json.loads(row[0])


def privileged_records(start, end, limit):
    # Do not run user-owned Python as root, allow arbitrary SQL/path arguments,
    # change permissions, prompt for passwords, or load an SQLite startup file.
    result = subprocess.run(
        ["/usr/bin/sudo", "-n", "/usr/bin/sqlite3", "-readonly", "-batch", "-noheader",
         "-init", "/dev/null", str(STORE), statement(start, end, limit)],
        capture_output=True, text=True, timeout=5, check=True)
    return json.loads(result.stdout)


def query(minutes=15, limit=50, *, allow_sudo=True, now=None, store=STORE, summary_path=SUMMARY):
    now = time.time() if now is None else now
    summary = read_fault_summary(summary_path, now=now)
    # Match the exact LCD snapshot at the default 15-minute setting. A
    # custom window intentionally uses the current time.
    observed_at = summary["observed_at_epoch"] if minutes == 15 and summary else int(now)
    start = max(0, (observed_at - minutes * 60) * 1_000_000)
    end = observed_at * 1_000_000
    result = {
        "schema": "gway-lcd-sound/faults/v1", "window_minutes": minutes,
        "from_epoch_us": start, "to_epoch_us": end,
        "summary": summary, "last_known": bool(summary and now - summary["observed_at_epoch"] > 180),
        "status": "unavailable", "count": None, "groups": [], "entries": [],
    }
    try:
        data = read_records(store, start, end, limit)
    except (OSError, sqlite3.Error, ValueError):
        # Only the existing, known recorder with a verified local projection
        # may use the fixed privileged read. No fallback on other hosts.
        if not (allow_sudo and store == STORE and summary is not None):
            return result
        try:
            data = privileged_records(start, end, limit)
        except (OSError, ValueError, subprocess.SubprocessError):
            return result
    result.update(data, status="ok")
    return result


def printable(value):
    # Journal text can include control characters. Preserve words and escape
    # controls including terminal escape/bidi sequences in the human view.
    return "".join(char if unicodedata.category(char)[0] != "C"
                   else f"\\u{ord(char):04x}" for char in str(value))


def timestamp(epoch_us):
    return datetime.fromtimestamp(epoch_us / 1_000_000, timezone.utc).astimezone().isoformat(timespec="seconds")


def render(result):
    summary = result["summary"]
    print(f"Faults · {result['window_minutes']} min · {timestamp(result['to_epoch_us'])}")
    if summary:
        print(f"LCD snapshot: {summary['fault_count']} retained faults"
              + (" (last known)" if result["last_known"] else ""))
    if result["status"] != "ok":
        print("Fault details unavailable: the recorder is missing or local read access was denied.", file=sys.stderr)
        return
    print(f"Retained records: {result['count']}")
    for group in result["groups"]:
        print(f"  {group['count']:5}  {printable(group['unit'])} · {printable(group['kind'])}")
    for entry in result["entries"]:
        print(f"{timestamp(entry['epoch_us'])}  {printable(entry['unit'])} · {printable(entry['kind'])}")
        print(f"  {printable(entry['detail'])}")
    if result["count"] > len(result["entries"]):
        print(f"Showing {len(result['entries'])}/{result['count']} records; adjust --limit.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="lcd faults",
        description="Read retained local faults; never change the recorder or route details remotely.")
    parser.add_argument("--minutes", type=bounded_integer(1, 1440), default=15)
    parser.add_argument("--limit", type=bounded_integer(1, 200), default=50)
    parser.add_argument("-j", "--json", action="store_true")
    parser.add_argument("--no-sudo", action="store_true",
        help="use direct read permissions only; by default try existing noninteractive sudo for a fixed read-only query")
    args = parser.parse_args(argv)
    result = query(args.minutes, args.limit, allow_sudo=not args.no_sudo)
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        render(result)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
