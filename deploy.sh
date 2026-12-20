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

# Hold the owner's shared lock through convergence and verification.
export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
exec python3 "$ROOT/scripts/deployment_lock.py" run -- ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
