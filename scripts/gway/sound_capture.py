"""Local-only CLI for explicitly requested finite sound capture."""
import argparse
import json
import subprocess
from sound_engine.capture import record, recordings, sources


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gway-lcd-sound sound")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("sources")
    commands.add_parser("recordings")
    capture = commands.add_parser("record")
    capture.add_argument("--source", required=True)
    capture.add_argument("--seconds", type=int, required=True)
    capture.add_argument("--name", default="inspection")
    capture.add_argument("--rate", type=int, default=16000)
    capture.add_argument("--channels", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        if args.command == "sources":
            result = {"sources": sources()}
        elif args.command == "recordings":
            result = recordings()
        else:
            result = record(args.source, args.seconds, rate=args.rate,
                            channels=args.channels, name=args.name)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
