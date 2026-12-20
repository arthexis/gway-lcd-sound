#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$(id -u)" -eq 0 ]; then
  echo "Run deployment as the non-root GWAY user." >&2
  exit 1
fi
# Pruning is explicit; no Ansible, service restart or package changes.
if [ "${1:-}" = "--prune" ]; then
  shift
  exec python3 "$ROOT/scripts/release_prune.py" "$@"
fi
command -v ansible-playbook >/dev/null 2>&1 || { echo "ansible-playbook is required" >&2; exit 1; }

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

# Ansible alone owns convergence and verification, including same-SHA repairs.
export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
exec ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
