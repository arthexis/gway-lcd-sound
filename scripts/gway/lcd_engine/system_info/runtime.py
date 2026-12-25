"""Private volatile location for generated LCD system-info files."""
import os
from pathlib import Path
import stat


def generated_runtime_dir():
    """Return the systemd user tmpfs location, never a persistent fallback."""
    try:
        parent = Path("/run/user") / str(os.getuid())
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        mount = None
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            before, after = line.split(" - ", 1)
            target = before.split()[4]
            if str(parent) == target or str(parent).startswith(target.rstrip("/") + "/"):
                if mount is None or len(target) >= len(mount[0]):
                    mount = (target, after.split()[0])
        if mount is None or mount[1] != "tmpfs":
            return None
        path = parent / "gway-lcd-system-info"
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
            return path
    except (OSError, ValueError, IndexError):
        pass
    return None
