#!/usr/bin/env python3
"""Repeat a Codex blocking-question cue until its matching tool finishes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

DEFAULT_DIR = Path.home() / ".local/state/codex-question-attention"


def key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def paths(state_dir: Path, data: dict) -> tuple[Path, Path]:
    session, turn, call = data.get("session_id"), data.get("turn_id"), data.get("tool_use_id")
    if not all(isinstance(x, str) and x for x in (session, turn, call)):
        raise ValueError("hook input missing session_id, turn_id, or tool_use_id")
    directory = state_dir / key(session) / key(turn)
    return directory, directory / (key(call) + ".done")


def run(action: str, state_dir: Path, data: dict, *, interval: float = 2.0) -> None:
    if action == "cancel":
        session, turn = data.get("session_id"), data.get("turn_id")
        if not all(isinstance(x, str) and x for x in (session, turn)):
            raise ValueError("hook input missing session_id or turn_id")
        directory = state_dir / key(session) / key(turn)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory / "cancelled").touch(mode=0o600, exist_ok=True)
        return
    directory, done = paths(state_dir, data)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if action == "stop":
        # Leave the marker for the start hook even if it is scheduled late.
        done.touch(mode=0o600, exist_ok=True)
        return
    cancelled = directory / "cancelled"
    while not done.exists() and not cancelled.exists():
        try:
            subprocess.run(["/usr/local/bin/sound", "--event", "PermissionRequest",
                            "--source", "codex"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        deadline = time.monotonic() + interval
        while time.monotonic() < deadline and not done.exists() and not cancelled.exists():
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "cancel"))
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin)
        run(args.action, args.state_dir, data)
    except (ValueError, OSError, TypeError) as exc:
        print(f"question attention: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
