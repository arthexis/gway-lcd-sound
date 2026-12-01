#!/usr/bin/env python3
"""Local producer CLI for LCD interaction v1; no hardware access."""
from __future__ import annotations

import argparse
import json
import socket
import sys

from lcd_engine.interaction_host import MAX_PACKET, VERSION, encode, socket_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status")
    publish = commands.add_parser("publish")
    publish.add_argument("message", help="JSON message, or - to read bounded stdin")
    args = parser.parse_args(argv)
    try:
        fields = {}
        if args.op == "publish":
            raw = sys.stdin.buffer.read(MAX_PACKET + 1) if args.message == "-" else args.message.encode()
            if len(raw) > MAX_PACKET:
                raise ValueError("message exceeds limit")
            fields = json.loads(raw)
            if type(fields) is not dict or "op" in fields or "version" in fields:
                raise ValueError("expected a message object without protocol fields")
        packet = encode({"version": VERSION, "op": args.op, **fields})
        if len(packet) > MAX_PACKET:
            raise ValueError("message exceeds limit")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(3)
            client.connect(str(socket_path()))
            client.sendall(packet)
            raw = client.recv(MAX_PACKET + 1)
        if not raw or len(raw) > MAX_PACKET:
            raise ValueError("invalid broker response")
        response = json.loads(raw)
        print(json.dumps(response, sort_keys=True))
        return 0 if response.get("ok") is True else 1
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(f"LCD interaction unavailable: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
