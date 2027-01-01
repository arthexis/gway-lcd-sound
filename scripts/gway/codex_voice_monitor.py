#!/usr/bin/env python3
"""Monitor local Codex PulseAudio capture streams without reading audio or transcripts."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

DEFAULT_DIR = Path.home() / ".local/state/lcd-lockfiles"
SOUND = Path.home() / ".local/bin/gway-lcd-sound"
VOICE_NAMES = {"codex-voice-host", "codex-voice-host.original"}
SOURCE_CHECK_SECONDS = 5.0


def process_identity(pid: int) -> tuple[int, int, str] | None:
    try:
        root = Path("/proc") / str(pid)
        if root.stat().st_uid != os.getuid():
            return None
        try:
            executable = (root / "exe").resolve(strict=True).name
        except PermissionError:
            # Codex's native helper can be non-dumpable, hiding /proc/PID/exe.
            # Its argv[0], UID, parent identity, and the capture stream are
            # jointly checked before treating it as a voice conversation.
            executable = Path(os.fsdecode((root / "cmdline").read_bytes().split(b"\0", 1)[0])).name
        fields = (root / "stat").read_text().rsplit(") ", 1)[1].split()
        return int(fields[1]), int(fields[19]), executable
    except (OSError, ValueError, IndexError):
        return None


def codex_voice_process(pid: int) -> tuple[int, int] | None:
    identity = process_identity(pid)
    if not identity or identity[2] not in VOICE_NAMES:
        return None
    parent = process_identity(identity[0])
    if not parent or parent[2] != "codex":
        return None
    return pid, identity[1]


def capture_processes() -> set[tuple[int, int]] | None:
    try:
        result = subprocess.run(["pactl", "-f", "json", "list", "source-outputs"],
                                capture_output=True, timeout=3, check=True)
        streams = json.loads(result.stdout)
        if not isinstance(streams, list):
            return None
        found = set()
        for stream in streams:
            props = stream.get("properties", {})
            if props.get("application.process.binary") not in VOICE_NAMES:
                continue
            try:
                identity = codex_voice_process(int(props["application.process.id"]))
            except (KeyError, TypeError, ValueError):
                continue
            if identity:
                found.add(identity)
        return found
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None


def play_cue(sound: str) -> None:
    try:
        result = subprocess.run([str(SOUND), "sound", "play", sound, "--motif", "codex"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=10, check=False)
        if result.returncode:
            print(f"voice cue {sound} failed with exit {result.returncode}", file=sys.stderr, flush=True)
        else:
            print(f"voice cue {sound} completed", flush=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"voice cue unavailable: {exc}", file=sys.stderr, flush=True)


def cue(sound: str) -> None:
    # A sound must never block capture detection or the voice timeout.
    threading.Thread(target=play_cue, args=(sound,), daemon=True).start()


class Monitor:
    def __init__(self, directory: Path):
        self.directory = directory
        self.active: dict[tuple[int, int], float] = {}
        self.off_started: float | None = None
        self.first_observation = True

    def publish(self, mode: str, started: float, expires: float) -> None:
        path = self.directory / "lcd-codex-voice.json"
        temp = self.directory / f".lcd-codex-voice.{os.getpid()}.tmp"
        try:
            temp.write_text(json.dumps({"mode": mode, "started_monotonic": started,
                                        "expires_monotonic": expires}) + "\n")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def tick(self, now: float, observed: set[tuple[int, int]] | None, *,
             suspended: bool = False) -> None:
        for identity in (observed or set()) - self.active.keys() if not suspended else ():
            started = now
            if self.first_observation:
                # If restarted during a call, never grant another full 80 seconds.
                boot_now = time.clock_gettime(time.CLOCK_BOOTTIME)
                age = max(0.0, boot_now - identity[1] / os.sysconf("SC_CLK_TCK"))
                started -= min(age, 80.0)
            self.active[identity] = started
            self.off_started = None
            cue("notice")
        if suspended:
            self.first_observation = True
            self.off_started = None
        elif observed is not None:
            self.first_observation = False
        for identity, started in list(self.active.items()):
            pid, start_tick = identity
            current = process_identity(pid)
            if not current or current[1] != start_tick or current[2] not in VOICE_NAMES:
                del self.active[identity]
                if not suspended:
                    cue("ok")
                    if not self.active:
                        self.off_started = now
            elif now - started >= 80:
                try:
                    fd = os.pidfd_open(pid)
                    try:
                        # Recheck identity after obtaining the pidfd to avoid PID reuse.
                        current = process_identity(pid)
                        if current and current[1] == start_tick and current[2] in VOICE_NAMES:
                            signal.pidfd_send_signal(fd, signal.SIGTERM)
                    finally:
                        os.close(fd)
                except (OSError, AttributeError) as exc:
                    print(f"could not stop voice helper {pid}: {exc}", file=sys.stderr, flush=True)
        if suspended:
            # Stop publishing voice activity, but do not forget a previously
            # tracked helper or extend its existing 80-second safety deadline.
            (self.directory / "lcd-codex-voice.json").unlink(missing_ok=True)
        elif self.active:
            started = min(self.active.values())
            # If termination fails, keep the full bar visible while the
            # tracked helper is alive. The rolling expiry still clears stale
            # state promptly if this monitor dies during an overdue session.
            display_started = max(started, now - 80)
            self.publish("on", display_started, display_started + 81)
        elif self.off_started is not None and now < self.off_started + 5:
            self.publish("off", self.off_started, self.off_started + 5)
        else:
            self.off_started = None
            (self.directory / "lcd-codex-voice.json").unlink(missing_ok=True)


def microphone_sources() -> list[str] | None:
    # The same read-only PulseAudio source discovery used by explicit capture.
    # A monitor of a playback sink is not a microphone.
    from sound_engine.capture import sources
    return sources()


class SourceGate:
    """Park capture-stream discovery when the microphone is disconnected."""
    def __init__(self, monitor: Monitor, interval: float):
        self.monitor = monitor
        self.interval = interval
        self.present: bool | None = None
        self.next_probe = float("-inf")

    def step(self, now: float) -> float:
        if now >= self.next_probe:
            available = microphone_sources()
            self.present = None if available is None else bool(available)
            self.next_probe = now + SOURCE_CHECK_SECONDS
        if self.present is True:
            self.monitor.tick(now, capture_processes())
        else:
            # No source or a failed server query is not a capture event. Keep
            # known deadlines; when absent, suppress off cues and the overlay.
            self.monitor.tick(now, None, suspended=self.present is False)
        return self.interval if self.present is True or self.monitor.active else SOURCE_CHECK_SECONDS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    if not 0.2 <= args.interval <= 2:
        parser.error("interval must be between 0.2 and 2 seconds")
    args.directory.mkdir(parents=True, exist_ok=True)
    lock = (args.directory / ".codex-voice-monitor.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("voice monitor is already running", file=sys.stderr)
        return 1
    gate = SourceGate(Monitor(args.directory), args.interval)
    while True:
        time.sleep(gate.step(time.monotonic()))


if __name__ == "__main__":
    raise SystemExit(main())
