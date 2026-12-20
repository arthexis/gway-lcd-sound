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
[[ -z "${2:-}" || "${2:-}" == --no-restart ]] || usage
[[ "$#" -le 2 ]] || usage
if [[ "$#" -eq 2 && -z "$2" ]]; then set -- "$1"; fi

# Share the owner lock with Ansible and the broker; never trust a marker alone.
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
lock_helper="$source_dir/scripts/deployment_lock.py"
if (( ! locked )); then
  exec python3 "$lock_helper" run -- bash "$0" --locked "$@"
fi
# Python verifies the enclosing lock again before any deployment state is read.
export PYTHONDONTWRITEBYTECODE=1 GWAY_LCD_SOUND_FORCE_LOCAL=1
exec python3 "$source_dir/scripts/release_activation.py" compatibility "$@"
