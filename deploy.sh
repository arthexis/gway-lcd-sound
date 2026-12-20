#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$(id -u)" -eq 0 ]; then
  echo "Run deployment as the non-root GWAY user." >&2
  exit 1
fi
command -v ansible-playbook >/dev/null 2>&1 || { echo "ansible-playbook is required" >&2; exit 1; }
# Pruning is explicit; no Ansible, service restart or package changes.
if [ "${1:-}" = "--prune" ]; then
  shift
  exec python3 "$ROOT/scripts/release_prune.py" "$@"
fi

# Prevent installation and pruning from overlapping.
state_dir="$HOME/.local/state/gway-lcd-sound"
[ ! -L "$HOME/.local/state" ] && [ ! -L "$state_dir" ] || {
  echo "Unsafe deployment lock directory" >&2; exit 2;
}
(umask 077; mkdir -p "$state_dir")
[ ! -L "$state_dir/deploy.lock" ] || { echo "Unsafe deployment lock" >&2; exit 2; }
(umask 077; : >> "$state_dir/deploy.lock")
exec 9<>"$state_dir/deploy.lock"
flock -n 9 || { echo "Deployment/prune already running" >&2; exit 3; }

# The same-SHA shortcut must not hide a missing or broken installed command.
command_links_healthy() {
  for pair in \
    lcd-lockfile-runner:lcd_lockfile_runner.py \
    lcd-system-info-publisher:lcd_system_info_publisher.py \
    lcd-actions-runner-status:lcd-actions-runner-status \
    gway-event-sound-monitor:gway_event_sound_monitor.py \
    codex-sound-hook:codex-sound-hook \
    github-actions-sound-hook:github-actions-sound-hook \
    github-actions-job-started:github-actions-job-started \
    github-actions-job-completed:github-actions-job-completed \
    gway-app-observer:gway_app_observer.py \
    gway-lcd-sound:gway-lcd-sound \
    gway-lcd-route:gway-lcd-route \
    gway-sound-route:gway-sound-route
  do
    command_name=${pair%%:*}
    command_file=${pair#*:}
    [ "$(readlink "$bin/$command_name" 2>/dev/null || true)" = "$prefix/current/scripts/gway/$command_file" ] &&
      [ -f "$bin/$command_name" ] && [ -x "$bin/$command_name" ] || return 1
  done
  # A valid external public command is intentionally preserved by Ansible.
  for command_name in lcd sound; do
    [ -f "$bin/$command_name" ] && [ -x "$bin/$command_name" ] || return 1
  done
  [ -f "$release/scripts/gway/.transparent-public-cli-v1" ] &&
    [ -f "$release/scripts/gway/sound.sh" ] && [ -x "$release/scripts/gway/sound.sh" ] &&
    [ -f "$release/scripts/gway/lcd_control.py" ] && [ -x "$release/scripts/gway/lcd_control.py" ]
}

# Skip only when the active release and all installed command links are verified.
if [ "$#" -eq 0 ]; then
  revision=$(git -C "$ROOT" rev-parse --short=12 HEAD)
  prefix="$HOME/.local/share/gway-lcd-sound"
  release="$prefix/releases/$revision"
  bin="$HOME/.local/bin"
  if [ ! -e "$prefix/renderer-restart.pending" ] &&
     [ ! -L "$prefix/renderer-restart.pending" ] &&
     [ "$(readlink "$prefix/current" 2>/dev/null || true)" = "$release" ] &&
     [ -d "$release/scripts/gway" ] &&
     command_links_healthy &&
     "$bin/lcd-system-info-publisher" --help >/dev/null 2>&1 &&
     "$bin/gway-app-observer" --help >/dev/null 2>&1 &&
     "$bin/lcd-lockfile-runner" --help >/dev/null 2>&1 &&
     "$bin/gway-event-sound-monitor" --help >/dev/null 2>&1 &&
     "$bin/gway-lcd-sound" --help >/dev/null 2>&1 &&
     GWAY_LCD_SOUND_FORCE_LOCAL=1 "$bin/gway-lcd-route" --help >/dev/null 2>&1 &&
     GWAY_LCD_SOUND_FORCE_LOCAL=1 "$bin/gway-sound-route" --help >/dev/null 2>&1; then
    printf 'LCD Sound revision %s already installed and healthy; skipped Ansible.\n' "$revision"
    exit 0
  fi
fi
export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
exec ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
