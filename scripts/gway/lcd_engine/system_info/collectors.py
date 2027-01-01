from __future__ import annotations
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
DEFAULT_LOCK_DIR = Path.home() / ".local" / "state" / "lcd-lockfiles"
DEFAULT_TODO_FILE = Path("/home/arthe/TODO.txt")
DEFAULT_WORKGROUP_FILE = Path("/home/arthe/workgroup.txt")
DEFAULT_PRX_ASSIGNMENTS = Path.home() / ".local" / "state" / "prx" / "assignments.json"
ROTATION_SCRIPT_NAME = "lcd-rotation.script"
CHANNELS_NAME = "lcd-channels.lck"
STATUS_NAME = "lcd-system-info.json"


def run(command: list[str], *, timeout: float = 2.0) -> str:
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def clean(text: object, *, limit: int = 64) -> str:
    value = "" if text is None else str(text)
    value = value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    value = re.sub(r"[\x00-\x1F\x7F]", " ", value)
    value = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def compact(text: object, *, limit: int = 16) -> str:
    return clean(text, limit=limit)


def quote_frame_line(text: str) -> str:
    return clean(text).replace('"', "'")


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "?m"
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d{hours}h"
    if hours:
        return f"{hours}h{minutes}m"
    return f"{minutes}m"


def uptime_seconds() -> int | None:
    try:
        return int(float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0]))
    except Exception:
        return None


def read_first(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except Exception:
        return ""


def systemctl_active(unit: str, *, user: bool = False) -> bool:
    command = ["systemctl"]
    if user:
        command.append("--user")
    command.extend(["is-active", unit])
    return run(command, timeout=1.5).strip() == "active"


REMOTE_STATUS_SCHEMA = "gway-remote/local-status-snapshot/v1"
REMOTE_STATUS_MAX_BYTES = 32768
REMOTE_STATUS_STALE_SECONDS = 300


def _remote_snapshot(path, filename, schema, now):
    if path is None:
        path = Path("/run/user") / str(os.getuid()) / filename
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > REMOTE_STATUS_MAX_BYTES):
            raise ValueError("invalid snapshot file")
        raw = source.read(REMOTE_STATUS_MAX_BYTES + 1)
    if len(raw) > REMOTE_STATUS_MAX_BYTES:
        raise ValueError("snapshot too large")
    report = json.loads(raw)
    if (report.get("schema") != schema
            or report.get("node") != socket.gethostname().split(".")[0]):
        raise ValueError("unexpected snapshot schema or node")
    observed = datetime.fromisoformat(report["observed_at"].replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise ValueError("naive observation")
    age = ((now or datetime.now(timezone.utc)) - observed).total_seconds()
    if age < -5:
        raise ValueError("future observation")
    return report, age


def remote_capacity(path: Path | None = None, *, now: datetime | None = None) -> tuple[int, int] | None:
    """Read once when the normal rotation selects Remote. Never probe the node."""
    try:
        data, age = _remote_snapshot(path, "gway-remote-capacity.json",
                                     "gway-remote/execution-capacity/v1", now)
        if type(data["ttl_seconds"]) is not int or data["ttl_seconds"] != 60:
            raise ValueError("unexpected lifetime")
        if age >= 60:
            return None
        profiles = data["profiles"]
        if not isinstance(profiles, dict) or set(profiles) != {"default", "standard", "extended"}:
            raise ValueError("unresolved profile")
        default, standard, extended = (profiles[k] for k in ("default", "standard", "extended"))
        used, capacity = data["used"], data["capacity"]
        cleanup, unknown, reserved = data["cleanup_slots"], data["unknown_slots"], data["reserved"]
        if (any(type(n) is not int or not 0 <= n <= 8 for n in
                (default, standard, extended, used, capacity, cleanup, unknown, reserved))
                or not 1 <= capacity <= 8 or reserved > default + standard + extended
                or used != default + 2 * standard + 3 * extended + cleanup + unknown):
            raise ValueError("inconsistent capacity")
        # Queued, cleanup and unknown slots are already charged in used.
        return used, capacity
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        return None


def deployment_summary(path: Path | None = None, *, now: datetime | None = None) -> tuple[str, str]:
    """Read only the owner's last deep observation; never trigger a probe."""
    try:
        report, age = _remote_snapshot(path, "gway-remote-local-status.json", REMOTE_STATUS_SCHEMA, now)
        components = report["components"]
        if not isinstance(components, list) or not 1 <= len(components) <= 9:
            raise ValueError("invalid components")
        installation = {key: 0 for key in ("activated", "staged", "unavailable", "unknown")}
        runtime = {key: 0 for key in ("healthy", "unhealthy", "not_applicable", "unknown")}
        names = set()
        for component in components:
            name = component["name"]
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or name in names:
                raise ValueError("invalid component name")
            names.add(name)
            installation[component["installation_state"]] += 1
            runtime[component["runtime_state"]] += 1
        prefix = "OLD" if age > REMOTE_STATUS_STALE_SECONDS else "DEP"
        return (f"{prefix} A{installation['activated']} S{installation['staged']} U{installation['unavailable']} ?{installation['unknown']}",
                f"H{runtime['healthy']} B{runtime['unhealthy']} N{runtime['not_applicable']} ?{runtime['unknown']}")
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "DEP unavailable", "status unknown"


def primary_route() -> tuple[str, str, bool]:
    output = run(["ip", "route", "get", "1.1.1.1"], timeout=1.5)
    iface_match = re.search(r"\bdev\s+(\S+)", output)
    src_match = re.search(r"\bsrc\s+(\S+)", output)
    iface = iface_match.group(1) if iface_match else "none"
    src = src_match.group(1) if src_match else ""
    reachable = False
    if src:
        try:
            with socket.create_connection(("1.1.1.1", 53), timeout=0.7):
                reachable = True
        except OSError:
            reachable = False
    return iface, src, reachable


def wlan_interfaces() -> list[str]:
    interfaces: list[str] = []
    for path in sorted(Path("/sys/class/net").glob("wlan*")):
        interfaces.append(path.name)
    return interfaces


def wifi_summary() -> tuple[str, str]:
    interfaces = wlan_interfaces()
    if not interfaces:
        return "WIFI none", "no wlan ifaces"

    ap_parts: list[tuple[str, str]] = []
    link_parts: list[tuple[str, str, str]] = []
    for iface in interfaces:
        info = run(["iw", "dev", iface, "info"], timeout=1.0)
        if "type AP" in info:
            stations = run(["iw", "dev", iface, "station", "dump"], timeout=1.0)
            clients = len(re.findall(r"^Station\s+", stations, flags=re.MULTILINE))
            ssid_match = re.search(r"^\s*ssid\s+(.+)$", info, flags=re.MULTILINE)
            ap_parts.append((f"{iface} AP{clients}", ssid_match.group(1) if ssid_match else "SSID unavailable"))
            continue
        link = run(["iw", "dev", iface, "link"], timeout=1.0)
        ssid_match = re.search(r"^\s*SSID:\s+(.+)$", link, flags=re.MULTILINE)
        signal_match = re.search(r"^\s*signal:\s+(-?\d+)", link, flags=re.MULTILINE)
        if ssid_match:
            signal = signal_match.group(1) if signal_match else "?"
            link_parts.append((iface, signal, ssid_match.group(1)))

    if ap_parts and link_parts:
        return compact(f"WIFI {ap_parts[0][0]}"), compact(link_parts[0][2])
    if ap_parts:
        return compact(f"WIFI {ap_parts[0][0]}"), compact(ap_parts[0][1])
    if link_parts:
        iface, signal, ssid = link_parts[0]
        return compact(f"WIFI {iface} {signal}"), compact(ssid)
    return compact(f"WIFI {interfaces[0]}"), "not connected"


def cpu_temp_c() -> str:
    for path in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        try:
            value = int(path.read_text(encoding="utf-8").strip())
        except Exception:
            continue
        if value > 1000:
            value = round(value / 1000)
        return f"{value}C"
    return "?C"


def rtc_temp_c(root: Path = Path("/sys/bus/i2c/devices/1-0068/hwmon")) -> str:
    """Read the optional DS3231 package temperature without probing the bus."""
    for path in sorted(root.glob("hwmon*/temp1_input"))[:8]:
        try:
            if (path.parent / "name").read_text(encoding="ascii").strip() != "ds3231":
                continue
            value = int(path.read_text(encoding="ascii").strip())
        except (OSError, ValueError, UnicodeError):
            continue
        if -55000 <= value <= 125000:
            return f"{round(value / 1000)}C"
    return "?C"


def memory_percent() -> int | None:
    data: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, raw = line.partition(":")
            match = re.search(r"\d+", raw)
            if match:
                data[key] = int(match.group(0))
    except OSError:
        return None
    total = data.get("MemTotal")
    available = data.get("MemAvailable")
    if not total or available is None:
        return None
    return int(round((1 - available / total) * 100))


def disk_line(path: Path) -> tuple[str, str]:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return f"{path} ?", "disk unknown"
    used_pct = int(round((1 - usage.free / usage.total) * 100)) if usage.total else 0
    free_gib = usage.free / (1024**3)
    label = str(path)
    return compact(f"DISK {label} {used_pct}%"), compact(f"free {free_gib:.1f}G")


def disk_usage_label(path: Path) -> tuple[str, str]:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return "?", "?G"
    used_pct = int(round((1 - usage.free / usage.total) * 100)) if usage.total else 0
    free_gib = usage.free / (1024**3)
    return f"{used_pct}%", f"{free_gib:.0f}G"


def cpu_freq_label() -> str:
    paths = [
        Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"),
        Path("/sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq"),
    ]
    for path in paths:
        try:
            khz = int(path.read_text(encoding="utf-8").strip())
        except Exception:
            continue
        if khz >= 1_000_000:
            return f"{khz / 1_000_000:.1f}GHz"
        return f"{khz // 1000}MHz"
    return "?GHz"


def throttle_label() -> str:
    output = run(["vcgencmd", "get_throttled"], timeout=1.0)
    match = re.search(r"0x[0-9a-fA-F]+", output)
    if match:
        value = match.group(0)
        return "thr ok" if value == "0x0" else f"thr {value}"
    return "thr n/a"


def failed_systemd_count() -> int:
    output = run(["systemctl", "--failed", "--no-legend", "--no-pager"], timeout=2.0)
    if not output:
        return 0
    return sum(1 for line in output.splitlines() if line.strip())


def process_count() -> int:
    try:
        return sum(1 for path in Path("/proc").iterdir() if path.name.isdigit())
    except OSError:
        return 0


def usb_count() -> int:
    count = 0
    for path in Path("/sys/bus/usb/devices").glob("*"):
        try:
            vendor = (path / "idVendor").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if vendor and vendor != "1d6b":
            count += 1
    return count


def i2c_addresses(root: Path = Path("/sys/bus/i2c/devices")) -> list[str]:
    """Only kernel-enumerated devices on bus 1; never scan the live bus."""
    addresses = set()
    for path in root.glob("1-*"):
        match = re.fullmatch(r"1-([0-9a-fA-F]{4})", path.name)
        if match:
            address = int(match.group(1), 16)
            if 0x03 <= address <= 0x77:
                addresses.add(f"{address:02x}")
    return sorted(addresses)


def rfid_state() -> str:
    candidates: list[Path] = [Path.home() / ".local" / "state" / "rfid-mode" / "rfid-scan.json"]
    env_scan_file = os.environ.get("RFID_MODE_SCAN_FILE")
    if env_scan_file:
        candidates.insert(0, Path(env_scan_file))
    now = time.time()
    for path in candidates:
        try:
            age = now - path.stat().st_mtime
        except OSError:
            continue
        return "rf-ok" if age < 900 else "rf-old"
    return "rf-none"


def read_fault_summary(path: Path = Path("/run/gway-fault-retention/summary.json"), *, now=None) -> dict | None:
    """Validate the existing public projection without opening the private store."""
    try:
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o022:
            raise ValueError("unsafe summary directory")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != parent.st_uid
                    or info.st_mode & 0o022 or info.st_size > 1024):
                raise ValueError("unsafe fault summary")
            raw = stream.read(1025)
        if len(raw) > 1024:
            raise ValueError("summary exceeds bound")
        data = json.loads(raw)
        if (data.get("schema") != "gway-remote/fault-summary/v1"
                or data.get("node") != socket.gethostname().split(".")[0]
                or data.get("window_seconds") != 900
                or type(data.get("fault_count")) is not int
                or not 0 <= data["fault_count"] <= 20000
                or type(data.get("observed_at_epoch")) is not int):
            raise ValueError("invalid fault summary")
        age = (time.time() if now is None else now) - data["observed_at_epoch"]
        if age < -5:
            raise ValueError("future fault observation")
        return data
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None


def fault_summary(path: Path = Path("/run/gway-fault-retention/summary.json"), *, now=None) -> tuple[str, str]:
    """Consume only the recorder's public aggregate, not its private DB/journal."""
    now = time.time() if now is None else now
    data = read_fault_summary(path, now=now)
    if data is None:
        return "FAULT unknown", "no observation"
    return (compact(f"FAULT {data['fault_count']} 15m"),
            "last known" if now - data["observed_at_epoch"] > 180 else "retained faults")


def pending_todos(path: Path = DEFAULT_TODO_FILE) -> int:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    match = re.search(r"^## Pending\s*(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        return 0
    return len(re.findall(r"^###\s+", match.group(1), re.MULTILINE))


def workgroup_active(path: Path = DEFAULT_WORKGROUP_FILE) -> int:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    return sum(1 for line in lines if line.strip() and not line.lstrip().startswith("#"))


def assignment_count(path: Path = DEFAULT_PRX_ASSIGNMENTS) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    assignments = data.get("assignments") if isinstance(data, dict) else None
    if not isinstance(assignments, list):
        return 0
    return sum(1 for item in assignments if isinstance(item, dict) and item.get("status") in {"assigned", "active"})



from .model import Snapshot


def collect_snapshot() -> Snapshot:
    hostname = socket.gethostname().split(".")[0]
    role = "node"
    iface, ip_addr, reachable = primary_route()
    root_pct, root_free = disk_usage_label(Path("/"))
    home_pct, home_free = disk_usage_label(Path.home())
    fault_lines = fault_summary()
    wifi_line1, wifi_line2 = wifi_summary()
    return Snapshot(
        hostname=hostname, role=role, iface=iface, ip_addr=ip_addr,
        reachable=reachable, load1=os.getloadavg()[0], ram_pct=memory_percent(),
        root_pct=root_pct, root_free=root_free, home_pct=home_pct, home_free=home_free,
        err_count=None, warn_count=None, last_log=None,
        fault_lines=fault_lines,
        addrs=i2c_addresses(), camera_count=len(list(Path("/dev").glob("video*"))),
        throttle=throttle_label(),
        wifi_line1=wifi_line1, wifi_line2=wifi_line2,
        uptime=uptime_seconds(), cpu_temp=cpu_temp_c(), rtc_temp=rtc_temp_c(), usb_count=usb_count(),
        rfid=rfid_state(), cpu_freq=cpu_freq_label(),
        deployment_lines=deployment_summary(),
    )
