#!/usr/bin/env bash
set -euo pipefail

cleanup_gpio() {
  if command -v pinctrl >/dev/null 2>&1; then
    python3 -m sound_gpio_lock "${NODE_SOUND_GPIO_PIN:-${GWAY_SOUND_GPIO_PIN:-18}}" >/dev/null 2>&1 || true
  fi
}

script_dir="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
export PYTHONPATH="$script_dir${PYTHONPATH:+:$PYTHONPATH}"
if [[ "${1:-}" == "status" ]]; then
  exec python3 -m sound_engine.mute "$@"
fi
file_mode=0
for arg in "$@"; do
  if [[ "$arg" == "--file" || "$arg" == --file=* ]]; then file_mode=1; break; fi
done
# Listing and previews must not touch GPIO, including the EXIT cleanup.
read_only=0
if [[ "$#" == 0 || "${1:-}" == "list" || "${1:-}" == "ls" ]]; then read_only=1; fi
for arg in "$@"; do
  case "$arg" in --dry-run|--resolve|--list-motifs|--help|-h) read_only=1 ;; esac
done
if [[ "$file_mode" == 0 && "$read_only" == 0 ]]; then trap cleanup_gpio EXIT; fi

if [[ "${1:-}" == "mute" || "${1:-}" == "unmute" || "${1:-}" == "toggle" ]]; then
  if [[ "${2:-}" == "--json" ]]; then
    bash "$script_dir/gway-toggle-gpio-sound-mute" "$1" >/dev/null
    exec python3 -m sound_engine.mute status --json
  fi
  [[ $# == 1 ]] || { echo "sound: unexpected arguments" >&2; exit 2; }
  exec bash "$script_dir/gway-toggle-gpio-sound-mute" "$1"
fi
# The EXIT trap owns fallback GPIO cleanup; never run it for read-only or file modes.
python3 -m sound_engine.cli "$@"
