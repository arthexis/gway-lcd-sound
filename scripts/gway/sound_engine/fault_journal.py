"""Fault-only, bounded journald diagnostics shared by local hardware services."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

_TAGS = {"gway-lcd-runner", "gway-event-sound", "gway-sound-backend"}
_last_fault: dict[tuple[str, str], float] = {}


def token(value: object) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", str(value))[:80]


def fault(tag: str, code: str, *, error_type: str | None = None) -> None:
    """Emit only classified faults; do not include arbitrary exception text or device IDs."""
    if tag not in _TAGS:
        raise ValueError("unknown fault journal tag")
    code = token(code)
    key = (tag, code)
    now = time.monotonic()
    if now - _last_fault.get(key, float("-inf")) < 60:
        return
    # All callers use fixed codes; bound the cache defensively as well.
    if len(_last_fault) >= 128:
        _last_fault.pop(next(iter(_last_fault)))
    _last_fault[key] = now
    msg = f"event={code}" + (f" error_type={token(error_type)}" if error_type else "")
    try:
        result = subprocess.run(["logger", "--priority", "user.err", "--tag", tag, "--", msg],
                                check=False, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=2)
        if result.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    # systemd recognizes the stream severity prefix; never create a fallback file.
    print(f"<3>{tag}: {msg}", file=sys.stderr, flush=True)


def runtime_directory(name: str) -> Path:
    """Volatile per-user path. Never silently fall back to the SD card."""
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / name


def ensure_runtime_directory(path: Path) -> None:
    parent = path.parent
    st = parent.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022):
        raise PermissionError("unsafe runtime root")
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & 0o077):
        raise PermissionError("unsafe runtime state directory")


def write_runtime_text(path: Path, content: str) -> None:
    """Atomically publish private volatile state without following old links."""
    ensure_runtime_directory(path.parent)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
