"""Volatile, expiring indication of an active foreground priority screen.

The renderer owns this projection; other periodic publishers only read it.
It is not an owner reservation or authority for backup admission.
"""
from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from .system_info.publishing import atomic_write

NAME = "foreground-priority.json"
TTL = 15
RENEW = 5
HIGH_NOTICE_LABELS = frozenset(("notice-critical", "notice-error", "notice-backup"))


def high_priority(notice=None, runner=None, app_priority=None):
    return bool(runner or (notice and notice.label in HIGH_NOTICE_LABELS)
                or (app_priority is not None and app_priority <= 1))


def paused(directory: Path | None, *, clock=time.monotonic):
    if directory is None:
        return False
    try:
        fd = os.open(directory / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or not 0 < info.st_size <= 256:
                return False
            data = json.loads(stream.read(257))
        if type(data) is not dict or set(data) != {"schema", "expires"} or data["schema"] != 1:
            return False
        now = clock()
        return type(data["expires"]) in (int, float) and now < data["expires"] <= now + TTL
    except (OSError, ValueError, TypeError, UnicodeError):
        return False


class PriorityLease:
    def __init__(self, directory: Path | None, *, clock=time.monotonic):
        self.directory, self.clock = directory, clock
        self.next_renew = float("-inf")
        self.active = False

    def update(self, active):
        if self.directory is None:
            return
        now = self.clock()
        if not active:
            # The renderer owns this file, not any of the producer notices.
            if self.active:
                try:
                    (self.directory / NAME).unlink(missing_ok=True)
                except OSError:
                    pass  # TTL restores background even after failed release.
            self.active = False
            self.next_renew = float("-inf")
        elif not self.active or now >= self.next_renew:
            try:
                atomic_write(self.directory / NAME, json.dumps({"schema": 1, "expires": now + TTL}))
            except OSError:
                return
            self.active = True
            self.next_renew = now + RENEW
