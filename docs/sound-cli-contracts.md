# Sound CLI A1–A3 contracts

- `sound NAME`, `sound list`, `sound test`, `sound --event ... --source ...`, `sound --resolve` unchanged.
- `sound status [--json]` read-only and silent; JSON: `muted`, `runtime_muted`, `legacy_codex_muted`.
- `sound mute|unmute|toggle [--json]`: runtime-only mute, with lock-serialized toggle. The mute marker is `/run/user/<uid>/gway-sound/gpio-muted` (or configured `GWAY_SOUND_GPIO_MUTE_FILE`).
- `gway-lcd-sound mute toggle [--status]` and `gway-toggle-gpio-sound-mute [--status]` remain supported and use the same runtime marker.
- Sound is **enabled after reboot**, because the runtime marker is removed. The historical persistent Codex `silent` marker is reported for diagnostics but is no longer an effective mute source.
- State-changing CLI calls preserve the legacy LCD notification and event audit log; status is read-only.
- The current default installer creates the routed `~/.local/bin/sound` alias only when absent or already release-owned; it never replaces an existing external command. A separate explicitly approved ownership migration is required before adopting an existing user sound command on gway-001.
- Tests must cover CLI entrypoints, LCD notification, concurrent toggles, legacy markers and reboot simulation. No deployment in PR #53.

## gway-001 ownership audit (read-only)
`~/.local/bin/sound -> /usr/local/bin/sound -> /usr/local/libexec/gway-home-tools/sound.sh`.
Current `gway-lcd-sound/current` points at release `4a908110fc31`.
The release installer must not replace this externally owned symlink. Before deployment, plan a separate approved migration of producers and the absolute `/usr/local/bin/sound` entrypoint; verify ownership and compatibility and do not assume a new `~/.local/bin/sound` link takes precedence for all producers.

## Explicit fail-forward user-link adoption

`scripts/deploy/migrate-sound-command.sh inspect|adopt|verify` supports an opt-in, idempotent replacement of the user-level `~/.local/bin/sound` link only. It refuses unexpected ownership and never writes `/usr/local/bin/sound` or its `gway-home-tools` target. Adoption retains its historical direct local `current/scripts/gway/sound.sh` target (not the routed shim), serializes with deployment/prune via the same owner lock, and refuses pending activation/restart state or unsafe owner paths. Before a new adoption, it saves a private `sound-adoption.original.json` receipt in the install prefix containing the exact original symlink target. It never overwrites an inconsistent existing receipt or invents history for an already-adopted legacy link. No automatic restoration is performed; failures are fixed forward and the corrected release is revalidated. Absolute callers of `/usr/local/bin/sound` continue using the old implementation until separately migrated. Normal installation does not run adoption; host activation requires explicit authorization.

## Field consumer audit (gway-001, read-only, 2026-11-08)

Verified symlink chain: `/home/arthe/.local/bin/sound -> /usr/local/bin/sound -> /usr/local/libexec/gway-home-tools/sound.sh`.

Observed absolute-path consumers:
- `codex-sound-hook`: `CODEX_SOUND_HOOK_SOUND_BIN` defaults to `/usr/local/bin/sound`, calls named cue with `--volume`.
- `github-actions-sound-hook`: `GWAY_RUNNER_SOUND_BIN` defaults to `/usr/local/bin/sound`, calls `--event ... --source github-actions`.
- `examine`: `SOUND_PATH=/usr/local/bin/sound`, calls named cue with `--backend gpio --volume`.
- `gway-jabra-rolling-recorder`: `DEFAULT_NOISE_SOUND_COMMAND=/usr/local/libexec/gway-home-tools/sound.sh`, configurable via `JABRA_ROLLING_NOISE_SOUND_COMMAND`.

The opt-in adoption only changes the user symlink and does **not** redirect these absolute-path consumers. Their existing command implementation stays in place, preserving call-path compatibility. Both old and new sound implementations check the same GPIO runtime mute marker, but their complete behavior has not been field-tested together. Migrating these producers to the new executable is out of scope and requires separate approval. No host files were modified.

## Aeon MUD notifications

The factory `aeon-mud` source motif is a descending F5–B-flat4–F4 call (698.46, 466.16, 349.23 Hz), with a long–short–medium rhythm. Its 485 ms duration and descending contour distinguish it from the ascending and arch-shaped factory source motifs. The source event `watch` defaults to `notice` and uses the normal 45-second source-motif context cooldown. Existing operator overrides are preserved on upgrade.

```sh
gway-lcd-sound sound play --event watch --source aeon-mud
gway-lcd-sound sound play notice --motif aeon-mud --dry-run
```

Aeon MUD watch rules can select the motif explicitly with `//watch PATTERN --sound aeon-mud.notice` (or `aeon-mud.attention`, etc.). Existing unqualified sound choices and silent rules are unchanged.
