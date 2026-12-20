#!/usr/bin/env bash
# Explicit fail-forward local sound adoption; never changes system-owned sound.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec python3 "$ROOT/scripts/sound_adoption.py" "$@"
