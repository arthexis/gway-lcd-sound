# Provider deployment broker

Deployment development and unit tests are cloud-first. Use AgentOps development
only if an identified local hardware or exclusive environment dependency cannot
be exercised via remote execution. Deployment and live acceptance alone do not
justify delegating portable development to AgentOps.

For an already authorized node, stage a clean detached full-SHA checkout under
the installation user's `~/.local/share/gway-lcd-sound/checkouts/<sha>`.
Use only a reviewed, CI-approved revision. The root publication playbook
`ansible/playbooks/publish-mcp.yml` accepts `lcd_sound_deployment_checkout` and
`lcd_sound_deployment_revision` together. This registers the fixed
`broker-deploy.sh` from that checkout; it does not grant OAuth execute access.
The existing installed provider revision is independent of the deployment target.
Subsequent publication without a new pin preserves the previous declaration.
Refresh the pin explicitly through root-controlled publication; never fetch
mutable main in the runner. Invalid or dirty checkouts fail closed.
Publication verification restores the previous manifest on failure. Existing
application rollback remains the responsibility of the provider installer.
Do not remove a checkout referenced by the manifest or an active deployment.

## Shared deployment lock

The broker holds the owner's normal deployment lock across MCP staging, local
activation/verification, and privileged publication. It runs these phases in
order and does not reacquire the lock in nested serial deployment commands.
Direct mutating playbook invocations must run under the lock wrapper; the
playbooks verify a real enclosing exclusive flock before mutation, including
across sudo (not an environment flag or a user-supplied PID).

Run explicit staging and publication from the same owner's checkout as before:

```sh
revision=$(git rev-parse HEAD)
python3 scripts/deployment_lock.py run -- ansible-playbook ansible/playbooks/stage-mcp-release.yml -i localhost, -c local -e "lcd_sound_revision=$revision"
python3 scripts/deployment_lock.py run -- sudo -n ansible-playbook ansible/playbooks/publish-mcp.yml -i localhost, -c local -e "lcd_sound_revision=$revision"
```

The wrapper must run as the release owner, outside sudo; it retains the lock
while the privileged child executes. Publication still needs the existing
explicit root authorization. The release root must be the owner's canonical MCP
release directory. Use the broker for a single serialized stage/install/publish
transaction. Do not daemonize deployment commands. Normal INT/TERM/HUP is
forwarded to the active phase and the supervisor waits for it before releasing
the lock. Abrupt host/process death still requires existing recovery checks.
