"""SQLite event resolution, factory data and source motif definitions."""

from contextlib import contextmanager
import json
import math
import os
import sqlite3

from .catalogue import PATTERNS

def default_event_db():
    return os.environ.get(
        "GWAY_SOUND_EVENT_DB",
        os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                     "gway-sound", "events.sqlite3"),
    )


# Compatibility for callers importing the historical constant.
DEFAULT_EVENT_DB = default_event_db()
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


def event_database(path=None, *, editor=False):
    """Open private SQLite mapping; seed only on first creation."""
    if path is None:
        path = default_event_db()
    if editor:
        path = os.path.expanduser(path)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if os.stat(directory).st_mode & 0o077:
        raise PermissionError("sound event directory must be private")
    if os.path.islink(path):
        raise ValueError("sound event database must not be symlinked")
    created = not os.path.exists(path)
    connection = sqlite3.connect(path, timeout=5)
    try:
        if created:
            os.chmod(path, 0o600)
        if editor and os.stat(path).st_mode & 0o077:
            raise ValueError("database permissions must be 0600")
        with connection:
            if editor:
                initialize_composition_schema(connection)
            else:
                initialize_event_database(connection, created=created)
    except BaseException:
        connection.close()
        raise
    return connection


@contextmanager
def event_session(path=None, *, editor=False):
    """Own a connection and commit or roll back before closing it."""
    connection = event_database(path, editor=editor)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_composition_schema(connection):
    connection.execute("CREATE TABLE IF NOT EXISTS motifs (source TEXT PRIMARY KEY, notes TEXT NOT NULL, cooldown_seconds REAL NOT NULL DEFAULT 45)")
    connection.execute("CREATE TABLE IF NOT EXISTS sounds (name TEXT PRIMARY KEY, notes TEXT NOT NULL)")


def initialize_event_database(connection, *, created=False):
    """Initialize existing schema and factory data in the caller's transaction."""
    connection.execute("BEGIN")
    connection.execute("CREATE TABLE IF NOT EXISTS events (source TEXT NOT NULL, event TEXT NOT NULL, sound TEXT NOT NULL, PRIMARY KEY(source, event))")
    connection.execute("CREATE TABLE IF NOT EXISTS aliases (source TEXT NOT NULL, alias TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY(source, alias))")
    initialize_composition_schema(connection)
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
