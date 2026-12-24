"""Volatile event monitor state; fault-only structured journal diagnostics."""
from __future__ import annotations
import json
from typing import Any
from .fault_journal import fault, write_runtime_text
from .config import STATE_DIR, STATE_FILE, LOG_FILE  # historical log retained, never appended


_HARDWARE_FAULTS = {"thermal-hot", "thermal-critical", "undervoltage",
                    "bastion-failed", "repo-upgrade-failed"}


def log(event: str, **payload: Any) -> None:
    if event == "error":
        fault("gway-event-sound", "monitor-error")
    elif event == "play-failed":
        fault("gway-event-sound", "playback-failed")
    elif event == "play-skipped" and payload.get("reason") == "missing-sound":
        fault("gway-event-sound", "missing-sound")
    elif event == "play" and payload.get("event_name") in _HARDWARE_FAULTS:
        fault("gway-event-sound", payload["event_name"])


def save_state(payload: dict[str, Any]) -> None:
    # This is current diagnostic state only, not a recovery receipt.
    # If a user runtime is unavailable, keep observing but do not write to SD.
    try:
        write_runtime_text(STATE_FILE, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        fault("gway-event-sound", "volatile-state-unavailable", error_type=type(exc).__name__)
