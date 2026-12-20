#!/usr/bin/env python3
"""Opt-in immutable MCP release installer; never activates or publishes a provider."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

# The shared preflight module resides in the checkout, not the provider release.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deployment_lock import LockBusy, owner_lock
import release_preflight as pre


def install(source, releases, revision):
    """Retain the installer callable while delegating all staging to preflight."""
    return pre.prepare_mcp(Path(os.path.abspath(source)), Path(releases), revision)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--releases", required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    try:
        home = Path.home()
        releases = Path(args.releases)
        if releases != pre.canonical_paths(home)[0] / "mcp-releases":
            raise ValueError("MCP releases must use the canonical owner directory")
        pre.owner_path(home, releases)
        source = Path(os.path.abspath(args.source))
        if pre.checkout(source) != args.revision:
            raise ValueError("revision_mismatch")
        # Revalidate checkout and destinations while holding the same owner
        # transaction; direct CLI invocation still serializes with the broker.
        with owner_lock(home):
            print("installed" if install(source, releases, args.revision) else "unchanged")
    except LockBusy as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(pre.report_failure("MCP staging", exc)) from exc


if __name__ == "__main__":
    main()
