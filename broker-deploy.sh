#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
[ "$#" -eq 0 ] || exit 2
exec python3 "$ROOT/scripts/deployment_lock.py" broker
