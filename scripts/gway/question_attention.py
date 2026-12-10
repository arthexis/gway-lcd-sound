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


def async_directory(state_dir: Path, session: str, call: str) -> Path:
    return state_dir / key(session) / "async" / key(call)


def dismiss_async(state_dir: Path, call: str) -> None:
    """Dismiss one obsolete question, including a start hook scheduled later."""
    if not isinstance(call, str) or not call:
        raise ValueError("missing tool-use ID")
    directory = state_dir / "dismissed"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    (directory / key(call)).touch(mode=0o600, exist_ok=True)


def async_reply_ids(prompt: object) -> list[tuple[str, int | None]]:
    """Read only reply identifiers from Codex's question-reply envelope."""
    if not isinstance(prompt, str):
        return []
    text = prompt.strip()
    if text.startswith("# Context from my IDE setup:\n"):
        text = text.rsplit("\n## My request for Codex:\n", 1)[-1].strip()
    start, end = "<send_user_message_question_reply>", "</send_user_message_question_reply>"
    if not text.startswith(start) or not text.endswith(end):
        return []
    try:
        replies = json.loads(text[len(start):-len(end)])
        replies = replies if isinstance(replies, list) else [replies]
        found = []
        for reply in replies:
            if not isinstance(reply, dict) or not isinstance(reply.get("answer"), str):
                return []
            raw_id = reply["questionItemId"]
            if not isinstance(raw_id, str) or not raw_id:
                return []
            try:
                question_id = json.loads(raw_id)
            except ValueError:
                # Older clients can identify the entire source message.
                found.append((raw_id, None))
                continue
            if (not isinstance(question_id, list) or len(question_id) != 3
                    or question_id[0] != "request_user_input_async"
                    or not isinstance(question_id[1], str) or not question_id[1]
                    or type(question_id[2]) is not int or question_id[2] < 0):
                return []
            found.append((question_id[1], question_id[2]))
        return found
    except (KeyError, TypeError, ValueError):
        return []


def play_cue() -> None:
    player = Path(__file__).resolve().with_name("sound.sh")
    try:
        subprocess.run([str(player), "--event", "PermissionRequest",
                        "--source", "codex", "--backend", "gpio"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def run_async(action: str, state_dir: Path, data: dict, *, interval: float = 2.0,
              max_duration: float | None = None) -> None:
    session = data.get("session_id")
    if not isinstance(session, str) or not session:
        raise ValueError("hook input missing session_id")
    if action == "answer-async":
        prompt = data.get("prompt")
        for call, index in async_reply_ids(prompt):
            directory = async_directory(state_dir, session, call)
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            (directory / ("resolved" if index is None else f"{index}.done")).touch(mode=0o600, exist_ok=True)
        # A normal submitted message dismisses pending async questions in the
        # TUI. Do not treat a malformed structured envelope as a blanket reply.
        if (isinstance(prompt, str) and prompt.strip()
                and "<send_user_message_question_reply>" not in prompt):
            root = state_dir / key(session) / "async"
            if root.is_dir():
                for directory in root.iterdir():
                    if directory.is_dir() and not directory.is_symlink():
                        (directory / "resolved").touch(mode=0o600, exist_ok=True)
        return
    call, turn = data.get("tool_use_id"), data.get("turn_id")
    tool_input = data.get("tool_input")
    questions = tool_input.get("questions", []) if isinstance(tool_input, dict) else []
    if (not isinstance(call, str) or not call or not isinstance(turn, str) or not turn
            or not isinstance(questions, list) or not 1 <= len(questions) <= 100):
        raise ValueError("invalid async question hook input")
    directory = async_directory(state_dir, session, call)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = None if max_duration is None else time.monotonic() + max_duration
    def pending() -> bool:
        return ((deadline is None or time.monotonic() < deadline) and not (directory / "resolved").exists()
                and not (state_dir / "dismissed" / key(call)).exists()
                and any(not (directory / f"{i}.done").exists() for i in range(len(questions))))
    while pending():
        play_cue()
        next_cue = time.monotonic() + interval
        while pending() and time.monotonic() < next_cue:
            time.sleep(min(0.2, max(0.0, next_cue - time.monotonic())))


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
        play_cue()
        deadline = time.monotonic() + interval
        while time.monotonic() < deadline and not done.exists() and not cancelled.exists():
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "cancel", "start-async", "answer-async", "dismiss-async"))
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--call-id", help="tool-use ID of the obsolete asynchronous question")
    args = parser.parse_args()
    try:
        if args.action == "dismiss-async":
            dismiss_async(args.state_dir, args.call_id)
            return 0
        data = json.load(sys.stdin)
        if args.action.endswith("-async"):
            run_async(args.action, args.state_dir, data)
        else:
            run(args.action, args.state_dir, data)
    except (ValueError, OSError, TypeError) as exc:
        print(f"question attention: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
