"""Remote is read on normal selection, independently of the AgentOps console."""
from datetime import datetime, timedelta, timezone
import json
import socket
from types import SimpleNamespace

import pytest

from lcd_engine.system_info.collectors import remote_capacity

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
UNKNOWN = ("REMOTE unknown", "No current data")


def snapshot(path, **changes):
    data = dict(schema="gway-remote/execution-capacity/v1", node=socket.gethostname().split(".")[0],
                observed_at=NOW.isoformat(), ttl_seconds=60, used=0, capacity=8,
                profiles=dict(default=0, standard=0, extended=0),
                reserved=0, cleanup_slots=0, unknown_slots=0)
    data.update(changes)
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("counts,used,reserved,cleanup,unknown,expected", [
    ((0, 0, 0), 0, 0, 0, 0, ("REMOTE 0/8", "0DEF 0STD 0EXT")),
    ((1, 1, 1), 6, 0, 0, 0, ("REMOTE 6/8", "1DEF 1STD 1EXT")),
    ((8, 0, 0), 8, 8, 0, 0, ("REMOTE 8/8R8", "8DEF 0STD 0EXT")),
    ((0, 1, 1), 8, 1, 2, 1, ("REMOTE 8/8R1C2?1", "0DEF 1STD 1EXT")),
])
def test_frames(tmp_path, counts, used, reserved, cleanup, unknown, expected):
    path = snapshot(tmp_path / "view", profiles=dict(zip(("default", "standard", "extended"), counts)),
                    used=used, reserved=reserved, cleanup_slots=cleanup, unknown_slots=unknown)
    assert remote_capacity(path, now=NOW) == expected
    assert all(len(line) <= 16 for line in expected)


@pytest.mark.parametrize("changes", [
    dict(used=1), dict(used=False), dict(reserved=1), dict(capacity=99), dict(unknown_slots=-1),
    dict(ttl_seconds=3600), dict(node="other-node"), dict(schema="agentops"),
    dict(profiles={"auto": 1}), dict(observed_at=(NOW + timedelta(minutes=1)).isoformat()),
])
def test_invalid_is_unknown(tmp_path, changes):
    assert remote_capacity(snapshot(tmp_path / "view", **changes), now=NOW) == UNKNOWN


def test_expiry_missing_and_unsafe(tmp_path):
    path = tmp_path / "view"
    assert remote_capacity(path, now=NOW) == UNKNOWN
    snapshot(path, capacity=4)
    assert remote_capacity(path, now=NOW + timedelta(seconds=59))[0] == "REMOTE 0/4"
    assert remote_capacity(path, now=NOW + timedelta(seconds=60)) == ("REMOTE stale", "Status unknown")
    path.chmod(0o644)
    assert remote_capacity(path, now=NOW) == UNKNOWN


@pytest.mark.parametrize("script", [True, False])
def test_lazy_normal_rotation(lcd_module, tmp_path, monkeypatch, script):
    m = lcd_module
    runner = m.Runner(SimpleNamespace(lock_dir=[tmp_path]))
    monkeypatch.setattr(runner.agent_console, "available", lambda: False)
    monkeypatch.setattr(m, "load_rotation_script", lambda *a, **k: [m.Payload("A", "B", "host")] if script else [])
    calls = []
    monkeypatch.setattr(m, "remote_capacity", lambda **kw: calls.append(kw) or UNKNOWN)
    runner.load_channels(NOW)
    runner.configure_order()
    assert not calls
    if script:
        runner.order_index = runner.order.index("script")
        assert runner.current_payload(NOW).label == "host"
    else:
        runner.order_index = runner.order.index("remote")
    assert runner.current_payload(NOW).label == "remote"
    assert calls == [dict(now=NOW)]
