"""Compile opt-in named screens from the existing read-only snapshot."""
from __future__ import annotations
import math
import re
import tomllib
from pathlib import Path
from .model import Frame, Snapshot
from .collectors import clean, format_duration
from .formatting import build_frames

_NAME = re.compile(r"[a-zA-Z0-9_-]{1,48}")
_TOKEN = re.compile(r"\[([a-zA-Z0-9_.:-]+)(?:\|([^\[\]]*))?\]")
_PROVIDERS = {"device", "network", "arthexis", "host", "net", "wifi",
              "health", "disk", "power", "deployments", "logs"}


def hold_seconds(value):
    if type(value) not in (float, int) or not math.isfinite(value) or not 1 <= value <= 300:
        raise ValueError("hold must be 1..300 seconds")
    return float(value)


def names(value):
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, list) or any(
        not isinstance(v, str) or not _NAME.fullmatch(v) for v in value
    ):
        raise ValueError("expected names")
    if len(value) > 64 or len(set(value)) != len(value):
        raise ValueError("duplicate or excessive names")
    return value


def render(template, values):
    if not isinstance(template, str) or len(template) > 256 or any(
        ord(c) < 32 for c in template
    ):
        raise ValueError("invalid screen text")

    def replace(match):
        key, fallback = match.groups()
        if key not in values:
            raise ValueError("unknown telemetry field: " + key)
        value = values[key]
        return str(value) if value is not None and value != "" else (fallback or "?")

    return clean(_TOKEN.sub(replace, template))


def load(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("standby configuration too large")
    config = tomllib.loads(raw.decode("utf-8")).get("standby")
    if not isinstance(config, dict):
        raise ValueError("standby must be a table")
    return config


def compile_frames(config: dict, snapshot: Snapshot) -> list[Frame]:
    if set(config) - {"screens", "rotation", "order", "hold", "interval"}:
        raise ValueError("unknown standby setting")
    if "rotation" in config and "order" in config:
        raise ValueError("choose rotation or order")
    default_hold = hold_seconds(config.get("hold", config.get("interval", 10)))
    builtins = {f.key: f for f in build_frames(snapshot)}
    available = set(builtins) | {"device"}
    if snapshot.ip_addr:
        available.add("network")
    if snapshot.deployment_lines:
        available.add("arthexis")
    values = {
        "hostname": snapshot.hostname, "device.hostname": snapshot.hostname,
        "device.uptime": format_duration(snapshot.uptime) if snapshot.uptime is not None else None,
        "device.memory:percent": snapshot.ram_pct, "device.load": snapshot.load1,
        "device.disk:used-percent": snapshot.root_pct,
        "device.errors": snapshot.err_count, "device.warnings": snapshot.warn_count,
        "device.error-source": snapshot.last_log,
        "network.ip": snapshot.ip_addr, "network.interface": snapshot.iface,
        "arthexis.node-role": snapshot.role,
    }
    screens = config.get("screens", {})
    if not isinstance(screens, dict) or len(screens) > 64:
        raise ValueError("invalid standby screens")
    frames = {}
    for name, entry in screens.items():
        if not _NAME.fullmatch(name) or not isinstance(entry, dict):
            raise ValueError("invalid screen")
        if set(entry) - {"hi", "high", "lo", "low", "hold", "priority", "requires"}:
            raise ValueError("unknown screen setting")
        hold = hold_seconds(entry.get("hold", default_hold))
        priority = entry.get("priority", 100)
        if type(priority) is not int or not -10000 <= priority <= 10000:
            raise ValueError("invalid priority")
        requires = names(entry.get("requires", []))
        if set(requires) - _PROVIDERS:
            raise ValueError("unknown screen prerequisite")
        hi = render(entry.get("hi", entry.get("high", "")), values)
        lo = render(entry.get("lo", entry.get("low", "")), values)
        if all(key in available for key in requires) and (hi.strip() or lo.strip()):
            frames[name] = (priority, Frame(name, hi, lo, hold))
    order = config.get("rotation", config.get("order"))
    if order is None:
        selected = sorted(frames, key=lambda key: frames[key][0])
    else:
        selected = list(screens) if order == "*" else names(order)
        if set(selected) - set(screens) - _PROVIDERS:
            raise ValueError("unknown rotation screen")
    return [frames[n][1] if n in frames else builtins[n] for n in selected
            if n in frames or (n not in screens and n in builtins)] or list(builtins.values())
