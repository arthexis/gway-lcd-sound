# Codex voice LCD and sound monitor

`codex_voice_monitor.py` watches PulseAudio-compatible capture stream metadata
for a local Codex voice helper with a Codex parent. It does not read audio,
transcripts, or conversation contents. Once it observes a capture stream, it
tracks the helper until exit and sends SIGTERM after 80 seconds. The LCD runner
shows a dedicated priority frame, with one of 80 dot columns per second, then
an OFF frame for five seconds. Start and stop cues use the Codex sound motif.

This integration covers Codex voice using PulseAudio or PipeWire's PulseAudio
compatibility layer, including muted streams that remain present. It does not
detect other audio backends, remote voice, a call before the capture stream is
opened, or changes to Codex's helper process model. On restart during a call,
the helper's process start time bounds the remaining time, which can shorten
the first interval. A failure to query PulseAudio does not abandon a tracked
helper; process identity is rechecked before signalling, using a Linux pidfd.
The LCD state expires if the monitor dies. If the timeout signal fails, the
service logs the error; the signal cannot guarantee that Codex closes cleanly.

Install the LCD Sound release, then link the user unit to
`current/scripts/gway/codex-voice-monitor.service`, reload user systemd, and
enable and start `codex-voice-monitor.service`. Disable the service to stop
monitoring. Normal LCD rotation resumes after the bounded voice state expires.

## Blocking question reminder

`question_attention.py` can be used with asynchronous `PreToolUse` and
`PostToolUse` hooks for `^request_user_input$`: `start` plays repeatedly until
the matching `stop` hook receives the same session, turn, and tool-use IDs.
An `Interrupt` hook invokes `cancel` to stop alerts for the interrupted turn.
These hooks require Codex trust and a long enough background-hook timeout.
This does not support `request_user_input_async`, which returns before the user
responds; that path should keep its existing short notification until a
separate reliable answer and dismissal signal is available. Marker files carry
only hashes of identifiers and may be removed after the corresponding turn.
