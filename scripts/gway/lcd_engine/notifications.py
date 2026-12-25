"""Bounded, identity-preserving operational notices for the LCD1602.

The transport authorizes the *producer*. This module validates only data and
owns the receiver's private lockfiles; it never executes user-controlled text
or plays sound. Audio is emitted once by the durable producer.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata

from .model import Payload
from .lockfiles import generation_for_stat, read_text_generation

SCHEMA = "gway-notification/v1"
MAX_BYTES = 4096
MAX_ACTIVE = 32
MAX_PAGES = 16
PREFIX = "lcd-notice-"
NOTICE_FILE = re.compile(r"lcd-notice-[0-9a-f]{32}\.json\Z")
MAX_SCAN = 256
MAINTENANCE_INTERVAL = 15.0
NODE = re.compile(r"(?!unknown\Z)[a-z0-9][a-z0-9.-]{0,127}\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100}\Z")
SERVICE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
EPISODE = re.compile(r"[A-Za-z0-9:_-]{1,80}\Z")
REASON = re.compile(r"[A-Z][A-Z0-9_]{0,31}\Z")

BACKUP_PHASES = {"admission": "ADMISSION", "base": "BASE IMAGE", "prepare": "PREP", "capture": "CAPTURE", "database": "DB SNAP",
                 "assemble": "ASSEMBLE", "copy": "COPY", "check": "CHECK",
                 "offline": "OFFLINE", "recheck": "RECHECK"}
BACKUP_TERMINALS = {"completed": "verified", "failed": "failed", "interrupted": "interrupted"}
STATES = {
    "backup": {"active": "important", "completed": "important",
               "failed": "error", "interrupted": "error"},
    "agentops": {"finished": "important", "codex_failed": "error",
                 "interrupted": "error"},
    "fleet": {"down": "critical", "unreachable": "error",
              "degraded": "error", "recovered": "important"},
    "deploy": {"deploy-started": "info", "deploy-activated": "info",
               "deploy-skipped": "important", "deploy-verified": "important",
               "deploy-failed": "error", "rollback-started": "important",
               "rollback-verified": "important", "rollback-failed": "critical"},
}
LABELS = {
    "finished": "ENDED", "codex_failed": "FAILED", "interrupted": "BLOCKED",
    "down": "DOWN", "unreachable": "UNREACHABLE", "degraded": "DEGRADED",
    "recovered": "RECOVERED", "deploy-started": "STARTED",
    "deploy-activated": "ACTIVATED", "deploy-skipped": "SKIPPED",
    "deploy-verified": "VERIFIED", "deploy-failed": "FAILED",
    "rollback-started": "RB START", "rollback-verified": "RB OK",
    "rollback-failed": "RB FAILED",
}
PRIORITY = {"critical": 0, "error": 1, "important": 2, "info": 3}


def backup_directory():
    return Path("/run/user") / str(os.getuid()) / "gway-box-lcd"


def _validate_backup(doc, subject):
    if (doc["origin_node"] != doc["target_node"]
            or not re.fullmatch("[a-f0-9]{32}", doc["episode_id"])
            or set(subject) != {"type", "name", "phase", "elapsed_seconds", "done_bytes", "total_bytes"}
            or subject["type"] != "service" or subject["name"] != "gway-box"):
        raise ValueError("invalid backup identity")
    phase, state = subject["phase"], doc["state"]
    elapsed, done, total = (subject[k] for k in ("elapsed_seconds", "done_bytes", "total_bytes"))
    if (type(phase) is not str or doc["reason_code"] != "BACKUP_" + phase.upper()
            or (phase not in BACKUP_PHASES if state == "active" else phase != BACKUP_TERMINALS[state])
            or type(elapsed) is not int or not 0 <= elapsed <= 2**31-1):
        raise ValueError("invalid backup phase")
    if done is not None or total is not None:
        if (phase not in ("copy", "check") or type(done) is not int or type(total) is not int
                or not 0 <= done <= total <= 2**63-1 or total == 0):
            raise ValueError("invalid backup counters")


def _size(value):
    for unit in ("B", "K", "M", "G", "T", "P", "E"):
        if value < 1000:
            return f"{value}{unit}"
        value //= 1000


def _backup_pages(doc):
    item = doc["subject"]
    minutes = item["elapsed_seconds"] // 60
    clock = f"{minutes//60:02}:{minutes%60:02}"
    if minutes >= 6000:
        clock = f"{minutes//1440}d"
    node = node_code(doc["target_node"])[:8]
    phase = item["phase"]
    if doc["state"] != "active":
        # A failed/interrupted attempt needs one terminal frame, not two
        # alternating pages of duplicated text. Keep the verified receipt
        # presentation distinct.
        if phase in ("failed", "interrupted"):
            result = "FAILED" if phase == "failed" else "INTERRUPT"
            return [("BACKUP " + node, f"{result} {clock}")]
        result = "VERIFIED 100%"
        return [("BACKUP " + node, result), (result, clock)]
    total, done = item["total_bytes"], item["done_bytes"]
    progress = "..." if total is None else f"{min(99, 100*done//total)}%"
    detail = "BACKUP" if total is None else f"{_size(done)}/{_size(total)}"
    label = BACKUP_PHASES[phase]
    return [("BACKUP " + node, f"{label} {progress}"), (f"{label} {progress}", f"{detail} {clock}"[:16])]


def valid_notice(doc):
    if (type(doc) is not dict or set(doc) != {
        "schema", "system", "origin_node", "target_node", "subject",
        "state", "severity", "reason_code", "episode_id", "expires_in"
    } or doc["schema"] != SCHEMA):
        raise ValueError("invalid notification schema")
    system = doc["system"]
    if type(system) is not str or system not in STATES:
        raise ValueError("invalid notification system")
    if (type(doc["state"]) is not str or doc["state"] not in STATES[system]
            or doc["severity"] != STATES[system][doc["state"]]):
        raise ValueError("inconsistent notification state/severity")
    if any(type(doc[key]) is not str or not NODE.fullmatch(doc[key])
           for key in ("origin_node", "target_node")):
        raise ValueError("invalid notification node")
    if (type(doc["episode_id"]) is not str or
            not EPISODE.fullmatch(doc["episode_id"])):
        raise ValueError("invalid episode identity")
    if (type(doc["reason_code"]) is not str or
            not REASON.fullmatch(doc["reason_code"])):
        raise ValueError("invalid reason code")
    if type(doc["expires_in"]) is not int or not 5 <= doc["expires_in"] <= 300:
        raise ValueError("invalid notification lifetime")
    subject = doc["subject"]
    if type(subject) is not dict:
        raise ValueError("invalid notification subject")
    if system == "backup":
        _validate_backup(doc, subject)
    elif system == "agentops":
        if (set(subject) != {"type", "repository", "number"} or
                subject["type"] != "github_issue" or
                type(subject["repository"]) is not str or
                not REPO.fullmatch(subject["repository"]) or
                type(subject["number"]) is not int or
                not 1 <= subject["number"] <= 999999999):
            raise ValueError("invalid GitHub issue subject")
    elif system == "deploy":
        if (set(subject) != {"type", "repository"} or
                subject["type"] != "repository" or
                type(subject["repository"]) is not str or
                not REPO.fullmatch(subject["repository"])):
            raise ValueError("invalid deployment subject")
    else:
        if (set(subject) != {"type", "name"} or
                subject["type"] != "service" or
                type(subject["name"]) is not str or
                not SERVICE.fullmatch(subject["name"])):
            raise ValueError("invalid service subject")
    if len(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()) > MAX_BYTES:
        raise ValueError("notification over size budget")
    return doc


def parse_notice(raw):
    if type(raw) is not str or len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("notification over size budget")
    return valid_notice(json.loads(raw))


def node_code(node):
    if re.fullmatch(r"gway-[0-9]{3,}", node):
        return node.split("-")[-1]
    return {"ocpp-abb-1": "ABB1", "watchtower": "WT",
            "gelectriic.com": "GE"}.get(node, node[:8].upper())


def _ascii(value):
    text = unicodedata.normalize("NFKD", value)
    return "".join(c for c in text if 32 <= ord(c) <= 126)


def render(doc):
    """Grouped pages: identity, evidence, and any subject continuation."""
    valid_notice(doc)
    system, subject, state = doc["system"], doc["subject"], doc["state"]
    if system == "backup":
        return _backup_pages(doc)
    prefix = {"agentops": "AGT@", "fleet": "FLT>", "deploy": "DEP>"}[system]
    node = doc["origin_node"] if system == "agentops" else doc["target_node"]
    headline = prefix + node_code(node) + " " + LABELS[state]
    name = (subject["name"] if system == "fleet" else
            subject["repository"].split("/", 1)[1])
    pages = [(headline[:16], _ascii(name)[:16])]
    if system == "agentops":
        second = "ISSUE #" + str(subject["number"])
    elif system == "fleet":
        second = "MONITOR: " + node_code(doc["origin_node"])
    else:
        second = "DEP " + doc["episode_id"][:8]
    reason = _ascii(doc["reason_code"].replace("_", " "))
    pages.append((second[:16], reason[:16]))
    if len(reason) > 16:
        for i in range(16, len(reason), 16):
            pages.append(("REASON CONT", reason[i:i + 16]))
    if system != "fleet":
        repository = _ascii(name if system == "deploy" else subject["repository"])
        if len(repository) > 16:
            chunks = [repository[i:i + 16] for i in range(0, len(repository), 16)]
            for i, piece in enumerate(chunks):
                pages.append((f"REPO {i+1}/{len(chunks)}", piece))
    elif len(name) > 16:
        chunks = [_ascii(name)[i:i + 16] for i in range(0, len(name), 16)]
        for i, piece in enumerate(chunks):
            pages.append((f"SERVICE {i+1}/{len(chunks)}", piece))
    if len(pages) > MAX_PAGES or any(len(a) > 16 or len(b) > 16 for a, b in pages):
        raise ValueError("too many notification display pages")
    return pages


def _identity(doc):
    subject = doc["subject"]
    item = (f"{subject['repository']}#{subject['number']}"
            if doc["system"] == "agentops"
            else subject.get("repository", subject.get("name")))
    return "\n".join([doc["system"], doc["origin_node"], doc["target_node"],
                      item, doc["episode_id"]])


def _datetime(raw):
    if type(raw) is not str:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except ValueError:
        return None


def _notice_filename(doc):
    digest = hashlib.sha256(_identity(doc).encode()).hexdigest()[:32]
    return PREFIX + digest + ".json"


@contextmanager
def _store_lock(root, *, blocking):
    """Serialize owner publication and cleanup; readers never wait for writers."""
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022):
        raise PermissionError("unsafe notification directory")
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(root / ".lcd-notice-store.lock", flags, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or info.st_nlink != 1):
            raise PermissionError("unsafe notification lock")
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def _candidate_paths(root):
    # Normal stores have at most MAX_ACTIVE files. Allow a bounded recovery
    # scan for older stores with leftover entries without blocking LCD polling.
    return islice(root.glob(PREFIX + "*.json"), MAX_SCAN)


def _owned_notices(root, now, *, since=None):
    """Under the shared lock, prune only validated, unchanged expired notices."""
    active = 0
    removed = 0
    for path in _candidate_paths(root):
        if not NOTICE_FILE.fullmatch(path.name):
            continue
        try:
            initial = path.lstat()
            if (not stat.S_ISREG(initial.st_mode) or initial.st_uid != os.geteuid()
                    or initial.st_nlink != 1 or not 0 < initial.st_size <= MAX_BYTES):
                continue
            raw, generation = read_text_generation(path, max_bytes=MAX_BYTES, nofollow=True)
            if generation_for_stat(path, initial) != generation:
                continue
            doc, expiry = _record(raw)
            if _notice_filename(doc) != path.name:
                continue
            if expiry > now:
                active += 1
                continue
            if since is not None and expiry < since:
                continue
            if generation_for_stat(path, path.lstat()) == generation:
                path.unlink()
                removed += 1
        except (OSError, ValueError, TypeError):
            continue
    return active, removed


def _record(raw):
    record = json.loads(raw)
    if (type(record) is not dict or set(record) != {"schema", "notice", "expires_at"}
            or type(record["schema"]) is not int or record["schema"] != 1):
        raise ValueError("invalid stored notification")
    expiry = _datetime(record["expires_at"])
    if expiry is None:
        raise ValueError("invalid stored expiry")
    return valid_notice(record["notice"]), expiry


def prune_expired(lock_dirs, *, now=None, since=None):
    """Best-effort maintenance; never emit audio or delete unrecognized files."""
    now = now or datetime.now(timezone.utc)
    removed = 0
    for root in map(Path, lock_dirs):
        try:
            with _store_lock(root, blocking=False):
                removed += _owned_notices(root, now, since=since)[1]
        except OSError:
            # A missing, unowned, shared, or busy store remains untouched.
            continue
    return removed


def store_notice(root, doc, *, now=None):
    valid_notice(doc)
    render(doc)  # Enforce page count before committing any state.
    root = Path(root)
    if root.is_symlink():
        raise PermissionError("unsafe notification directory")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = root / _notice_filename(doc)
    with _store_lock(root, blocking=True):
        now = now or datetime.now(timezone.utc)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise PermissionError("unsafe notification target")
        active, _ = _owned_notices(root, now)
        if doc["system"] == "backup" and path.exists():
            raw, _ = read_text_generation(path, max_bytes=MAX_BYTES, nofollow=True)
            previous, _ = _record(raw)
            if (previous["state"] != "active" or
                    previous["subject"]["elapsed_seconds"] > doc["subject"]["elapsed_seconds"]):
                return path  # A delayed refresh cannot resurrect or extend a terminal notice.
        if active >= MAX_ACTIVE and not path.exists():
            raise ValueError("notification capacity exceeded")
        record = {"schema": 1, "notice": doc,
                  "expires_at": (now + timedelta(seconds=doc["expires_in"])).isoformat()}
        data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if len(data) > MAX_BYTES:
            raise ValueError("stored notification exceeds budget")
        fd, temporary = tempfile.mkstemp(dir=root, prefix=".lcd-notice-")
        try:
            with os.fdopen(fd, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return path


def read_notices(lock_dirs, *, now=None, excluded=(), include_generation=False):
    now = now or datetime.now(timezone.utc)
    found = []
    for root in lock_dirs:
        root = Path(root)
        if root.is_symlink():
            continue
        for path in _candidate_paths(root):
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or info.st_size < 1:
                    continue
                raw, generation = read_text_generation(path, max_bytes=MAX_BYTES, nofollow=True)
                if generation in excluded:
                    continue
                doc, expiry = _record(raw)
                if not now < expiry <= now + timedelta(seconds=301):
                    continue
                rank = (1.5 if doc["system"] == "backup" and doc["state"] == "active"
                        else PRIORITY[doc["severity"]])
                item = (rank, _identity(doc), doc, path)
                found.append((*item, generation) if include_generation else item)
            except (OSError, ValueError, TypeError):
                continue
    return sorted(found, key=lambda item: (item[0], item[1]))[:MAX_ACTIVE]


def current_payload(lock_dirs, *, now=None, monotonic=0.0, excluded=()):
    notices = read_notices(lock_dirs, now=now, excluded=excluded, include_generation=True)
    if not notices:
        return None
    # All pages from one episode stay together, with fair rotation among
    # notices of the same severity; critical alerts outrank lower levels.
    best = notices[0][0]
    eligible = [item for item in notices if item[0] == best]
    page_sets = [(render(doc), path, generation) for _rank, _key, doc, path, generation in eligible]
    pages = [(page, path, generation) for group, path, generation in page_sets for page in group]
    (line1, line2), path, generation = pages[int(monotonic // 5) % len(pages)]
    label = "notice-" + eligible[0][2]["severity"]
    if any(p == path and d["system"] == "backup" and d["state"] == "active"
           for _, _, d, p, _ in eligible):
        label = "notice-backup"
    return Payload(line1, line2, label=label, source=path,
                   generation=generation)
