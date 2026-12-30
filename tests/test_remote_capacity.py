"""Remote is read on normal selection, independently of the AgentOps console."""
from datetime import datetime, timedelta, timezone
import json
import socket
from types import SimpleNamespace

import pytest

from lcd_engine.system_info.collectors import remote_capacity

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
UNKNOWN = None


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
    ((0, 0, 0), 0, 0, 0, 0, (0, 8)),
    ((1, 1, 1), 6, 0, 0, 0, (6, 8)),
    ((8, 0, 0), 8, 8, 0, 0, (8, 8)),
    ((0, 1, 1), 8, 1, 2, 1, (8, 8)),
])
def test_frames(tmp_path, counts, used, reserved, cleanup, unknown, expected):
    path = snapshot(tmp_path / "view", profiles=dict(zip(("default", "standard", "extended"), counts)),
                    used=used, reserved=reserved, cleanup_slots=cleanup, unknown_slots=unknown)
    assert remote_capacity(path, now=NOW) == expected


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
    assert remote_capacity(path, now=NOW + timedelta(seconds=59)) == (0, 4)
    assert remote_capacity(path, now=NOW + timedelta(seconds=60)) == UNKNOWN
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

@pytest.mark.parametrize("script", [True, False])
def test_combined_page_only_once_with_agentops(lcd_module, tmp_path, monkeypatch, script):
    m = lcd_module
    runner = m.Runner(SimpleNamespace(lock_dir=[tmp_path]))
    monkeypatch.setattr(runner.agent_console, "available", lambda: True)
    calls = []
    monkeypatch.setattr(m, "load_rotation_script", lambda *a, **k: [m.Payload("A", "B", "host")] if script else [])
    monkeypatch.setattr(m, "remote_capacity", lambda **kw: calls.append(kw) or (0,8))
    monkeypatch.setattr(runner.agent_console, "combined_payload",
                        lambda slots, now: m.Payload("REM 0/8 AOP 0/8", "5HNA W75% WLE2%", "remote"))
    runner.load_channels(NOW)
    runner.configure_order()
    assert "agentops" not in runner.order and not calls
    if script:
        assert [p.label for p in runner.channels["script"].payloads] == ["host", "remote"]
        runner.order_index = runner.order.index("script")
        assert runner.current_payload(NOW).label == "host"
    else:
        assert runner.order.count("remote") == 1
        runner.order_index = runner.order.index("remote")
    payload = runner.current_payload(NOW)
    assert (payload.line1, payload.line2) == ("REM 0/8 AOP 0/8", "5HNA W75% WLE2%")
    assert calls == [dict(now=NOW)]
