"""Explicit local finite capture; never signal PIDs read from files."""
from __future__ import annotations
import fcntl
import os
import re
import shutil
import stat
import subprocess
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

_SOURCE = re.compile(r"[A-Za-z0-9_.:-]{1,256}")
MAX_SECONDS = 60
MAX_ENTRIES = 1000


def sources():
    """None means unavailable, [] means no capture sources."""
    executable = shutil.which("pactl")
    if not executable:
        return None
    try:
        result = subprocess.run([executable, "list", "short", "sources"],
                                capture_output=True, text=True, timeout=3)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    if result.returncode or len(result.stdout) > 65536:
        return None
    names = []
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) < 2 or not _SOURCE.fullmatch(fields[1]):
            return None
        if not fields[1].lower().endswith(".monitor"):
            names.append(fields[1])
    return sorted(set(names))


def archive_root():
    return Path.home() / ".local/share/gway-lcd-sound/recordings"


def private_archive(root, *, create=False):
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("recording archive must be a private owner-only directory")
    return root


def recordings(root=None):
    root = archive_root() if root is None else root
    try:
        private_archive(root)
    except FileNotFoundError:
        return {"recordings": [], "truncated": False}
    entries = []
    truncated = False
    with os.scandir(root) as listing:
        for i, entry in enumerate(listing):
            if i >= MAX_ENTRIES:
                truncated = True
                break
            if entry.name.endswith(".wav") and entry.is_file(follow_symlinks=False):
                info = entry.stat(follow_symlinks=False)
                if info.st_uid == os.getuid() and not info.st_mode & 0o077:
                    entries.append(entry.name)
    return {"recordings": sorted(entries, reverse=True), "truncated": truncated}


def _lock(root):
    fd = os.open(root / ".capture.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe capture lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _validate(source, seconds, rate, channels, name):
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or source.lower().endswith(".monitor"):
        raise ValueError("an explicit non-monitor source is required")
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("seconds must be 1..60")
    if type(rate) is not int or not 8000 <= rate <= 48000 or type(channels) is not int or channels not in (1, 2):
        raise ValueError("unsupported sample rate or channels")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", name):
        raise ValueError("invalid recording name")


def record(source, seconds, *, rate=16000, channels=1, name="inspection", root=None):
    _validate(source, seconds, rate, channels, name)
    if source not in (sources() or []):
        raise ValueError("requested capture source unavailable")
    recorder, deadline = shutil.which("parec"), shutil.which("timeout")
    if not recorder or not deadline:
        raise RuntimeError("bounded capture requires parec and GNU timeout")
    root = private_archive(archive_root() if root is None else root, create=True)
    lock = _lock(root)
    # No persisted PID or cross-invocation signals. GNU timeout bounds
    # capture independently of the lifetime of the invoking process.
    command = [deadline, "--signal=TERM", "--kill-after=2s", f"{seconds}s",
               recorder, "--raw", "--format=s16le", f"--rate={rate}",
               f"--channels={channels}", f"--device={source}"]
    try:
        with tempfile.TemporaryFile(dir=root) as raw:
            result = subprocess.run(command, stdout=raw, stderr=subprocess.DEVNULL,
                                    timeout=seconds + 5, pass_fds=(lock,))
            if result.returncode != 124:
                raise RuntimeError("capture did not complete its bounded duration")
            width = 2 * channels
            limit = seconds * rate * width
            raw.seek(0)
            data = raw.read(limit)
            data = data[:len(data) - len(data) % width]
            if not data:
                raise RuntimeError("capture returned no audio")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            target = root / f"{stamp}-{name}-{uuid4().hex}.wav"
            with tempfile.NamedTemporaryFile(dir=root, prefix=".capture-", delete=False) as output:
                staging = Path(output.name)
                try:
                    with wave.open(output, "wb") as wav:
                        wav.setnchannels(channels)
                        wav.setsampwidth(2)
                        wav.setframerate(rate)
                        wav.writeframes(data)
                    output.flush()
                    os.fsync(output.fileno())
                    os.link(staging, target)
                finally:
                    staging.unlink(missing_ok=True)
            return {"path": str(target), "duration_seconds": len(data) / (rate * width),
                    "source": source, "rate": rate, "channels": channels}
    finally:
        os.close(lock)
