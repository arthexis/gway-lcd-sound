"""Hermetic structured LCD operational notifications; no I2C or audio."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))
from lcd_engine.notifications import (
    parse_notice, valid_notice, render, store_notice, read_notices,
    current_payload, node_code,
)

NOW = datetime(2026, 11, 24, 7, 0, tzinfo=timezone.utc)


def agent(**extra):
    return dict({
        "schema": "gway-notification/v1", "system": "agentops",
        "origin_node": "gway-001", "target_node": "gway-001",
        "subject": {"type": "github_issue", "repository": "arthexis/gway-agent-ops",
                    "number": 107},
        "state": "codex_failed", "severity": "error", "reason_code": "CODEX_FAILED",
        "episode_id": "example-invocation", "expires_in": 120,
    }, **extra)


def fleet(**extra):
    return dict({
        "schema": "gway-notification/v1", "system": "fleet",
        "origin_node": "gway-001", "target_node": "ocpp-abb-1",
        "subject": {"type": "service", "name": "ocpp-reports"},
        "state": "down", "severity": "critical", "reason_code": "NO_HEARTBEAT",
        "episode_id": "failure-1", "expires_in": 120,
    }, **extra)


def deployment(**extra):
    return dict({
        "schema": "gway-notification/v1", "system": "deploy",
        "origin_node": "gway-001", "target_node": "ocpp-abb-1",
        "subject": {"type": "repository", "repository": "arthexis/ocpp-reports"},
        "state": "deploy-failed", "severity": "error", "reason_code": "HEALTH_FAILED",
        "episode_id": "7ac2f1abcd", "expires_in": 120,
    }, **extra)


def test_identity_pages_and_full_repository_coverage():
    pages = render(agent())
    assert pages[:2] == [("AGT@001 FAILED", "gway-agent-ops"),
                         ("ISSUE #107", "CODEX FAILED")]
    full = "".join(text for label, text in pages[2:] if label.startswith("REPO"))
    assert full == "arthexis/gway-agent-ops"
    assert len(pages) <= 8
    assert all(len(line1) <= 16 and len(line2) <= 16 for line1, line2 in pages)
    assert render(fleet()) == [("FLT>ABB1 DOWN", "ocpp-reports"),
                               ("MONITOR: 001", "NO HEARTBEAT")]
    assert render(deployment())[:2] == [
        ("DEP>ABB1 FAILED", "ocpp-reports"), ("DEP 7ac2f1ab", "HEALTH FAILED")]
    assert node_code("gelectriic.com") == "GE"
    assert node_code("watchtower") == "WT"
    assert node_code("new.example") == "NEW.EXAM"
    assert render(deployment(origin_node="gelectriic.com", target_node="watchtower"))[0] == (
        "DEP>WT FAILED", "ocpp-reports")


@pytest.mark.parametrize("state,severity", [
    ("deploy-started", "info"), ("deploy-activated", "info"),
    ("deploy-skipped", "important"), ("deploy-verified", "important"),
    ("deploy-failed", "error"), ("rollback-started", "important"),
    ("rollback-verified", "important"), ("rollback-failed", "critical"),
])
def test_deploy_short_repository_never_adds_owner_pages(state, severity):
    notice = deployment(state=state, severity=severity, target_node="gway-001")
    assert len(render(notice)) == 2
    assert render(notice)[0][1] == "ocpp-reports"
    assert notice["subject"]["repository"] == "arthexis/ocpp-reports"


def test_deploy_long_short_name_retains_all_name_characters(tmp_path):
    name = "long-repository-name-for-deploy"
    a = deployment(subject={"type": "repository", "repository": "arthexis/" + name})
    b = deployment(subject={"type": "repository", "repository": "elsewhere/" + name})
    pages = render(a)
    assert render(b) == pages
    assert "".join(line for label, line in pages if label.startswith("REPO ")) == name
    assert all(len(line) <= 16 for page in pages for line in page)
    assert store_notice(tmp_path, a, now=NOW) != store_notice(tmp_path, b, now=NOW)
    assert {item[2]["subject"]["repository"] for item in read_notices([tmp_path], now=NOW)} == {
        "arthexis/" + name, "elsewhere/" + name,
    }


def test_different_repository_owner_retains_visible_disambiguation():
    a = agent()
    b = agent(subject={"type": "github_issue", "repository": "elsewhere/gway-agent-ops",
                       "number": 107})
    assert render(a) != render(b)


@pytest.mark.parametrize("changes", [
    {"schema": "v2"}, {"system": "other"}, {"origin_node": "unknown"},
    {"target_node": "gway-001;rm -rf /"}, {"reason_code": "leak secret"},
    {"episode_id": "../escape"}, {"expires_in": 301}, {"expires_in": 3},
    {"severity": "info"}, {"subject": {"type": "github_issue",
                                       "repository": "arthexis/gway-agent-ops", "number": -1}},
    {"subject": {"type": "service", "name": "ocpp-reports"}},
])
def test_invalid_messages_are_rejected(changes):
    with pytest.raises(ValueError):
        valid_notice(agent(**changes))


def test_private_atomic_store_and_grouped_rotation(tmp_path):
    a, b = agent(), fleet()
    store_notice(tmp_path, a, now=NOW)
    store_notice(tmp_path, b, now=NOW)
    assert len(read_notices([tmp_path], now=NOW)) == 2
    count = len(render(b))
    seen = [current_payload([tmp_path], now=NOW, monotonic=i*5)
            for i in range(count)]
    assert [p.line1 for p in seen] == ["FLT>ABB1 DOWN", "MONITOR: 001"]
    # Critical fleet incident remains ahead of operational AgentOps failure.
    assert current_payload([tmp_path], now=NOW, monotonic=60).label == "notice-critical"
    assert all(not p.is_symlink() and (p.stat().st_mode & 0o077) == 0
               for p in tmp_path.glob("lcd-notice-*.json"))
    # Updating the same episode/state renews TTL, never creates another file.
    store_notice(tmp_path, b, now=NOW + timedelta(seconds=60))
    assert len(list(tmp_path.glob("lcd-notice-*.json"))) == 2


def test_notice_expires_without_touching_normal_channels(tmp_path):
    store_notice(tmp_path, fleet(), now=NOW)
    assert current_payload([tmp_path], now=NOW + timedelta(seconds=119)) is not None
    assert current_payload([tmp_path], now=NOW + timedelta(seconds=121)) is None
    assert not (tmp_path / "lcd-event-remote-overlay.lck").exists()


def test_symlink_file_blocked(tmp_path):
    n = agent()
    p = store_notice(tmp_path, n, now=NOW)
    p.unlink()
    target = tmp_path / "unrelated"
    target.write_text("unchanged")
    p.symlink_to(target)
    with pytest.raises(PermissionError):
        store_notice(tmp_path, n, now=NOW)
    assert target.read_text() == "unchanged"


def test_publisher_payload_roundtrip():
    assert parse_notice(json.dumps(agent())) == agent()
    with pytest.raises(ValueError):
        parse_notice(json.dumps(agent()) + " " * 4096)


def test_blocked_uses_the_same_silent_structured_rotation_as_failed(tmp_path):
    note = agent(state="interrupted", severity="error", reason_code="RUN_INTERRUPTED")
    store_notice(tmp_path, note, now=NOW)
    top = current_payload([tmp_path], now=NOW, monotonic=0)
    second = current_payload([tmp_path], now=NOW, monotonic=5)
    assert (top.line1, top.label) == ("AGT@001 BLOCKED", "notice-error")
    assert second.line2 == "RUN INTERRUPTED"
    assert current_payload([tmp_path], now=NOW + timedelta(seconds=120)) is None


def test_maintenance_prunes_only_owned_valid_expired_records(tmp_path):
    from lcd_engine.notifications import prune_expired

    active = store_notice(tmp_path, fleet(), now=NOW)
    expired = store_notice(tmp_path, agent(expires_in=5), now=NOW)
    legacy = tmp_path / "lcd-event-charge.lck"
    legacy.write_text("Charging\nPreserve this\n")
    malformed = tmp_path / ("lcd-notice-" + "0" * 32 + ".json")
    malformed.write_text('{"expires_at":"2000-01-01T00:00:00Z"}')
    unrelated = tmp_path / ("lcd-notice-" + "1" * 32 + ".json")
    unrelated.write_bytes(expired.read_bytes())  # Record identity does not match its name.
    link = tmp_path / ("lcd-notice-" + "2" * 32 + ".json")
    link.symlink_to(active)
    hard_note = store_notice(tmp_path, agent(episode_id="multi-link", expires_in=5), now=NOW)
    hard_target = tmp_path / "outside-notice-store"
    hard_target.hardlink_to(hard_note)

    assert prune_expired([tmp_path], now=NOW + timedelta(seconds=5)) == 1
    assert not expired.exists()
    assert active.exists() and legacy.exists() and malformed.exists() and unrelated.exists()
    assert link.is_symlink() and hard_note.exists() and hard_target.exists()
    assert prune_expired([tmp_path], now=NOW + timedelta(seconds=6)) == 0


def test_busy_or_shared_notice_store_is_not_modified(tmp_path):
    from lcd_engine.notifications import _store_lock, prune_expired

    expired = store_notice(tmp_path, agent(expires_in=5), now=NOW)
    later = NOW + timedelta(seconds=10)
    with _store_lock(tmp_path, blocking=True):
        assert prune_expired([tmp_path], now=later) == 0
        assert expired.exists()
    tmp_path.chmod(0o770)
    assert prune_expired([tmp_path], now=later) == 0
    tmp_path.chmod(0o700)
    assert prune_expired([tmp_path], now=later) == 1
    assert not expired.exists()


def test_old_writer_refresh_wins_over_expiry_scan(tmp_path, monkeypatch):
    from lcd_engine import notifications

    note = agent(expires_in=5)
    path = store_notice(tmp_path, note, now=NOW)
    later = NOW + timedelta(seconds=6)
    real_read = notifications.read_text_generation
    def refresh_after_read(p, **kwargs):
        old = real_read(p, **kwargs)
        renewed = p.with_suffix(".new")
        renewed.write_text(json.dumps({"schema": 1, "notice": note,
                            "expires_at": (later + timedelta(seconds=5)).isoformat()}))
        renewed.replace(p)
        return old
    monkeypatch.setattr(notifications, "read_text_generation", refresh_after_read)
    assert notifications.prune_expired([tmp_path], now=later) == 0
    assert path.exists()
    monkeypatch.setattr(notifications, "read_text_generation", real_read)
    assert read_notices([tmp_path], now=later)[0][3] == path


def test_expired_records_cannot_hide_active_notices_at_read_limit(tmp_path):
    from lcd_engine.notifications import _notice_filename, MAX_ACTIVE

    for n in range(MAX_ACTIVE + 8):
        doc = agent(episode_id=f"historical-{n}", expires_in=5)
        (tmp_path / _notice_filename(doc)).write_text(json.dumps({
            "schema": 1, "notice": doc, "expires_at": (NOW + timedelta(seconds=5)).isoformat(),
        }))
    live = fleet()
    (tmp_path / _notice_filename(live)).write_text(json.dumps({
        "schema": 1, "notice": live, "expires_at": (NOW + timedelta(seconds=30)).isoformat(),
    }))
    assert [item[2] for item in read_notices([tmp_path], now=NOW + timedelta(seconds=7))] == [live]


def test_periodic_opt_in_cutoff_leaves_historical_records_intact(tmp_path):
    from lcd_engine.notifications import prune_expired

    historic = store_notice(tmp_path, agent(expires_in=5), now=NOW)
    newer = store_notice(tmp_path, fleet(expires_in=15), now=NOW)
    assert prune_expired([tmp_path], now=NOW + timedelta(seconds=20),
                         since=NOW + timedelta(seconds=10)) == 1
    assert historic.exists() and not newer.exists()


def backup(phase="check", state="active", **fields):
    subject = dict(type="service", name="gway-box", phase=phase,
                   elapsed_seconds=1500, done_bytes=None, total_bytes=None)
    subject.update(fields)
    return agent(system="backup", subject=subject, episode_id="a"*32,
                 state=state, severity="error" if state in ("failed", "interrupted") else "important",
                 reason_code="BACKUP_" + phase.upper(), expires_in=30)


def test_backup_transfer_terminal_and_preemption(tmp_path):
    active = backup(done_bytes=18_000_000_000, total_bytes=78_000_000_000)
    assert render(active)[1] == ("CHECK 23%", "18G/78G 00:25")
    assert render(backup("copy"))[1][0] == "COPY ..."
    assert render(backup("admission"))[1][0] == "ADMISSION ..."
    assert render(backup("base"))[1][0] == "BASE IMAGE ..."
    assert render(backup(done_bytes=10, total_bytes=10))[1][0] == "CHECK 99%"
    path = store_notice(tmp_path, active, now=NOW)
    later = NOW + timedelta(seconds=20)
    assert store_notice(tmp_path, backup("offline"), now=later) == path
    assert current_payload([tmp_path], now=NOW+timedelta(seconds=31)).label == "notice-backup"
    terminal = backup("verified", "completed")
    assert store_notice(tmp_path, terminal, now=later) == path
    store_notice(tmp_path, active, now=later+timedelta(seconds=1))
    assert current_payload([tmp_path], now=later).line2 == "VERIFIED 100%"
    store_notice(tmp_path, fleet(expires_in=5), now=later)
    assert current_payload([tmp_path], now=later).label == "notice-critical"
    assert current_payload([tmp_path], now=later+timedelta(seconds=30)) is None


def test_backup_failure_terminal_is_one_compact_frame():
    failed = backup("failed", "failed")
    interrupted = backup("interrupted", "interrupted")
    assert render(failed) == [("BACKUP 001", "FAILED 00:25")]
    assert render(interrupted) == [("BACKUP 001", "INTERRUPT 00:25")]
    maximum = backup("interrupted", "interrupted", elapsed_seconds=2**31-1)
    assert len(render(maximum)) == 1
    assert all(len(line) <= 16 for line in render(maximum)[0])


@pytest.mark.parametrize("item", [
    backup("verified"), backup("copy", "completed"), backup("private"),
    backup(done_bytes=True, total_bytes=1), backup(done_bytes=9, total_bytes=8),
    backup("database", done_bytes=2, total_bytes=2), backup(path="/private"),
    backup(elapsed_seconds=-1), dict(backup(), target_node="other"),
])
def test_invalid_backup(item):
    with pytest.raises(ValueError):
        valid_notice(item)


def test_backup_volatile_cli_and_no_durable_frame(tmp_path, monkeypatch):
    import lcd_control
    import lcd_lockfile_runner as runner
    from lcd_engine import notifications
    from unittest.mock import Mock
    root = tmp_path / "ram"
    monkeypatch.setattr(notifications, "backup_directory", lambda: root)
    monkeypatch.setenv("GWAY_LCD_LOCK_DIR", str(tmp_path / "persistent"))
    assert lcd_control.main(["notice", json.dumps(backup())]) == 0
    payload = current_payload([root])
    owner = runner.Runner.__new__(runner.Runner)
    owner.ensure_lcd = Mock()
    owner.lcd = Mock()
    for name in ("WORK_FILE", "CURRENT_FRAME_FILE", "HISTORY_FILE"):
        monkeypatch.setattr(runner, name, tmp_path / "persistent" / name)
    assert owner.write_frame(payload.line1, payload.line2, payload.label)
    owner.lcd.write_frame.assert_called_once()
    assert not (tmp_path / "persistent").exists()
    warning = Mock()
    choice = Mock(payload=payload)
    assert runner.select_display(choice, warning=warning, voice_active=False,
                                 urgent=False, app=None)[0] is warning


def test_backup_mapping_upgrade(tmp_path):
    from sound_engine.event_store import event_session, resolve_event
    path = str(tmp_path / "events.sqlite3")
    with event_session(path) as db:
        db.execute("UPDATE events SET sound='notice' WHERE source='gway-box' AND event='backup-started'")
        db.execute("DELETE FROM events WHERE source='gway-box' AND event='backup-failed'")
    with event_session(path) as db:
        assert [resolve_event("gway-box", "backup-" + event, db)["sound"]
                for event in ("started", "completed", "failed")] == ["notice", "ok", "warning"]
