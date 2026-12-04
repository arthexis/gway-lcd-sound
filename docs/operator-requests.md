# Operator Requests on LCD (P5)

Companion to [GWay Remote #851](https://github.com/arthexis/gway-remote/issues/851),
GWay Remote #852 and AgentOps #156. Disabled by default; no new service,
GPIO ownership, route, credential or hardware setting is automatically
installed or enabled.

On a trusted physical operator console, provision an owner-only 0600
configuration at ~/.config/gway-lcd-sound/operator-responder.json with the
same schema as the GWay Remote request CLI: endpoint, token_file, role
(responder). The token file must be separately provisioned and private.
The responder must belong to the designated root principal for the
requests it can see. A different root cannot answer the same requests.
Use a reviewed same-scope child credential under that principal if
multiple responder devices are required; never copy a producer token or
put responder authority on an unattended producer host. Same-UID programs
are not distinct security principals. Physical presence alone is not
authentication. No privileged execution approval is routed here.

After the API and updated GWay Remote CLI are installed, run locally:

```sh
gway-lcd-sound lcd operator-requests
```

This opt-in foreground client checks the private pending list about every
30 seconds. The first page (up to 20 assigned requests) is considered.
It publishes one generic dismissible notice with a 45-second TTL and a
distinct operator-requests.question earcon for newly observed IDs.
No question text is shown on the normal rotation or persisted by this
client. The motif uses C5–G5–C5 and the existing attention sound, with a
30-second motif cooldown; existing mute, arbitration and customization
remain in force. Restarting the client may replay an alert for pending
requests. No constant reminder loop. A short dismissal is temporary;
the next successful poll can republish the notice. An empty or
unavailable pending list leaves the last generic notice to expire.

## Physical answering (separate opt-in)

Add the following allowed action to the existing LCD interaction registry,
preserving the existing actions, and restart the LCD runner through the
normal operator procedure:

```json
{"operator-requests.reply":{"request_id":"string"}}
```

Run `gway-lcd-sound lcd operator-requests --allow-answer` only on the
trusted operator console with the button broker already enabled.
The client registers the action via the existing same-UID socket.
For a supported oldest pending request, hold/release to enter the modal.
Read the title/question; short presses cycle the choices. Long release
arms confirmation; another long release confirms the selected choice.
Short press while confirming cancels confirmation; four-second hold
cancels the modal without submitting an answer. The existing five-minute
inactivity timeout and urgent/undervoltage priorities remain authoritative.
Wait for the displayed receipt and use any gesture to leave it.

Only unambiguous single-choice requests with printable ASCII title,
question and choices fitting the broker's 128-character lines are offered
physical answering. Multiple selection, free-text-only, unsupported text
and remaining pending requests can be handled in Android. A request with
optional text can be answered by choosing an option; the LCD does not
provide text entry. The broker is responsible for scrolling.

The client re-reads the exact immutable request before submission and
verifies the stable answer receipt ID, selected choice and terminal state.
If the POST is uncertain, it reconciles with GET; it never automatically
submits another answer. Server expiry and first-answer-wins apply across
devices. After the final confirm release, a later cancel cannot undo an
accepted POST. The CLI and socket operations are bounded; slow/unavailable
API calls can make an invocation expire, in which case no answer is sent.
No automatic permission changes or credential enrollment.

The AgentOps rotation also recognizes waiting_for_operator telemetry as
"Awaiting reply". Background audio, voice controls and existing display
priorities are unchanged.

## Validation

Synthetic tests cover the modal, stale requests, response reconciliation,
private configuration and motif seeding. Actual physical button behavior,
sound audition, installed client and Android cross-device responses are
canary acceptance steps, not claims of this PR.


## Preferred existing-identity mode

On the enrolled gway-001, no additional responder config or token is needed
when Watchtower explicitly binds the existing Feed producer to the mobile
operator inbox with `--allow-local-reply`. In this mode the LCD calls
`gway-remote request --local-reply`; the server permits only listing and
answering questions originating from that exact producer. The host can
also submit these replies programmatically; the button is an interaction
mechanism, not a security approval or proof of human presence. Existing
execution authorization is unchanged. The separate `--allow-answer` CLI
opt-in still controls physical submission. Explicit private responder
configurations remain supported for independently trusted consoles; never
copy credentials between roles. A malformed or missing explicit config
does not fall back to the local identity.

AgentOps base screen (P4.2) reads optional redacted native_wait metadata from the existing status refresh, with generation and expiry validation. The screen is passive: it never publishes another question modal or plays a cue, and never treats a sent reply as confirmed. The existing authenticated operator-request notifier owns alerts and answers. Old AgentOps status remains supported.
