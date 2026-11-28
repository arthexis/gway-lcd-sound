"""Bounded, monotonic voice display state shared with the LCD runner."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

VOICE_FILE = "lcd-codex-voice.json"


@dataclass(frozen=True)
class VoiceFrame:
    mode: str
    dots: int
    source: Path


def read_voice(lock_dirs: list[Path], now: float) -> VoiceFrame | None:
    for directory in lock_dirs:
        path = directory / VOICE_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mode = data["mode"]
            start = float(data["started_monotonic"])
            expires = float(data["expires_monotonic"])
            if not all(map(math.isfinite, (start, expires, now))):
                continue
            if mode not in ("on", "off") or not start <= now < expires:
                continue
            # Reject stale or malformed state, including across a host reboot.
            if expires - start > (81 if mode == "on" else 5.5):
                continue
            return VoiceFrame(mode, min(80, int(now - start)) if mode == "on" else 0, path)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
    return None


def dot_cells(dots: int) -> str:
    """Return HD44780 character codes for 0..80 illuminated dot columns."""
    dots = max(0, min(80, dots))
    full, partial = divmod(dots, 5)
    return (chr(4) * full + (chr(partial - 1) if partial else "")).ljust(16)


def install_dot_glyphs(lcd: object) -> None:
    """Program five left-aligned 5x8 CGRAM glyphs."""
    for width in range(1, 6):
        lcd.command(0x40 + (width - 1) * 8)
        for _ in range(8):
            lcd.data((0x1f << (5 - width)) & 0x1f)
