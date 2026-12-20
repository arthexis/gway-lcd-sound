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
# Verify the canonical user installation without Ansible or any reconciliation.
if [ "${1:-}" = "--verify" ]; then
  [ "$#" -eq 1 ] || { echo "--verify must be used alone" >&2; exit 2; }
  exec python3 "$ROOT/scripts/deployment_lock.py" run -- python3 "$ROOT/scripts/release_activation.py" verify \
    --home "$HOME" --prefix "$HOME/.local/share/gway-lcd-sound" \
    --bin-dir "$HOME/.local/bin" --unit-dir "$HOME/.config/systemd/user" \
    --man-dir "$HOME/.local/share/man/man1" --canonical
fi
command -v ansible-playbook >/dev/null 2>&1 || { echo "ansible-playbook is required" >&2; exit 1; }

# Only explicit local install/verbosity and single informational modes are supported.
# Reject target, transport, extra-vars, task/tag selection and check mode before
# creating any lock or launching Ansible.
case "${1:-}" in
  -h|--help|--version|--syntax-check|--list-hosts|--list-tasks|--list-tags)
    [ "$#" -eq 1 ] || { echo "Informational mode must be used alone" >&2; exit 2; }
    export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
    exec ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
    ;;
esac
for arg in "$@"; do
  case "$arg" in
    -v|-vv|-vvv|-vvvv|--verbose) ;;
    *) echo "Unsupported deployment option: $arg (use sh deploy.sh, --verify, --prune, -v, or an informational mode)" >&2; exit 2;;
  esac
done

# Hold the owner's shared lock through convergence and verification.
export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
exec python3 "$ROOT/scripts/deployment_lock.py" run -- ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
