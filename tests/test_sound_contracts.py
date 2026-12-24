"""Exercise the real Bash sound hook without audio hardware."""
from __future__ import annotations

import fcntl


def journal(state):
    return state.parent / "journal.txt"


def assert_silent(result, state):
    assert result.returncode == 0
    assert not result.stdout and not result.stderr
    assert not (state / "events.log").exists()
    assert not journal(state).exists()


def test_sound_name_volume_and_no_routine_log(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("actions-job-start", "busy")
    assert_silent(result, state)
    assert playback.read_text().splitlines() == ["busy --volume 0.21"]


def test_explicit_mute_skips_playback(audio_harness):
    invoke, state, playback = audio_harness
    state.mkdir(parents=True)
    (state / "silent").touch()
    assert_silent(invoke("actions-job-start", "busy"), state)
    assert not playback.exists()


def test_disabled_env_skips_playback(audio_harness):
    invoke, state, playback = audio_harness
    assert_silent(invoke("actions-job-start", "busy",
                         extra={"CODEX_SOUND_HOOKS_DISABLED": "1"}), state)
    assert not playback.exists()
    assert not state.exists()


def test_busy_playback_is_not_an_error(audio_harness):
    invoke, state, playback = audio_harness
    state.mkdir()
    with (state / "play.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert_silent(invoke("actions-job-start", "busy"), state)
    assert not playback.exists()


def assert_failure(result, state, message):
    assert result.returncode == 0
    assert not (state / "events.log").exists()
    rows = journal(state).read_text().splitlines()
    assert len(rows) == 1
    assert rows[0].startswith("--priority user.err --tag codex-sound-hook -- ")
    assert message in rows[0]


def test_playback_errors_are_nonfatal(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("actions-job-finish", "error", extra={"FAKE_SOUND_EXIT": "7"})
    assert_failure(result, state, "playback=failed rc=7 reason=playback-command-failed")


def test_timeout_is_one_error(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("actions-job-start", "busy",
                    extra={"FAKE_SOUND_SLEEP": "3", "CODEX_SOUND_HOOK_TIMEOUT": "0.1"})
    assert_failure(result, state, "playback=failed rc=124 reason=playback-command-failed")


def test_missing_sound_executable_does_not_fail_job(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("actions-job-start", "busy",
                    extra={"CODEX_SOUND_HOOK_SOUND_BIN": "/nonexistent/sound"})
    assert_failure(result, state, "playback=failed rc=127 reason=executable-unavailable")
    assert not playback.exists()


def test_invalid_lock_is_an_error(audio_harness):
    invoke, state, playback = audio_harness
    state.mkdir()
    (state / "play.lock").mkdir()
    result = invoke("actions-job-start", "busy")
    assert_failure(result, state, "reason=playback-lock-unavailable")
    assert not playback.exists()


def test_invalid_state_is_an_error(audio_harness):
    invoke, state, playback = audio_harness
    state.write_text("not a directory")
    result = invoke("actions-job-start", "busy")
    assert_failure(result, state, "reason=state-directory-unavailable")
    assert not playback.exists()


def test_journal_failure_falls_back_to_stderr_not_disk(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("actions-job-finish", "error",
                    extra={"FAKE_SOUND_EXIT": "7", "FAKE_LOGGER_EXIT": "1"})
    assert result.returncode == 0
    assert "playback=failed rc=7" in result.stderr
    assert not (state / "events.log").exists()
    assert not journal(state).exists()


def test_untrusted_labels_are_bounded_and_sanitized(audio_harness):
    invoke, state, playback = audio_harness
    result = invoke("bad\nlabel", "x" * 150, extra={"FAKE_SOUND_EXIT": "2"})
    assert_failure(result, state, "event=unknown sound=unknown")


def test_historical_log_is_not_modified(audio_harness):
    invoke, state, playback = audio_harness
    state.mkdir()
    old = state / "events.log"
    old.write_text("historical evidence\n")
    assert invoke("actions-job-start", "busy").returncode == 0
    assert old.read_text() == "historical evidence\n"
    assert not journal(state).exists()


def test_sound_aliases_and_thermal_levels(sound_monitor):
    aliases = sound_monitor.SOUND_ALIASES
    assert aliases["repo-upgrade-start"] == "busy"
    assert aliases["repo-upgrade-failed"] == "error"
    assert aliases["undervoltage"] == "undervoltage"
    assert sound_monitor.thermal_level(69.9) == "normal"
    assert sound_monitor.thermal_level(70) == "warm"
    assert sound_monitor.thermal_level(75) == "hot"
    assert sound_monitor.thermal_level(80) == "critical"
    assert sound_monitor.thermal_level(None) == "unknown"
