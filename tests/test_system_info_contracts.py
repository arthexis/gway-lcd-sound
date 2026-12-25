from __future__ import annotations
import json

from scripts.gway.lcd_engine.system_info import formatting, publishing, collectors
from scripts.gway.lcd_engine.system_info.model import Snapshot


def sample(**overrides):
    values = dict(hostname="gway-001", role="control", iface="eth0", ip_addr="10.0.0.3",
                  reachable=True, load1=0.32, ram_pct=38, root_pct="42%", root_free="11G",
                  home_pct="36%", home_free="28G", err_count=0, warn_count=0,
                  last_log="none", addrs=["27"], camera_count=0,
                  throttle="thr ok", wifi_line1="WIFI none",
                  wifi_line2="no wlan ifaces", uptime=3600, cpu_temp="54C", rtc_temp="31C",
                  usb_count=2, rfid="rf-none", cpu_freq="1200MHz",
                  deployment_lines=None)
    values.update(overrides)
    return Snapshot(**values)


def test_normal_frames_preserve_order_and_format():
    frames = formatting.build_frames(sample())
    assert [f.key for f in frames] == ["host", "net", "wifi", "health", "disk"]
    assert frames[0].line1 == "HOST gway-001"
    assert frames[1].line1 == "NET eth0 ok"
    assert frames[3].line1 == "SOC54C RTC31C"
    assert frames[3].line2 == "L0.32 FRAM62%"
    assert all(len(f.line1) <= 16 and len(f.line2) <= 16 for f in frames)


def test_health_free_ram_and_width():
    for used, expected in [(30, "L4.08 FRAM70%"), (0, "L4.08 FRAM100%"),
                           (100, "L4.08 FRAM0%")]:
        frame = formatting.build_frames(sample(load1=4.08, ram_pct=used))[3]
        assert frame.line2 == expected
    assert formatting.build_frames(sample(load1=12345.67, ram_pct=0))[3].line2 == "L12346 FRAM100%"
    assert formatting.build_frames(sample(load1=123456789.0, ram_pct=0))[3].line2 == "FRAM100%"


def test_conditional_frames_preserve_existing_order():
    frames = formatting.build_frames(sample(throttle="thr 0x1",
                                            deployment_lines=("DEP A1 S1 U0 ?0", "H1 B0 N1 ?0"), err_count=3, warn_count=4))
    assert [f.key for f in frames] == [
        "host", "net", "wifi", "health", "disk", "power", "deployments", "logs"
    ]


def test_publishing_preserves_lockfile_protocol(tmp_path):
    frames = formatting.build_frames(sample())
    result = publishing.publish(tmp_path, frames=frames)
    assert result == frames
    assert (tmp_path / "lcd-channels.lck").read_text() == "script\n"
    script = (tmp_path / "lcd-rotation.script").read_text()
    assert 'frame "HOST gway-001" "control up 1h0m"' in script
    data = json.loads((tmp_path / "lcd-system-info.json").read_text())
    assert data["frame_count"] == len(frames)


def test_generated_publication_does_not_rewrite_unchanged_frames(tmp_path):
    frames = formatting.build_frames(sample())
    publishing.publish(tmp_path, frames=frames)
    paths = [tmp_path / n for n in ("lcd-rotation.script", "lcd-channels.lck", "lcd-system-info.json")]
    before = [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in paths]
    publishing.publish(tmp_path, frames=frames)
    assert [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in paths] == before
    publishing.publish(tmp_path, frames=formatting.build_frames(sample(cpu_temp="55C")))
    assert paths[0].read_bytes() != before[0][2]
    assert paths[1].stat().st_ino == before[1][0]
    assert paths[2].read_bytes() != before[2][2]


def test_passive_i2c_inventory_does_not_probe_hardware(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No active I2C scan during LCD refresh")
    monkeypatch.setattr(collectors.subprocess, "run", forbidden)
    for name in ("1-0027", "1-0068", "0-0030", "1-00ff", "i2c-1"):
        (tmp_path / name).mkdir()
    assert collectors.i2c_addresses(tmp_path) == ["27", "68"]


def test_fault_summary_reads_only_bounded_aggregate(tmp_path, monkeypatch):
    monkeypatch.setattr(collectors.socket, "gethostname", lambda: "gway-001")
    def forbidden(*args, **kwargs):
        raise AssertionError("No journal or Remote subprocess")
    monkeypatch.setattr(collectors.subprocess, "run", forbidden)
    path = tmp_path / "summary.json"
    assert collectors.fault_summary(path, now=1000) == ("FAULT unknown", "no observation")
    data = {"schema": "gway-remote/fault-summary/v1", "node": "gway-001",
            "observed_at_epoch": 1000, "window_seconds": 900, "fault_count": 3}
    path.write_text(json.dumps(data))
    path.chmod(0o644)
    assert collectors.fault_summary(path, now=1050) == ("FAULT 3 15m", "retained faults")
    assert collectors.fault_summary(path, now=1200) == ("FAULT 3 15m", "last known")
    data["fault_count"] = -1
    path.write_text(json.dumps(data))
    assert collectors.fault_summary(path, now=1050) == ("FAULT unknown", "no observation")
    assert formatting.build_frames(sample(fault_lines=("FAULT 3 15m", "retained faults")))[-1].key == "logs"


def test_runtime_rotation_does_not_duplicate_legacy_generated_frames(tmp_path):
    from datetime import datetime, timezone
    from scripts.gway.lcd_engine import lockfiles
    runtime = tmp_path / "runtime"
    legacy = tmp_path / "legacy"
    custom = tmp_path / "custom"
    runtime.mkdir()
    legacy.mkdir()
    custom.mkdir()
    publishing.publish(runtime, frames=formatting.build_frames(sample()))
    publishing.publish(legacy, frames=formatting.build_frames(sample(hostname="old")))
    (custom / "lcd-rotation.script").write_text('frame "CUSTOM" "kept"\n')
    payloads = lockfiles.load_rotation_script([runtime, legacy, custom],
                now=datetime.now(timezone.utc), skip_generated_dirs=(legacy,))
    assert len(payloads) == 6
    assert payloads[-1].line1 == "CUSTOM"
    assert not any("old" in p.line1 for p in payloads)


def test_dry_run_never_creates_lockfiles(tmp_path):
    frames = formatting.build_frames(sample())
    publishing.publish(tmp_path, frames=frames, dry_run=True)
    assert not list(tmp_path.iterdir())


def test_missing_metrics_remain_unknown():
    frames = formatting.build_frames(sample(ram_pct=None, cpu_temp="?C", rtc_temp="?C", iface="none",
                                            ip_addr="", reachable=False))
    assert frames[1].line2 == "no primary ip"
    assert frames[3].line1 == "SOC?C RTC?C"
    assert frames[3].line2 == "L0.32 FRAM?%"


def test_rtc_temperature_uses_only_valid_ds3231(tmp_path):
    hwmon = tmp_path / "hwmon3"
    hwmon.mkdir()
    (hwmon / "name").write_text("ds3231\n")
    (hwmon / "temp1_input").write_text("31250\n")
    assert collectors.rtc_temp_c(tmp_path) == "31C"
    (hwmon / "temp1_input").write_text("invalid")
    assert collectors.rtc_temp_c(tmp_path) == "?C"
    (hwmon / "temp1_input").write_text("126000")
    assert collectors.rtc_temp_c(tmp_path) == "?C"
    (hwmon / "name").write_text("other")
    (hwmon / "temp1_input").write_text("31250")
    assert collectors.rtc_temp_c(tmp_path) == "?C"


def test_command_runner_timeout_is_nonfatal(monkeypatch):
    import subprocess
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 0.01)
    monkeypatch.setattr(collectors.subprocess, "run", timed_out)
    assert collectors.run(["fake", "cmd"], timeout=0.01) == ""


def _deployment_fixture():
    return {"schema": collectors.REMOTE_STATUS_SCHEMA, "node": "gway-001",
            "observed_at": "2026-01-01T00:00:00+00:00", "components": [
        {"name": "remote", "installation_state": "activated", "runtime_state": "unhealthy"},
        {"name": "bastion", "installation_state": "staged", "runtime_state": "not_applicable"},
        {"name": "reports", "installation_state": "unknown", "runtime_state": "healthy"},
        {"name": "other", "installation_state": "unavailable", "runtime_state": "unknown"},
    ]}


def _write_snapshot(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def test_deployment_summary_distinguishes_evidence_and_runtime(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    monkeypatch.setattr(collectors.socket, "gethostname", lambda: "gway-001")
    def forbidden(*args, **kwargs):
        raise AssertionError("LCD should never invoke Remote status")
    monkeypatch.setattr(collectors.subprocess, "run", forbidden)
    path = tmp_path / "snapshot.json"
    _write_snapshot(path, _deployment_fixture())
    assert collectors.deployment_summary(path, now=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)) == (
        "DEP A1 S1 U1 ?1", "H1 B1 N1 ?1")
    assert collectors.deployment_summary(path, now=datetime(2026, 1, 1, 0, 6, tzinfo=timezone.utc)) == (
        "OLD A1 S1 U1 ?1", "H1 B1 N1 ?1")


def test_deployment_summary_absent_invalid_or_symlink(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    monkeypatch.setattr(collectors.socket, "gethostname", lambda: "gway-001")
    def forbidden(*args, **kwargs):
        raise AssertionError("missing cache must not invoke Remote")
    monkeypatch.setattr(collectors.subprocess, "run", forbidden)
    path = tmp_path / "snapshot.json"
    now = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)
    unknown = ("DEP unavailable", "status unknown")
    assert collectors.deployment_summary(path, now=now) == unknown
    for key, value in (("schema", "wrong"), ("node", "other"), ("observed_at", "bad"),
                       ("observed_at", "2026-01-01T10:00:00+00:00")):
        data = _deployment_fixture()
        data[key] = value
        _write_snapshot(path, data)
        assert collectors.deployment_summary(path, now=now) == unknown
    data = _deployment_fixture()
    data["components"][0]["runtime_state"] = "invented"
    _write_snapshot(path, data)
    assert collectors.deployment_summary(path, now=now) == unknown
    path.unlink()
    other = tmp_path / "other.json"
    _write_snapshot(other, _deployment_fixture())
    path.symlink_to(other)
    assert collectors.deployment_summary(path, now=now) == unknown


def test_wifi_summary_shows_connected_ssid_below_ap_status(monkeypatch):
    monkeypatch.setattr(collectors, "wlan_interfaces", lambda: ["wlan0", "wlan1"])

    def run(argv, timeout):
        if argv == ["iw", "dev", "wlan0", "info"]:
            return "type AP\n"
        if argv == ["iw", "dev", "wlan0", "station", "dump"]:
            return "Station aa:bb:cc:dd:ee:ff\n"
        if argv == ["iw", "dev", "wlan1", "info"]:
            return "type managed\n"
        if argv == ["iw", "dev", "wlan1", "link"]:
            return "SSID: IZZI-158E\nsignal: -47 dBm\n"
        raise AssertionError(argv)

    monkeypatch.setattr(collectors, "run", run)

    assert collectors.wifi_summary() == ("WIFI wlan0 AP1", "IZZI-158E")


def test_wifi_summary_shows_ap_ssid_when_no_client_connection(monkeypatch):
    monkeypatch.setattr(collectors, "wlan_interfaces", lambda: ["wlan0"])
    monkeypatch.setattr(collectors, "run", lambda argv, timeout: {
        ("iw", "dev", "wlan0", "info"): "type AP\nssid arthexis-1\n",
        ("iw", "dev", "wlan0", "station", "dump"): "",
    }[tuple(argv)])
    assert collectors.wifi_summary() == ("WIFI wlan0 AP0", "arthexis-1")


def test_wifi_summary_handles_missing_ap_ssid(monkeypatch):
    monkeypatch.setattr(collectors, "wlan_interfaces", lambda: ["wlan0"])
    monkeypatch.setattr(collectors, "run", lambda argv, timeout: "type AP\n" if argv[-1] == "info" else "")
    assert collectors.wifi_summary() == ("WIFI wlan0 AP0", "SSID unavailable")


def test_standby_named_frames_and_prerequisites(tmp_path):
    from scripts.gway.lcd_engine.system_info import standby
    from scripts.gway.lcd_engine.lockfiles import load_rotation_script
    from datetime import datetime, timezone
    config = tmp_path / "screens.toml"
    config.write_text("""
[standby]
hold = 12
[standby.screens.identity]
hi = "[device.hostname]"
lo = "RAM [device.memory:percent|?]%"
priority = 200
[standby.screens.net]
hi = "IP [network.ip]"
requires = ["network"]
priority = 100
hold = 4
""")
    frames = standby.compile_frames(standby.load(config), sample())
    assert [(f.key, f.hold_seconds) for f in frames] == [("net", 4), ("identity", 12)]
    assert frames[1].line2 == "RAM 38%"
    offline = standby.compile_frames(standby.load(config), sample(ip_addr="", ram_pct=None))
    assert [f.key for f in offline] == ["identity"]
    assert offline[0].line2 == "RAM ?%"
    publishing.publish(tmp_path, frames=frames)
    loaded = load_rotation_script([tmp_path], now=datetime.now(timezone.utc))
    assert [p.hold_seconds for p in loaded] == [4, 12]
    assert loaded[1].line1 == "gway-001"


def test_standby_rejects_invalid_config_and_falls_back():
    import pytest
    from scripts.gway.lcd_engine.system_info import standby
    for entry in ({"hold": float("nan")}, {"requires": ["unknown"]},
                  {"hi": "[shell.run]"}, {"hi": "x", "priority": True}):
        with pytest.raises(ValueError):
            standby.compile_frames({"screens": {"bad": entry}}, sample())
    config = {"screens": {"net": {"hi": "online", "requires": ["network"]}}}
    assert standby.compile_frames(config, sample(ip_addr="")) == formatting.build_frames(sample(ip_addr=""))
