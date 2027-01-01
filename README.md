# GWAY LCD and Sound

Host-local LCD, event-sound, and GPIO/audio alert helpers for GWAY boxes.

This repository intentionally keeps these Raspberry Pi field-node features out
of the Arthexis application repository. The scripts still read a few historical
Arthexis lock paths for compatibility with deployed producers, but the runtime
surface belongs to GWAY.

## Contents

- `scripts/gway/`: standalone Python and Bash helpers for LCD rotation,
  LCD summaries, eth0 node display, event-sound polling, hotplug sounds,
  sound playback, GPIO mute control, and archived local media shortcuts.
- `config/systemd/gway/`: system and user service units copied from the live
  GWAY layout.
- `config/templates/`: non-secret environment templates.
- `config/udev/rules.d/`: redacted udev hotplug rule templates.
- `docs/`: operations notes and man pages.
- `tests/`: focused unit tests that do not require the physical LCD or audio
  hardware.

## Install and verify

The canonical Ansible deployment (`sh deploy.sh`) installs and verifies the
release-owned `gway-lcd-sound`, `gway-lcd-route` and `gway-sound-route`
commands in the service user's `~/.local/bin`. It also exposes the public
`lcd` and `sound` aliases when their paths are absent, and retains existing
links owned by the active release. External public commands are preserved;
a broken or non-executable external command is a deployment conflict, not
permission to overwrite it. Redeploying the same SHA repairs missing managed
links and rejects an incomplete immutable release. Every deployment, including
an unchanged SHA, runs the same Ansible convergence and verification tasks;
there is no shell shortcut that can overlook managed unit drift. An unchanged
healthy installation requires no renderer restart. The verifier uses local
help-only probes and does not display messages or play sound.

Deployment, compatibility install/verify/rollback, pruning, and MCP staging and
publication use the same owner-scoped `~/.local/state/gway-lcd-sound/deploy.lock`.
The regular owner-only 0600 lock is never deleted; contenders wait up to three
60-second intervals before failing. Mutating direct Ansible invocations require
an enclosing lock (`python3 scripts/deployment_lock.py run -- ansible-playbook ...`);
use `sh deploy.sh` for ordinary install. The optional leading `--profile` selects
a local layout. Verbosity (`-v` through `-vvvv`, `--verbose`) can follow it.
Single informational options
(`--syntax-check`, `--list-hosts`, `--list-tasks`, `--list-tags`, `--help`, `--version`)
run without acquiring a lock. `--check`, inventory/connection overrides, arbitrary
extra vars, task selection and other options are rejected before deployment.
Direct role execution must use the canonical local owner paths and full playbook;
check mode is intentionally unsupported until a read-only plan is implemented.

The role's static task dispatcher (`ansible/roles/gway_lcd_sound/tasks/main.yml`)
imports four ordered phases under that same lock:

| Task file | Responsibility |
| --- | --- |
| `preflight.yml` | Assert the non-root local owner, verify the enclosing lock and validate checkout, destination paths and derived release identity. |
| `recover.yml` | Compensate any pending activation journal before staging. |
| `stage.yml` | Create owner-local directories and prepare or verify the exact committed payload. |
| `activate.yml` | Converge managed commands, unit and manual links; switch the release pointers; verify installed interfaces and satisfy the durable renderer restart obligation. |

The activation helper keeps link convergence, cutover and installed verification
in one journal. Once that transaction commits, the role flushes its renderer
handler only for an outstanding restart. The handler rechecks the active target,
the journal and the durable marker under the same lock. A lost notification,
failed restart or failed health check leaves a retry for the next install.
Compatibility installs and rollbacks finish their restart inline. Repairing an
alias or the shadow observer alone does not restart an active renderer.

### Local profiles and offline installation

| Command | Existing host layout |
| --- | --- |
| `sh deploy.sh` or `sh deploy.sh --profile auto` | Discover the user unit as before. |
| `sh deploy.sh --profile sender-only` | Require no local renderer unit and no outstanding renderer restart. |
| `sh deploy.sh --profile local-renderer` | Require an existing local renderer unit. An inactive unit stays inactive unless a prior restart is pending. |

These checks run before recovery or staging. They never provision, enable or
remove units. The corresponding role variable is `gway_lcd_sound_profile`.
MCP staging/publication and MIDI package provisioning have separate playbooks
and privilege boundaries. They cannot be selected through this flag.

For offline use, transfer a reviewed clean Git checkout with its commit objects,
executable modes and all required files. Preinstall Python 3, Git, Ansible Core
and host runtime dependencies. CI exercises Ansible Core 2.16–2.18. As the
non-root owner, compare `git rev-parse HEAD` to the approved full SHA and ensure
`git status --porcelain --untracked-files=all` is empty. Run `sh deploy.sh`
and `sh deploy.sh --verify`. Local staging reads the selected commit directly,
without fetching or installing packages. A source archive lacking Git metadata
cannot establish revision identity. See the [acceptance procedure](docs/operations/gway/m4-acceptance.md)
for timing, rollback and separate field checks.

Install uses a clean local Git checkout and its exact committed payload (12-character
release directory maintained for compatibility), not the mutable filesystem tree.
Ignored generated bytecode is not copied. Existing immutable payloads are verified
without editing them, and known runtime `__pycache__` files may remain in existing
releases. Before changing `current`, verify owner paths, rollback pointers, reserved
command/unit links, the pending restart marker, and the candidate imports/interfaces.
An unmanaged file occupying a reserved path, invalid symlink or corrupted release
blocks deployment; resolve the conflict deliberately rather than overwrite it.

Activation writes a private, durable `activation.pending.json` before changing
managed links; `current` is switched last. Verification failure compensates
all recorded changes, including the shared `previous` pointer and user manual
page. A surviving journal blocks pruning and is reconciled on the next
install/rollback with the same destination layout. The default Ansible and
compatibility layouts can also compensate each other's journals and the older
Ansible journal without the manual/previous entries; custom layouts remain
isolated. Unexpected outside edits block recovery rather than
being overwritten. Do not remove a pending journal to force a deployment.

For an active local renderer, the separate `renderer-restart.pending` obligation
is persisted before cutover and cleared only after restart and health confirmation.
A failed or interrupted restart retains the verified new release and the obligation;
rerun deployment to retry. An absent or inactive renderer is not started, and
unchanged deployments without an outstanding obligation do not restart it.
Compatibility `--no-restart` cannot suppress a preexisting obligation. The observer
unit definition is only linked; this flow never enables or starts the observer.

This non-root role does not recreate or replace legacy `/usr/local/bin/lcd`
or `/usr/local/bin/sound`. Host-level consumers should use the release-owned
commands or be explicitly migrated by their owning administrative setup.

For the standalone compatibility installer, run from the repository root as
the GWAY service user:

```bash
bash scripts/deploy/install.sh install
bash scripts/deploy/install.sh verify
# Restore the previous release, if needed:
bash scripts/deploy/install.sh rollback
```

Both canonical Ansible install and compatibility install maintain the same
`previous` pointer on a real revision switch and `~/.local/share/man/man1/gway-lcd-sound.1`
link. Same-revision repair does not change rollback history. An existing
unrecognized manual link or regular file is a conflict, never overwritten. There
is no invented previous release on first install or same-SHA migration; historical
rollback pointers are preserved until the next actual release switch.

The compatibility installer requires a clean Git checkout for install
(no timestamp fallback), accepts only owner-contained non-overlapping destination
overrides, and validates legacy rollback pointers before activation. It remains
Ansible-free and supports rollback to historical pre-public-alias releases. It restarts only a previously
active renderer or recovers an outstanding restart obligation; `--no-restart` is
available for CI or isolated tests, but never suppresses a pending obligation.
Explicit `verify` is read-only with respect to deployment state: it checks the same
managed links, local help probes and release imports without repairing links,
restarting services, or clearing pending records.

### Supported deployment entrypoints and boundaries

| Entrypoint | Purpose and authority |
| --- | --- |
| `sh deploy.sh` | Default non-root, local Ansible install/repair; no packages, MCP publication or optional service activation. |
| `sh deploy.sh --verify` | Verify the canonical owner installation without Ansible, link repair or service changes; uses the shared lock. |
| `sh deploy.sh --prune` | Separate owner-locked dry-run retention report; deletion requires explicit `--apply`. |
| `bash scripts/deploy/install.sh install\|verify\|rollback` | Supported compatibility entrypoint; owner-contained paths, manual page and previous pointer. |
| `ansible/playbooks/install.yml` | Direct local Ansible execution only through the owner lock as described above; canonical destination paths. |
| `ansible/playbooks/stage-mcp-release.yml` and `publish-mcp.yml` | Explicit opt-in full-SHA provider staging and separate root manifest publication; see [broker deployment](docs/broker-deployment.md). |
| `broker-deploy.sh` | Existing authorized, pinned provider runner; serializes staging, local install and privileged publication. |
| `ansible/playbooks/music-audio.yml` | Explicit optional Debian-family MIDI package provisioning with `gway_music_audio_install=true`; separate privileged operation, never part of default install. |
| `scripts/deploy/migrate-sound-command.sh inspect\|adopt\|verify` | Explicit owner-only direct local sound adoption under the shared lock; retains the original target receipt, never changes system commands or runs by default. |
| Tracked systemd/udev templates | Explicit operator-managed user/system profiles, not automatic installation or cleanup. |

The local command map, conditional public aliases, executable requirements and
help/import probe lists are defined in `scripts/release_preflight.py`. Ansible and
the compatibility installer consume that contract rather than their own maps;
historical direct-role map overrides, if supplied, must exactly match it.
The shared local preflight plan derives the owner layout, full checkout revision,
12-character release identity and release/current paths for both install
entrypoints. The compatibility shell only validates its historical arguments and
enters the same owner lock; the Python activation helper handles install,
read-only verify and rollback using that plan. Prune uses the shared canonical
root and historical pointer reader, but remains a separate explicit retention
operation: no new release format or deletion on install.
Invalid deploy options are rejected with exit 2 even without Ansible; ordinary
install still requires Ansible. Lock contention retains exit 3.

MCP staging uses the same committed archive and atomic materialization helper,
but retains its full-SHA identity, narrower provider artifacts, historical digest
and explicit publication boundary. Exact-commit comparison rejects same-SHA
content or mode drift even when the digest was recomputed; the owner-only staging
probe lists metadata, never invokes an LCD/sound tool. See
[broker deployment and SHA migration decision](docs/broker-deployment.md).
No default installation grants privileges, installs system-wide sound/LCD aliases
or applies optional systemd/udev templates. See the [deployment ownership contract](docs/deployment-ownership.md) for the tracked inventory, external consumers and retention boundary. Run `python3 scripts/release_preflight.py ownership` to print the source policy without inspecting or changing the host.


### Release-owned LCD/Sound helper CLI

Use the stable dispatcher for the four user-level helper contracts:

```bash
gway-lcd-sound monitor eth0 --interval 15
gway-lcd-sound hotplug wifi-add
gway-lcd-sound mute toggle --status
gway-lcd-sound notify --subject "GWAY status" --body "ready" --dry-run
man gway-lcd-sound
```

For canonical installations, prefer `sh deploy.sh --verify`; use the compatibility
verifier for custom paths and historical pre-alias releases. Retain `install.sh`
for explicit `--no-restart` or Ansible-free callers and rollback. The operator
runbooks for the canonical field installation now use the canonical verifier.

The installer reports, but does not replace or delete, stale independent legacy
helpers. The tracked systemd templates now use the dispatcher; applying those
templates, reloading systemd or udev, restarting services, and retiring the old
files are separate approved field operations. Before a future field migration,
record each legacy file's path, mode and SHA-256, copy it to an operator-owned
backup directory, update consumers, verify the new dispatcher, and retain a
temporary compatibility alias only when an audited consumer still needs it.

The historical OCPP-CSMS trusted self-hosted simulator CI contract uses this compatibility installer and checks the installed LCD runner, status publisher and sound monitor. No direct invocation was found in the current OCPP-CSMS/OCPP Simulator main CI workflows and simulator checks reviewed for P1.1; this does not establish that pinned, external or operator invocations are retired. Keep the compatibility entrypoint until P1.2 completes caller migration and equivalent acceptance. GWay Remote still recognizes the fixed gway-lcd-sound/lcd_sound provider alias; its pinned broker contract and notification consumers are unchanged. Hardware-free checks do not substitute for a physical I²C/audio field test.

## Optional physical LCD interaction

See [LCD interactivity v1](docs/lcd-interactivity.md) for the event-driven BCM17 button, contextual actions, local publisher protocol, modal ownership and operator setup. Disabled by default; no GPIO access is granted to applications.

## Validation

```bash
PYTHONPATH=. python3 -m pytest tests
bash -n scripts/gway/codex-sound-hook scripts/gway/gway-event-sound-hotplug scripts/gway/gway-lcd-sound scripts/gway/gway-toggle-gpio-sound-mute scripts/gway/sound.sh scripts/gway/radio-play
python3 -m py_compile scripts/gway/*.py
```

Do not commit state from `/home/arthe/.local/state`, `/run`, recordings,
generated summaries, or local service drop-ins containing machine-specific
values.

## Behavioral baseline (refactor chunk 1)

The hardware-free contract suite exercises LCD formatting, rotation/event and
Actions runner lockfile priority, expiration, sound aliases, mute/disable,
playback errors, concurrent playback locking, and fake-display output.

```bash
python3 -m pip install pytest
python3 -m pytest -q tests
```

A GitHub-hosted `Behavior contracts` workflow runs this suite on PRs and
main pushes. It requires no I²C, GPIO, audio equipment or self-hosted runner.
Chunk 1 preserves all production scripts; later refactors should extend the
contracts before moving implementation code.

## Local sound engine internals

The release-owned `sound.sh` remains the compatibility launcher, including
mute/status dispatch and legacy GPIO cleanup for playback. The Python engine
lives in `scripts/gway/sound_engine/`: `cli` parses the existing command line,
`catalogue` supplies built-in patterns, `event_store` owns the playback mapping
and motif definitions, `event_player` owns event/cooldown coordination, and
`player` / `backends` and `music_player` handle local output. Custom patterns
and motifs pass explicit note data to the player instead of temporarily
modifying the built-in catalogue. Existing SQLite tables and CLI contracts
are unchanged.

## S1 — Event-aware `sound`

The existing `sound ok` / `sound warning` vocabulary remains intact.
Callers can now supply events without knowing the available sounds:

```bash
sound --event SessionStart --source codex
sound --event disconnected --source wifi
sound --resolve --event Stop --source codex
```

`--resolve` prints a JSON record with `source`, `event`, `sound`
and `matched_source`, without playing audio. Unknown events are **silent**.

The `ssh` producer maps `session-opened` to `notice` and has a 60-second
source motif cooldown. The producer, rate limit, and PAM integration are owned
by `gway-bastion`; LCD/Sound only owns this shared playback mapping. SSH is
not enabled by this repository's installer.

`gway-monitor` has a neutral ascending three-note source motif with a
45-second cooldown. It announces monitor context before the existing event
earcon, without changing any monitor event mapping. A confirmed LCD takeover
outside normal rotation (event, runner, or warning) emits its existing
`notice` earcon once per display origin; rotation and scroll updates are silent.

Mapping data is stored in SQLite at
`~/.local/state/gway-sound/events.sqlite3` by default (override with
`GWAY_SOUND_EVENT_DB` or `--event-db`). The first database creation seeds
a small set of known Codex and Wi-Fi event mappings. The schema is:

- `events(source, event, sound)` with unique (source, event)
- `aliases(source, alias, event)` with unique (source, alias)

Use source `*` for global mapping and aliases. A source-specific mapping
wins over the global mapping. Aliases are resolved before mapping; there
are no implicit aliases or heuristic guesses. SQLite changes to mappings
are deliberately outside the public sound CLI in S1. No separate
`sound-hook` command is introduced.

**Motifs and source-context cooldown** are reserved for S2. Motif playback
will precede the event sound, with a configurable context timeout and
reannouncement on source change; S1 does not play motifs yet.

## S2 — Source motifs and auditory context

Motifs announce **which source is speaking**, before the event-specific
earcon. Each source can have one motif, defined in the SQLite `motifs`
table with `source`, `notes` (JSON array of `[frequency_hz,
duration_seconds, pause_seconds]`) and `cooldown_seconds`. The initial
Codex and Wi-Fi motifs have a 45-second timeout. Existing S1 databases
receive these defaults through an idempotent migration.

The single persisted `motif_context` row holds the last audible source
and motif playback timestamp. A source motif is played when the source
changes, the timeout expires, or no prior context exists. Back-to-back
events from the same source within the timeout play only the event sound.
An intervening source without its own motif does not establish a new
motif context.

Playback of the motif followed by the event is serialized with an
exclusive `motif-play.lock`, preventing other event-aware sound
invocations from interleaving. The context is saved only after successful
motif playback; muted GPIO output and dry runs do not advance it.
`sound --event Stop --source codex --dry-run` previews whether a motif
would play without changing context. `sound --resolve` continues to
return the static event mapping without affecting playback state.

The original `sound NAME` interface remains intact. Existing direct
sound callers are unaffected by motif context and will be migrated in
S3 where appropriate.

## S3 — Producer migration (first pass)

The hotplug entry point and host event monitor now emit source/event
notifications directly to `sound` without invoking `codex-sound-hook`.
Existing legacy hook remains installed for external callers until the
compatibility migration is complete. Hotplug uses
`GWAY_SOUND_BIN` to override the default `/usr/local/bin/sound`.
The monitor accepts `GWAY_EVENT_SOUND_SOUND_BIN` (with the older
`GWAY_EVENT_SOUND_HOOK` as an override alias).

The SQLite event database is seeded idempotently on first use with existing
monitor sound-name aliases, preserving historic event distinctions while
removing the playback wrapper. Changing a mapping no longer requires changing
the producer. Codex lifecycle configuration and any remaining Actions-runner
call sites still need their own audit and migration; this first pass does not
modify the installed Codex runtime or remove its legacy hook.

## Shared GitHub motif

The `github` motif is shared by `github-actions` and future `github-*` sources. Its three-note melody and 45-second cooldown are unchanged. Event mappings remain source-specific. Existing `started` and
`stopped` event mappings use the `notice` and `warning` earcons respectively.
The motif is seeded idempotently for both new and existing event databases;
customized motif rows are never overwritten.

The repository also ships `github-actions-sound-hook`, a best-effort hook
for the official runner's **job** lifecycle. It maps `started` to
`job-started / notice` and `completed` to `job-completed / notice`.
Completion is intentionally neutral: the official completed hook alone does
not establish whether the job succeeded or failed. Audio failures are ignored.

To opt in on Gway-001, configure these two variables **in the runner process
environment**, using the installed absolute path (adapt the home directory
to the runner account):

```sh
ACTIONS_RUNNER_HOOK_JOB_STARTED=/home/arthe/.local/bin/github-actions-job-started
ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/home/arthe/.local/bin/github-actions-job-completed
```

The two installed wrappers invoke the shared sound hook with the correct
event argument. Hooks must be executable
and available to the runner OS account. Do not configure them in a repository
workflow: these are runner-side settings. Validate runner service ownership
and its environment before installing or restarting anything.

The installer does **not** activate runner hooks or modify the runner service. Playback requires a
trusted runner-side producer to emit `sound --event started --source github-actions`
and `sound --event stopped --source github-actions`. Do not claim audible
runner notifications until those hooks are installed and field-tested.

## Codex lifecycle integration

Codex lifecycle hooks invoke the existing `sound --event EVENT --source codex` directly, with a static event per configured hook. No new executable wrappers are installed. See [Codex sound integration](docs/codex-sound.md) for the eight-event mapping, preview and opt-in policy.

## Local piano composer

Run `gway-lcd-sound piano` on GWay-001 to edit a monophonic motif or event sound.
The terminal shows precise Hz, note duration in ms and pause in ms.
See [Piano CLI documentation](docs/piano.md) for keyboard controls,
persistence, import/export and deployment caveats.

## GWAY Remote deployment motif

Source `gway-remote` uses a low–high–middle dispatch motif (392, 784, 587 Hz),
with the existing 45-second motif context cooldown. Deployment events map to:
`deploy-started` → `busy`, `deploy-activated` → `notice`, `deploy-verified` → `ok`,
`deploy-failed` → `error`, `rollback-started` → `warning`,
`rollback-verified` → `ok`, and `rollback-failed` → `critical`.
The producer owns verification; activation alone does not earn a success sound.
Mappings and motif seed existing databases without replacing customizations.
Preview without playing audio:

```sh
sound --event deploy-verified --source gway-remote --dry-run
```

### Immutable release cleanup

The release owner can inspect prior releases without changing services or persistent data:

```sh
./deploy.sh --prune
./deploy.sh --prune --json
./deploy.sh --prune --apply
```

Dry-run is the default; `--apply` is an explicit destructive operation. Only owner-managed
immutable release directories are candidates; `current`, the available `previous` rollback
pointer, installed CLI references, historical naming aliases and the independently
pinned public sound release are preserved. Missing rollback history with other
candidates, unknown/staging entries, pending activation or renderer restart, unsafe
links, unverified public promotion coordination, lock contention and excessive
candidate counts block cleanup. Where GWay Remote's privileged promoter is installed,
see the [coordination prerequisite](docs/deployment-ownership.md#retention-and-public-sound-promotion-p23)
before applying retention. Apply uses the same
deployment lock and rechecks each candidate before removal. No database, credentials,
shared dependencies or system services are removed, and deployment never prunes automatically.

## Ephemeral sound sequences (PR #59)

The dispatcher accepts the same versioned pure-data JSON exported by `gway-lcd-sound piano`:

```sh
gway-lcd-sound sound play --sequence '{"format":"gway-piano-v1","notes":[[440,0.12,0.03],[660,0.12,0]]}'
sound --sequence '{"format":"gway-piano-v1","notes":[[440,0.12,0.03],[660,0.12,0]]}' --dry-run
```

The federated `lcd_sound__sound` tool accepts `{"action":"play","sequence":"<versioned JSON string>"}` as an alternative to `name`. Only data is passed as an argv element; no shell is involved. No event mappings, named sounds, or motif context are saved. The piano validation limits apply (1–12 steps, 80–4000 Hz or rest, 10–400 ms duration, 0–400 ms pause), with a 4096-byte input cap. One-shot playback uses a private runtime flock, respects mute, and does not repeat. Existing named cues remain supported.

The LCD health frame displays `SOC` temperature and the optional `RTC`
DS3231 temperature at I2C bus 1 address 0x68, rounded to whole degrees C.
The RTC reading is local to the clock module and can differ from room air.
Missing readings appear as `?C`; load and RAM remain on the second line.

The LCD deployment frame reads Remote's existing owner-published, volatile
`/run/user/<uid>/gway-remote-local-status.json` snapshot. It never invokes
`gway-remote status` during a display refresh. `DEP A` counts activated releases,
`S` staged, `U` authoritatively unavailable, and `?` unknown. The second line
counts runtime states: `H` healthy, `B` unhealthy, `N` not applicable, and `?`
unknown. Activation does not prove runtime health. `OLD` replaces `DEP` for a
last-known observation older than five minutes. A missing or invalid snapshot
shows `DEP unavailable` and `status unknown`. For an intentional fresh deep
observation, use `gway-remote status`; Remote owns publication.

Generated standby rotation, channel order and system-info status live under the
private per-user tmpfs `/run/user/<uid>/gway-lcd-system-info/`; the publisher
does not fall back to persistent storage. Explicit `--lock-dir` can still be
used for a deliberate custom destination. The runner preserves manually authored
lockfiles and suppresses the legacy generated SD rotation when the volatile path
is available. Equal rendered frames do not rewrite any of the three generated
files, and the status timestamp refers to the last content change. Normal timer
refreshes are silent.

I²C information uses kernel-enumerated addresses from sysfs, not repeated active
bus scans. The log frame consumes the aggregate
`/run/gway-fault-retention/summary.json` published by Remote's opt-in recorder;
it reports retained faults in the last 15 minutes, marked last-known if older
than three minutes. Missing/invalid observations are unknown, not zero. The
private recorder database and raw journal remain inaccessible to the LCD.
No journalctl subprocess runs for this frame.

For the local operator, `lcd faults`, `gway-lcd-sound faults` and
`gway-lcd-sound lcd faults` show the retained fault count, grouped origin and
recent individual records (time, unit, kind and detail). The default window
matches the LCD snapshot exactly; `--minutes 60` uses a fresh one-hour window.
Use `--limit 100` (maximum 200) or `-j/--json` to control the output.
The operation never changes the recorder or logs and never follows the
configured LCD network route. It first uses local read permissions; on the
known recorder it can use existing noninteractive sudo for a fixed read-only
SQLite query. `--no-sudo` disables that fallback. No permissions are granted
and the private details remain local, outside the MCP tool catalog. An
unavailable recorder is not reported as zero faults.

### Suppressing repeated sounds

`sound --event deploy-started --source gway-remote --within 30` plays the
sound once, then suppresses opt-in invocations resolving to the same sound
and motif for 30 seconds, even across sources sharing that motif. The same
sound with a different motif or no motif remains independent. The private event database stores the last successful
opt-in playback; calls without `--within` remain unchanged. Muted, failed and
`--dry-run` attempts do not start a window, and `--repeat` remains a sequence
within one invocation. `--within` is for named sounds and resolved events.

Codex MCP tool hooks may use `sound --event tool-started --source mcp --within 20`
and `tool-finished` for a distinct MCP motif and start/finish cues. Hooks must
be configured and trusted in Codex; other MCP clients do not use Codex hooks.
A finish cue means the tool returned, not that it succeeded.

## Local music files (MIDI and RTTTL)

```sh
sound --file alert.rtttl --dry-run
sound --file alert.rtttl
sound --file theme.mid --track 0 --tempo 1.25 --dry-run
sound --file theme.mid --backend audio
gway-lcd-sound sound play --file theme.rtttl --backend audio
```

File playback is local-only: configured remote sound routes reject file paths instead of forwarding or falling back. Use `gway-lcd-sound route local` only if intentionally changing the configured route; execute on the physical node for music. The existing named cues and event vocabulary remain available. Dry-run validates and prints a JSON summary without playing or creating playback state. Mute is respected.

- RTTTL accepts `name:defaults:notes`, dotted notes, sharps, octave 4–7 and pauses. Example: `Alert:d=8,o=5,b=140:c,e,g,4c6,p,g,e,c`.
- MIDI accepts Standard MIDI Files type 0 and 1 (`.mid` / `.midi`) with PPQN timing. GPIO selects the highest active melodic note, excludes channel 10 percussion, honors tempo changes, note-offs and rests; `--track` is a zero-based index. `--tempo` is a multiplier (0.25–4). Controllers, pitch bends, sustain and instrument timbres are not reproduced on GPIO.
- GPIO music supports up to 300 seconds of musical time. The shared per-user GPIO lock is released every 200 ms or less of musical time; waiting alerts announce intent before acquiring GPIO, take precedence and play their normal cue, then music resumes. Sustained alert traffic can stop music after 30 seconds of waiting; mute cancels the remaining composition. Short slice boundaries can introduce audible rearticulation of sustained notes. Real-time scheduling latency is not guaranteed. The normal GPIO earcon path uses the same lock; independently controlled GPIO producers outside this engine do not participate.
- Audio RTTTL uses existing PCM rendering. MIDI audio requires the optional `fluidsynth` executable and a General MIDI SoundFont (default `/usr/share/sounds/sf2/default-GM.sf2`, override `GWAY_SOUND_SOUNDFONT`). It renders the full arrangement, at original tempo only; `--track` and non-unit `--tempo` are rejected for MIDI audio. No automatic package installation, audio device changes, or silent fallback. The optional idempotent Debian-family provisioning playbook uses `ansible-playbook ansible/playbooks/music-audio.yml -i localhost, -c local -e gway_music_audio_install=true`; it installs only the requested packages and their dependencies without starting package services and disables the package's global FluidSynth user-service autostart. MIDI rendering invokes the executable on demand; an already-running daemon in an existing user session must be stopped separately with `systemctl --user stop fluidsynth.service`. Audio rendering/playback observes live mute and stops the subprocess; duration, file size and subprocess runtime are bounded.
- Input is restricted to regular files at most 1 MiB, 64 MIDI tracks, 20,000 events and 300 seconds; file playback is one-shot (no repeat, event, motif or cooldown). Remote MCP contract is unchanged.

Physical GPIO and speaker acceptance remains a separate controlled field test.

### Structured operational notice audio and expiry

AgentOps, fleet, and deployment producers own their episode/state sound.
The LCD receiver is display-only: refreshing a notice, rotating its pages,
and revealing the same covered legacy alert do not emit a second sound.
An interrupted AgentOps notice is still shown as `BLOCKED` at error priority.

The runner always ignores notices at their expiry. To also remove expired
notice files without waiting for the next publication, opt in with
`LCD_PRUNE_EXPIRED_NOTICES=1` on `lcd-lockfile.service` (or pass
`--prune-expired-notices`). Every 15 seconds the runner attempts bounded,
nonblocking cleanup. It only deletes owned, validated, unchanged expired
records in owner-managed directories that other users cannot write. It does
not touch legacy lockfiles, Reports pages, symlinks, malformed records or
in-flight publications. The producer-side store uses the same cleanup lock.
For a rollout that must preserve already-expired files, set
`LCD_NOTICE_PRUNE_SINCE` to the rollout's ISO timestamp with timezone. The
periodic runner then prunes only notices expiring at or after that cutoff;
the publisher's existing expiry sweep is unchanged.

### Optional named standby screens

Set `LCD_STANDBY_CONFIG` for the existing system-info publisher to a local TOML
file (Python 3.11+). Without it the original frames, lockfiles and timing are
unchanged. Example:

```toml
[standby]
rotation = ["identity", "net"]
hold = 10
[standby.screens.identity]
hi = "[device.hostname]"
lo = "RAM [device.memory:percent|?]%"
priority = 100
hold = 8
```

Use `rotation` (or `order`) for explicit order, or omit both for priority
order among custom screens. Built-in frames may be selected by name.
`requires` accepts observed provider names (device, network, arthexis,
host, net, wifi, health, disk, power, deployments, logs); these describe
snapshot availability, not installed legacy packages. No GWay command or
arbitrary Sigil evaluation occurs. Allowed substitutions are hostname,
device.hostname, device.uptime, device.memory:percent, device.load,
device.disk:used-percent, device.errors, device.warnings,
device.error-source, network.ip, network.interface, arthexis.node-role.
Missing values use the optional `|fallback` or question mark.
Unknown fields fail validation; unavailable prerequisites skip the screen.
When no selected frames remain, retain normal built-ins. Per-frame holds
(1–300 seconds) apply only to normal rotation. Existing notifications,
modal interaction, AgentOps and hardware ownership remain authoritative.
The retired raw-I2C CLI is not reintroduced; use the release-owned LCD
overlay for writes and existing driver configuration for hardware selection.

### Explicit local audio inspection and recording

The canonical sound CLI provides `sound sounds` for built-in earcons,
including `noise` and the compatibility alias `alert` (attention, unless
a custom sound of that name exists). Use `gway-piano.py` and the existing
SQLite sound/event catalogue for custom patterns. The old independent
playback engine is not installed.

Local-only commands (not routed or exposed through MCP):

```sh
gway-lcd-sound sound sounds
gway-lcd-sound sound sources
gway-lcd-sound sound recordings
gway-lcd-sound sound record --source SOURCE --seconds 5 --name inspection
gway-lcd-sound sound play --file /absolute/path/inspection.wav --backend audio --dry-run
```

Recording requires explicit selection of a non-monitor source and duration
(1–60 seconds), with `pactl`, `parec` and GNU `timeout` available.
It is foreground, bounded and serialized, not an automatic or remote
recording service. No process ID is persisted or accepted as a signal target.
The recording directory is owner-only (0700) at
`~/.local/share/gway-lcd-sound/recordings`, files are 0600, and enumeration
is bounded. The source list distinguishes unavailable (null) from empty ([]).
The recording archive is independent of Jabra rolling capture; no change
to Jabra noise policy or lifecycle. No automatic retention or upload.
Record only with appropriate permission.

WAV playback uses the existing local-file route policy, mute, shared music
lock and owned child-process cleanup. It validates regular non-symlink
16-bit PCM WAV files (8–48 kHz, mono/stereo, up to 60 seconds / 12 MiB),
scales volume and plays a private snapshot. MIDI and RTTTL behavior is
unchanged. Use explicit file paths rather than implicit shared-directory
lookup. Compressed arbitrary media, unbounded background recordings and
cross-invocation stop-by-PID are intentionally not migrated.
Existing playback and capture files in legacy directories are not moved.

### Remote execution capacity

One normal 16×2 frame combines Remote weighted occupancy and the independent
AgentOps worker occupancy, followed by the working-hours quota. For example:

```text
REM 0/8 AOP 0/8
5HNA W75% WLE2%
```

The two counts are occupied/total, not a shared pool or a grant of admission.
Remote's count includes queued, retained cleanup and uncertain units already
charged by its publisher. AgentOps reports its own worker count until the
shared capacity authority (GWay Remote #1255) is implemented. No legacy
profile breakdown or separate hold-for-voice page rotates normally. Holding
the combined page retains the existing voice gesture; short press opens
cached AgentOps details, and transient voice feedback may replace the quota
line when an operator initiates a voice action. Neither action changes the
underlying admission policy.

Selection reads the same user's private volatile
`/run/user/<uid>/gway-remote-capacity.json` from Remote #1249 only during
normal rotation. The renderer never starts a probe or writes a capacity cache.
Missing, inconsistent, or 60-second-old data shows `REM ?` and never
invents availability. The independent AgentOps count and budget remain
visible when their own input is fresh. The existing 30-second system-info
timer calls the installed Remote #1249 producer in-process after the priority,
runner and backup checks. Remote reads its existing ledger without waiting for
locks, starting a deep status probe or renewing a frozen maintenance view.
No new timer or service is needed. The producer and renderer must share the
executor UID. If the producer is unavailable, previous evidence expires normally.

### Working-hours quota display

The combined frame's second line shows remaining quota and weekly WLE, the
expected used percentage during configured working hours. For example
`5HNA W75% WLE2%` means weekly remaining 75%, WLE 2% and no five-hour
window. WLE rounds to the nearest whole percent. Percent signs may be
omitted to fit 16 columns. WLEN/A means the working estimate is unavailable,
including older AgentOps responses that supply only LE. The schedule lives
in AgentOps. The LCD performs no new polling or schedule calculations.
