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
P3.2 owns future opt-in profiles and their lifecycle; do not broaden this default.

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

## Follow-up: pin lifetime and hardware acceptance

Remote promotion links the root libexec player to an **exact release**, not to
`current`. A local upgrade can move `current` and `previous` without a new
privileged promotion. The current pruning policy protects those two pointers,
not that independent pin. P2.3 must account for the external pinned release
and coordinate promotion with deletion under an appropriate shared transaction
boundary with GWay Remote (#1125). Until that is implemented, do not apply
pruning on a host with an unverified external pin; dry-run is not proof a
candidate is unreferenced. No retention behavior or privileged mechanism is
changed in P1.3.

Host acceptance remains separate: inspect real command targets, existing unit
definitions and owner, state of renderer/observer/monitor, hook registration
and actual LCD/audio behavior on an authorized canary. This source change does
not deploy, enable, disable, start or stop an optional component.
