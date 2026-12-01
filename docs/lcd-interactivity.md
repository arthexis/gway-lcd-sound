# LCD interactivity — application contract v1 (proposed)

Status: draft for issue #88. The first implementation provides the pure
interaction state machine; transport, renderer integration, registration,
GPIO adapter and queue enforcement are not yet available. Do not use these
examples against an installed release until the integration is released.

## Ownership and gestures

The existing LCD runner remains the sole hardware writer and authority for
the screen currently confirmed on the LCD. BCM17 (physical pin 11) is an
optional normally-open switch to ground with internal pull-up. No Dallas
1-Wire setup, GPIO polling, or hardware access by applications.

Defaults: 50 ms edge debounce, short press <800 ms, long press from 800 ms
to under 4000 ms, reserved hold at 4000 ms. Use monotonic time and an
edge-event GPIO backend plus one-shot deadlines. Short/long fire on release;
a four-second hold cancels the modal immediately and consumes release.
Outside a modal, a four-second hold is a no-op. Capture confirmed screen
identity at press; freeze rotation or reject the gesture if the binding
changed before release. A screen without an action ignores long presses.

In normal mode short dismisses only the captured notification generation,
or advances the base cycler. Do not delete a producer's replacement message.
Base screens use the same registered action mechanism as external producers.
An action can perform a bounded operation or start an interactive modal.

## Producer message extension

Existing lockfile producers and routing commands remain valid. Extend the
existing producer path with optional structured metadata; absence of
metadata preserves ordinary display semantics. The following is the
logical v1 envelope, **not yet the deployed lockfile format or CLI syntax**:

```json
{
  "version": 1,
  "message_id": "ocpp:session:123",
  "lines": ["Charging 72%", "12.4 kW"],
  "ttl_seconds": 120,
  "priority": "normal",
  "dismissible": true,
  "action": {
    "id": "ocpp.session.details",
    "args": {"session_id": "123"}
  }
}
```

The broker assigns an immutable display generation for each accepted message
revision; producer IDs alone do not identify a confirmed frame. Scrolling
and refresh of the same generation must not change its action. Validate
version, ID, arguments, priority and expiry on admission. Proposed limits:
16 KiB envelope, 4 KiB action arguments, 128 UTF-8 bytes per ID, finite
positive TTL bounded by operator configuration. Unrecognized or unauthorized
actions are rejected (or display-only with explicit diagnostic), never
executed. Messages cannot contain executable paths, shell, arbitrary argv,
environment, credentials or callback URLs.

## Registration and invocation

An operator-managed registry binds a namespaced action ID to a trusted
local application identity, argument validator and preconfigured handler.
A producer must be authorized for that action. Registration is not available
through an ordinary LCD message. Existing remote LCD forwarding does not
grant action registration or modal access; remote action metadata remains
disabled until a separate authenticated capability is reviewed.

Use a local, permission-restricted Unix-domain IPC transport with peer
credentials and explicit application authorization. Exact socket location
and CLI flags are integration decisions; the broker owns all IDs and
validates ownership. Do not expose a network listener or broaden privileges.
Same-UID applications are not distinct security principals unless separately
isolated; use the existing service trust boundary, not claimed app names.
Physical interaction is not authentication or authority for privileged work.

Long press on a valid frame produces a bounded one-shot invocation with
invocation ID, action ID, validated args, and confirmed display generation.
Dispatch asynchronously; no blocking callback or spawned process on idle,
input or rendering path. An authorized handler may claim a modal only
through its live invocation; reject stale/replayed claims, competing claims,
and claims after a newer screen supersedes the invocation. Use a bounded
invocation deadline. A handler that returns without claiming simply exits.

## Modal protocol

Logical operations for the eventual v1 local adapter:

| Operation | Inputs | Result |
| --- | --- | --- |
| claim | live invocation ID | scoped opaque session token or busy/stale |
| render | session token, lines | replace modal frame |
| next_event | session token | asynchronous short/long event or terminal reason |
| release | session token | release ownership (idempotent) |

Bind the token to the authenticated owner connection; never log the token.
Reject stale tokens even if the same app owns a newer session. Disconnect,
handler exit/failure, explicit release, runner restart, four-second cancel,
or 300 seconds without physical interaction terminates ownership. Only
accepted physical presses/releases renew inactivity; render, heartbeat,
application traffic and sound do not. Terminal reason is exit, cancel,
timeout or owner-lost; no late event may reach another session. A terminal
notification is best effort and ownership release cannot wait for the app.

While owned, the modal alone writes LCD content and receives normal
gestures. Base rotation is suspended. The reserved cancel is handled by
the broker even if the client hangs. Resume valid pending alerts ahead
of the base rotation, respecting existing notification priority and
expiration; preserve live producer lockfiles instead of introducing a
second unbounded queue. Bound any new pending state, expire obsolete
messages, coalesce superseded generations, and document overflow policy
before enabling. Important alerts need an appropriate producer TTL;
do not silently extend expired data.

## Sound

The built-in `sound button` earcon is a single 180 Hz, 55 ms pulse.
Emit it at the debounced press. At the 800 ms long-press arming deadline
(while still held), emit `sound button-long`: the same 180 Hz pitch stretched
to 120 ms. At the 4000 ms cancellation threshold, emit `sound button-cancel`:
two 35 ms pulses at 180 Hz separated by 15 ms of silence. No release cue or auto-repeat; a very long hold outside a modal
still gives threshold feedback but performs no action. The second pulse
is feedback only: long actions remain release-triggered and cancellation
never also invokes them. The core exposes `take_feedback()` and its next
one-shot `deadline`; the host drains after each transition and submits
cues asynchronously to the existing local sound engine. Drain promptly;
the three-entry buffer is bounded and discards oldest on overflow. The
adapter must drop stale cues rather than play a delayed burst, respect mute,
never suppress legitimate repeats via cooldown, and never delay cancellation
or LCD updates while waiting for playback. Background alerts retain their
normal audio arbitration. Field acceptance must confirm the low pulse is
recognizable on the installed speaker; adjust frequency/duration if needed.

The modal has no sound ownership. Applications, including modal owners,
use the existing sound CLI/API, respecting mute, playback serialization
and alert precedence. Background alerts remain audible while their LCD
message waits. A modal may not mute or acquire an exclusive audio lease
as a side effect of claiming the LCD. The operator can hold four seconds
to leave the modal and inspect queued alerts.

## Example application

OCPP Reports registers ocpp.session.details through the operator-managed
registry and publishes the example message. On invocation it validates
the session ID, fetches read-only details, claims a modal and renders SoC.
Short presses page through energy, current and duration; long press can
exit. If an alert sounds, a four-second hold immediately restores the
normal scheduler and displays the pending valid alert. If the operator
walks away, the modal closes after five minutes of physical inactivity.

## Compatibility and acceptance

Button disabled by default until configured on a hardware-capable node.
Missing/busy GPIO must not stop the LCD runner or sound. Preserve existing
legacy message semantics, routing, mute and release rollback behavior.
First phase tests exercise gesture classification and modal lifetime
without hardware. Integration must additionally test authorized message
binding, replacement/dismissal races, queue priority/expiry, owner
disconnect, unrelated sounds during modal, optional hardware, and event
wakeups without GPIO polling; physical acceptance is on gway-001 only.
