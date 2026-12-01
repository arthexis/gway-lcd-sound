#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_IFACE = "eth0"
DEFAULT_LOCK_FILE = Path.home() / ".local" / "state" / "lcd-lockfiles" / "lcd-low-3"
DEFAULT_STATE_FILE = Path("/home/arthe/.local/state/gway-eth0-node-lcd/state.json")
DEFAULT_INTERVAL = 15
LCD_WIDTH = 16
NEIGHBOR_BUDGET = 4
SCAN_BATCH = 8
SCAN_WORKERS = 4
IDENTITY_TTL = 120
BAD_NEIGHBOR_STATES = {"FAILED", "INCOMPLETE", "NOARP"}
RASPBERRY_PI_OUIS = {
    "2C:CF:67",
    "B8:27:EB",
    "DC:A6:32",
    "D8:3A:DD",
    "E4:5F:01",
}
ROLE_WORDS = {
    "TERMINAL": "TERM",
    "GATEWAY": "GWAY",
    "CONTROL": "CTRL",
    "WATCHTOWER": "WATCH",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def run_command(args: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def carrier_is_up(iface: str) -> bool:
    carrier_path = Path(f"/sys/class/net/{iface}/carrier")
    return read_text(carrier_path) == "1"


def parse_neighbors(iface: str) -> list[dict[str, str]]:
    result = run_command(["ip", "-4", "neigh", "show", "dev", iface], timeout=3)
    neighbors: list[dict[str, str]] = []
    for raw_line in result.stdout.splitlines():
        parts = raw_line.split()
        if not parts:
            continue
        ip = parts[0]
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            continue
        state = parts[-1].upper() if parts else ""
        if state in BAD_NEIGHBOR_STATES:
            continue
        mac = ""
        if "lladdr" in parts:
            idx = parts.index("lladdr")
            if idx + 1 < len(parts):
                mac = parts[idx + 1].upper()
        neighbors.append({"ip": ip, "mac": mac, "state": state})
    return neighbors


def interface_network(iface: str) -> ipaddress.IPv4Interface | None:
    result = run_command(["ip", "-j", "-4", "addr", "show", "dev", iface], timeout=3)
    try:
        payload = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return None
    for item in payload:
        for addr in item.get("addr_info", []):
            if addr.get("family") == "inet" and addr.get("local") and addr.get("prefixlen"):
                try:
                    return ipaddress.ip_interface(f"{addr['local']}/{addr['prefixlen']}")
                except ValueError:
                    continue
    return None


def ping_host(ip: str, timeout: int = 1, iface: str = DEFAULT_IFACE) -> tuple[bool, int | None, str]:
    try:
        result = run_command(["ping", "-I", iface, "-c", "1", "-W", str(timeout), ip], timeout=timeout + 1.5)
    except subprocess.TimeoutExpired:
        return False, None, ""
    output = f"{result.stdout}\n{result.stderr}"
    ttl_match = re.search(r"\bttl=(\d+)\b", output, flags=re.IGNORECASE)
    ttl = int(ttl_match.group(1)) if ttl_match else None
    return result.returncode == 0, ttl, output.strip()


@dataclass
class DiscoveryState:
    context: tuple[str, str, tuple[str, ...] | None] | None = None
    cursor: int = 0
    next_scan: float = 0
    backoff: int = 60
    identity: dict[str, Any] = field(default_factory=dict)
    identity_key: tuple[str, str] | None = None
    identity_until: float = 0

    def reset(self, context=None):
        self.context = context
        self.cursor = 0
        self.next_scan = 0
        self.backoff = 60
        self.identity.clear()
        self.identity_key = None
        self.identity_until = 0


def default_gateways(iface: str) -> tuple[str, ...] | None:
    """None means route state is unknown; never scan in that case."""
    try:
        result = run_command(["ip", "-j", "-4", "route", "show", "default", "dev", iface], timeout=3)
        if result.returncode:
            return None
        routes = json.loads(result.stdout)
        if not isinstance(routes, list):
            return None
        # Even an on-link default route with no gateway denotes an uplink.
        return tuple(sorted(str(route.get("gateway") or "") for route in routes))
    except (ValueError, TypeError, AttributeError, OSError, subprocess.TimeoutExpired):
        return None


def scan_batch(iface: str, iface_net: ipaddress.IPv4Interface, state: DiscoveryState) -> list[tuple[str, int | None, str]]:
    now = time.monotonic()
    if now < state.next_scan:
        return []
    network = (ipaddress.ip_network(f"{iface_net.ip}/24", strict=False)
               if iface_net.network.prefixlen < 24 else iface_net.network)
    hosts = [str(ip) for ip in network.hosts() if ip != iface_net.ip]
    # Common directly attached peers first, then cover every remaining address.
    if len(hosts) > 4:
        hosts = hosts[:3] + hosts[-1:] + hosts[3:-1]
    batch = hosts[state.cursor:state.cursor + SCAN_BATCH]
    state.cursor += len(batch)
    found = []
    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        futures = {pool.submit(ping_host, ip, 1, iface): ip for ip in batch}
        for future in as_completed(futures):
            try:
                ok, ttl, output = future.result()
            except (OSError, subprocess.TimeoutExpired):
                continue
            if ok:
                found.append((futures[future], ttl, output))
    if found:
        state.cursor = 0
        state.backoff = 60
        state.next_scan = now + 60
    elif state.cursor >= len(hosts):
        state.cursor = 0
        state.next_scan = now + state.backoff
        state.backoff = min(state.backoff * 2, 600)
    return sorted(found, key=lambda item: ipaddress.ip_address(item[0]))


def load_previous_ip(state_file: Path) -> str:
    try:
        payload = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    ip = str(payload.get("ip") or "")
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return ""
    return ip


def choose_device(iface: str, state_file: Path, allow_scan: bool = True,
                  discovery: DiscoveryState | None = None) -> dict[str, Any] | None:
    state = discovery if discovery is not None else DiscoveryState()
    iface_net = interface_network(iface)
    gateways = default_gateways(iface)
    context = (iface, str(iface_net), gateways)
    if state.context != context:
        state.reset(context)
    if iface_net is None:
        return None
    previous_ip = load_previous_ip(state_file)
    neighbors = {item["ip"]: item for item in parse_neighbors(iface)
                 if ipaddress.ip_address(item["ip"]) in iface_net.network
                 and item["ip"] != str(iface_net.ip)}
    # Retest the prior peer even when the kernel has aged out its ARP entry.
    for ip in (previous_ip, *(gateways or ())):
        if ip and ipaddress.ip_address(ip) in iface_net.network and ip != str(iface_net.ip):
            neighbors.setdefault(ip, {"ip": ip, "mac": "", "state": "UNKNOWN"})
    def rank(item):
        ip = item["ip"]
        return (ip in (gateways or ()), not is_raspberry_pi_mac(item.get("mac", "")),
                ip != previous_ip, item.get("state") != "REACHABLE", ipaddress.ip_address(ip))
    for item in sorted(neighbors.values(), key=rank)[:NEIGHBOR_BUDGET]:
        ok, ttl, output = ping_host(item["ip"], iface=iface)
        if ok:
            return dict(item, ttl=ttl, ping=output)
    # A default route or an indeterminate route means no broad discovery.
    if not allow_scan or gateways is None or gateways:
        return None
    scanned = scan_batch(iface, iface_net, state)
    if not scanned:
        return None
    refreshed = {item["ip"]: item for item in parse_neighbors(iface)}
    ip, ttl, output = scanned[0]
    return dict(refreshed.get(ip, {"ip": ip, "mac": "", "state": "PING"}), ttl=ttl, ping=output)


def tcp_banner(ip: str, port: int, timeout: float = 1.5) -> str:
    try:
        with socket.create_connection((ip, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            try:
                data = sock.recv(256)
            except TimeoutError:
                return ""
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


def tcp_open(ip: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_raspberry_pi_mac(mac: str) -> bool:
    normalized = mac.upper().replace("-", ":")
    return any(normalized.startswith(prefix) for prefix in RASPBERRY_PI_OUIS)


def clean_word(value: str, default: str, max_len: int) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", value or "").upper()
    if not cleaned:
        cleaned = default
    return cleaned[:max_len]


def guess_os(mac: str, ssh: str, ttl: int | None) -> str:
    text = ssh.upper()
    if "OPENSSH_FOR_WINDOWS" in text or "MICROSOFT" in text:
        return "WIN"
    if is_raspberry_pi_mac(mac) or "RASPBIAN" in text or "RASPBERRY" in text:
        return "RPIOS"
    if "UBUNTU" in text:
        return "UBUNTU"
    if "DEBIAN" in text:
        return "DEBIAN"
    if "DROPBEAR" in text:
        return "LINUX"
    if "OPENSSH" in text:
        return "LINUX"
    if ttl is not None:
        if ttl >= 120:
            return "WIN"
        if ttl <= 70:
            return "LINUX"
    return "UNK"


def http_opener() -> urllib.request.OpenerDirector:
    context = ssl._create_unverified_context()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
    )


def fetch_node_info(ip: str) -> dict[str, Any]:
    opener = http_opener()
    probes = [
        ("http", 8888),
        ("http", 8000),
        ("http", 80),
        ("https", 443),
        ("https", 8888),
        ("https", 8443),
    ]
    for scheme, port in probes:
        url = f"{scheme}://{ip}:{port}/nodes/info/"
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "gway-eth0-node-lcd/1.0"},
        )
        try:
            with opener.open(request, timeout=2) as response:
                body = response.read(8192)
                status = int(getattr(response, "status", 0) or response.getcode())
                content_type = response.headers.get("content-type", "")
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                return {"detected": True, "role": "ARTHEX", "url": url, "status": exc.code}
            continue
        except Exception:
            continue

        if status != 200:
            continue

        text = body.decode("utf-8", errors="replace")
        data: Any = None
        if "json" in content_type.lower() or text.lstrip().startswith("{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
        if isinstance(data, dict):
            role = (
                data.get("role")
                or data.get("role_name")
                or data.get("node_role")
                or data.get("roleName")
            )
            if isinstance(role, dict):
                role = role.get("name")
            if isinstance(role, str) and role.strip():
                return {"detected": True, "role": role.strip(), "url": url, "status": status}
            if {"public_key", "hostname", "token_signature"} & set(data.keys()):
                return {"detected": True, "role": "ARTHEX", "url": url, "status": status}
        if "gway" in text.lower():
            return {"detected": True, "role": "ARTHEX", "url": url, "status": status}
    return {"detected": False, "role": "NONODE"}


def role_word(role: str) -> str:
    cleaned = clean_word(role, "NONODE", 10)
    return ROLE_WORDS.get(cleaned, cleaned[:8])


def fit_two_words(first: str, second: str) -> str:
    first = clean_word(first, "UNK", 7)
    second = role_word(second)
    text = f"{first} {second}".strip()
    if len(text) <= LCD_WIDTH:
        return text
    available = max(1, LCD_WIDTH - len(first) - 1)
    return f"{first} {second[:available]}"


def write_lock(lock_file: Path, subject: str, body: str, ttl_seconds: int) -> None:
    expires_at = utc_now() + timedelta(seconds=ttl_seconds)
    payload = f"{subject.strip()[:64]}\n{body.strip()[:64]}\n{expires_at.isoformat()}\n"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = lock_file.with_name(f".{lock_file.name}.tmp")
    temp_file.write_text(payload, encoding="utf-8")
    os.replace(temp_file, lock_file)


def remove_lock(lock_file: Path) -> None:
    try:
        lock_file.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        print(f"failed to remove {lock_file}: {exc}", file=sys.stderr)


def write_state(state_file: Path, payload: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = state_file.with_name(f".{state_file.name}.tmp")
    temp_file.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp_file, state_file)


def collect(iface: str, lock_file: Path, state_file: Path, interval: int, allow_scan: bool,
            discovery: DiscoveryState | None = None) -> dict[str, Any]:
    discovery = discovery if discovery is not None else DiscoveryState()
    record: dict[str, Any] = {
        "time": utc_now().isoformat(),
        "iface": iface,
        "lock_file": str(lock_file),
    }

    if not carrier_is_up(iface):
        discovery.reset()
        remove_lock(lock_file)
        record.update({"status": "eth0_down"})
        write_state(state_file, record)
        return record

    device = choose_device(iface, state_file, allow_scan=allow_scan, discovery=discovery)
    if device is None:
        discovery.identity_key = None
        remove_lock(lock_file)
        record.update({"status": "no_device"})
        write_state(state_file, record)
        return record

    ip = device["ip"]
    mac = device.get("mac", "")
    ttl = device.get("ttl")
    key = (ip, mac)
    now = time.monotonic()
    if discovery.identity_key != key or now >= discovery.identity_until:
        ssh = tcp_banner(ip, 22)
        ports = [port for port in (22, 80, 443, 8000, 8888) if tcp_open(ip, port)]
        gateway = fetch_node_info(ip)
        discovery.identity = {"ssh": ssh, "ports": ports, "gateway": gateway}
        discovery.identity_key = key
        discovery.identity_until = time.monotonic() + IDENTITY_TTL
    ssh = discovery.identity["ssh"]
    ports = discovery.identity["ports"]
    gateway = discovery.identity["gateway"]
    os_word = guess_os(mac, ssh, ttl)
    role = str(gateway.get("role") or "NONODE")
    line1 = ip[:LCD_WIDTH]
    line2 = fit_two_words(os_word, role)
    lock_ttl = max(interval * 8, 120)
    write_lock(lock_file, line1, line2, lock_ttl)

    record.update(
        {
            "status": "device",
            "ip": ip,
            "mac": mac,
            "neighbor_state": device.get("state", ""),
            "ttl": ttl,
            "ssh_banner": ssh,
            "open_ports": ports,
            "gateway": gateway,
            "os": os_word,
            "role": role_word(role),
            "line1": line1,
            "line2": line2,
            "expires_at_seconds": lock_ttl,
        }
    )
    write_state(state_file, record)
    return record


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show the eth0 attached node on the GWAY LCD loop.")
    parser.add_argument("--iface", default=DEFAULT_IFACE)
    parser.add_argument("--lock-file", type=Path, default=DEFAULT_LOCK_FILE)
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE)
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--no-scan", action="store_true", help="Use neighbor table only; do not ping-scan the local /24.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    interval = max(5, int(args.interval))
    allow_scan = not args.no_scan

    discovery = DiscoveryState()
    while True:
        try:
            record = collect(args.iface, args.lock_file, args.state_file, interval, allow_scan, discovery)
            print(json.dumps(record, sort_keys=True), flush=True)
        except Exception as exc:
            print(f"eth0 node lcd monitor failed: {exc}", file=sys.stderr, flush=True)
        if args.once:
            break
        time.sleep(interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
