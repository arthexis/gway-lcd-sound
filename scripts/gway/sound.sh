#!/usr/bin/env bash
set -euo pipefail

cleanup_gpio() {
  if command -v pinctrl >/dev/null 2>&1; then
    python3 -m sound_gpio_lock "${NODE_SOUND_GPIO_PIN:-${GWAY_SOUND_GPIO_PIN:-18}}" >/dev/null 2>&1 || true
  fi
}

script_dir="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
export PYTHONPATH="$script_dir${PYTHONPATH:+:$PYTHONPATH}"
if [[ "${1:-}" == "status" ]]; then
  exec python3 -m sound_engine.mute "$@"
fi
file_mode=0
for arg in "$@"; do
  if [[ "$arg" == "--file" || "$arg" == --file=* ]]; then file_mode=1; break; fi
done
# Listing and previews must not touch GPIO, including the EXIT cleanup.
read_only=0
if [[ "$#" == 0 || "${1:-}" == "list" || "${1:-}" == "ls" ]]; then read_only=1; fi
for arg in "$@"; do
  case "$arg" in --dry-run|--resolve|--list-motifs|--help|-h) read_only=1 ;; esac
done
if [[ "$file_mode" == 0 && "$read_only" == 0 ]]; then trap cleanup_gpio EXIT; fi

if [[ "${1:-}" == "mute" || "${1:-}" == "unmute" || "${1:-}" == "toggle" ]]; then
  if [[ "${2:-}" == "--json" ]]; then
    bash "$script_dir/gway-toggle-gpio-sound-mute" "$1" >/dev/null
    exec python3 -m sound_engine.mute status --json
  fi
  [[ $# == 1 ]] || { echo "sound: unexpected arguments" >&2; exit 2; }
  exec bash "$script_dir/gway-toggle-gpio-sound-mute" "$1"
fi
python3 /dev/fd/3 "$@" 3<<'PY'
import argparse
from sound_engine import mute as sound_mute
from sound_sequence import validate as validate_sequence, parse_sequence
from sound_music import load_music, run_music_process
from sound_gpio_lock import playback_lock, alert_playback, play_interruptible
import json
import sqlite3
import fcntl
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import tempfile
import wave
from datetime import datetime, timezone


DEFAULT_PIN = int(os.environ.get("NODE_SOUND_GPIO_PIN") or os.environ.get("GWAY_SOUND_GPIO_PIN", "18"))
DEFAULT_BACKEND = "gpio"
DEFAULT_AUDIO_DEVICE = os.environ.get("NODE_SOUND_AUDIO_DEVICE") or os.environ.get("GWAY_SOUND_AUDIO_DEVICE", "")
DEFAULT_ALSA_DEVICE = os.environ.get("NODE_SOUND_ALSA_DEVICE") or os.environ.get("GWAY_SOUND_ALSA_DEVICE", "")
BACKEND_LOG = os.environ.get("GWAY_SOUND_BACKEND_LOG", "/home/arthe/.local/state/codex-sound-hooks/backend.log")
GPIO_MUTE_FILE = (
    os.environ.get("NODE_SOUND_GPIO_MUTE_FILE")
    or os.environ.get("GWAY_SOUND_GPIO_MUTE_FILE")
    or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "gway-sound", "gpio-muted")
)
MAX_DUTY_CYCLE = 28.0
SAMPLE_RATE = 48000
CHANNELS = 2
AUDIO_GAIN = float(os.environ.get("NODE_SOUND_AUDIO_GAIN") or os.environ.get("GWAY_SOUND_AUDIO_GAIN", "2.0"))
GPIO_WAIT_SECONDS = float(os.environ.get("NODE_SOUND_GPIO_WAIT_SECONDS") or os.environ.get("GWAY_SOUND_GPIO_WAIT_SECONDS", "8.0"))
NOISE_ALARM_SUPPRESS_FILE = (
    os.environ.get("NODE_SOUND_NOISE_ALARM_SUPPRESS_FILE")
    or os.environ.get("GWAY_SOUND_NOISE_ALARM_SUPPRESS_FILE")
    or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "gway-sound", "noise-alarm-suppress.json")
)
NOISE_ALARM_SUPPRESS_SECONDS = float(
    os.environ.get("NODE_SOUND_NOISE_ALARM_SUPPRESS_SECONDS")
    or os.environ.get("GWAY_SOUND_NOISE_ALARM_SUPPRESS_SECONDS", "15.0")
)

PATTERNS = {
    "button": (
        (180, 0.055, 0.0),
    ),
    "button-long": (
        (180, 0.120, 0.0),
    ),
    "button-cancel": (
        (180, 0.035, 0.015),
        (180, 0.035, 0.0),
    ),
    "ok": (
        (1047, 0.075, 0.0),
    ),
    "notice": (
        (784, 0.055, 0.085),
        (784, 0.105, 0.0),
    ),
    "email": (
        (659, 0.055, 0.025),
        (880, 0.065, 0.025),
        (1175, 0.095, 0.0),
    ),
    "attention": (
        (523, 0.080, 0.050),
        (1047, 0.105, 0.0),
    ),
    "warning": (
        (1047, 0.080, 0.085),
        (523, 0.190, 0.0),
    ),
    "error": (
        (392, 0.085, 0.050),
        (392, 0.085, 0.050),
        (392, 0.110, 0.0),
    ),
    "noise": (
        (147, 0.4995, 0.0),
        (98, 0.1665, 0.0),
    ),
    "busy": (
        (659, 0.035, 0.035),
        (659, 0.035, 0.095),
        (659, 0.035, 0.035),
        (659, 0.055, 0.0),
    ),
    "critical": (
        (880, 0.090, 0.035),
        (440, 0.110, 0.035),
        (880, 0.090, 0.035),
        (440, 0.150, 0.0),
    ),
    "undervoltage": (
        (247, 0.120, 0.045),
        (196, 0.170, 0.045),
        (147, 0.240, 0.0),
    ),
}

DESCRIPTIONS = {
    "button": "short low button thump",
    "button-long": "extended low button thump",
    "button-cancel": "quick low double tap",
    "ok": "single high chirp",
    "notice": "two even mid chirps",
    "email": "quick rising mail triad",
    "attention": "rising low-high pair",
    "warning": "falling high-low pair",
    "error": "three low buzzes",
    "noise": "long grave buzz with deeper tail",
    "busy": "four fast ticks",
    "critical": "alternating alarm",
    "undervoltage": "low descending power sag",
}


def clamp(value, lower, upper):
    return max(lower, min(upper, value))


def log_backend(message):
    try:
        os.makedirs(os.path.dirname(BACKEND_LOG), exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(BACKEND_LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except Exception:
        pass


def pattern_seconds(pattern):
    return sum(max(0.0, duration) + max(0.0, pause) for _frequency, duration, pause in pattern)


def mark_noise_alarm_suppressed(name, backend, pattern):
    if backend != "gpio" or NOISE_ALARM_SUPPRESS_SECONDS <= 0:
        return
    now = time.time()
    suppress_until_epoch = now + pattern_seconds(pattern) + NOISE_ALARM_SUPPRESS_SECONDS
    payload = {
        "sound": name,
        "backend": backend,
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "suppress_until": datetime.fromtimestamp(suppress_until_epoch, timezone.utc).isoformat(),
        "suppress_until_epoch": suppress_until_epoch,
    }
    try:
        directory = os.path.dirname(NOISE_ALARM_SUPPRESS_FILE)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        tmp_path = f"{NOISE_ALARM_SUPPRESS_FILE}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            import json

            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, NOISE_ALARM_SUPPRESS_FILE)
    except Exception as exc:
        log_backend(f"sound={name} noise_alarm_suppress_marker_failed={exc!r}")


def gpio_muted():
    # Retain legacy function name; the marker now mutes all backends.
    return os.path.exists(GPIO_MUTE_FILE)


def playback_muted():
    return sound_mute.status()["muted"]

def repeat_playback(callback, args):
    for iteration in range(args.repeat):
        if not args.dry_run and playback_muted():
            log_backend(f"playback skipped=muted iteration={iteration + 1}")
            break
        callback()
        if iteration + 1 < args.repeat and not args.dry_run and args.pause > 0:
            time.sleep(args.pause)



def ensure_gpio_workdir():
    candidates = []
    configured = os.environ.get("NODE_SOUND_GPIO_WORKDIR") or os.environ.get("GWAY_SOUND_GPIO_WORKDIR")
    if configured:
        candidates.append(configured)
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    candidates.append(os.path.join(runtime_dir, "gway-sound"))
    candidates.append(os.path.join(tempfile.gettempdir(), f"gway-sound-{os.getuid()}"))

    last_error = ""
    for candidate in candidates:
        try:
            os.makedirs(candidate, mode=0o700, exist_ok=True)
            os.chmod(candidate, 0o700)
            os.chdir(candidate)
            return candidate
        except Exception as exc:
            last_error = f"{candidate}: {exc}"
    raise RuntimeError(f"no writable GPIO workdir available: {last_error}")


def audio_env():
    env = os.environ.copy()
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if os.path.isdir(runtime_dir):
        env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
        pulse_socket = os.path.join(runtime_dir, "pulse", "native")
        if os.path.exists(pulse_socket):
            env.setdefault("PULSE_SERVER", f"unix:{pulse_socket}")
    return env


def sample_envelope(index, total):
    if total <= 1:
        return 1.0
    attack = min(int(SAMPLE_RATE * 0.012), max(1, total // 4))
    release = min(int(SAMPLE_RATE * 0.018), max(1, total // 4))
    if index < attack:
        return index / attack
    if index >= total - release:
        return max(0.0, (total - index - 1) / release)
    return 1.0


def render_wave(path, pattern, volume, cancelled=None):
    amplitude = int(32767 * clamp(volume * AUDIO_GAIN, 0.0, 1.0))
    with wave.open(path, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        for frequency, duration, pause in pattern:
            tone_samples = max(1, int(SAMPLE_RATE * duration))
            frames = bytearray()
            for index in range(tone_samples):
                if cancelled is not None and index % 2048 == 0 and cancelled():
                    return False
                envelope = sample_envelope(index, tone_samples)
                sample = int(amplitude * envelope * math.sin(2 * math.pi * frequency * index / SAMPLE_RATE)) if frequency > 0 else 0
                frames.extend(struct.pack("<h", sample) * CHANNELS)
            wav.writeframes(frames)
            pause_samples = int(SAMPLE_RATE * pause)
            if pause_samples > 0:
                wav.writeframes(b"\x00\x00" * CHANNELS * pause_samples)
    return True


def audio_commands(path, device):
    if shutil.which("paplay"):
        command = ["paplay"]
        if device:
            command.extend(["--device", device])
        command.append(path)
        yield "paplay", command
    if shutil.which("pw-play"):
        command = ["pw-play"]
        if device:
            command.extend(["--target", device])
        command.append(path)
        yield "pw-play", command
    if shutil.which("aplay"):
        command = ["aplay", "-q"]
        alsa_device = DEFAULT_ALSA_DEVICE or device
        if alsa_device:
            command.extend(["-D", alsa_device])
        command.append(path)
        yield "aplay", command


def play_audio_pattern(name, pattern, *, volume, device):
    if volume <= 0:
        return
    last_error = "no audio player found"
    with tempfile.NamedTemporaryFile(prefix=f"gway-sound-{name}-", suffix=".wav", delete=False) as handle:
        path = handle.name
    try:
        render_wave(path, pattern, volume)
        for backend_name, command in audio_commands(path, device):
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=audio_env(), check=False)
            if result.returncode == 0:
                log_backend(f"sound={name} backend={backend_name} device={device or 'default'} ok")
                return
            stderr = result.stderr.decode("utf-8", "replace").strip()
            last_error = f"{backend_name} exited {result.returncode}: {stderr}"
            log_backend(f"sound={name} backend={backend_name} device={device or 'default'} failed={last_error!r}")
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    raise RuntimeError(last_error)


def load_gpio():
    try:
        import RPi.GPIO as GPIO  # type: ignore
    except Exception as exc:
        raise RuntimeError(f"RPi.GPIO unavailable: {exc}") from exc
    return GPIO


def gpio_ready_error():
    try:
        ensure_gpio_workdir()
    except Exception as exc:
        return f"GPIO workdir unavailable: {exc}"
    if not (os.path.exists("/dev/gpiomem") or os.path.exists("/dev/gpiochip0")):
        return "GPIO device node is missing"
    try:
        import RPi.GPIO  # type: ignore  # noqa: F401
    except Exception as exc:
        return f"RPi.GPIO unavailable: {exc}"
    return ""


def wait_for_gpio_ready(timeout_seconds):
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last_error = gpio_ready_error()
    while last_error and time.monotonic() < deadline:
        time.sleep(0.15)
        last_error = gpio_ready_error()
    if last_error:
        raise RuntimeError(last_error)


def configure_gpio(GPIO, pin):
    GPIO.setwarnings(False)
    mode = GPIO.getmode()
    if mode is None:
        GPIO.setmode(GPIO.BCM)
    elif mode != GPIO.BCM:
        raise RuntimeError(f"different GPIO mode already active: {mode}")
    GPIO.setup(pin, GPIO.OUT)


def reset_gpio(GPIO, pin):
    try:
        GPIO.cleanup(pin)
    except Exception:
        pass


def play_tone(GPIO, pin, frequency, duration, volume):
    duty = clamp(volume, 0.0, 1.0) * MAX_DUTY_CYCLE
    if duty <= 0 or frequency <= 0 or duration <= 0:
        time.sleep(max(0.0, duration))
        return
    pwm = GPIO.PWM(pin, int(round(frequency)))
    pwm.start(0)
    try:
        attack = min(0.012, duration / 4)
        release = min(0.018, duration / 4)
        sustain = max(0.0, duration - attack - release)
        for step in range(1, 5):
            pwm.ChangeDutyCycle(duty * step / 4)
            time.sleep(attack / 4)
        if sustain > 0:
            time.sleep(sustain)
        for step in range(3, -1, -1):
            pwm.ChangeDutyCycle(duty * step / 4)
            time.sleep(release / 4)
    finally:
        pwm.stop()


def play_gpio_pattern(name, *, pin, volume):
    workdir = ensure_gpio_workdir()
    wait_for_gpio_ready(GPIO_WAIT_SECONDS)
    GPIO = load_gpio()
    try:
        configure_gpio(GPIO, pin)
        for frequency, duration, pause in PATTERNS[name]:
            play_tone(GPIO, pin, frequency, duration, volume)
            if pause > 0:
                time.sleep(pause)
    finally:
        reset_gpio(GPIO, pin)


def play_pattern(name, *, pin, volume, backend, device, dry_run=False):
    if name not in PATTERNS:
        raise RuntimeError(f"unknown sound: {name}")
    pattern = PATTERNS[name]
    if dry_run:
        steps = " ".join(f"{freq}Hz/{duration * 1000:.0f}ms" for freq, duration, _pause in pattern)
        print(f"{name}: {DESCRIPTIONS.get(name, 'source motif')} - {steps} backend={backend} device={device or 'default'}")
        return
    if backend == "auto":
        backend = "gpio"
    if playback_muted():
        log_backend(f"sound={name} backend={backend} skipped=muted")
        return
    if backend == "audio":
        try:
            play_audio_pattern(name, pattern, volume=volume, device=device)
            return
        except Exception as exc:
            log_backend(f"sound={name} backend=audio failed={exc!r}")
            raise
    # Button feedback is opportunistic: never wait behind an alert.
    with alert_playback(timeout=0 if name in ("button", "button-long", "button-cancel") else 10):
        if playback_muted():
            return
        mark_noise_alarm_suppressed(name, backend, pattern)
        play_gpio_pattern(name, pin=pin, volume=volume)
    log_backend(f"sound={name} backend=gpio pin={pin} cwd={os.getcwd()} ok")



DEFAULT_EVENT_DB = os.environ.get(
    "GWAY_SOUND_EVENT_DB",
    os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                 "gway-sound", "events.sqlite3"),
)
# Source owns event names. The engine owns their audio mapping.
DEFAULT_EVENTS = (
    ("codex", "SessionStart", "notice"),
    ("codex", "UserPromptSubmit", "busy"),
    ("codex", "PermissionRequest", "attention"),
    ("codex", "PreCompact", "warning"),
    ("codex", "PostCompact", "notice"),
    ("codex", "SubagentStart", "busy"),
    ("codex", "SubagentStop", "notice"),
    ("codex", "Stop", "ok"),
    ("codex", "Interrupt", "warning"),
    ("aeon-mud", "watch", "notice"),
    ("operator-requests", "question", "attention"),
    ("mcp", "tool-started", "busy"),
    ("mcp", "tool-finished", "ok"),
    ("gway-remote", "deploy-started", "busy"),
    ("gway-remote", "deploy-activated", "notice"),
    ("gway-remote", "deploy-verified", "ok"),
    ("gway-remote", "deploy-failed", "error"),
    ("gway-remote", "rollback-started", "warning"),
    ("gway-remote", "rollback-verified", "ok"),
    ("gway-remote", "rollback-failed", "critical"),
    ("gway-remote", "mcp-exec-started", "busy"),
    ("gway-remote", "mcp-exec-completed", "ok"),
    ("gway-remote", "mcp-exec-failed", "error"),
    ("gway-remote", "mcp-exec-timed-out", "warning"),
    ("ssh", "session-opened", "notice"),
    ("wifi", "connected", "ok"),
    ("gway-monitor", "bastion-ready", "ok"),
    ("gway-monitor", "bastion-failed", "error"),
    ("gway-monitor", "eth-connect", "ok"),
    ("gway-monitor", "eth-disconnect", "warning"),
    ("gway-monitor", "hdmi-connect", "notice"),
    ("gway-monitor", "hdmi-disconnect", "warning"),
    ("gway-monitor", "camera-connect", "notice"),
    ("gway-monitor", "camera-disconnect", "warning"),
    ("gway-monitor", "kindle-connect", "notice"),
    ("gway-monitor", "kindle-disconnect", "warning"),
    ("gway-monitor", "usb-peripheral", "notice"),
    ("gway-monitor", "usb-unknown", "attention"),
    ("gway-monitor", "usb-remove", "warning"),
    ("gway-monitor", "thermal-warm", "warning"),
    ("gway-monitor", "thermal-hot", "error"),
    ("gway-monitor", "thermal-critical", "critical"),
    ("gway-monitor", "repo-upgrade-complete-unknown", "notice"),
    ("gway-monitor", "ap-connect", "notice"),
    ("gway-monitor", "ap-disconnect", "warning"),
    ("gway-monitor", "wifi-connect", "ok"),
    ("gway-monitor", "wifi-disconnect", "warning"),
    ("gway-monitor", "eth0-connected", "ok"),
    ("gway-monitor", "eth0-disconnected", "warning"),
    ("gway-monitor", "hdmi-connected", "notice"),
    ("gway-monitor", "hdmi-disconnected", "warning"),
    ("gway-monitor", "camera-connect", "notice"),
    ("gway-monitor", "camera-disconnect", "warning"),
    ("gway-monitor", "bastion-insert", "ok"),
    ("gway-monitor", "bastion-remove", "warning"),
    ("gway-monitor", "bastion-result", "ok"),
    ("gway-monitor", "kindle-connect", "notice"),
    ("gway-monitor", "kindle-disconnect", "warning"),
    ("gway-monitor", "usb-connect", "attention"),
    ("gway-monitor", "usb-disconnect", "warning"),
    ("gway-monitor", "lcd-important", "attention"),
    ("gway-monitor", "lcd-external-change", "notice"),
    ("gway-monitor", "feedback-lock", "attention"),
    ("gway-monitor", "repo-upgrade-start", "busy"),
    ("gway-monitor", "repo-upgrade-complete", "ok"),
    ("gway-monitor", "repo-upgrade-failed", "error"),
    ("gway-monitor", "thermal", "warning"),
    ("gway-monitor", "undervoltage", "undervoltage"),
    ("hotplug", "bastion-insert", "notice"),
    ("hotplug", "bastion-remove", "warning"),
    ("wifi", "disconnected", "warning"),
    ("hotplug", "unknown", "attention"),
    ("github-actions", "started", "notice"),
    ("github-actions", "stopped", "warning"),
    ("github-actions", "job-started", "notice"),
    ("github-actions", "job-completed", "notice"),
)


def event_database(path=DEFAULT_EVENT_DB):
    """Open private SQLite mapping; seed only on first creation."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if os.stat(directory).st_mode & 0o077:
        raise PermissionError("sound event directory must be private")
    if os.path.islink(path):
        raise ValueError("sound event database must not be symlinked")
    created = not os.path.exists(path)
    connection = sqlite3.connect(path, timeout=5)
    if created:
        os.chmod(path, 0o600)
    connection.execute("CREATE TABLE IF NOT EXISTS events (source TEXT NOT NULL, event TEXT NOT NULL, sound TEXT NOT NULL, PRIMARY KEY(source, event))")
    connection.execute("CREATE TABLE IF NOT EXISTS aliases (source TEXT NOT NULL, alias TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY(source, alias))")
    connection.execute("CREATE TABLE IF NOT EXISTS motifs (source TEXT PRIMARY KEY, notes TEXT NOT NULL, cooldown_seconds REAL NOT NULL DEFAULT 45)")
    connection.execute("CREATE TABLE IF NOT EXISTS sounds (name TEXT PRIMARY KEY, notes TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS motif_context (slot INTEGER PRIMARY KEY CHECK(slot=1), source TEXT NOT NULL, played_at REAL NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS sound_within (sound TEXT PRIMARY KEY, played_at REAL NOT NULL)")
    if created:
        connection.executemany("INSERT OR IGNORE INTO events VALUES (?, ?, ?)", DEFAULT_EVENTS)
    # Idempotent seed also applies to databases created by S1.
    connection.executemany("INSERT OR IGNORE INTO events(source,event,sound) VALUES (?,?,?)", DEFAULT_EVENTS)
    connection.executemany(
        "INSERT OR IGNORE INTO motifs(source,notes,cooldown_seconds) VALUES (?,?,?)",
        (
            ("codex", json.dumps([[659, 0.18, 0.09], [988, 0.28, 0.0]]), 45),
            ("mcp", json.dumps([[523, 0.055, 0.025], [659, 0.055, 0.025], [494, 0.10, 0.0]]), 20),
            ("operator-requests", json.dumps([[523.25, 0.10, 0.035], [784.0, 0.10, 0.06], [523.25, 0.19, 0.0]]), 30),
            ("aeon-mud", json.dumps([[698.46, 0.17, 0.07], [466.16, 0.065, 0.04], [349.23, 0.14, 0.0]]), 45),
            ("gway-monitor", json.dumps([[330, 0.16, 0.07], [494, 0.11, 0.04], [659, 0.08, 0.0]]), 45),
            ("ssh", json.dumps([[440, 0.08, 0.05], [659, 0.12, 0.0]]), 60),
            ("gway-remote", json.dumps([[392, 0.08, 0.05], [784, 0.08, 0.06], [587, 0.24, 0.0]]), 45),
            ("wifi", json.dumps([[350, 0.08, 0.035], [440, 0.08, 0.08], [620, 0.08, 0.025], [470, 0.08, 0.025], [880, 0.12, 0.0]]), 45),
            ("github", json.dumps([[392, 0.11, 0.09], [587, 0.11, 0.09], [784, 0.11, 0.0]]), 45),
        ),
    )
    # Upgrade only exact factory motifs; never overwrite user-edited compositions.
    legacy_factory_motifs = {
        "codex": [[659, 0.07, 0.04], [988, 0.09, 0.0]],
        "gway-monitor": [[330, 0.055, 0.025], [494, 0.055, 0.025], [659, 0.085, 0.0]],
        "ssh": [[440, 0.06, 0.035], [659, 0.08, 0.0]],
        "gway-remote": [[392, 0.06, 0.025], [784, 0.07, 0.025], [587, 0.09, 0.0]],
        "wifi": [[523, 0.06, 0.035], [784, 0.06, 0.0]],
        "github": [[392, 0.06, 0.025], [587, 0.07, 0.025], [784, 0.10, 0.0]],
    }
    new_factory_motifs = {
        "codex": [[659, 0.18, 0.09], [988, 0.28, 0.0]],
        "gway-monitor": [[330, 0.16, 0.07], [494, 0.11, 0.04], [659, 0.08, 0.0]],
        "ssh": [[440, 0.08, 0.05], [659, 0.12, 0.0]],
        "gway-remote": [[392, 0.08, 0.05], [784, 0.08, 0.06], [587, 0.24, 0.0]],
        "wifi": [[350, 0.08, 0.035], [440, 0.08, 0.08], [620, 0.08, 0.025], [470, 0.08, 0.025], [880, 0.12, 0.0]],
        "github": [[392, 0.11, 0.09], [587, 0.11, 0.09], [784, 0.11, 0.0]],
    }
    for source, previous_notes in legacy_factory_motifs.items():
        row = connection.execute("SELECT notes FROM motifs WHERE source=?", (source,)).fetchone()
        if row and json.loads(row[0]) == previous_notes:
            connection.execute("UPDATE motifs SET notes=? WHERE source=?",
                               (json.dumps(new_factory_motifs[source]), source))
    # Preserve an existing customized Actions motif when upgrading its identity.
    legacy = connection.execute("SELECT notes, cooldown_seconds FROM motifs WHERE source='github-actions'").fetchone()
    if legacy:
        default_github = (json.dumps([[392, 0.06, 0.025], [587, 0.07, 0.025], [784, 0.10, 0.0]]), 45)
        current_github = connection.execute("SELECT notes, cooldown_seconds FROM motifs WHERE source='github'").fetchone()
        if current_github == default_github or (current_github and json.loads(current_github[0]) == new_factory_motifs["github"] and current_github[1] == 45):
            connection.execute("UPDATE motifs SET notes=?, cooldown_seconds=? WHERE source='github'", legacy)
        connection.execute("DELETE FROM motifs WHERE source='github-actions'")
    connection.commit()
    return connection


def custom_pattern(name, db):
    row = db.execute("SELECT notes FROM sounds WHERE name=?", (name,)).fetchone()
    if not row:
        return None
    try:
        pattern = tuple((float(hz), float(duration), float(pause)) for hz, duration, pause in json.loads(row[0]))
        if not pattern or len(pattern) > 12 or any(
            not math.isfinite(hz) or not math.isfinite(duration) or not math.isfinite(pause)
            or (hz != 0 and not 80 <= hz <= 4000)
            or not 0.01 <= duration <= 0.4 or not 0 <= pause <= 0.4
            for hz,duration,pause in pattern
        ):
            raise ValueError("invalid custom pattern")
        return pattern
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid custom sound") from exc


def play_custom(name, pattern, args):
    private = "__custom_preview__"
    PATTERNS[private] = pattern
    try:
        play_pattern(private, pin=args.pin, volume=args.volume,
                     backend=args.backend, device=args.device, dry_run=args.dry_run)
    finally:
        PATTERNS.pop(private, None)


def resolve_event(source, event, db):
    """Explicit source mapping, then global mapping; aliases are source-scoped."""
    source = (source or "").strip().lower()
    event = event.strip()
    if not event:
        raise ValueError("event cannot be empty")
    if not source:
        source = "*"
    # A per-source alias is looked up first. Global aliases are fallback.
    for owner in (source, "*"):
        row = db.execute("SELECT event FROM aliases WHERE source=? AND alias=?",
                         (owner, event)).fetchone()
        if row:
            event = row[0]
            break
    for owner in (source, "*"):
        row = db.execute("SELECT sound FROM events WHERE source=? AND event=?",
                         (owner, event)).fetchone()
        if row:
            if row[0] not in PATTERNS and custom_pattern(row[0], db) is None:
                raise ValueError("event maps to an unavailable sound")
            return {"source": source, "event": event, "sound": row[0],
                    "matched_source": owner}
    return {"source": source, "event": event, "sound": None,
            "matched_source": None}



def motif_identity(source):
    source = (source or "").strip().lower()
    return "github" if source == "github" or source.startswith("github-") else source


def motif_for(source, db):
    source = motif_identity(source)
    row = db.execute("SELECT notes, cooldown_seconds FROM motifs WHERE source=?", (source,)).fetchone()
    if not row:
        return None
    notes, cooldown = row
    try:
        pattern = tuple((float(hz), float(duration), float(pause)) for hz, duration, pause in json.loads(notes))
        if not pattern or len(pattern) > 12 or any(
            not 80 <= hz <= 4000 or not 0.01 <= duration <= 0.4 or not 0 <= pause <= 0.4
            for hz, duration, pause in pattern
        ) or not 0 <= cooldown <= 3600:
            raise ValueError("invalid motif")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid motif definition") from exc
    return pattern, cooldown


def play_event(resolved, args):
    """Serialize source motif and event as one unit; commit context after motif playback."""
    if resolved["sound"] is None:
        return
    source = motif_identity(resolved["source"])
    db_path = os.path.abspath(args.event_db)
    lock_path = os.path.join(os.path.dirname(db_path), "motif-play.lock")
    with open(lock_path, "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with event_database(db_path) as db:
            motif = motif_for(source, db)
            previous = db.execute("SELECT source, played_at FROM motif_context WHERE slot=1").fetchone()
            now = time.time()
            announce = bool(motif and (
                previous is None or previous[0] != source or
                now - previous[1] >= motif[1] or now < previous[1]
            ))
            if announce and not args.dry_run and not playback_muted():
                # Reuse the same playback backend; the motif is not part of public earcon vocabulary.
                private_name = "__source_motif__"
                PATTERNS[private_name] = motif[0]
                try:
                    play_pattern(private_name, pin=args.pin, volume=args.volume,
                                 backend=args.backend, device=args.device)
                finally:
                    PATTERNS.pop(private_name, None)
                db.execute(
                    "INSERT INTO motif_context(slot,source,played_at) VALUES (1,?,?) "
                    "ON CONFLICT(slot) DO UPDATE SET source=excluded.source, played_at=excluded.played_at",
                    (source, time.time()),
                )
                db.commit()
            if args.dry_run:
                repeat_playback(lambda: print(json.dumps({
                    "source": source, "event": resolved["event"],
                    "motif": announce, "sound": resolved["sound"]
                }, sort_keys=True)), args)
            else:
                custom = custom_pattern(resolved["sound"], db)
                def play_one_event():
                    if custom is not None:
                        play_custom(resolved["sound"], custom, args)
                    else:
                        play_pattern(resolved["sound"], pin=args.pin, volume=args.volume,
                                     backend=args.backend, device=args.device)
                repeat_playback(play_one_event, args)


def play_within(name, args, callback, motif=None):
    """Optionally suppress identical named sounds and motifs across opt-in invocations.

    Serialize the check, playback and commit across processes. Muted, failed and
    dry-run attempts do not advance the window. Repeats are one invocation.
    """
    if args.within is None:
        return callback()
    db_path = os.path.abspath(args.event_db)
    identity = json.dumps([name, motif], separators=(",", ":"))
    with event_database(db_path):
        pass
    lock_path = os.path.join(os.path.dirname(db_path), "sound-within.lock")
    with open(lock_path, "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with event_database(db_path) as db:
            row = db.execute("SELECT played_at FROM sound_within WHERE sound=?", (identity,)).fetchone()
            now = time.time()
            if row and 0 <= now - row[0] < args.within:
                log_backend(f"sound={name} skipped=within")
                return
            if args.dry_run or playback_muted() or args.volume <= 0:
                return callback()
            callback()
            db.execute("INSERT INTO sound_within(sound,played_at) VALUES (?,?) "
                       "ON CONFLICT(sound) DO UPDATE SET played_at=excluded.played_at", (identity, now))
            db.commit()


def list_sounds():
    for name in PATTERNS:
        print(f"{name:<9} {DESCRIPTIONS[name]}")
    print("alert     alias for attention (unless custom)")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="sound.sh",
        description="GPIO earcon vocabulary for this host.",
    )
    parser.add_argument(
        "sound",
        nargs="?",
        default="list",
        help="sound name, list, all, or test",
    )
    parser.add_argument("--pattern-json", help="Internal: preview a validated JSON pattern without saving")
    parser.add_argument("--file", help="Local MIDI, RTTTL or bounded PCM WAV file")
    parser.add_argument("--track", type=int, help="Zero-based MIDI track (GPIO only)")
    parser.add_argument("--tempo", type=float, help="Playback speed multiplier (0.25-4)")
    parser.add_argument("--sequence", help="One-shot gway-piano-v1 JSON composition; never persisted")
    parser.add_argument("--motif", help="Explicit motif to play before a sound; bypasses event cooldown")
    parser.add_argument("--list-motifs", action="store_true", help="Print installed motif names as JSON")
    parser.add_argument("--event", help="Producer-owned event name")
    parser.add_argument("--source", help="Producer identity for event lookup")
    parser.add_argument("--resolve", action="store_true", help="Print event resolution as JSON without playback")
    parser.add_argument("--event-db", default=DEFAULT_EVENT_DB, help="SQLite event mapping path")
    parser.add_argument("--pin", type=int, default=DEFAULT_PIN, help="BCM GPIO pin, default 18")
    parser.add_argument("--volume", type=float, default=0.42, help="0.0-1.0, default 0.42")
    parser.add_argument("--pause", type=float, default=0.35, help="seconds between repeats or sounds (0-3)")
    parser.add_argument("--repeat", type=int, default=1, help="plays per invocation (1-20; default 1)")
    parser.add_argument("--within", type=float, help="suppress the same sound and motif for N seconds (0-86400)")
    parser.add_argument("--backend", choices=("auto", "audio", "gpio"), default=DEFAULT_BACKEND, help="playback backend; normal earcons use gpio")
    parser.add_argument("--device", default=DEFAULT_AUDIO_DEVICE, help="PulseAudio/PipeWire sink or ALSA device")
    parser.add_argument("--dry-run", action="store_true", help="print patterns without playing")
    return parser


def play_music_gpio(music, args):
    # Hardware discovery happens before taking any playback lock.
    wait_for_gpio_ready(GPIO_WAIT_SECONDS)
    GPIO = load_gpio()
    next_suppression = 0.0

    def play_slice(frequency, duration):
        nonlocal next_suppression
        if frequency > 0 and time.monotonic() >= next_suppression:
            mark_noise_alarm_suppressed("music", "gpio", ((frequency, duration, 0),))
            next_suppression = time.monotonic() + 1
        try:
            configure_gpio(GPIO, args.pin)
            play_tone(GPIO, args.pin, frequency, duration, args.volume)
        finally:
            reset_gpio(GPIO, args.pin)

    completed = play_interruptible(music.pattern, play_slice, playback_muted)
    log_backend(f"sound=music backend=gpio {'ok' if completed else 'stopped=muted'}")


def play_music_audio(music, args):
    """Use a validated private snapshot; never pass arbitrary user paths to a player."""
    with tempfile.TemporaryDirectory(prefix="gway-music-") as directory:
        wav_path = os.path.join(directory, "music.wav")
        if music.kind == "midi":
            synth = shutil.which("fluidsynth")
            bank = os.environ.get("GWAY_SOUND_SOUNDFONT", "/usr/share/sounds/sf2/default-GM.sf2")
            if not synth or not os.path.isfile(bank):
                raise RuntimeError("MIDI audio requires FluidSynth and a General MIDI SoundFont (GWAY_SOUND_SOUNDFONT)")
            midi_path = os.path.join(directory, "music.mid")
            with open(midi_path, "wb") as handle:
                handle.write(music.midi_bytes)
            status = run_music_process([synth, "-ni", "-F", wav_path, "-r", "44100", "-g",
                                        str(args.volume), bank, midi_path],
                                       playback_muted, 90, output_path=wav_path)
            if status is None:
                log_backend("sound=music backend=audio stopped=muted")
                return
            if status:
                raise RuntimeError(f"FluidSynth rendering failed (exit {status})")
        elif not render_wave(wav_path, music.pattern, args.volume, playback_muted):
            log_backend("sound=music backend=audio stopped=muted")
            return
        if playback_muted():
            return
        with wave.open(wav_path, "rb") as rendered:
            actual_seconds = rendered.getnframes() / rendered.getframerate()
        if actual_seconds > music.seconds + 30 or os.path.getsize(wav_path) > 80 * 1024 * 1024:
            raise RuntimeError("rendered music exceeds duration or size limit")
        for backend_name, command in audio_commands(wav_path, args.device):
            status = run_music_process(command, playback_muted, actual_seconds + 10,
                                       env=audio_env())
            if status is None:
                log_backend("sound=music backend=audio stopped=muted")
                return
            if status == 0:
                log_backend(f"sound=music backend={backend_name} ok")
                return
        raise RuntimeError("no audio player succeeded")


def music_main(parser, args):
    if (args.sequence is not None or args.pattern_json or args.event or args.motif
            or args.source or args.resolve or args.list_motifs or args.within is not None
            or args.sound != "list" or args.repeat != 1):
        parser.error("--file cannot be combined with other sound selection, cooldown or repeat")
    backend = "gpio" if args.backend == "auto" else args.backend
    try:
        if args.file.lower().endswith(".wav"):
            from sound_engine.wav_file import load, render
            if backend != "audio" or args.track is not None or args.tempo is not None:
                raise ValueError("WAV requires --backend audio, without track or tempo")
            pcm = load(args.file)
            if args.dry_run:
                print(json.dumps({"format": "wav", "backend": "audio",
                                  "seconds": pcm.seconds}, sort_keys=True))
                return 0
            if playback_muted() or args.volume <= 0:
                return 0
            with playback_lock("music-playback", timeout=0):
                with tempfile.TemporaryDirectory(prefix="gway-wav-") as directory:
                    target = os.path.join(directory, "audio.wav")
                    render(pcm, target, args.volume)
                    for backend_name, command in audio_commands(target, args.device):
                        status = run_music_process(command, playback_muted, pcm.seconds + 10,
                                                   env=audio_env())
                        if status is None or status == 0:
                            return 0
                    raise RuntimeError("no audio player succeeded")
        music = load_music(args.file, args.track, 1.0 if args.tempo is None else args.tempo)
        if backend == "audio" and music.kind == "midi" and (args.track is not None or args.tempo not in (None, 1.0)):
            raise ValueError("MIDI audio requires full file at original tempo")
        if not math.isfinite(args.volume):
            raise ValueError("invalid volume")
        if args.dry_run:
            print(json.dumps({"format": music.kind, "backend": backend, "track": args.track,
                              "tracks": music.tracks, "seconds": round(music.seconds, 3),
                              "steps": len(music.pattern)}, sort_keys=True))
            return 0
        if playback_muted() or args.volume <= 0:
            return 0
        with playback_lock("music-playback", timeout=0):
            if backend == "audio":
                play_music_audio(music, args)
            else:
                play_music_gpio(music, args)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, wave.Error, EOFError) as exc:
        parser.error(str(exc))


def main(argv):
    if argv and argv[0] in ("status", "mute", "unmute", "toggle"):
        return sound_mute.main(argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.file is not None and not math.isfinite(args.volume):
        parser.error("invalid volume")
    args.volume = clamp(args.volume, 0.0, 1.0)
    if not math.isfinite(args.pause) or not 0 <= args.pause <= 3:
        parser.error("--pause must be between 0 and 3 seconds")
    if not 1 <= args.repeat <= 20:
        parser.error("--repeat must be between 1 and 20")
    if args.within is not None and (not math.isfinite(args.within) or not 0 <= args.within <= 86400):
        parser.error("--within must be between 0 and 86400 seconds")
    if args.within is not None and (args.sequence is not None or args.pattern_json or args.list_motifs or args.resolve):
        parser.error("--within requires a named sound or event playback")
    args.backend = (args.backend or "auto").strip().lower()
    if args.file is not None:
        return music_main(parser, args)
    if args.track is not None or args.tempo is not None:
        parser.error("--track and --tempo require --file")
    if args.sequence is not None:
        if args.pattern_json or args.event or args.motif or args.resolve or args.source or args.sound != "list":
            parser.error("--sequence cannot be combined with other sound selection")
        if args.repeat != 1:
            parser.error("--sequence cannot be repeated")
        try:
            pattern = tuple(tuple(note) for note in parse_sequence(args.sequence))
        except ValueError as exc:
            parser.error(str(exc))
        runtime = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(tempfile.gettempdir(), f"gway-sound-{os.getuid()}")
        lock_dir = os.path.join(runtime, "gway-sound")
        if os.path.islink(lock_dir):
            parser.error("unsafe sound lock directory")
        os.makedirs(lock_dir, mode=0o700, exist_ok=True)
        dir_info = os.lstat(lock_dir)
        if (not __import__("stat").S_ISDIR(dir_info.st_mode)
                or dir_info.st_uid != os.getuid() or dir_info.st_mode & 0o077):
            parser.error("unsafe sound lock directory")
        lock_fd = os.open(os.path.join(lock_dir, "one-shot.lock"),
                          os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            lock_info = os.fstat(lock_fd)
            if lock_info.st_uid != os.getuid() or lock_info.st_mode & 0o077 or not __import__("stat").S_ISREG(lock_info.st_mode):
                parser.error("unsafe sound lock file")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            repeat_playback(lambda: play_custom("sequence", pattern, args), args)
        finally:
            os.close(lock_fd)
        return 0
    if args.pattern_json:
        if args.event or args.motif or args.resolve:
            parser.error("--pattern-json cannot be combined with event or motif playback")
        try:
            raw = json.loads(args.pattern_json)
            pattern = tuple(tuple(note) for note in validate_sequence(raw))
            repeat_playback(lambda: play_custom("preview", pattern, args), args)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            parser.error(str(exc))
        return 0
    if args.list_motifs:
        if args.repeat != 1:
            parser.error("--repeat requires playback")
        if args.event or args.motif or args.sound != "list":
            parser.error("--list-motifs cannot be combined with playback")
        with event_database(args.event_db) as db:
            print(json.dumps([row[0] for row in db.execute("SELECT source FROM motifs ORDER BY source")]))
        return 0
    if args.motif and args.event:
        parser.error("--motif is only for direct sound playback")
    if args.resolve and not args.event:
        parser.error("--resolve requires --event")
    if args.resolve and args.repeat != 1:
        parser.error("--repeat cannot be used with --resolve")
    if args.source and not args.event:
        parser.error("--source requires --event")
    if args.event:
        try:
            with event_database(args.event_db) as db:
                resolved = resolve_event(args.source, args.event, db)
        except (sqlite3.Error, ValueError, OSError) as exc:
            parser.error(f"cannot resolve event: {exc}")
        if args.resolve:
            print(json.dumps(resolved, sort_keys=True))
            return 0
        if resolved["sound"] is None:
            # Unknown events stay silent, not an implicit 'ok' beep.
            return 0
        with event_database(args.event_db) as db:
            event_motif = motif_identity(resolved["source"])
            if motif_for(event_motif, db) is None:
                event_motif = None
        play_within(resolved["sound"], args, lambda: play_event(resolved, args), event_motif)
        return 0
    else:
        requested = args.sound.strip().lower().replace("_", "-")

    if requested in {"list", "ls"}:
        if args.within is not None:
            parser.error("--within requires a named sound or event playback")
        if args.repeat != 1:
            parser.error("--repeat requires playback")
        list_sounds()
        return 0
    if requested in {"all", "test", "demo"}:
        if args.within is not None:
            parser.error("--within requires a named sound or event playback")
        names = list(PATTERNS)
        for index, name in enumerate(names):
            if not args.dry_run and playback_muted():
                break
            print(name, flush=True)
            repeat_playback(lambda name=name: play_pattern(
                name, pin=args.pin, volume=args.volume, backend=args.backend,
                device=args.device, dry_run=args.dry_run), args)
            if index + 1 < len(names) and not args.dry_run and args.pause > 0 and not playback_muted():
                time.sleep(args.pause)
        return 0
    with event_database(args.event_db) as db:
        custom = custom_pattern(requested, db)
    if requested == "alert" and custom is None:
        requested = "attention"
    if requested not in PATTERNS and custom is None:
        parser.error(f"unknown sound: {requested}")
    def play_direct():
        if args.motif:
            with event_database(args.event_db) as db:
                motif = motif_for(args.motif, db)
                if motif is None:
                    parser.error("unknown motif")
            db_path = os.path.abspath(args.event_db)
            lock_path = os.path.join(os.path.dirname(db_path), "motif-play.lock")
            with open(lock_path, "a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                private_name = "__manual_motif__"
                PATTERNS[private_name] = motif[0]
                try:
                    if args.dry_run or not playback_muted():
                        play_pattern(private_name, pin=args.pin, volume=args.volume,
                                     backend=args.backend, device=args.device, dry_run=args.dry_run)
                    repeat_playback(lambda: (
                        play_custom(requested, custom, args) if custom is not None else
                        play_pattern(requested, pin=args.pin, volume=args.volume,
                                     backend=args.backend, device=args.device, dry_run=args.dry_run)), args)
                finally:
                    PATTERNS.pop(private_name, None)
        else:
            repeat_playback(lambda: (
                play_custom(requested, custom, args) if custom is not None else
                play_pattern(requested, pin=args.pin, volume=args.volume,
                             backend=args.backend, device=args.device, dry_run=args.dry_run)), args)
    play_within(requested, args, play_direct, motif_identity(args.motif) if args.motif else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
PY
status=$?
if [[ "$file_mode" == 0 ]]; then cleanup_gpio; fi
trap - EXIT
exit "$status"
