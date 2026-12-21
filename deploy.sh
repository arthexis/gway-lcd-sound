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
  exec python3 "$ROOT/scripts/deployment_lock.py" run -- python3 "$ROOT/scripts/release_activation.py" verify --canonical
fi
# Local profiles assert the operator-provisioned layout. Privileged playbooks
# are deliberately unreachable through this non-root entrypoint.
profile=
if [ "${1:-}" = "--profile" ]; then
  case "${2:-}" in
    auto|sender-only|local-renderer) profile=$2; shift 2 ;;
    *) echo "Expected --profile auto, sender-only or local-renderer" >&2; exit 2 ;;
  esac
fi
# Only explicit local install/verbosity and single informational modes are supported.
# Reject target, transport, extra-vars, task/tag selection and check mode before
# creating any lock or launching Ansible.
case "${1:-}" in
  -h|--help|--version|--syntax-check|--list-hosts|--list-tasks|--list-tags)
    [ "$#" -eq 1 ] && [ -z "$profile" ] || { echo "Informational mode must be used alone" >&2; exit 2; }
    informational=1 ;;
  *)
    informational=0
    for arg in "$@"; do
      case "$arg" in
        -v|-vv|-vvv|-vvvv|--verbose) ;;
        *) echo "Unsupported deployment option: $arg (use sh deploy.sh, --verify, --prune, -v, or an informational mode)" >&2; exit 2;;
      esac
    done
    ;;
esac
command -v ansible-playbook >/dev/null 2>&1 || { echo "ansible-playbook is required" >&2; exit 1; }
export ANSIBLE_ROLES_PATH="$ROOT/ansible/roles"
if [ "$informational" -eq 1 ]; then
  exec ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
fi

if [ -n "$profile" ]; then
  set -- -e "gway_lcd_sound_profile=$profile" "$@"
fi
# Hold the owner's shared lock through convergence and verification.
exec python3 "$ROOT/scripts/deployment_lock.py" run -- ansible-playbook "$ROOT/ansible/playbooks/install.yml" -i localhost, -c local "$@"
