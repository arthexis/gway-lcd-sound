"""Host-local LCD interaction broker. GPIO edges and IPC share one event loop.

The LCD runner remains the sole renderer. The broker owns gestures, generation
bindings, bounded messages and modal leases. No application code runs here.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import fcntl
import json
import logging
from contextlib import suppress
import os
from pathlib import Path
import queue
import re
import selectors
import signal
import socket
import stat
import struct
import subprocess
import threading
import time
from secrets import token_urlsafe

from .input_gpio import EdgeGPIO
from .interaction import Interaction
from .agentops import START, STOP

VERSION = 1
MAX_PACKET = 16384
MAX_CLIENTS = 16
MAX_MESSAGES = 32
MAX_ARGS = 4096
MAX_TTL = 3600
CLAIM_SECONDS = 5
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
PRIORITY = {"critical": 0, "error": 1, "important": 2, "normal": 3, "info": 3}
CUES = {"pressed": "button", "long-armed": "button-long",
        "cancel-threshold": "button-cancel"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def identifier(value):
    if type(value) is not str or not ID.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def lines(value):
    if (type(value) is not list or len(value) != 2 or
            any(type(line) is not str or len(line) > 128 or
                any(not 32 <= ord(ch) <= 126 for ch in line) for line in value)):
        raise ValueError("expected two printable ASCII LCD lines (max 128 chars each)")
    return tuple(value)


def socket_path():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return runtime / "gway-lcd-interaction" / "broker.sock"


def load_registry(path):
    """Operator-controlled, same-service-UID trust boundary; no executable data."""
    if path is None:
        return {}
    path = Path(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
                   "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_mode & 0o022 or info.st_size > MAX_PACKET):
            raise ValueError("unsafe action registry")
        raw = stream.read(MAX_PACKET + 1)
    if len(raw) > MAX_PACKET:
        raise ValueError("oversized action registry")
    value = json.loads(raw)
    if (type(value) is not dict or set(value) != {"version", "actions"}
            or type(value["version"]) is not int or value["version"] != VERSION
            or type(value["actions"]) is not dict or len(value["actions"]) > 32):
        raise ValueError("invalid action registry")
    for action, schema in value["actions"].items():
        identifier(action)
        if (action.startswith("base.") or type(schema) is not dict or len(schema) > 16
                or any(not ID.fullmatch(key) or kind not in ("string", "integer", "boolean")
                       for key, kind in schema.items())):
            raise ValueError("invalid action argument schema")
    return value["actions"]


def validate_args(registry, action, args):
    identifier(action)
    if action not in registry:
        raise ValueError("action not authorized")
    schema = registry[action]
    if type(args) is not dict or set(args) != set(schema):
        raise ValueError("invalid action argument keys")
    for key, kind in schema.items():
        value = args[key]
        if kind == "string" and type(value) is str and len(value.encode("utf-8")) <= 256:
            continue
        if kind == "integer" and type(value) is int and -(2**31) <= value < 2**31:
            continue
        if kind == "boolean" and type(value) is bool:
            continue
        raise ValueError("invalid action argument value")
    if len(encode(args)) > MAX_ARGS:
        raise ValueError("action arguments too large")
    return dict(args)


@dataclass(frozen=True)
class Screen:
    key: str
    lines: tuple[str, str]
    kind: str
    dismissible: bool = True
    action: str | None = None
    args: dict | None = None
    pages: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Message:
    message_id: str
    screen: Screen
    expires: float
    priority: int
    sequence: int


@dataclass
class Invocation:
    id: str
    peer: socket.socket
    screen_key: str
    expires: float


class Broker:
    def __init__(self, path, registry, *, sound=None, clock=time.monotonic):
        self.path = Path(path)
        self.registry = registry
        self.sound = sound
        self.clock = clock
        self.state = Interaction()
        self.lock = threading.RLock()
        self.redraw = threading.Event()
        self.stop = threading.Event()
        self.edges = queue.Queue(maxsize=32)
        self.overflow = threading.Event()
        self.cues = queue.Queue(maxsize=3)
        self.confirmed_since = None
        self.confirmed = None
        self.messages = OrderedDict()
        self.sequence = 0
        self.handlers = {}
        self.peers = set()
        self.pending = None
        self.owner = None
        self.modal_lines = None
        self.modal_pages = ()
        self.modal_page = 0
        self.shorts = deque(maxlen=16)
        self.base_actions = deque(maxlen=4)
        self.last_gesture = None
        self.last_feedback = None
        self.press_count = 0
        self.selector = None
        self.listener = None
        self.wake_in = self.wake_out = None
        self.lock_fd = None
        self.gpio = None
        self.thread = self.audio_thread = None
        self.bound = False
        self.ignore_until_release = False

    def start(self, *, gpio_chip=None, gpio_pin=17):
        try:
            root = self.path.parent
            root.mkdir(mode=0o700, exist_ok=True)
            info = root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise PermissionError("unsafe interaction socket directory")
            self.lock_fd = os.open(root / "broker.lock",
                                   os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            lock_info = os.fstat(self.lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.getuid()
                    or lock_info.st_mode & 0o077):
                raise PermissionError("unsafe interaction socket lock")
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.path.exists() or self.path.is_symlink():
                info = self.path.lstat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                    raise PermissionError("unsafe interaction socket path")
                self.path.unlink()
            self.selector = selectors.DefaultSelector()
            self.wake_in, self.wake_out = socket.socketpair()
            for sock in (self.wake_in, self.wake_out):
                sock.setblocking(False)
            self.selector.register(self.wake_in, selectors.EVENT_READ, "wake")
            self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.listener.bind(str(self.path))
            self.bound = True
            self.path.chmod(0o600)
            self.listener.listen(MAX_CLIENTS)
            self.listener.setblocking(False)
            self.selector.register(self.listener, selectors.EVENT_READ, "accept")
            if gpio_chip is not None:
                self.gpio = EdgeGPIO(gpio_chip, gpio_pin)
                self.selector.register(self.gpio, selectors.EVENT_READ, "gpio")
            self.audio_thread = threading.Thread(target=self._audio, daemon=True)
            self.audio_thread.start()
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        except Exception:
            self.close()
            raise

    def close(self):
        self.stop.set()
        self._wake()
        self.redraw.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.gpio:
            try:
                self.gpio.close()
            except Exception:
                pass
            self.gpio = None
        if self.audio_thread:
            try:
                self.cues.put_nowait(None)
            except queue.Full:
                pass
            self.audio_thread.join(timeout=2)
        for peer in tuple(self.peers):
            peer.close()
        for sock in (self.listener, self.wake_in, self.wake_out):
            if sock is not None:
                sock.close()
        if self.selector is not None:
            self.selector.close()
        if self.bound:
            self.path.unlink(missing_ok=True)
            self.bound = False
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def _wake(self):
        if self.wake_out:
            try:
                self.wake_out.send(b"x")
            except (BlockingIOError, OSError):
                pass

    def edge(self, pressed):
        """Called by the debounced GPIO callback; no hardware or IPC work here."""
        try:
            self.edges.put_nowait((pressed, self.clock()))
        except queue.Full:
            self.overflow.set()
        self._wake()

    def wait_render(self, seconds):
        self.redraw.wait(seconds)
        self.redraw.clear()

    def invalidate(self, next_key=None):
        with self.lock:
            if self.confirmed and self.confirmed.key != next_key:
                self.confirmed = None
                self.pending = None

    def confirm(self, screen):
        with self.lock:
            if self.confirmed and self.confirmed.key != screen.key:
                self.pending = None
            # Repainting the same logical frame does not change its binding.
            if self.confirmed is None or self.confirmed.key != screen.key:
                self.confirmed_since = self.clock()
            self.confirmed = screen

    def frozen(self):
        with self.lock:
            return bool(self.confirmed and not self.state.modal and
                        (self.state.held or self.pending))

    def take_shorts(self):
        with self.lock:
            result = tuple(self.shorts)
            self.shorts.clear()
            return result

    def take_base_actions(self):
        with self.lock:
            result = tuple(self.base_actions)
            self.base_actions.clear()
            return result

    def _prune(self, now):
        expired = [key for key, msg in self.messages.items() if msg.expires <= now]
        for key in expired:
            del self.messages[key]
        if expired:
            self.redraw.set()
        if self.pending and (self.pending.expires <= now or not any(
                msg.screen.key == self.pending.screen_key for msg in self.messages.values())):
            self.pending = None
            self.redraw.set()

    def selected_message(self):
        with self.lock:
            self._prune(self.clock())
            return min(self.messages.values(),
                       key=lambda msg: (msg.priority, msg.sequence), default=None)

    def modal_screen(self):
        with self.lock:
            if not self.state.modal or self.modal_lines is None:
                return None
            # Token never becomes a frame identity, history field or log entry.
            return Screen("modal", self.modal_lines, "modal", False)

    def _send(self, peer, value):
        try:
            packet = encode({"version": VERSION, **value})
            if len(packet) > MAX_PACKET or peer.send(packet) != len(packet):
                raise OSError("invalid response length")
            return True
        except (OSError, ValueError):
            self._disconnect(peer)
            return False

    def _disconnect(self, peer):
        if peer not in self.peers:
            return
        self.peers.remove(peer)
        try:
            self.selector.unregister(peer)
        except (KeyError, ValueError):
            pass
        peer.close()
        for action, handler in tuple(self.handlers.items()):
            if handler is peer:
                del self.handlers[action]
        if self.pending and self.pending.peer is peer:
            self.pending = None
        if self.owner is peer and self.state.modal:
            decision = self.state.close(self.state.modal.token, reason="owner-lost")
            self._finish(decision)
        self.redraw.set()

    def _finish(self, decision):
        if not decision:
            return
        owner = self.owner
        self.owner = None
        self.modal_lines = None
        self.modal_pages = ()
        self.modal_page = 0
        self.confirmed = None
        self.pending = None
        self.last_gesture = decision.kind
        if owner in self.peers:
            self._send(owner, {"type": "terminal", "reason": decision.kind})
        self.redraw.set()

    def _decision(self, decision, now):
        if decision is None:
            return
        self.last_gesture = decision.kind
        self.redraw.set()
        if decision.kind in ("cancel", "timeout", "owner-lost", "exit"):
            self._finish(decision)
            return
        if decision.token:
            if not self.state.owns(decision.token):
                return
            if self.owner in self.peers:
                self._send(self.owner, {"type": "gesture", "gesture": decision.kind})
            elif self.modal_pages:
                if decision.kind == "long":
                    self._finish(self.state.close(decision.token))
                else:
                    self.modal_page = (self.modal_page + 1) % len(self.modal_pages)
                    self.modal_lines = self.modal_pages[self.modal_page]
            return
        screen = self.confirmed
        if screen is None or screen.key != decision.screen_id:
            return
        if screen.kind == "app" and not any(
                msg.screen.key == screen.key and msg.expires > now
                for msg in self.messages.values()):
            return
        if (decision.kind == "long" and
                ((screen.kind == "normal" and screen.action == START) or
                 (screen.kind == "voice" and screen.action == STOP))) or (
                decision.kind == "cancel-base" and screen.kind == "voice"
                and screen.action == STOP):
            if screen.action not in self.base_actions:
                self.base_actions.append(screen.action)
            self.confirmed = None
            return
        if decision.kind == "cancel-base":
            return
        if decision.kind == "short":
            if not screen.dismissible:
                return
            if screen.kind == "app":
                for key, msg in tuple(self.messages.items()):
                    if msg.screen.key == screen.key:
                        del self.messages[key]
            else:
                self.shorts.append(screen)
            self.confirmed = None
            self.pending = None
        elif screen.pages:
            self.state.acquire(now)
            self.modal_pages = screen.pages
            self.modal_page = 0
            self.modal_lines = screen.pages[0]
            self.confirmed = None
        elif screen.action and not self.pending:
            peer = self.handlers.get(screen.action)
            if peer in self.peers:
                pending = Invocation(token_urlsafe(24), peer, screen.key, now + CLAIM_SECONDS)
                self.pending = pending
                if not self._send(peer, {"type": "invoke", "invocation_id": pending.id,
                                         "action": screen.action, "args": screen.args or {}}):
                    self.pending = None

    def _feedback(self, at):
        # A delayed timer can cross multiple thresholds. Retain the latest
        # audible cue rather than emitting a burst that no longer reflects input.
        feedback = self.state.take_feedback()
        for cue in feedback:
            self.last_feedback = cue
            if cue == "pressed":
                self.press_count += 1
        if feedback:
            try:
                self.cues.put_nowait((CUES[feedback[-1]], at))
            except queue.Full:
                pass

    def _audio(self):
        while not self.stop.is_set():
            item = self.cues.get()
            if item is None or self.stop.is_set():
                return
            cue, at = item
            if self.sound is None or self.clock() - at > .35:
                continue
            process = None
            try:
                process = subprocess.Popen([str(self.sound), cue], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           start_new_session=True,
                                           env={**os.environ, "NODE_SOUND_GPIO_WAIT_SECONDS": ".2"})
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                # The Bash engine has child processes: terminate only our cue
                # process group so stale feedback cannot play after an alert.
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                except ProcessLookupError:
                    process.wait()
            except OSError:
                pass

    def _disable_gpio(self, error):
        """Retire the failed line once, preserving IPC and modal ownership."""
        gpio, self.gpio = self.gpio, None
        with suppress(KeyError, ValueError, OSError):
            self.selector.unregister(gpio)
        with suppress(OSError):
            gpio.close()
        # drain() may already have queued part of a malformed batch.
        self.overflow.clear()
        with suppress(queue.Empty):
            while True:
                self.edges.get_nowait()
        self.state.discard_press()
        self.redraw.set()
        logging.getLogger(__name__).error(
            "lcd-gpio-input-disabled pin=%s error=%s errno=%s detail=%s",
            gpio.pin, type(error).__name__, error.errno, error)

    def _drain_edges(self):
        if self.overflow.is_set():
            self.overflow.clear()
            if self.state.modal:
                self._finish(self.state.close(self.state.modal.token, reason="owner-lost"))
            self.state = Interaction()
            self.ignore_until_release = True
        while True:
            try:
                pressed, at = self.edges.get_nowait()
            except queue.Empty:
                break
            if self.ignore_until_release:
                if not pressed:
                    self.ignore_until_release = False
                continue
            # The renderer or IPC can win the lock after an edge was queued.
            # Never bind that press to a later frame or a replacement owner.
            # Releases still need to unwind held or consumed gestures.
            if pressed:
                if self.state.modal:
                    if at < self.state.modal.acquired_at:
                        continue
                elif self.confirmed and at < self.confirmed_since:
                    continue
            key = self.confirmed.key if self.confirmed else None
            decision = (self.state.press(at, key, cancel_base=bool(
                self.confirmed and self.confirmed.kind == "voice" and
                self.confirmed.action == STOP)) if pressed else self.state.release(at, key))
            self._decision(decision, at)
            self._feedback(at)
            self.redraw.set()

    def _accept(self):
        peer, _ = self.listener.accept()
        peer.setblocking(False)
        try:
            _pid, uid, _gid = struct.unpack("3i", peer.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if uid != os.getuid() or len(self.peers) >= MAX_CLIENTS:
                peer.close()
                return
            self.peers.add(peer)
            self.selector.register(peer, selectors.EVENT_READ, "peer")
        except OSError:
            peer.close()

    def _request(self, peer, doc, now):
        if (type(doc) is not dict or type(doc.get("version")) is not int
                or doc["version"] != VERSION or type(doc.get("op")) is not str):
            raise ValueError("invalid protocol version or operation")
        op = doc["op"]
        allowed = {
            "status": set(),
            "register": {"action"},
            "publish": {"message_id", "lines", "ttl_seconds", "priority", "dismissible", "action"},
            "claim": {"invocation_id", "lines"},
            "complete": {"invocation_id"},
            "render": {"token", "lines"},
            "release": {"token"},
        }
        if op not in allowed or set(doc) - allowed[op] - {"version", "op"}:
            raise ValueError("invalid operation fields")
        if op == "status":
            return {"gpio": self.gpio is not None, "modal": self.state.modal is not None,
                    "queued": len(self.messages), "registered": sorted(self.handlers),
                    "last_gesture": self.last_gesture,
                    "last_feedback": self.last_feedback, "press_count": self.press_count,
                    "screen_kind": self.confirmed.kind if self.confirmed else None}
        if op == "register":
            action = identifier(doc.get("action"))
            if action not in self.registry or self.handlers.get(action, peer) is not peer:
                raise ValueError("action unavailable")
            self.handlers[action] = peer
            return {}
        if op == "publish":
            message_id = identifier(doc.get("message_id"))
            frame = lines(doc.get("lines"))
            ttl = doc.get("ttl_seconds", 30)
            priority = doc.get("priority", "normal")
            dismissible = doc.get("dismissible", True)
            if (type(ttl) is not int or not 1 <= ttl <= MAX_TTL or
                    type(priority) is not str or priority not in PRIORITY or
                    type(dismissible) is not bool):
                raise ValueError("invalid message lifetime/priority")
            action = doc.get("action")
            args = None
            if action is not None:
                if type(action) is not dict or set(action) != {"id", "args"}:
                    raise ValueError("invalid action metadata")
                action_id = identifier(action["id"])
                args = validate_args(self.registry, action_id, action["args"])
                if action_id not in self.handlers:
                    raise ValueError("action handler unavailable")
            else:
                action_id = None
            if message_id not in self.messages and len(self.messages) >= MAX_MESSAGES:
                raise ValueError("message queue full")
            self.sequence += 1
            screen = Screen("app:" + token_urlsafe(18), frame, "app",
                            dismissible, action_id, args)
            old = self.messages.get(message_id)
            if old and self.pending and self.pending.screen_key == old.screen.key:
                self.pending = None
            self.messages[message_id] = Message(message_id, screen, now + ttl,
                                                PRIORITY[priority], self.sequence)
            self.redraw.set()
            return {"generation": screen.key}
        if op in ("claim", "complete"):
            pending = self.pending
            if (not pending or pending.peer is not peer or doc.get("invocation_id") != pending.id
                    or pending.expires <= now or self.state.modal or
                    self.confirmed is None or self.confirmed.key != pending.screen_key):
                raise ValueError("stale or unauthorized invocation")
            if not any(msg.screen.key == pending.screen_key and msg.expires > now
                       for msg in self.messages.values()):
                raise ValueError("expired invocation screen")
            if op == "complete":
                self.pending = None
                self.redraw.set()
                return {}
            frame = lines(doc.get("lines"))
            token = self.state.acquire(now)
            self.owner = peer
            self.modal_lines = frame
            self.pending = None
            self.confirmed = None
            self.redraw.set()
            return {"token": token}
        token = doc.get("token")
        if type(token) is not str or self.owner is not peer or not self.state.owns(token):
            if op == "release":
                return {"released": False}
            raise ValueError("stale or unauthorized modal token")
        if op == "render":
            self.modal_lines = lines(doc.get("lines"))
            self.redraw.set()
            return {}
        # The asynchronous terminal event can precede this operation's response.
        self._finish(self.state.close(token))
        return {"released": True}

    def _read(self, peer, now):
        try:
            packet = peer.recv(MAX_PACKET + 1)
            if not packet:
                self._disconnect(peer)
                return
            if len(packet) > MAX_PACKET:
                raise ValueError("packet exceeds limit")
            doc = json.loads(packet, parse_constant=lambda _v: None)
            self._prune(now)
            result = self._request(peer, doc, now)
            self._send(peer, {"type": "response", "op": doc["op"], "ok": True, **result})
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            self._send(peer, {"type": "response", "ok": False, "error": "invalid or unauthorized request"})
        except OSError:
            self._disconnect(peer)

    def _run(self):
        try:
            while not self.stop.is_set():
                with self.lock:
                    now = self.clock()
                    deadlines = [self.state.deadline,
                                 self.pending.expires if self.pending else None]
                    deadlines.extend(msg.expires for msg in self.messages.values())
                    deadline = min((value for value in deadlines if value is not None), default=None)
                timeout = None if deadline is None else max(0, deadline - now)
                ready = self.selector.select(timeout)
                with self.lock:
                    # A queued release must precede the hold deadline, even
                    # when IPC and both edges arrive in the same selector turn.
                    if any(key.data == "gpio" for key, _ in ready):
                        try:
                            self.gpio.drain(self.edges, self.overflow)
                        except OSError as error:
                            self._disable_gpio(error)
                        except queue.Full:
                            self.overflow.set()
                    self._drain_edges()
                    now = self.clock()
                    self._decision(self.state.advance(now), now)
                    self._feedback(now)
                    self._prune(now)
                    for key, _ in ready:
                        if key.data == "wake":
                            try:
                                self.wake_in.recv(4096)
                            except BlockingIOError:
                                pass
                        elif key.data == "accept":
                            try:
                                self._accept()
                            except BlockingIOError:
                                pass
                        elif key.fileobj in self.peers:
                            self._read(key.fileobj, self.clock())
        finally:
            with self.lock:
                if self.state.modal:
                    self._finish(self.state.close(self.state.modal.token, reason="owner-lost"))
                self.confirmed = None
                self.pending = None
                self.redraw.set()
