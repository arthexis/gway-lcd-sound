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
current="$prefix/current"
previous="$prefix/previous"
releases="$prefix/releases"
unit_dir="${GWAY_LCD_SOUND_UNIT_DIR:-$HOME/.config/systemd/user}"
man_dir="${GWAY_LCD_SOUND_MAN_DIR:-$HOME/.local/share/man/man1}"
observer_unit="gway-app-observer.service"
preflight="$source_dir/scripts/release_preflight.py"
preflight_args=(inspect --home "$HOME" --prefix "$prefix" --bin-dir "$bin_dir" --unit-dir "$unit_dir" --man-dir "$man_dir")
if [[ "$action" == install ]]; then preflight_args+=(--source "$source_dir" --expected-source "$source_dir"); fi
preflight_result="$(python3 "$preflight" "${preflight_args[@]}")"
export PYTHONDONTWRITEBYTECODE=1 GWAY_LCD_SOUND_FORCE_LOCAL=1

# Entry-point symlinks stay fixed, while their resolved targets switch releases.
commands=(
  lcd-lockfile-runner:lcd_lockfile_runner.py
  lcd-system-info-publisher:lcd_system_info_publisher.py
  lcd-actions-runner-status:lcd-actions-runner-status
  gway-event-sound-monitor:gway_event_sound_monitor.py
  codex-sound-hook:codex-sound-hook
  github-actions-sound-hook:github-actions-sound-hook
  github-actions-job-started:github-actions-job-started
  github-actions-job-completed:github-actions-job-completed
  gway-app-observer:gway_app_observer.py
  gway-lcd-sound:gway-lcd-sound
  gway-sound-route:gway-sound-route
  gway-lcd-route:gway-lcd-route
)
manpages=(gway-lcd-sound.1)
# Public names are opt-in-by-release, never overwrite another application's
# existing sound/lcd. On rollback to an older release, remove only our links.
public_commands=(sound:gway-sound-route lcd:gway-lcd-route)
public_manifest=".transparent-public-cli-v1"
managed_public() {
  local cmd="$1" file="$2"
  [[ -L "$bin_dir/$cmd" && "$(readlink "$bin_dir/$cmd")" == "$current/scripts/gway/$file" ]]
}

legacy_helpers=(
  gway-eth0-node-lcd-monitor
  gway-event-sound-hotplug
  gway-toggle-gpio-sound-mute
  gway-system-notify
)
resolve_current() {
  [[ -L "$current" && -d "$current/scripts/gway" ]]
}
report_stale_legacy_helpers() {
  local command
  for command in "${legacy_helpers[@]}"; do
    if [[ -f "$bin_dir/$command" && ! -L "$bin_dir/$command" ]]; then
      echo "Warning: stale independent legacy helper retained: $bin_dir/$command" >&2
    fi
  done
}
verify() {
  resolve_current || { echo "No active LCD Sound release" >&2; return 1; }
  for pair in "${commands[@]}"; do
    local cmd="${pair%%:*}" file="${pair#*:}"
    [[ -L "$bin_dir/$cmd" && "$(readlink "$bin_dir/$cmd")" == "$current/scripts/gway/$file" && -x "$bin_dir/$cmd" && -f "$current/scripts/gway/$file" ]] || {
      echo "Missing installed command: $cmd" >&2; return 1;
    }
  done
  if [[ -f "$current/scripts/gway/$public_manifest" ]]; then
    for pair in "${public_commands[@]}"; do
      local cmd="${pair%%:*}" file="${pair#*:}"
      if managed_public "$cmd" "$file"; then
        [[ -x "$bin_dir/$cmd" ]] || { echo "Broken public command: $cmd" >&2; return 1; }
      elif [[ -x "$bin_dir/$cmd" ]]; then
        echo "Notice: external public command preserved: $bin_dir/$cmd" >&2
      else
        echo "Missing public command: $cmd" >&2
        return 1
      fi
    done
  fi
  for page in "${manpages[@]}"; do
    if [[ -f "$current/docs/man/man1/$page" ]]; then
      [[ -L "$man_dir/$page" && "$(readlink "$man_dir/$page")" == "$current/docs/man/man1/$page" ]] || {
        echo "Missing installed manual page: $page" >&2; return 1;
      }
    fi
  done
  "$bin_dir/lcd-lockfile-runner" --help >/dev/null
  "$bin_dir/lcd-system-info-publisher" --help >/dev/null
  "$bin_dir/gway-event-sound-monitor" --help >/dev/null
  "$bin_dir/gway-app-observer" --help >/dev/null
  if [[ -f "$current/scripts/deploy/systemd/user/$observer_unit" ]]; then
    [[ -L "$unit_dir/$observer_unit" && "$(readlink "$unit_dir/$observer_unit")" == "$current/scripts/deploy/systemd/user/$observer_unit" ]] || {
      echo "Missing or unexpected observer user unit: $unit_dir/$observer_unit" >&2; return 1;
    }
    grep -q -- "--notification-mode shadow" "$unit_dir/$observer_unit" || {
      echo "Observer unit must remain in shadow mode" >&2; return 1;
    }
  fi
  PYTHONDONTWRITEBYTECODE=1 python3 - "$current/scripts/gway" <<'PY'
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1]).resolve()))
import lcd_engine.hardware.discovery
import lcd_engine.system_info.collectors
import sound_engine.events
import sound_engine.cli
import sound_music
import sound_gpio_lock
import event_engine.app_observer
import event_engine.observer_lock
import event_engine.notification_journal
PY
  report_stale_legacy_helpers
  echo "LCD Sound installation verified: $(readlink -f "$current")"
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
    [[ ! -e "$prefix/activation.pending.json" && ! -L "$prefix/activation.pending.json" ]] || {
      echo "Interrupted activation pending; rerun install or rollback to reconcile" >&2
      exit 1
    }
    [[ ! -e "$prefix/renderer-restart.pending" && ! -L "$prefix/renderer-restart.pending" ]] || {
      echo "Renderer restart obligation pending; rerun installation" >&2
      exit 1
    }
    resolve_current || { echo "No active LCD Sound release" >&2; exit 1; }
    python3 "$preflight" probe-existing --target "$(readlink -f "$current")"
    verify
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
