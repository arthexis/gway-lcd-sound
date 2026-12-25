"""Priority screen suspension is bounded and requires no hardware."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))
import lcd_system_info_publisher as publisher
from lcd_engine.priority import PriorityLease, paused, NAME
from lcd_engine.notifications import store_notice


def test_lease_renews_only_when_due_and_expires_after_crash(tmp_path):
    now = [100.]
    lease = PriorityLease(tmp_path, clock=lambda: now[0])
    assert not paused(tmp_path, clock=lambda: now[0])
    lease.update(True)
    path = tmp_path / NAME
    before = path.stat().st_ino
    assert paused(tmp_path, clock=lambda: now[0])
    now[0] += 3
    lease.update(True)
    assert path.stat().st_ino == before
    now[0] += 3
    lease.update(True)
    assert path.stat().st_ino != before
    now[0] += 15  # Crash, no further renewal.
    assert not paused(tmp_path, clock=lambda: now[0])
    lease.update(True)
    assert paused(tmp_path, clock=lambda: now[0])
    lease.update(False)
    assert not path.exists()


def test_timer_skips_collectors_for_priority_notice_and_lease(tmp_path, monkeypatch):
    runtime, locks, backups = (tmp_path / n for n in ("runtime", "locks", "backups"))
    monkeypatch.setattr(publisher, "generated_runtime_dir", lambda: runtime)
    monkeypatch.setattr(publisher, "DEFAULT_LOCK_DIR", locks)
    monkeypatch.setattr(publisher, "backup_directory", lambda: backups)
    monkeypatch.setattr(sys, "argv", ["lcd-system-info-publisher"])
    calls = []
    monkeypatch.setattr(publisher, "publish", lambda *a, **k: calls.append(a) or [])
    assert publisher.main() == 0 and len(calls) == 1
    lease = PriorityLease(runtime)
    lease.update(True)
    assert publisher.main() == 0 and len(calls) == 1
    lease.update(False)
    doc = dict(schema="gway-notification/v1", system="backup", origin_node="gway-001",
               target_node="gway-001", subject=dict(type="service", name="gway-box",
                   phase="admission", elapsed_seconds=1, done_bytes=None, total_bytes=None),
               state="active", severity="important", reason_code="BACKUP_ADMISSION",
               episode_id="a"*32, expires_in=30)
    path = store_notice(backups, doc)
    assert publisher.main() == 0 and len(calls) == 1
    path.unlink()
    # An expired episode does not retain the suppression.
    store_notice(backups, doc, now=datetime.now(timezone.utc)-timedelta(seconds=31))
    assert publisher.main() == 0 and len(calls) == 2
