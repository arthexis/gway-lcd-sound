#!/usr/bin/env bash
# Install host-local LCD Sound without root privileges.
# A versioned release is activated by an atomic current-symlink replacement.
set -euo pipefail

usage() {
  echo "Usage: $0 install|verify|rollback [--no-restart]" >&2
  exit 2
}

locked=0
if [[ "${1:-}" == --locked ]]; then
  shift
  locked=1
fi
action="${1:-}"
[[ "$action" == install || "$action" == verify || "$action" == rollback ]] || usage
restart=1
[[ "${2:-}" == --no-restart ]] && restart=0
[[ -z "${2:-}" || "${2:-}" == --no-restart ]] || usage
[[ "$#" -le 2 ]] || usage

# Share the owner lock with Ansible and the broker; never trust a marker alone.
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
lock_helper="$source_dir/scripts/deployment_lock.py"
if (( ! locked )); then
  exec python3 "$lock_helper" run -- bash "$0" --locked "$@"
fi
python3 "$lock_helper" verify
prefix="${GWAY_LCD_SOUND_PREFIX:-$HOME/.local/share/gway-lcd-sound}"
bin_dir="${GWAY_LCD_SOUND_BIN_DIR:-$HOME/.local/bin}"
previous="$prefix/previous"
releases="$prefix/releases"
unit_dir="${GWAY_LCD_SOUND_UNIT_DIR:-$HOME/.config/systemd/user}"
man_dir="${GWAY_LCD_SOUND_MAN_DIR:-$HOME/.local/share/man/man1}"
preflight="$source_dir/scripts/release_preflight.py"
preflight_args=(inspect --home "$HOME" --prefix "$prefix" --bin-dir "$bin_dir" --unit-dir "$unit_dir" --man-dir "$man_dir")
if [[ "$action" == install ]]; then preflight_args+=(--source "$source_dir" --expected-source "$source_dir"); fi
preflight_result="$(python3 "$preflight" "${preflight_args[@]}")"
export PYTHONDONTWRITEBYTECODE=1 GWAY_LCD_SOUND_FORCE_LOCAL=1

legacy_helpers=(
  gway-eth0-node-lcd-monitor
  gway-event-sound-hotplug
  gway-toggle-gpio-sound-mute
  gway-system-notify
)
report_stale_legacy_helpers() {
  local command
  for command in "${legacy_helpers[@]}"; do
    if [[ -f "$bin_dir/$command" && ! -L "$bin_dir/$command" ]]; then
      echo "Warning: stale independent legacy helper retained: $bin_dir/$command" >&2
    fi
  done
}
activation="$source_dir/scripts/release_activation.py"
activation_args=(--home "$HOME" --prefix "$prefix" --bin-dir "$bin_dir" --unit-dir "$unit_dir" --man-dir "$man_dir")
if [[ "$restart" == 0 ]]; then activation_args+=(--no-restart); fi
case "$action" in
  install)
    python3 "$activation" recover "${activation_args[@]}"
    revision="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["revision"])' "$preflight_result")"
    version="${revision:0:12}"
    target="$releases/$version"
    python3 "$preflight" prepare --source "$source_dir" --revision "$revision" --releases "$releases"
    python3 "$activation" activate "${activation_args[@]}" --target "$target"
    report_stale_legacy_helpers
    ;;
  verify)
    python3 "$activation" verify "${activation_args[@]}"
    report_stale_legacy_helpers
    ;;
  rollback)
    python3 "$activation" recover "${activation_args[@]}"
    [[ -L "$previous" ]] || { echo "No previous release available" >&2; exit 1; }
    prior="$(readlink -f "$previous")"
    python3 "$preflight" probe-existing --target "$prior"
    python3 "$activation" activate "${activation_args[@]}" --target "$prior"
    report_stale_legacy_helpers
    ;;
esac
