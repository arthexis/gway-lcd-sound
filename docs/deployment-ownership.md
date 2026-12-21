# Deployment ownership (epic #123, P1.3)

This is a **source contract**, not a statement that any optional unit or root
alias is installed, active, or healthy on a real node. The base install and
compatibility install converge the same owner-local release. The source-policy
inventory is printable without Ansible, a systemd bus, elevated privileges or
hardware:

```sh
python3 scripts/release_preflight.py ownership
```

## Release and host ownership

| Component | Authority | Base deployment |
| --- | --- | --- |
| Committed `scripts/gway/` payload and manual | LCD/Sound local release, non-root release owner | Stage exact committed content; converge owner-local links. |
| `lcd` / `sound` in the owner's bin | LCD/Sound only for its managed aliases; otherwise existing external owner | Preserve executable external aliases; explicit sound adoption remains separate. |
| `gway-app-observer.service` under `scripts/deploy/systemd/user/` | LCD/Sound local release definition | Install shadow-only link; never enable, start or restart the observer. |
| `lcd-lockfile.service` | Owner/operator's optional user renderer | Never install or enable the unit; restart an already-active renderer on cutover, or retry a durable outstanding restart obligation. |
| `lcd-system-info-publisher.service`, `.timer`, `98-boot-stagger-30s.conf` | Owner/operator's optional user publisher profile | Do not install, enable, start, restart or clean up. |
| `gway-eth0-node-lcd.service` | System administrator's optional network monitor | Do not install or change. |
| `gway-event-sound.service`, `gway-event-sound-hotplug@.service` | System administrator's optional sound monitor / hotplug profile | Deploy helper payload only; do not install or change services. |
| `20-gway-sound.conf` | Actions runner administrator | Reference drop-in; no changes to runner lifecycle or hooks. |
| `gway-event-sound.env.template`, `gway-lcd.env.template` | Operator or administrator of target unit | Reference environment settings, never copied automatically. |
| `94-gway-event-sound.rules.template` | System administrator | Reference udev rules with local placeholders; never apply, reload, or trigger. |
| MCP provider stage / manifest | Explicit broker deployment; privileged manifest publication is a separate authority | No provider activation or registry mutation by default. Provider stage contains only payload plus its digest, no unit definitions. |
| MIDI packages | Explicit privileged optional recipe | No default package installation. |

All eleven files in `config/` are reference-only. The managed observer is
the sole unit definition allowlisted for local release packaging. The canonical
and compatibility activations share that link contract; the latter retains an
existing best-effort user daemon-reload for renderer installations. The inventory
test requires new tracked configuration or deploy systemd files to be classified
before CI can pass; a new template is not permission to deploy it. Existing
machine-specific values such as `arthe`, `/home/arthe`, device selectors, GPIO,
and timing settings are historical examples and require explicit local review.
The local `auto`, `sender-only` and `local-renderer` profiles validate existing
owner layouts. Only the existing renderer may receive a marker-backed restart
after the link transaction commits. The observer stays shadow-only. The
privileged MIDI and MCP operations remain separate explicit playbooks.

## Cross-repository and external boundaries

Source findings from GWay Remote at
[`cc6eb7edfa7b148e1046ad2ef8a9be677592d435`](https://github.com/arthexis/gway-remote/tree/cc6eb7edfa7b148e1046ad2ef8a9be677592d435):

- [Ansible appliance auxiliary tasks](https://github.com/arthexis/gway-remote/blob/cc6eb7edfa7b148e1046ad2ef8a9be677592d435/ansible/roles/gway_remote/tasks/appliance-auxiliary.yml)
  own the separately provisioned root sound-promotion helper and its narrowly
  scoped sudoers entry. [Promotion helper](https://github.com/arthexis/gway-remote/blob/cc6eb7edfa7b148e1046ad2ef8a9be677592d435/scripts/gway-promote-sound)
  and [caller](https://github.com/arthexis/gway-remote/blob/cc6eb7edfa7b148e1046ad2ef8a9be677592d435/gway_remote/public_sound.py)
  validate the pinned active release and preserve the pre-existing
  `/usr/local/bin/sound` and `/usr/local/bin/sound.sh` links through
  `/usr/local/libexec/gway-home-tools/sound.sh`. LCD/Sound supplies the pinned
  content but neither owns nor rewrites those privileged paths or grants.
- Remote owns its fleet-LCD unit definitions and notification producers, not
  the local renderer unit. The Remote deployment/event sound consumers and
  MCP relay operate through their own contracts; they do not authorize
  installation of additional LCD/Sound services.
- System-wide LCD aliases are external to this release; the audit did not
  establish a current root installer for them. Preserve existing aliases;
  record their actual owner during operational acceptance, rather than assuming
  they belong to either repository.
- LCD/Sound owns the hook executable payload
  (`codex-sound-hook`, `github-actions-sound-hook`, job start/completion helpers).
  The application/runner administrator owns registration and service drop-ins.
  The Codex hook defaults to its sibling player; the Actions hook and optional
  event-sound configuration can target the public system player. Deploying the
  payload is not authorization to register a hook or change its player choice.

## Retention and public sound promotion (P2.3)

Remote promotion links the root libexec player to an **exact release**, not to
`current`. A local upgrade or rollback may move both local pointers without
moving this independent pin. Prune preserves that release, current, previous,
known owner command/unit/man links, historical hexadecimal names (13–40
characters) and short directories with an ambiguous historical prefix.
Unrecognized entries, unsafe/dangling references, an activation journal, a
pending renderer restart, or candidates with no established previous pointer
block apply. The first install with only its active release has nothing to prune.
Prune still never touches the MCP publication root, broker checkouts, services,
credentials or data. Installation/rollback never deletes an old release.

**Remote coordination:** all promotions must validate and publish under the
same owner's exclusive `~/.local/state/gway-lcd-sound/deploy.lock` used by prune
and the two local install paths. GWay Remote (#1125, companion PR arthexis/gway-remote#1138) owns the privileged helper.
A legacy helper can validate a release and publish it after prune's final
inventory, so inspecting a pin or the new helper alone is insufficient.
When the helper or an independent public sound pin exists, apply is blocked
unless the fixed root-owned helper advertises the owner-flock protocol and a
root-owned receipt matches its SHA-256. Dry-run reports the pin and the blocker.
A missing, changed, untrusted or malformed receipt is never permission to delete.

After deploying the coordinated helper **and separately confirming all legacy
promotion processes have exited** (for example, during an authorized maintenance
window with a quiescent runner), an administrator may provision
`/etc/gway-lcd-sound/retention-lock-v1.json` as a root-owned regular file with
mode 0644 in root-owned, non-group/world-writable directories. Its exact format:

```json
{"schema": 1, "helper_sha256": "<sha256 of /usr/local/sbin/gway-promote-sound>"}
```

Do not attest a legacy helper, create the receipt automatically, or copy a
receipt from another installation without verifying the installed executable
and quiescence. Repeat the maintenance verification and update the receipt if
the helper changes. Do not upgrade/downgrade or remove the promoter/receipt
concurrently with pruning; administrator changes to those paths are outside
the owner lock. No new sudo operation or grant is required. Normal install
does not provision the receipt or run prune.

Host acceptance remains separate: inspect real command targets, existing unit
definitions and owner, state of renderer/observer/monitor, hook registration
and actual LCD/audio behavior on an authorized canary. This source change does
not deploy, enable, disable, start or stop an optional component.
