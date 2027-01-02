"""Export existing LCD/Sound tool declarations and installed-binding metadata.

Run as the installation owner; neither form invokes hardware or registers a
provider. The existing administrative publication remains the authority.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from lcd_sound_mcp import TOOLS


def descriptor():
    return {"schema_version": 1, "kind": "provider_tool_descriptor",
            "source_id": "lcd_sound", "tools": list(TOOLS)}


def installed_manifest(revision, release):
    """Render only the canonical installed artifact; no caller-chosen command."""
    release = Path(release)
    if (not re.fullmatch(r"[0-9a-f]{40}", revision) or not release.is_absolute()
            or release.name != revision or release.parent.name != "mcp-releases"
            or release.resolve(strict=True) != release):
        raise ValueError("invalid installed LCD Sound release")
    executable = release / "scripts/gway/lcd-sound-mcp"
    fd = os.open(executable, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                or not info.st_mode & stat.S_IXUSR):
            raise ValueError("unsafe installed LCD Sound artifact")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        after = os.fstat(stream.fileno())
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("installed LCD Sound artifact changed")
    path = str(executable)
    return {"schema_version": 1, "source_id": "lcd_sound", "revision": revision,
            "transport": {"type": "stdio", "executable": path, "argv": [path],
                          "executable_sha256": digest.hexdigest()},
            "tools": list(TOOLS)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", metavar="REVISION")
    args = parser.parse_args()
    try:
        result = (installed_manifest(args.manifest, Path(__file__).resolve().parents[2])
                  if args.manifest else descriptor())
    except (ValueError, OSError):
        parser.exit(2, "LCD Sound: invalid installed provider declaration\n")
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
