# LCD interactivity — local application contract v1

The existing LCD runner remains the only hardware writer. It owns optional
button input, the confirmed display generation, application messages and
modal sessions. Applications never open GPIO, I²C or the LCD directly.

## Operator setup

BCM17 (physical pin 11) is a normally open switch to ground (e.g. physical
pin 9). Do not connect to 5 V. The Linux GPIO v2 adapter requests both edges,
an internal pull-up and 50 ms kernel debounce on a single input line.
The broker registers the line descriptor with its existing selector.
Queued edges remain readable even before the first wait. This avoids the
lgpio alert thread startup race and notification FIFO. The kernel and
driver must support the v2 line request and debounce. Unsupported requests
disable interaction and log lcd-interaction-unavailable. No periodic reads
or output claims are used. The initial level is read once; a button
held at startup is ignored until released.

Enable only on a node with the physical switch and available GPIO access.
On a Pi using gpiochip0 for its BCM header, a user-service drop-in for
lcd-lockfile.service can contain:

```ini
[Service]
Environment=LCD_BUTTON_ENABLED=1
Environment=LCD_BUTTON_PIN=17
Environment=LCD_BUTTON_CHIP=0
Environment=LCD_INTERACTION_REGISTRY=%h/.config/gway-lcd-sound/interaction-actions.json
```

Verify the chip with gpiodetect/gpioinfo on the target. Omit the registry
environment variable if no external actions are enabled. The registry
must exist if configured; absent hardware, failed GPIO claim or invalid
registry disables interaction without stopping normal LCD or sound.
The equivalent runner flags are --button, --button-pin, --button-chip
and --button-registry. No-hardware mode never claims GPIO.

```sh
systemctl --user daemon-reload
systemctl --user restart lcd-lockfile.service
gway-lcd-sound lcd interactive status
```

The status response includes gpio, modal, queued, registered, screen_kind,
last_gesture, last_feedback and press_count. These are local observations,
not remote events or authentication evidence. The default is disabled.
A true gpio flag means a line is claimed. It cannot establish that a
physical press has reached the broker. Check press_count across a known
press on a confirmed normal frame during an approved field test. The
counter resets when the renderer restarts. A gap in kernel event sequence
numbers discards the ambiguous batch and requires a fresh release.

## Gestures

| Gesture | Normal display | Modal |
| --- | --- | --- |
| Short (under 800 ms), on release | Dismiss the confirmed notification generation or advance rotation | Deliver short to owner |
| Long (800 ms to under 4000 ms), on release | Invoke confirmed registered action if any | Deliver long to owner |
| Hold 4000 ms | No action, except stop on confirmed voice ON | Cancel immediately, consume release |

While a modal owns the display, a reverse-video double chevron in the first cell of the
top row marks the modal. The rest of the title scrolls through the remaining 15 cells; the
second row is unchanged. The marker indicates ownership, not a particular
button target, since each modal owner defines its own gestures.

Input freezes the confirmed normal frame for at most the hold threshold
or the live five-second invocation window. A replacement/expired action
cannot be invoked using an older frame. Only successful hardware writes
establish a confirmed frame. Short on a legacy event or notice suppresses
only its read inode/content generation without deleting the producer file.
The dismissal history is bounded to 256 generations and is not persistent.
A short press on a Reports frame advances its existing carousel.
Persistent undervoltage and voice indicators are not dismissible. Built-in
clock and low/stats/uptime screens offer read-only detail pages. The generated
system-info rotation also exposes details for HOST and health (uptime and
load averages) and DISK (root/home free space). The publisher's existing
frame-key comments identify these read-only actions; other script frames
remain display-only. Short pages, long exits, and the same unconditional
cancel/idle timeout applies.

The three cues use the release-owned local sound engine, not a legacy
/usr/local/bin/sound: button (180 Hz, 55 ms), button-long (180 Hz, 120 ms)
and button-cancel (two 35 ms pulses at 180 Hz, 15 ms silence between).
Play once at debounced press, 800 ms arming and 4000 ms cancellation,
respectively, not on release. Arming is feedback only. A very long hold
outside modal still gives threshold feedback and no contextual action except
stop on the confirmed voice ON overlay.
No periodic GPIO reads, repeated idle subprocesses, automatic cue repeat or
cooldown suppression. Cues are asynchronous, bounded and opportunistic:
if audio is busy or a cue is stale, it can be dropped. Mute remains honored.

## AgentOps base screen

When the local managed AgentOps executable exists at `~/.local/bin/agent`,
the runner adds one AgentOps frame to its normal rotation, including generated
system-info scripts. The first row shows local active count/capacity; the
second rotates admission, available slots, 5-hour/week remaining budget and
known issue/phase information. Unknown/stale values are explicitly marked;
there are no inferred distributed counts or progress percentages. Status uses
the existing read-only JSON CLI in a background worker (8-second command
timeout, at most one refresh per minute, 120-second local cache validity).
Budget observations older than 15 minutes or past reset display as unknown.

A short press advances this frame. A long release invokes the fixed local
`agent voice start` command, only with a fresh positive admission observation
and an active existing `codex-voice-monitor.service`. A long release or a
four-second hold on the confirmed ON overlay invokes the fixed
`agent voice stop` command. The hold consumes release; on the base frame it
cancels activation instead. No command is run at the 800 ms arming threshold.
An in-flight command is serialized, and stop can be queued behind start.
These are local built-in actions, not registry-supplied commands or a modal.

The existing monitor and `lcd-codex-voice.json` remain authoritative for the
ON/OFF overlay, monotonic 80-column/80-second bar and timeout. No capture
starts on boot, no new service is required, and an inactive monitor prevents
voice activation. Existing notification producers and their priorities are
unchanged; additional queued/suspended/background progress or attention
signals require authoritative producer telemetry rather than inferred events.

Field acceptance (separate authorization): verify the existing monitor is
running, button wiring and LCD service healthy, confirm one AgentOps frame per
cycle, exercise short/long/cancel, verify the real ON/OFF bar and microphone
release at timeout, check existing urgent/undervoltage priority and return to
rotation. Preserve the persistent voice session and existing operator config.

## Authorization

The private AF_UNIX SOCK_SEQPACKET socket is
`$XDG_RUNTIME_DIR/gway-lcd-interaction/broker.sock` (fallback runtime path
`/run/user/<uid>`). The broker owns a mode-0700 directory and mode-0600
socket, takes a single-instance lock and verifies SO_PEERCRED on each
connection. Only the LCD service OS UID may connect. Same-UID applications
share a trust boundary, not distinct security principals. No remote
registration or execution is enabled by existing LCD forwarding.

The local operator configures allowed action IDs and argument schemas in
a regular registry file owned by the service UID or root, not writable
by group/other. Example:

```json
{"version":1,"actions":{"ocpp.session.details":{"session_id":"string"},
                        "demo.details":{}}}
```

Up to 32 actions; each schema has at most 16 required named fields,
each string (max 256 UTF-8 bytes), integer (signed 32-bit) or boolean.
IDs are 1–128 ASCII characters beginning alphanumeric, followed by
alphanumeric, underscore, dot, colon or hyphen. Reserved base.* names
cannot be externally registered. Registry changes take effect on runner
restart. No action registry contains a command, executable, URL or secret.
No application-supplied data is executed by the broker. Authorization
for the application's own operation remains with that application;
physical presence is not authentication or privileged-work approval.

## Publisher interface

Existing lcd show/clear/status, event lockfiles, typed notices, Reports
and route forwarding continue working. For action-bearing local messages
use the managed dispatcher (the legacy public lcd alias is unchanged).
A live handler must register the action before it can be attached.
A plain interactive message can omit action entirely.

```sh
gway-lcd-sound lcd interactive publish '{"message_id":"ocpp:session:123","lines":["Charging 72%","12.4 kW"],"ttl_seconds":120,"priority":"normal","dismissible":true,"action":{"id":"ocpp.session.details","args":{"session_id":"123"}}}'
```

Also accepts - to read JSON from stdin. The command prints the broker
response and exits nonzero on rejection/unavailability. It deliberately
does not route remote action metadata or fall back to writing a legacy
lockfile. A successful publication returns an immutable generation;
republication of the same message_id replaces it with a new generation.
The message survives publisher disconnect until expiry/dismissal/replacement.
A missing handler at invocation time makes its message display-only.
The queue admits at most 32 distinct IDs; new IDs are rejected when full
rather than silently evicting a live alert. Each message TTL is 1–3600
seconds (default 30), priority critical/error/important/normal/info
(default normal), dismissible defaults true. Each line is printable ASCII
up to 128 characters and is scrolled by the LCD renderer.
Equal priority uses publication order. Expired messages are removed, and
replaced messages do not acquire another queue slot.

While modal, only its owner controls LCD + normal gestures; all background
messages remain in their existing producer queues/lockfiles with their
original expiration semantics. On exit, valid notices take precedence over
base rotation. Normal priority is undervoltage, urgent legacy notices,
urgent interactive messages, runner, legacy event, other interactive
messages, minor legacy notices, Reports and base rotation, with the
existing voice overlay precedence except for urgent/undervoltage frames.
No expiration is silently extended. The sound channel stays independent;
background alerts play normally under existing audio arbitration.

## IPC wire format

Linux local SOCK_SEQPACKET, one UTF-8 JSON object per packet, no newline
framing, maximum 16384 bytes. Request fields include version:1 and op.
Unknown fields/operations, invalid arguments and unauthorized requests
are rejected. One outstanding request per connection; replies contain
version:1, type:"response", ok:true or ok:false, and op on success.
An asynchronous invoke/gesture/terminal packet may arrive before a
response: dispatch packets by type, not position. Maximum 16 simultaneous
connections; a slow peer with a full socket buffer is disconnected.

| op | Additional request fields | Successful response fields |
| --- | --- | --- |
| status | none | gpio, modal, queued, registered, screen_kind, last_gesture, last_feedback, press_count |
| register | action (allowed ID) | none |
| publish | message_id, lines, optional ttl_seconds, priority, dismissible, action:{id,args} | generation |
| claim | invocation_id, lines | token |
| complete | invocation_id | none |
| render | token, lines | none |
| release | token | released (boolean) |

No polling is necessary for handler events. Keep a registered socket open
and block in recv (or integrate with the application's event loop).
Duplicate registrations by another connection are rejected. One live
invocation is bound to the confirmed message generation, action handler
connection and a five-second deadline. Only the handler can claim it.
complete ends a nonmodal invocation without taking ownership; otherwise
the invocation expires. An unrecognized/stale/replayed invocation cannot
claim. Claims require initial lines and return an opaque modal token.

Asynchronous packets:

```json
{"version":1,"type":"invoke","invocation_id":"opaque","action":"demo.details","args":{}}
{"version":1,"type":"gesture","gesture":"short"}
{"version":1,"type":"terminal","reason":"cancel"}
```

Gesture is short or long; terminal reason is exit, cancel, timeout or
owner-lost. Only one modal exists at a time. Token is scoped to the
authenticated connection and session, never logged; stale release returns
released:false and stale render is rejected. Explicit release, disconnect,
runner restart, 4-second hold or 300 seconds of physical inactivity
terminates the lease. Rendering, application traffic and sound do not
renew the inactivity deadline. Only accepted physical edges do.
The broker independently terminates a session even if the owner is hung.
Terminal notification is best effort and may precede a release response.

## Example external modal

After adding demo.details to the operator's registry and restarting the
runner, run the following as the service UID. This deliberately does
nothing privileged and exits its modal on a long press.

```python
import json
import os
import socket

path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or
                    f"/run/user/{os.getuid()}",
                    "gway-lcd-interaction", "broker.sock")

with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
    conn.connect(path)

    def send(op, **fields):
        conn.sendall(json.dumps({"version": 1, "op": op, **fields}).encode())

    def receive():
        packet = conn.recv(16385)
        if not packet:
            raise EOFError("LCD broker disconnected")
        return json.loads(packet)

    send("register", action="demo.details")
    assert receive()["ok"]
    send("publish", message_id="demo", lines=["DEMO", "HOLD FOR MENU"],
         ttl_seconds=300, action={"id": "demo.details", "args": {}})
    assert receive()["ok"]
    token = None
    page = 0
    while True:
        event = receive()
        if event["type"] == "invoke":
            page = 0
            send("claim", invocation_id=event["invocation_id"],
                 lines=["DEMO MODAL", "SHORT TO PAGE"])
        elif event["type"] == "response":
            if event["ok"] and event.get("op") == "claim":
                token = event["token"]
            elif not event["ok"]:
                token = None
        elif event["type"] == "gesture" and token:
            if event["gesture"] == "short":
                page += 1
                send("render", token=token, lines=["DEMO MODAL", f"PAGE {page}"])
            else:
                send("release", token=token)
        elif event["type"] == "terminal":
            token = None
```

## Validation and scope

Tests use a real private socket, injected monotonic time and hardware-free
edges; they cover ownership, cancellation, timeout, disconnect, priority,
generation replacement, base pages, and queue limits. Existing LCD and
sound regression suites remain required. Physical acceptance separately
requires pressing the wired switch on the enabled canary node. The broker
does not expose a synthetic button-injection IPC operation. Existing remote
LCD producers remain output-only until a separate authenticated action
transport is reviewed.

### Optional microphone and USB output

The Codex voice activity monitor queries real PulseAudio capture sources
at a bounded five-second interval while no microphone is available. It
never treats a playback monitor source as a microphone or runs capture
stream discovery while the capture source is absent. Reconnection resumes
normal activity observation without restarting the service. Already-tracked
voice helpers retain the existing safety deadline; no absence cue or stale
ON frame is published while disconnected. An explicitly selected USB sink
that is confirmed absent is likewise an optional, silent playback skip.
Failed audio-server discovery, present-device playback failures, GPIO faults,
and explicit recording requests remain independent conditions.
