from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class Frame:
    key: str
    line1: str
    line2: str
    hold_seconds: float | None = None

@dataclass(frozen=True)
class Snapshot:
    hostname: str
    role: str
    iface: str
    ip_addr: str
    reachable: bool
    load1: float
    ram_pct: int | None
    root_pct: str
    root_free: str
    home_pct: str
    home_free: str
    err_count: int | None
    warn_count: int | None
    last_log: str | None
    addrs: list[str]
    camera_count: int
    throttle: str
    wifi_line1: str
    wifi_line2: str
    uptime: int | None
    cpu_temp: str
    rtc_temp: str
    usb_count: int
    rfid: str
    cpu_freq: str
    deployment_lines: tuple[str, str] | None

    fault_lines: tuple[str, str] | None = None
