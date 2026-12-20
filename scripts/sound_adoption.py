#!/usr/bin/env python3
"""Explicit owner-local migration of the historical direct sound symlink."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import uuid

from deployment_lock import LockBusy, owner_lock
import release_preflight as pre
from release_activation import JOURNAL, MARKER, link_value, private_bytes, state_bytes, sync_dir

RECEIPT = "sound-adoption.original.json"


def destinations(home, prefix, bin_dir):
    home, prefix, bin_dir = map(pre.absolute, (home, prefix, bin_dir))
    lock_state = home / ".local/state/gway-lcd-sound"
    for path, other in ((prefix, bin_dir), (bin_dir, prefix)):
        if (path == home or path.is_relative_to(other)
                or path.is_relative_to(lock_state) or lock_state.is_relative_to(path)):
            raise ValueError("sound adoption destinations must be distinct owner paths")
        pre.owner_path(home, path)
    return prefix, bin_dir


def local_target(home, prefix):
    releases = prefix / "releases"
    pre.owner_path(home, releases)
    current = pre.pointer(releases, "current")
    if current is None:
        raise ValueError("New sound command unavailable: no active release")
    file = current / pre.GWAY / "sound.sh"
    pre.owner_path(home, file.parent)
    entry = pre.info(file)
    if (entry is None or not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid()
            or entry.st_nlink != 1 or entry.st_mode & 0o022 or not os.access(file, os.X_OK)):
        raise ValueError("New sound command unavailable or unsafe")
    return prefix / "current" / pre.GWAY / "sound.sh"


def adopt(home, prefix, bin_dir, original, action):
    prefix, bin_dir = destinations(home, prefix, bin_dir)
    link = bin_dir / "sound"
    target = prefix / "current" / pre.GWAY / "sound.sh"
    if action == "inspect":
        entry = pre.info(link)
        value = os.readlink(link) if entry is not None and stat.S_ISLNK(entry.st_mode) else "<not a symlink>"
        print(f"current={value}\ntarget={target}")
        return
    # No adoption while a cutover or renderer recovery is pending.
    if any(pre.info(prefix / name) is not None for name in (JOURNAL, MARKER)):
        raise ValueError("deployment recovery pending; refusing sound adoption")
    target = local_target(home, prefix)
    before = link_value(link)
    if action == "verify":
        if before != str(target):
            raise ValueError("sound command is not adopted")
        return
    if before == str(target):
        print("already adopted")
        return
    original = pre.absolute(original)
    if before != str(original) or not original.is_file() or not os.access(original, os.X_OK):
        raise ValueError("Unexpected sound owner; refusing adoption")
    # Preserve the known original symlink target before replacing the link.
    # Never invent a historical receipt for an already-adopted legacy link.
    record = prefix / RECEIPT
    data = (json.dumps({"schema": 1, "link": str(link), "original": str(original),
                        "target": str(target)}, sort_keys=True) + "\n").encode()
    stored = state_bytes(record)
    if stored is None:
        private_bytes(record, data)
    elif stored != data:
        raise ValueError("existing sound adoption receipt disagrees; retained unmodified")
    temp = bin_dir / f".sound-adopt-{uuid.uuid4().hex}"
    os.symlink(target, temp)
    try:
        # Only the explicitly matched owner symlink is replaced. The original
        # executable, external files and system-level links are never written.
        if link_value(link) != before:
            raise ValueError("sound owner changed before adoption")
        os.replace(temp, link)
        sync_dir(bin_dir)
    finally:
        temp.unlink(missing_ok=True)
    if link_value(link) != str(target):
        raise ValueError("sound adoption did not converge")
    print("adopted; fix forward if later checks fail")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "adopt", "verify"))
    args = parser.parse_args(argv)
    home = Path.home()
    original = Path(os.environ.get("GWAY_SOUND_ORIGINAL_COMMAND") or "/usr/local/bin/sound")
    try:
        default_prefix, default_bin, _, _ = pre.canonical_paths(home)
        prefix = Path(os.environ.get("GWAY_LCD_SOUND_PREFIX") or default_prefix)
        bin_dir = Path(os.environ.get("GWAY_LCD_SOUND_BIN_DIR") or default_bin)
        with owner_lock(home):
            adopt(home, prefix, bin_dir, original, args.action)
        return 0
    except LockBusy as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
