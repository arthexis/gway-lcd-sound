"""Opt-in local operator-request notifier and single-choice LCD modal.

The existing LCD broker owns all GPIO and display writes. The GWay Remote
CLI owns HTTPS authentication and authoritative answer validation. The ordinary Feed identity can be used for its own questions when explicitly
allowed by Watchtower policy. Replies are guidance, not security approvals.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time
import unicodedata

from lcd_engine.interaction_host import MAX_PACKET, VERSION, encode, socket_path

REMOTE = "/usr/local/bin/gway-remote"
ACTION = "operator-requests.reply"
CONFIG = Path.home() / ".config/gway-lcd-sound/operator-responder.json"
POLL = 30
TTL = 45
ID = re.compile(r"[a-f0-9]{32}\Z")
CHOICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
TERMINAL = {"answered", "expired", "cancelled"}


def private_config(path):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
            raise ValueError("private responder configuration required")
        config = json.loads(handle.read(4097))
    if type(config) is not dict or config.get("role") != "responder":
        raise ValueError("dedicated responder configuration required")
    return path


def call(config, *args):
    path = Path(config)
    if path == CONFIG and not path.exists() and not path.is_symlink():
        # Reuse existing Feed producer; Watchtower limits local replies to its own requests.
        options = ["--local-reply"]
    else:
        options = ["--config", str(private_config(path))]
    result = subprocess.run([REMOTE, "request", *options, *args],
                            stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=15, check=False)
    if result.returncode or len(result.stdout) > 1024 * 1024:
        raise ValueError("operator request unavailable")
    value = json.loads(result.stdout)
    if type(value) is not dict:
        raise ValueError("invalid operator receipt")
    return value


def display(text):
    """LCD broker permits printable ASCII, not arbitrary control characters."""
    if type(text) is not str:
        raise ValueError("invalid LCD text")
    value = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "".join(c if 32 <= ord(c) <= 126 else " " for c in value).strip()[:128] or "?"


def request(record):
    r = record.get("request")
    if (type(r) is not dict or not isinstance(r.get("id"), str) or not ID.fullmatch(r["id"])
            or record.get("state") not in TERMINAL | {"pending"}
            or type(r.get("title")) is not str or type(r.get("question")) is not str
            or type(r.get("multiple")) is not bool or type(r.get("allow_text")) is not bool):
        raise ValueError("invalid request")
    expires = datetime.fromisoformat(r["expires_at"].replace("Z", "+00:00"))
    if expires.tzinfo is None:
        raise ValueError("invalid expiry")
    choices = r.get("choices")
    if type(choices) is not list or len(choices) > 8:
        raise ValueError("invalid choices")
    keys = set()
    for choice in choices:
        if (type(choice) is not dict or set(choice) != {"id", "label"}
                or not isinstance(choice["id"], str) or not CHOICE.fullmatch(choice["id"])
                or choice["id"] in keys or type(choice["label"]) is not str
                or not choice["label"].strip()):
            raise ValueError("invalid choice")
        keys.add(choice["id"])
    return r


def live(record, now=None):
    r = request(record)
    return (record["state"] == "pending" and
            datetime.fromisoformat(r["expires_at"].replace("Z", "+00:00"))
            > (now or datetime.now(timezone.utc)))


def physical_choices(r):
    # Never silently truncate an answer label or conflate transliterations.
    # Complex, multiline, non-ASCII or oversized labels are Android-only.
    labels = [choice["label"] for choice in r["choices"]]
    return (not r["multiple"] and bool(labels)
            and all(len(s) <= 128 and s == display(s) for s in labels)
            and len(set(labels)) == len(labels)
            and all(len(r[key]) <= 128 and r[key] == display(r[key]) for key in ("title", "question")))


class Broker:
    def __init__(self, conn):
        self.conn = conn
        self.events = []

    def receive(self):
        raw = self.conn.recv(MAX_PACKET + 1)
        if not raw or len(raw) > MAX_PACKET:
            raise ValueError("LCD broker disconnected")
        msg = json.loads(raw)
        if type(msg) is not dict or msg.get("version") != VERSION:
            raise ValueError("invalid LCD packet")
        return msg

    def operation(self, op, **fields):
        packet = encode({"version": VERSION, "op": op, **fields})
        timeout = self.conn.gettimeout()
        deadline = time.monotonic() + 3
        try:
            self.conn.settimeout(3)
            self.conn.sendall(packet)
            # IPC can interleave events and responses. Do not drop terminal events.
            for _ in range(32):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.conn.settimeout(remaining)
                msg = self.receive()
                if msg.get("type") == "response":
                    if msg.get("ok") is not True or msg.get("op") != op:
                        raise ValueError("LCD operation rejected")
                    return msg
                self.events.append(msg)
            raise ValueError("LCD response unavailable")
        finally:
            self.conn.settimeout(timeout)

    def event(self):
        return self.events.pop(0) if self.events else self.receive()


def cue():
    try:
        # Release-owned local sound engine, not a configured remote route.
        subprocess.run(["bash", str(Path(__file__).with_name("sound.sh")),
                        "--source", "operator-requests", "--event", "question"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


class Panel:
    """Single selected option, separate confirmation. No implicit default."""
    def __init__(self, record):
        self.record = record
        self.request = request(record)
        if not live(record) or not physical_choices(self.request):
            raise ValueError("answer on Android")
        self.page = -1
        self.confirm = False

    @property
    def choice(self):
        return self.request["choices"][self.page] if self.page >= 0 else None

    def lines(self):
        if self.page < 0:
            return [display(self.request["title"]), display(self.request["question"])]
        if self.confirm:
            return ["HOLD TO CONFIRM", self.choice["label"]]
        return ["CHOICE %d/%d" % (self.page + 1, len(self.request["choices"])), self.choice["label"]]

    def gesture(self, kind):
        if kind == "short":
            if self.confirm:
                self.confirm = False
            else:
                self.page = (self.page + 1) % (len(self.request["choices"]) + 1)
                if self.page == len(self.request["choices"]):
                    self.page = -1
            return None
        if kind == "long" and self.choice is not None:
            if self.confirm:
                return self.choice["id"]
            self.confirm = True
        return None


def submit(config, panel, selected, *, client=call):
    r = panel.request
    if not panel.confirm or panel.choice is None or panel.choice["id"] != selected:
        raise ValueError("confirmation required")
    # A stale LCD frame cannot authorize a changed request or a closed one.
    current = client(config, "get", r["id"])
    if not live(current) or request(current) != r:
        return "NO LONGER OPEN"
    receipt_id = hashlib.sha256(("lcd:" + r["id"] + ":" + selected).encode()).hexdigest()[:32]
    try:
        result = client(config, "answer", r["id"], "--id", receipt_id, "--select", selected)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        # The POST could have committed. Never try another answer or new ID.
        result = client(config, "get", r["id"])
    if request(result) != r:
        return "REPLY UNCONFIRMED"
    if (result["state"] == "answered" and result.get("answer") ==
            {"id": receipt_id, "selected": [selected], "text": None}):
        return "ANSWER ACCEPTED"
    if result["state"] in TERMINAL:
        return "NO LONGER OPEN"
    return "REPLY UNCONFIRMED"


def modal(broker, config, event, records, *, client=call):
    args = event.get("args")
    rid = args.get("request_id") if type(args) is dict else None
    if event.get("action") != ACTION:
        return
    if type(rid) is not str or rid not in records:
        broker.operation("complete", invocation_id=event["invocation_id"])
        return
    try:
        panel = Panel(records[rid])
    except (ValueError, TypeError, KeyError):
        broker.operation("complete", invocation_id=event["invocation_id"])
        return
    response = broker.operation("claim", invocation_id=event["invocation_id"], lines=panel.lines())
    token = response["token"]
    try:
        while True:
            msg = broker.event()
            if msg.get("type") == "terminal":
                return
            if msg.get("type") != "gesture":
                continue
            selected = panel.gesture(msg.get("gesture"))
            if selected is None:
                broker.operation("render", token=token, lines=panel.lines())
                continue
            # Once the confirmed long release is delivered, it commits the
            # selected reply; a later cancel cannot undo an accepted POST.
            broker.operation("render", token=token, lines=["SENDING REPLY", "PLEASE WAIT"])
            if any(e.get("type") == "terminal" for e in broker.events):
                return
            try:
                result = submit(config, panel, selected, client=client)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                result = "REPLY UNCONFIRMED"
            broker.operation("render", token=token, lines=[result, "CHECK ANDROID"])
            # Leave receipt visible until the next physical gesture or timeout.
            while True:
                msg = broker.event()
                if msg.get("type") in ("gesture", "terminal"):
                    return
    finally:
        try:
            broker.operation("release", token=token)
        except (OSError, ValueError, TypeError):
            pass


def poll(broker, config, previous, *, allow_answer=False, client=call, play=cue):
    page = client(config, "pending", "--limit", "20")
    items = page.get("items")
    if type(items) is not list or len(items) > 20:
        raise ValueError("invalid pending list")
    records = {}
    for item in items:
        if live(item):
            r = request(item)
            if r["id"] in records:
                raise ValueError("duplicate request")
            records[r["id"]] = item
    # Show one generic alert, not question contents, on the idle display.
    if records:
        rid = next(iter(records))
        action = {}
        if allow_answer and physical_choices(request(records[rid])):
            action = {"action": {"id": ACTION, "args": {"request_id": rid}}}
        broker.operation("publish", message_id="operator-requests", lines=[
            "OPERATOR QUESTION", "HOLD FOR REPLY" if action else "ANSWER IN ANDROID"],
            ttl_seconds=TTL, priority="normal", dismissible=True, **action)
        if set(records) - previous:
            play()
    return records


def serve(config, allow_answer):
    path = Path(config)
    if path != CONFIG or path.exists() or path.is_symlink():
        private_config(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
        conn.settimeout(3)
        conn.connect(str(socket_path()))
        broker = Broker(conn)
        if allow_answer:
            broker.operation("register", action=ACTION)
        previous = set()
        records = {}
        next_poll = 0
        while True:
            if time.monotonic() >= next_poll:
                try:
                    records = poll(broker, config, previous, allow_answer=allow_answer)
                    previous = set(records)
                except (ValueError, TypeError, KeyError, subprocess.SubprocessError):
                    # Preserve previous IDs to avoid an audio storm after a
                    # transient failure. Stale generic notices expire by TTL.
                    records = {}
                next_poll = time.monotonic() + POLL
            conn.settimeout(max(0.1, min(3, next_poll - time.monotonic())))
            try:
                event = broker.event()
            except socket.timeout:
                continue
            if allow_answer and event.get("type") == "invoke":
                conn.settimeout(305)
                modal(broker, config, event, records)
                conn.settimeout(3)
                next_poll = 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--allow-answer", action="store_true",
                        help="Enable physical single-choice replies on a trusted operator console")
    args = parser.parse_args(argv)
    try:
        serve(args.config, args.allow_answer)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("LCD operator requests unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
