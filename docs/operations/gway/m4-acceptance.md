# M4 validation and field acceptance

**GitHub CI cannot establish live gway-001 state.**
Use the M3 cutover procedure at `docs/operations/gway/m3-field-cutover.md`.
Do not mark the host migration complete until field evidence is attached.

## Automated acceptance

- Dispatcher help, invalid arguments, monitor help, mute status, notification help.
- Installer clean install, verification, release switch and rollback.
- Stale regular-file helpers remain untouched and produce diagnostics.
- Broken/divergent command links are detected and repaired.
- Staging and partial activation errors do not publish a new `current` pointer.
- CI does not exercise GPIO, I²C, udev, live notifications or system services.

## Remote integration acceptance

Use the **existing** Gway Remote LCD Sound deploy workflow, not a new job.
For the selected repository SHA, record the attempted SHA, installed release
SHA, installer result and the output of:

```bash
sh deploy.sh --verify
readlink -f /home/arthe/.local/share/gway-lcd-sound/current
readlink -f /home/arthe/.local/bin/gway-lcd-sound
/home/arthe/.local/bin/gway-lcd-sound --help
```

A healthy status must not be inferred from installer exit code alone: an absent
or divergent dispatcher link, missing active release, or SHA mismatch is an
unhealthy installation. Validate Remote's actual diagnosis against these
conditions before claiming Remote integration complete. No new deployment
trigger or workflow is required.

## Field evidence to attach

Record host, UTC timestamp, active SHA, prior helper paths/modes/checksums,
backup location, effective monitor/hotplug ExecStart values, service status,
consumer audit, physical LCD and hotplug/audio observations, and operator
approval for privileged changes. Retire a legacy helper only when its
remaining consumer count is zero. Keep `/usr/local/bin/sound` and Codex
hooks outside this migration.

**M4 is not field-complete until this evidence exists.**

## Deployment refactor acceptance (epic #123)

CI records milliseconds for first installation, unchanged installation and an
upgrade with a simulated active renderer. Compare timings on equivalent runners.
Use the exact reviewed revision and record separate wall-clock time for a canary
deployment, including any provider staging and publication.

1. Before an authorized canary deployment, confirm gway-001 identity and capacity,
   check for competing deployments, backups and active charging, and record
   `current`, `previous`, the provider revision and the independent public sound
   target. Confirm a recovery path. Check that the deployment source selects the
   intended full SHA. Do not replay a stale broker pin.
2. After the deployment, run the checks below as the owner. Confirm the installed
   directory matches the approved short SHA and the provider receipt records
   the intended full SHA when using MCP. Inspect external aliases separately.
3. Verify the renderer state and shadow-only observer definition. Compare to the
   pre-deployment state. A failed user bus probe needs a working owner session,
   correct `XDG_RUNTIME_DIR` and `DBUS_SESSION_BUS_ADDRESS`. Keep any pending
   records and rerun the approved deployment after recovery.
4. With explicit authorization, issue one short LCD message and one brief sound
   on gway-001. Respect mute and collect renderer and playback evidence. Record
   physical observations separately. A queued message alone cannot prove display.

```sh
set -eu
prefix="$HOME/.local/share/gway-lcd-sound"
sh deploy.sh --verify
readlink -f "$prefix/current"
for name in lcd sound gway-lcd-route gway-sound-route gway-lcd-sound; do
  readlink -f "$HOME/.local/bin/$name"
done
readlink -f "$HOME/.config/systemd/user/gway-app-observer.service"
for state in activation.pending.json renderer-restart.pending; do
  test ! -e "$prefix/$state" && test ! -L "$prefix/$state" || exit 1
done
systemctl --user show lcd-lockfile.service gway-app-observer.service -p LoadState -p ActiveState
# Check the configured route destination is authorized before querying it.
for route in gway-lcd-route gway-sound-route; do
  "$HOME/.local/bin/$route" status
  GWAY_LCD_SOUND_FORCE_LOCAL=1 "$HOME/.local/bin/$route" status
done
```

For a local rollback, inspect `readlink -f "$prefix/previous"`, confirm the
target is the intended owner-managed release and run
`bash scripts/deploy/install.sh rollback` from the reviewed checkout with the
default owner paths. Repeat verification. Review MCP and root sound pins
independently. Use `sh deploy.sh --prune --json` for a dry-run inventory only.
Keep referenced releases and honor any coordination blocker. Installation,
acceptance and rollback require no destructive pruning.
