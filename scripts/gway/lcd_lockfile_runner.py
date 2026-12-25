#!/usr/bin/env python3
"""Standalone LCD1602 runner driven by lock files.

This is intentionally host-local and independent from the Arthexis Python
runtime. It keeps the existing lockfile contract so producers can keep writing
lcd-high, lcd-low, lcd-summary, lcd-event-*.lck, and lcd-channels.lck.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Allow the installed standalone script to locate the adjacent pure LCD engine.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lcd_engine.model import Payload, EventPayload, ChannelState
from lcd_engine.system_info.runtime import generated_runtime_dir
from lcd_engine.system_info.collectors import remote_capacity
from lcd_engine.priority import PriorityLease, high_priority, HIGH_NOTICE_LABELS
from lcd_engine.rendering import clean_line, modal_row, scroll_segment
from lcd_engine.scheduler import Scheduler, Selection
from lcd_engine.interaction_host import Broker, Screen, load_registry, socket_path
from lcd_engine.reports import current_payload as reports_payload
from lcd_engine.notifications import (
    MAINTENANCE_INTERVAL, backup_directory, current_payload as notice_payload, prune_expired,
)
from sound_engine.fault_journal import fault, runtime_directory, write_runtime_text
from lcd_engine.undervoltage import Incident, read_active, display_time
from lcd_engine.voice import read_voice
from lcd_engine.agentops import AgentConsole, START as VOICE_START, STOP as VOICE_STOP
from lcd_engine.lockfiles import (
    CHANNEL_FILES, KNOWN_CHANNELS, EVENT_PREFIX, EVENT_GLOB, RUNNER_LOCK,
    CHANNEL_ORDER_FILE, ROTATION_SCRIPT_FILE, TIMINGS_FILE,
    configure_logger, parse_datetime, is_do_nothing_payload,
    read_channel_payload, channel_lock_entries, load_channel_payloads,
    event_sort_key, parse_event_lock, active_runner_payload, load_next_event,
    generation_for_stat,
    parse_channel_order, load_channel_order, load_rotation_script,
)

from lcd_engine.hardware.bus import I2CBus, LCDUnavailableError
from lcd_engine.hardware.pcf8574 import PCF8574LCD, LCDTimings
from lcd_engine.hardware.aip31068 import AiP31068LCD
from lcd_engine.hardware.discovery import i2c_scan, prepare_lcd



COLUMNS = 16
ROWS = 2
DEFAULT_LOCK_DIRS = (Path.home() / ".local" / "state" / "lcd-lockfiles",)
STATE_DIR = Path.home() / ".local" / "state" / "lcd-lockfile-runner"
LOG_FILE = STATE_DIR / "lcd-lockfile-runner.log"
RUNTIME_STATE_DIR = runtime_directory("lcd-lockfile-runner")
WORK_FILE = RUNTIME_STATE_DIR / "lcd-screen.txt"
HISTORY_FILE = STATE_DIR / "lcd-history.ndjson"  # historical, explicit compaction only
CURRENT_FRAME_FILE = RUNTIME_STATE_DIR / "lcd-current.json"

# History is for operator review, not a high-rate trace of the render loop.
# Retain transitions only, and bound the on-disk journal if a producer emits
# unusually frequent distinct frames.
HISTORY_MAX_BYTES = 2 * 1024 * 1024
HISTORY_RETAIN_ENTRIES = 10_000

DEFAULT_ORDER = ("high", "low", "stats", "clock")
# Legacy process discovery is independent of frame and button timing.
EMBEDDED_CHECK_INTERVAL = 5.0


STOP = False
EVENT_INTERRUPT = False


def log(message: str, **fields: object) -> None:
    if message.endswith("-failed") or message.endswith("-unavailable"):
        fault("gway-lcd-runner", message)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def compact_history(
    path: Path | None = None,
    *,
    max_bytes: int = HISTORY_MAX_BYTES,
    retain_entries: int = HISTORY_RETAIN_ENTRIES,
) -> int:
    """Atomically retain the newest history entries when a journal is too large."""
    if path is None:
        path = HISTORY_FILE
    try:
        original_stat = path.stat()
    except FileNotFoundError:
        return 0
    except OSError as exc:
        log("history-stat-failed", path=str(path), error=str(exc))
        return 0
    if original_stat.st_size <= max_bytes:
        return 0

    try:
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as target:
                subprocess.run(
                    ["tail", "-n", str(retain_entries), str(path)],
                    stdout=target,
                    check=True,
                )
            os.chmod(temporary, original_stat.st_mode)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        log("history-compact-failed", path=str(path), error=str(exc))
        return 0
    with path.open(encoding="utf-8") as retained:
        return sum(1 for _ in retained)


configure_logger(log)


def boot_seconds() -> int | None:
    try:
        with Path("/proc/uptime").open(encoding="utf-8") as handle:
            first = handle.read().split()[0]
        return int(float(first))
    except Exception:
        return None


def format_duration(seconds: int | None) -> str:
    if seconds is None or seconds < 0:
        return "?d?h?m"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d{hours}h{minutes}m"
    if hours:
        return f"{hours}h{minutes}m"
    return f"{minutes}m"


def default_low_payload() -> Payload:
    return Payload(
        line1=f"UP {format_duration(boot_seconds())}",
        line2=datetime.now().strftime("%a %H:%M:%S"),
        label="low",
    )


def stats_payload() -> Payload:
    load = " ".join(f"{value:.2f}" for value in os.getloadavg()[:2])
    disk = ""
    try:
        st = os.statvfs(str(Path.home()))
        free = st.f_bavail * st.f_frsize
        total = st.f_blocks * st.f_frsize
        used_pct = int(round((1 - (free / total)) * 100)) if total else 0
        disk = f" D{used_pct}%"
    except OSError:
        pass
    return Payload(line1=f"LOAD {load}", line2=f"UP {format_duration(boot_seconds())}{disk}", label="stats")


def clock_payload() -> Payload:
    local_now = datetime.now()
    return Payload(
        line1=local_now.strftime("%p %I:%M").replace(" 0", " "),
        line2=local_now.strftime("%Y-%m-%d %a"),
        label="clock",
    )


def rank_scheduler_payloads(
    *, runner: Payload | None, event: Payload | None, notice: Payload | None,
    app: Payload | None, app_priority: int | None, reports: Payload | None,
) -> tuple[Payload | None, Payload | None, bool]:
    """Rank the two scheduler slots and identify alerts that suppress voice."""
    urgent = notice if notice and notice.label in HIGH_NOTICE_LABELS else None
    minor = notice if notice and not urgent else None
    app_urgent = app if app_priority is not None and app_priority <= 1 else None
    app_minor = app if not app_urgent else None
    return (urgent or app_urgent or runner,
            event or app_minor or minor or reports,
            bool(urgent or app_urgent))


def select_display(
    choice: Selection, *, warning: Payload | None, voice_active: bool,
    urgent: bool, app: Payload | None,
) -> tuple[Payload | None, str, int]:
    """Choose the post-tick frame; a voice selection has no ordinary payload."""
    if voice_active and not warning and not urgent:
        return None, "voice", 0
    shown = warning or choice.payload
    source = ("warning" if warning else shown.label if shown.label.startswith("notice-")
              else "interactive" if shown is app else "reports" if shown.label == "reports"
              else choice.source)
    return shown, source, 0 if warning else choice.scroll_step


class Runner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.lock_dirs = [Path(path).expanduser() for path in args.lock_dir]
        self.lock_dirs = list(dict.fromkeys(self.lock_dirs))
        self.system_info_runtime = (generated_runtime_dir()
                                    if DEFAULT_LOCK_DIRS[0] in self.lock_dirs else None)
        self.next_notice_maintenance = 0.0
        self.next_embedded_check = None
        self.channels: dict[str, ChannelState] = {}
        self.order: tuple[str, ...] = DEFAULT_ORDER
        self.order_index = 0
        self.event: EventPayload | None = None
        self.event_signature: tuple[int, int, int] | None = None
        self.event_line_index = 0
        self.lcd = None
        self.bus = None
        self.last_hardware_attempt = 0.0
        self.undervoltage = Incident(STATE_DIR / 'undervoltage.json')
        self.interactive: Broker | None = None
        self.dismissed = deque(maxlen=256)
        self.reports_offset = 0
        self.agent_console = AgentConsole()

    def setup(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        for lock_dir in self.lock_dirs:
            lock_dir.mkdir(parents=True, exist_ok=True)
            self.write_pid(lock_dir)
        self.install_signal_handlers()
        if self.args.stop_embedded:
            self.stop_embedded_if_due()
        if not self.args.no_hardware:
            self.ensure_lcd(force=True)
        log("runner-start", lock_dirs=[str(path) for path in self.lock_dirs])

    def install_signal_handlers(self) -> None:
        def _stop(_signum: int, _frame: object) -> None:
            global STOP
            STOP = True

        def _event(_signum: int, _frame: object) -> None:
            global EVENT_INTERRUPT
            EVENT_INTERRUPT = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGHUP, _stop)
        signal.signal(signal.SIGUSR1, _event)

    def write_pid(self, lock_dir: Path) -> None:
        try:
            (lock_dir / "lcd.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError as exc:
            log("pid-write-failed", path=str(lock_dir / "lcd.pid"), error=str(exc))

    def cleanup_pid_files(self) -> None:
        for lock_dir in self.lock_dirs:
            pid_file = lock_dir / "lcd.pid"
            try:
                if pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    pid_file.unlink()
            except OSError:
                pass

    def stop_embedded_if_due(self) -> None:
        now = time.monotonic()
        if self.next_embedded_check is not None and now < self.next_embedded_check:
            return
        # Establish the next check before invoking the process scanner.
        self.next_embedded_check = now + EMBEDDED_CHECK_INTERVAL
        self.stop_embedded_lcd_runner()

    def stop_embedded_lcd_runner(self) -> None:
        try:
            result = subprocess.run(
                ["pgrep", "-f", r"python -m apps\.screens\.lcd_screen\.runner"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return
        for raw in result.stdout.splitlines():
            try:
                pid = int(raw.strip())
            except ValueError:
                continue
            if pid <= 1 or pid == os.getpid():
                continue
            try:
                os.kill(pid, signal.SIGTERM)
                log("stopped-embedded-lcd-runner", pid=pid)
            except OSError as exc:
                log("stop-embedded-failed", pid=pid, error=str(exc))

    def ensure_lcd(self, *, force: bool = False) -> None:
        if self.args.no_hardware:
            return
        if self.lcd is not None and not force:
            return
        now = time.monotonic()
        if not force and now - self.last_hardware_attempt < 30:
            return
        self.last_hardware_attempt = now
        if self.lcd is not None:
            self.lcd.close()
            self.lcd = None
            self.bus = None
        try:
            self.lcd, self.bus = prepare_lcd(
                self.lock_dirs,
                driver_preference=os.environ.get("LCD_DRIVER", "auto"),
            )
            log("lcd-ready")
        except Exception as exc:
            self.lcd = None
            self.bus = None
            log("lcd-unavailable", error=str(exc))

    def load_channels(self, now: datetime) -> None:
        states: dict[str, ChannelState] = {}
        for channel in CHANNEL_FILES:
            payloads = load_channel_payloads(self.lock_dirs, channel, now=now)
            old_index = self.channels.get(channel, ChannelState([])).index
            states[channel] = ChannelState(payloads=payloads, index=old_index)
        runtime = getattr(self, "system_info_runtime", None)
        if runtime is None:
            script_payloads = load_rotation_script(self.lock_dirs, now=now)
        else:
            script_payloads = load_rotation_script([runtime, *self.lock_dirs], now=now,
                                                   skip_generated_dirs=DEFAULT_LOCK_DIRS)
        if script_payloads and self.agent_console.available():
            script_payloads.append(Payload("AGENT OPS", "Status unknown", "agentops"))
        if script_payloads:
            script_payloads.append(Payload("REMOTE unknown", "No current data", "remote"))
        states["script"] = ChannelState(
            payloads=script_payloads,
            index=self.channels.get("script", ChannelState([])).index,
        )
        self.channels = states

    def channel_available(self, label: str) -> bool:
        if label == "agentops":
            return self.agent_console.available()
        if label in {"low", "stats", "clock"}:
            return True
        return bool(self.channels.get(label) and self.channels[label].payloads)

    def configure_order(self) -> None:
        configured = load_channel_order(self.lock_dirs)
        runtime = getattr(self, "system_info_runtime", None)
        if not configured and runtime is not None:
            configured = load_channel_order([runtime])
        if configured:
            order = tuple(label for label in configured if self.channel_available(label))
            self.order = order or ("clock",)
            if self.agent_console.available() and "script" not in self.order:
                self.order = (*self.order, "agentops")
            if "script" not in self.order:
                self.order = (*self.order, "remote")
            self.order_index %= len(self.order)
            return

        if self.channel_available("script"):
            normal = ("script",)
        elif self.channel_available("high"):
            normal = ("high", "low", "stats", "clock")
        else:
            normal = ("low", "stats", "clock")

        if self.channel_available("github"):
            normal = (*normal[:-1], "github", normal[-1])
        if self.channel_available("usb"):
            normal = (*normal[:-1], "usb", normal[-1])
        if self.agent_console.available() and "script" not in normal:
            normal = (*normal, "agentops")
        if "script" not in normal:
            normal = (*normal, "remote")
        if self.channel_available("summary"):
            interleaved: list[str] = []
            for label in normal:
                interleaved.extend((label, "summary"))
            self.order = tuple(interleaved)
        else:
            self.order = normal
        self.order_index %= len(self.order)

    def current_payload(self, now: datetime) -> Payload:
        label = self.order[self.order_index]
        state = self.channels.get(label)
        payload = state.next() if state else None
        if label == "remote" or (payload and payload.label == "remote"):
            return Payload(*remote_capacity(now=now), label="remote")
        if label == "agentops" or (payload and payload.label == "agentops"):
            return self.agent_console.payload()
        if payload and payload.has_text:
            return payload
        if label in {"low", "uptime"}:
            return default_low_payload()
        if label == "stats":
            return stats_payload()
        if label == "clock":
            return clock_payload()
        return Payload("", "", label=label)

    @staticmethod
    def event_file_signature(path: Path) -> tuple[int, int, int] | None:
        """Notice atomic replacements and in-place event updates without I2C."""
        try:
            state = path.stat()
            return state.st_ino, state.st_mtime_ns, state.st_size
        except OSError:
            return None

    def active_event(self, now: datetime) -> EventPayload | None:
        global EVENT_INTERRUPT
        if EVENT_INTERRUPT:
            self.event = None
            self.event_signature = None
            self.event_line_index = 0
            EVENT_INTERRUPT = False
        if self.event is not None:
            current_signature = self.event_file_signature(self.event.source)
            try:
                generation = generation_for_stat(self.event.source, self.event.source.stat())
            except OSError:
                generation = None
            if (current_signature != self.event_signature or
                    (self.event.generation is not None and generation != self.event.generation) or
                    self.event.generation in self.dismissed):
                # The producer superseded the cached frame. Reload it now,
                # even when the old expiry has not elapsed.
                self.event = None
                self.event_signature = None
                self.event_line_index = 0
            elif self.event.expires_at > now:
                return self.event
            else:
                try:
                    self.event.source.unlink()
                except OSError:
                    pass
                self.event = None
                self.event_signature = None
        self.event = load_next_event(self.lock_dirs, now=now, excluded=self.dismissed)
        self.event_signature = (self.event_file_signature(self.event.source)
                                if self.event is not None else None)
        self.event_line_index = 0
        return self.event

    def event_payload(self, event: EventPayload) -> Payload:
        max_index = max(len(event.lines) - 2, 0)
        self.event_line_index = min(self.event_line_index, max_index)
        line1 = event.lines[self.event_line_index] if event.lines else ""
        line2 = event.lines[self.event_line_index + 1] if len(event.lines) > self.event_line_index + 1 else ""
        if max_index:
            self.event_line_index = (self.event_line_index + 1) % (max_index + 1)
        return Payload(line1=line1, line2=line2, label="event", expires_at=event.expires_at, source=event.source, generation=event.generation)

    def frame_for_payload(self, payload: Payload, step: int) -> tuple[str, str]:
        return scroll_segment(payload.line1, step), scroll_segment(payload.line2, step)

    def write_frame(
        self,
        line1: str,
        line2: str,
        label: str,
        *,
        source: str = "normal",
        origin: str = "",
        generation: str | None = None,
        voice_dots: int | None = None,
    ) -> bool:
        row1 = line1[:COLUMNS].ljust(COLUMNS)
        row2 = line2[:COLUMNS].ljust(COLUMNS)
        if label != "notice-backup":
            try:
                write_runtime_text(WORK_FILE, f"{row1}\n{row2}\n")
            except OSError:
                log("volatile-frame-unavailable")
        self.ensure_lcd()
        if self.lcd is None:
            return False
        try:
            if source == "modal":
                self.lcd.write_modal_frame(row1, row2)
            elif voice_dots is None:
                self.lcd.write_frame(row1, row2)
            else:
                self.lcd.write_voice_frame(row1, voice_dots)
            if label == "notice-backup":
                return True
            frame = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "label": label,
                "line1": row1,
                "line2": row2,
                "source": source,
                "origin": origin,
            }
            if generation is not None and source in {"runner", "event"}:
                frame["generation"] = generation
            if voice_dots is not None:
                frame["voice_dots"] = voice_dots
            try:
                write_runtime_text(CURRENT_FRAME_FILE, json.dumps(frame, sort_keys=True) + "\n")
            except OSError:
                log("volatile-frame-unavailable")
            return True
        except Exception as exc:
            log("lcd-write-failed", error=str(exc), label=label)
            try:
                self.lcd.close()
            except Exception:
                pass
            self.lcd = None
            self.bus = None
            return False

    @staticmethod
    def show_current(*, as_json: bool = False) -> int:
        """Read the last successful hardware write; never touch the I2C bus."""
        try:
            frame = json.loads(CURRENT_FRAME_FILE.read_text(encoding="utf-8"))
            if not isinstance(frame, dict) or not all(
                isinstance(frame.get(k), str) for k in ("ts", "label", "line1", "line2")
            ):
                raise ValueError("invalid current frame")
        except (OSError, ValueError) as exc:
            print(f"No confirmed LCD frame: {exc}", file=sys.stderr)
            return 1
        if as_json:
            print(json.dumps(frame, sort_keys=True))
        else:
            print(f"Last successful LCD write: {frame['ts']} [{frame['label']}]")
            print(f"|{frame['line1']}|")
            print(f"|{frame['line2']}|")
        return 0

    def undervoltage_payload(self) -> Payload | None:
        first_seen = self.undervoltage.update(read_active(), datetime.now().astimezone())
        if first_seen is None:
            return None
        return Payload('UNDERVOLTAGE', display_time(first_seen), label='undervoltage')

    def maintain_notices(self, now, monotonic):
        if (getattr(self.args, "prune_expired_notices", False)
                and not self.args.dry_run and monotonic >= self.next_notice_maintenance):
            self.next_notice_maintenance = monotonic + MAINTENANCE_INTERVAL
            prune_expired(self.lock_dirs, now=now, since=getattr(self.args, 'notice_prune_since', None))

    def run_once(self) -> int:
        now = now_utc()
        warning = self.undervoltage_payload()
        monotonic = time.monotonic()
        self.maintain_notices(now, monotonic)
        notice = notice_payload([*self.lock_dirs, backup_directory()], now=now, monotonic=monotonic)
        urgent = notice if notice and notice.label in HIGH_NOTICE_LABELS else None
        voice = read_voice(self.lock_dirs, monotonic)
        if voice and not warning and not urgent:
            line1 = "CODEX VOICE ON" if voice.mode == "on" else "CODEX VOICE OFF"
            if self.args.dry_run:
                print(f"voice: {line1!r} / {voice.dots} dots")
            else:
                self.write_frame(line1, "", "voice", source="voice", origin=str(voice.source),
                                 voice_dots=voice.dots if voice.mode == "on" else None)
            return 0
        self.load_channels(now)
        self.configure_order()
        runner = active_runner_payload(self.lock_dirs, now=now)
        event = self.active_event(now) if runner is None else None
        minor = notice if notice and not urgent else None
        reports = reports_payload(self.lock_dirs, now=now, monotonic=monotonic) if not runner and not event else None
        payload = warning or urgent or runner or (self.event_payload(event) if event else minor or reports or self.current_payload(now))
        source = ("warning" if warning else payload.label if payload.label.startswith("notice-")
                  else "runner" if runner else "event" if event else "reports" if reports else "normal")
        line1, line2 = self.frame_for_payload(payload, 0)
        if self.args.dry_run:
            print(f"{payload.label}: {line1!r} / {line2!r}")
        else:
            self.write_frame(
                line1,
                line2,
                payload.label,
                source=source,
                origin=str(payload.source) if payload.source else payload.label,
                generation=payload.generation,
            )
        return 0

    def setup_interaction(self) -> None:
        if not getattr(self.args, "button", False) or self.args.no_hardware:
            return
        broker = None
        try:
            registry = load_registry(self.args.button_registry)
            broker = Broker(socket_path(), registry,
                            sound=Path(__file__).resolve().parent / "sound.sh")
            broker.start(gpio_chip=self.args.button_chip, gpio_pin=self.args.button_pin)
            self.interactive = broker
            log("lcd-interaction-ready", gpio=self.args.button_pin, chip=self.args.button_chip)
        except Exception as exc:
            # Optional hardware must never prevent normal LCD operation.
            if broker is not None and broker.thread is not None:
                broker.close()
            log("lcd-interaction-unavailable", error=str(exc))

    def wait_frame(self) -> None:
        if self.interactive is not None:
            self.interactive.wait_render(self.args.poll_seconds)
        else:
            time.sleep(self.args.poll_seconds)

    def interaction_screen(self, payload: Payload, source: str) -> Screen:
        lines = (payload.line1, payload.line2)
        if source in ("warning", "voice"):
            return Screen(source, lines, source, False)
        if source == "normal":
            if payload.label == "agentops":
                return Screen("normal:agentops", lines, "normal",
                              action=VOICE_START if self.agent_console.available() else None)
            # Built-in read-only pages. No additional child processes.
            pages = ()
            if payload.label == "clock":
                utc = datetime.now(timezone.utc)
                pages = (lines, ("UTC " + utc.strftime("%H:%M"), utc.strftime("%Y-%m-%d")))
            elif (payload.label in ("stats", "low", "uptime") or
                  payload.rotation_key in ("host", "health")):
                pages = (lines, ("UPTIME", format_duration(boot_seconds())),
                         ("LOAD AVG", " ".join(f"{v:.2f}" for v in os.getloadavg())))
            elif payload.rotation_key == "disk":
                def free_space(path):
                    try:
                        stat = os.statvfs(path)
                        return f"{stat.f_bavail * stat.f_frsize / 2**30:.1f} GiB"
                    except OSError:
                        return "Unavailable"
                pages = (lines, ("ROOT FREE", free_space("/")),
                         ("HOME FREE", free_space(Path.home())))
            key = "normal:" + repr((payload.label, payload.rotation_key, payload.generation, lines))
            return Screen(key, lines, "normal", pages=pages)
        if source == "reports":
            return Screen("reports:" + repr((payload.generation, lines)), lines, "reports")
        if payload.generation:
            return Screen("legacy:" + payload.generation, lines, "legacy")
        return Screen(source + ":" + repr((payload.label, lines)), lines, source, False)

    def render_interactive(self, screen: Screen | None, line1: str, line2: str,
                           label: str, **kwargs) -> None:
        broker = self.interactive
        if broker:
            broker.invalidate(screen.key if screen else None)
        confirmed = self.write_frame(line1, line2, label, **kwargs)
        if broker:
            if confirmed and screen is not None:
                broker.confirm(screen)
            else:
                broker.invalidate()

    def run_forever(self) -> int:
        self.setup()
        self.setup_interaction()
        def new_scheduler():
            return Scheduler(rotation_seconds=self.args.rotation_seconds,
                             event_seconds=self.args.event_seconds)
        scheduler = new_scheduler()
        normal_payload: Payload | None = None
        event_payload: Payload | None = None
        event_source: Path | None = None
        last_event: EventPayload | None = None
        was_modal = False
        was_priority = False
        priority_lease = PriorityLease(self.system_info_runtime if not getattr(self.args, "dry_run", False) else None)
        try:
            while not STOP:
                self.maintain_notices(now_utc(), time.monotonic())
                broker = self.interactive
                if broker is not None and not broker.thread.is_alive():
                    log("lcd-interaction-stopped")
                    broker.close()
                    self.interactive = broker = None
                if broker:
                    for action in broker.take_base_actions():
                        self.agent_console.request(action, self.lock_dirs)
                    for screen in broker.take_shorts():
                        if screen.kind == "normal":
                            if normal_payload is not None and self.order:
                                self.order_index = (self.order_index + 1) % len(self.order)
                            normal_payload = None
                            scheduler = new_scheduler()
                        elif screen.kind == "legacy":
                            self.dismissed.append(screen.key.removeprefix("legacy:"))
                            event_payload = None
                            scheduler = new_scheduler()
                        elif screen.kind == "reports":
                            self.reports_offset += 1
                    modal = broker.modal_screen()
                    if modal is not None:
                        priority_lease.update(True)
                        was_modal = True
                        step = int(time.monotonic() / max(self.args.poll_seconds, .05))
                        self.render_interactive(
                            modal, modal_row(modal.lines[0], step),
                            scroll_segment(modal.lines[1], step), "modal",
                            source="modal", origin="interaction")
                        self.wait_frame()
                        continue
                    if was_modal:
                        scheduler = new_scheduler()
                        event_payload = None
                        was_modal = False
                    if broker.frozen():
                        # A normal button press freezes frame identity, not
                        # background collection; an existing priority does.
                        priority_lease.update(was_priority)
                        if not was_priority and self.agent_console.available():
                            self.agent_console.refresh_if_due()
                        self.wait_frame()
                        continue
                if self.args.stop_embedded:
                    self.stop_embedded_if_due()
                now = now_utc()
                monotonic = time.monotonic()
                runner = active_runner_payload(self.lock_dirs, now=now, excluded=self.dismissed)
                notice = notice_payload([*self.lock_dirs, backup_directory()], now=now, monotonic=monotonic,
                                        excluded=self.dismissed)
                message = broker.selected_message() if broker else None
                priority = high_priority(notice, runner, message.priority if message else None)
                priority_lease.update(priority)
                if not priority:
                    if was_priority:
                        normal_payload = None
                        scheduler = new_scheduler()
                    if self.agent_console.available():
                        self.agent_console.refresh_if_due()
                    self.load_channels(now)
                    self.configure_order()
                    if normal_payload is None:
                        normal_payload = self.current_payload(now)
                was_priority = priority
                event = self.active_event(now) if not priority else None
                if event is None:
                    event_payload = None
                    event_source = None
                    last_event = None
                elif (event_payload is None or event.source != event_source or
                      event != last_event or event.generation != last_event.generation):
                    event_source = event.source
                    event_payload = self.event_payload(event)
                    last_event = event
                reports = reports_payload(self.lock_dirs, now=now, monotonic=monotonic,
                                          offset=self.reports_offset) if not priority and not event else None
                app = (Payload(*message.screen.lines, label="interactive",
                               generation=message.screen.key) if message else None)
                ranked_runner, ranked_event, urgent = rank_scheduler_payloads(
                    runner=runner, event=event_payload, notice=notice, app=app,
                    app_priority=message.priority if message else None, reports=reports,
                )
                choice = scheduler.tick(
                    now=now, monotonic=monotonic,
                    runner=ranked_runner, event=ranked_event, normal=normal_payload or clock_payload(),
                )
                warning = self.undervoltage_payload()
                voice = read_voice(self.lock_dirs, monotonic)
                shown, source, scroll_step = select_display(
                    choice, warning=warning, voice_active=bool(voice), urgent=urgent, app=app,
                )
                if source == "voice":
                    assert voice is not None
                    line1 = "CODEX VOICE ON" if voice.mode == "on" else "CODEX VOICE OFF"
                    screen = (Screen("voice:" + voice.mode, (line1, ""), "voice", False,
                                     action=VOICE_STOP if voice.mode == "on" and
                                     self.agent_console.available() else None) if broker else None)
                    self.render_interactive(screen, line1, "", "voice", source="voice",
                                            origin=str(voice.source),
                                            voice_dots=voice.dots if voice.mode == "on" else None)
                    self.wait_frame()
                    continue
                assert shown is not None
                line1, line2 = self.frame_for_payload(shown, scroll_step)
                screen = None
                if broker:
                    screen = message.screen if shown is app else self.interaction_screen(shown, source)
                self.render_interactive(
                    screen, line1, line2, shown.label, source=source,
                    origin=str(shown.source) if shown.source else shown.label,
                    generation=shown.generation,
                )
                if choice.advance_normal:
                    if self.order:
                        self.order_index = (self.order_index + 1) % len(self.order)
                    normal_payload = None
                if choice.advance_event:
                    event_payload = None
                self.wait_frame()
        finally:
            priority_lease.update(False)
            if self.interactive:
                self.interactive.close()
            self.cleanup_pid_files()
            if self.lcd is not None:
                self.lcd.close()
            log("runner-stop")
        return 0


def parse_lock_dirs(values: list[str] | None) -> list[Path]:
    raw_values: list[str] = []
    env_value = os.environ.get("LCD_LOCK_DIRS")
    if env_value:
        raw_values.extend(part for part in env_value.split(":") if part)
    if values:
        raw_values.extend(values)
    if not raw_values:
        raw_values = [str(path) for path in DEFAULT_LOCK_DIRS if path.exists() or path == DEFAULT_LOCK_DIRS[0]]
    return [Path(raw).expanduser() for raw in raw_values]


def notice_prune_cutoff(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("notice prune cutoff must be an ISO timestamp with timezone") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Standalone lockfile-driven LCD1602 runner.")
    parser.add_argument("--lock-dir", action="append", default=None, help="Directory containing lcd-* lockfiles; may be repeated.")
    parser.add_argument("--rotation-seconds", type=float, default=float(os.environ.get("LCD_ROTATION_SECONDS", "10")))
    parser.add_argument("--event-seconds", type=float, default=float(os.environ.get("LCD_EVENT_FRAME_SECONDS", "10")))
    parser.add_argument("--poll-seconds", type=float, default=float(os.environ.get("LCD_POLL_SECONDS", "0.5")))
    parser.add_argument("--button", action="store_true", default=os.environ.get("LCD_BUTTON_ENABLED") == "1",
                        help="Enable local event-driven GPIO and modal interaction.")
    parser.add_argument("--button-pin", type=int, default=int(os.environ.get("LCD_BUTTON_PIN", "17")))
    parser.add_argument("--button-chip", type=int, default=int(os.environ.get("LCD_BUTTON_CHIP", "0")))
    parser.add_argument("--button-registry", default=os.environ.get("LCD_INTERACTION_REGISTRY"),
                        help="Local action allowlist and argument schemas.")
    parser.add_argument("--prune-expired-notices", action="store_true",
                        default=os.environ.get("LCD_PRUNE_EXPIRED_NOTICES") == "1",
                        help="Remove validated expired notices from owner-only stores every 15 seconds.")
    parser.add_argument("--notice-prune-since", type=notice_prune_cutoff,
                        default=os.environ.get("LCD_NOTICE_PRUNE_SINCE"),
                        help="Optional lower bound on expiry timestamps for periodic cleanup.")
    parser.add_argument("--no-hardware", action="store_true", help="Write only the fallback work/history files.")
    parser.add_argument("--stop-embedded", action="store_true", help="Stop embedded apps.screens.lcd_screen.runner processes owned by this user.")
    parser.add_argument("--once", action="store_true", help="Render one frame and exit.")
    parser.add_argument("--show-current", action="store_true", help="Read last confirmed physical LCD frame without I2C access.")
    parser.add_argument("--compact-history", action="store_true", help="Atomically trim oversized LCD history without I2C access.")
    parser.add_argument("--json", action="store_true", help="JSON output with --show-current.")
    parser.add_argument("--dry-run", action="store_true", help="Print selected frame instead of writing LCD/fallback output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.lock_dir = parse_lock_dirs(args.lock_dir)
    if args.show_current:
        return Runner.show_current(as_json=args.json)
    if args.compact_history:
        kept = compact_history()
        print(f"LCD history compacted: kept {kept} entries" if kept else "LCD history is already within its limit")
        return 0
    if args.json:
        parser.error("--json requires --show-current")
    runner = Runner(args)
    if args.once:
        if not args.dry_run:
            runner.setup()
        return runner.run_once()
    return runner.run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
