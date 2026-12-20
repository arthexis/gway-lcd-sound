import ipaddress
import json
from pathlib import Path
from unittest.mock import Mock

import gway_eth0_node_lcd_monitor as monitor


def configure_discovery_mocks(monkeypatch, gateway=(), neighbors=()):
    monkeypatch.setattr(monitor, "interface_network", lambda iface: ipaddress.ip_interface("192.168.1.10/24"))
    monkeypatch.setattr(monitor, "default_gateways", lambda iface: gateway)
    monkeypatch.setattr(monitor, "parse_neighbors", lambda iface: list(neighbors))
    ping = Mock(return_value=(False, None, ""))
    monkeypatch.setattr(monitor, "ping_host", ping)
    return ping


def test_routed_lan_never_sweeps(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch, ("192.168.1.1",))
    state = monitor.DiscoveryState()
    for _ in range(20):
        assert monitor.choose_device("eth0", tmp_path / "state", discovery=state) is None
    assert ping.call_count == 20
    assert all(call.args[0] == "192.168.1.1" for call in ping.call_args_list)


def test_unknown_route_never_sweeps(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch, None)
    assert monitor.choose_device("eth0", tmp_path / "state") is None
    ping.assert_not_called()


def test_isolated_scan_is_bounded_and_progresses(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch)
    state = monitor.DiscoveryState()
    for _ in range(2):
        assert monitor.choose_device("eth0", tmp_path / "state", discovery=state) is None
    assert ping.call_count == 16
    assert len({call.args[0] for call in ping.call_args_list}) == 16
    assert state.cursor == 16


def test_direct_peer_detected_even_without_arp(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch)
    ping.side_effect = lambda ip, *args, **kw: (ip == "192.168.1.2", 64, "")
    result = monitor.choose_device("eth0", tmp_path / "state")
    assert result["ip"] == "192.168.1.2"
    assert ping.call_count <= monitor.SCAN_BATCH


def test_neighbor_budget_and_no_scan(monkeypatch, tmp_path):
    neighbors = [{"ip": f"192.168.1.{i}", "mac": "", "state": "STALE"} for i in range(20, 40)]
    ping = configure_discovery_mocks(monkeypatch, (), neighbors)
    assert monitor.choose_device("eth0", tmp_path / "state", allow_scan=False) is None
    assert ping.call_count == monitor.NEIGHBOR_BUDGET


def test_cache_refreshes_lcd_and_invalidates_on_link_down(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch, (), [{"ip": "192.168.1.2", "mac": "B8:27:EB:00:00:01", "state": "REACHABLE"}])
    ping.return_value = (True, 64, "")
    monkeypatch.setattr(monitor, "carrier_is_up", lambda iface: True)
    monkeypatch.setattr(monitor, "tcp_banner", lambda *args: "OpenSSH")
    monkeypatch.setattr(monitor, "tcp_open", lambda *args: False)
    identify = Mock(return_value={"detected": True, "role": "GATEWAY"})
    monkeypatch.setattr(monitor, "fetch_node_info", identify)
    state = monitor.DiscoveryState()
    lock, record = tmp_path / "lock", tmp_path / "state"
    for _ in range(2):
        result = monitor.collect("eth0", lock, record, 15, True, state)
        assert result["line2"] == "RPIOS GWAY"
        assert lock.exists()
    identify.assert_called_once()
    monkeypatch.setattr(monitor, "carrier_is_up", lambda iface: False)
    assert monitor.collect("eth0", lock, record, 15, True, state)["status"] == "eth0_down"
    assert not lock.exists()
    assert state.identity_key is None


def test_scan_backoff_and_context_reset(monkeypatch, tmp_path):
    ping = configure_discovery_mocks(monkeypatch)
    state = monitor.DiscoveryState()
    for _ in range(32):
        monitor.choose_device("eth0", tmp_path / "state", discovery=state)
    calls = ping.call_count
    assert calls == 253
    monitor.choose_device("eth0", tmp_path / "state", discovery=state)
    assert ping.call_count == calls
    assert state.next_scan > 0
    monkeypatch.setattr(monitor, "interface_network", lambda iface: ipaddress.ip_interface("192.168.2.10/24"))
    monitor.choose_device("eth0", tmp_path / "state", discovery=state)
    assert ping.call_count == calls + 8
