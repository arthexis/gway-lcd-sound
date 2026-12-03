# Codex voice LCD and sound monitor

`codex_voice_monitor.py` watches PulseAudio-compatible capture stream metadata
for a local Codex voice helper with a Codex parent. It does not read audio,
transcripts, or conversation contents. Once it observes a capture stream, it
tracks the helper until exit and sends SIGTERM after 80 seconds. The LCD runner
shows a dedicated priority frame (below undervoltage and urgent operational
notices), with one of 80 dot columns per second, then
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
For `request_user_input_async`, `start-async` can repeat the cue and
`answer-async` can observe a subsequent `UserPromptSubmit` containing Codex's
structured question-reply envelope. It tracks each question in a batch by
session, item ID and index and stops when all have replies. At the user's
request it continues without an automatic time limit: Codex does not expose
all client-side dismissal or skip actions to hooks, so skipping or dismissing a
question can leave it sounding. An ordinary submitted message stops outstanding
reminders for that session, matching the TUI's handling of pending questions.
When an entire asynchronous question call becomes irrelevant without a reply,
the assistant can stop only that call's alert using its tool-use ID:

```sh
python3 ~/.local/share/gway-lcd-sound/current/scripts/gway/question_attention.py dismiss-async --call-id CALL_ID
```

This records a hashed dismissal even if the background start hook has not yet
begun. Use it only when every question in the call is obsolete; it does not
submit an answer or withdraw the question in the client.
Some clients may not send the structured envelope or run the prompt hook. Marker files
contain only hashed identifiers and question indexes, never question or answer
text, and may be removed after the corresponding turn.
