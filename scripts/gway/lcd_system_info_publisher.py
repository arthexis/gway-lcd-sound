#!/usr/bin/env python3
"""Publish host information to the established standalone LCD lockfiles."""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lcd_engine.system_info import collectors, formatting, publishing
from lcd_engine.system_info.model import Frame
from lcd_engine.system_info.runtime import generated_runtime_dir
from lcd_engine.priority import paused, high_priority
from lcd_engine.lockfiles import active_runner_payload
from lcd_engine.notifications import backup_directory, current_payload
from datetime import datetime, timezone
import time

DEFAULT_LOCK_DIR = collectors.DEFAULT_LOCK_DIR
ROTATION_SCRIPT_NAME = publishing.ROTATION_SCRIPT_NAME
CHANNELS_NAME = publishing.CHANNELS_NAME
STATUS_NAME = publishing.STATUS_NAME
render_rotation_script = publishing.render_rotation_script
atomic_write = publishing.atomic_write


REMOTE_PACKAGE = Path("/opt/gway-remote/gway_remote")


def refresh_remote_capacity() -> bool:
    """Call the installed Remote producer inside this existing timer process."""
    try:
        # Pin the active release once. Never search checkouts or run a CLI.
        package = REMOTE_PACKAGE.resolve(strict=True)
        if not (package / "__init__.py").is_file():
            return False
        old_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(package.parent))
        try:
            from gway_remote.node_exec_worker import refresh_local_capacity
            return refresh_local_capacity()
        finally:
            sys.path.pop(0)
            sys.dont_write_bytecode = old_bytecode
    except Exception:
        # Remote is optional. Leave expiry to the renderer on any failure.
        return False


def build_frames() -> list[Frame]:
    path = os.environ.get('LCD_STANDBY_CONFIG')
    snapshot = collectors.collect_snapshot()
    if path:
        from lcd_engine.system_info.standby import load, compile_frames
        return compile_frames(load(Path(path).expanduser()), snapshot)
    return formatting.build_frames(snapshot)


def publish(lock_dir: Path, *, dry_run: bool = False) -> list[Frame]:
    return publishing.publish(lock_dir, frames=build_frames(), dry_run=dry_run)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Publish system info frames for lcd-lockfile-runner.")
    parser.add_argument("--lock-dir", type=Path, default=os.environ.get("LCD_SYSTEM_INFO_LOCK_DIR"))
    parser.add_argument("--dry-run", action="store_true", help="Print generated frames without writing lockfiles.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.dry_run:
        frames = build_frames()
    else:
        directory = Path(args.lock_dir).expanduser() if args.lock_dir else generated_runtime_dir()
        if directory is None:
            return 0  # No volatile runtime; never fall back to SD.
        if not args.lock_dir:
            # Notice/runner read closes the small gap before the renderer
            # publishes its generic foreground lease. No deep collectors.
            now = datetime.now(timezone.utc)
            dirs = [DEFAULT_LOCK_DIR, backup_directory()]
            if paused(directory) or high_priority(
                    current_payload(dirs, now=now, monotonic=time.monotonic()),
                    active_runner_payload([DEFAULT_LOCK_DIR], now=now)):
                return 0
            refresh_remote_capacity()
        frames = publish(directory)
        if not args.lock_dir:
            return 0  # Timer refreshes are silent; explicit previews remain readable.
    for index, frame in enumerate(frames, 1):
        print(f"{index:02d} {frame.key}: {frame.line1} / {frame.line2}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
