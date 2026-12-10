import importlib.util
from pathlib import Path
import threading
import time
import json

SOURCE = Path(__file__).parents[1] / "scripts/gway/question_attention.py"
SPEC = importlib.util.spec_from_file_location("question_attention", SOURCE)
alert = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(alert)


def test_question_cue_uses_managed_gpio_player(monkeypatch):
    calls = []
    monkeypatch.setattr(alert.subprocess, "run", lambda command, **kwargs: calls.append(command))
    alert.play_cue()
    assert calls == [[str(SOURCE.resolve().with_name("sound.sh")), "--event",
                      "PermissionRequest", "--source", "codex", "--backend", "gpio"]]
    assert Path(calls[0][0]).is_file()


def test_repeats_until_matching_completion(tmp_path, monkeypatch):
    cues = []
    monkeypatch.setattr(alert.subprocess, "run", lambda *a, **k: cues.append(1))
    event = {"session_id": "a", "turn_id": "b", "tool_use_id": "c"}
    worker = threading.Thread(target=alert.run, args=("start", tmp_path, event),
                              kwargs={"interval": 0.05}, daemon=True)
    worker.start()
    deadline = time.monotonic() + 2
    while len(cues) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(cues) >= 2
    alert.run("stop", tmp_path, {**event, "tool_use_id": "other"})
    assert worker.is_alive()
    alert.run("stop", tmp_path, event)
    worker.join(timeout=1)
    assert not worker.is_alive()


def test_stop_or_interrupt_before_start_is_not_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(alert.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    event = {"session_id": "a", "turn_id": "b", "tool_use_id": "c"}
    alert.run("stop", tmp_path, event)
    alert.run("start", tmp_path, event)
    other = {**event, "tool_use_id": "d"}
    alert.run("cancel", tmp_path, other)
    alert.run("start", tmp_path, other)


def test_async_waits_for_each_question_across_turns(tmp_path, monkeypatch):
    cues = []
    monkeypatch.setattr(alert, "play_cue", lambda: cues.append(1))
    event = {"session_id": "s", "turn_id": "original", "tool_use_id": "call",
             "tool_input": {"questions": [{}, {}]}}
    worker = threading.Thread(target=alert.run_async, args=("start-async", tmp_path, event),
                              kwargs={"interval": .02, "max_duration": 2}, daemon=True)
    worker.start()
    def answer(index):
        envelope = {"questionItemId": json.dumps(["request_user_input_async", "call", index]),
                    "question": "Private question", "answer": "Private answer"}
        return {"session_id": "s", "turn_id": "later", "prompt":
                "<send_user_message_question_reply>" + json.dumps(envelope) +
                "</send_user_message_question_reply>"}
    alert.run_async("answer-async", tmp_path, answer(0))
    time.sleep(.05)
    assert worker.is_alive()
    alert.run_async("answer-async", tmp_path, answer(1))
    worker.join(timeout=1)
    assert not worker.is_alive() and cues
    assert all("Private" not in p.read_text() for p in tmp_path.rglob("*.done"))


def test_async_timeout(tmp_path, monkeypatch):
    cues = []
    monkeypatch.setattr(alert, "play_cue", lambda: cues.append(1))
    event = {"session_id": "s", "turn_id": "t", "tool_use_id": "call",
             "tool_input": {"questions": [{}]}}
    alert.run_async("answer-async", tmp_path, {"session_id": "s", "prompt": "hello"})
    alert.run_async("start-async", tmp_path, event, interval=.02, max_duration=.07)
    assert len(cues) >= 2


def test_plain_reply_stops_outstanding_questions_in_same_session(tmp_path, monkeypatch):
    monkeypatch.setattr(alert, "play_cue", lambda: None)
    event = {"session_id": "s", "turn_id": "t", "tool_use_id": "call",
             "tool_input": {"questions": [{}]}}
    worker = threading.Thread(target=alert.run_async, args=("start-async", tmp_path, event),
                              kwargs={"interval": .02}, daemon=True)
    worker.start()
    directory = alert.async_directory(tmp_path, "s", "call")
    for _ in range(100):
        if directory.exists():
            break
        time.sleep(.01)
    alert.run_async("answer-async", tmp_path, {"session_id": "other", "prompt": "hello"})
    assert worker.is_alive()
    alert.run_async("answer-async", tmp_path, {"session_id": "s", "prompt": "hello"})
    worker.join(timeout=1)
    assert not worker.is_alive()


def test_async_answer_before_start_is_not_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(alert, "play_cue", lambda: (_ for _ in ()).throw(AssertionError()))
    reply = {"questionItemId": json.dumps(["request_user_input_async", "call", 0]),
             "answer": "yes"}
    alert.run_async("answer-async", tmp_path, {"session_id": "s", "prompt":
                    "<send_user_message_question_reply>" + json.dumps(reply) +
                    "</send_user_message_question_reply>"})
    alert.run_async("start-async", tmp_path, {"session_id": "s", "turn_id": "t",
                    "tool_use_id": "call", "tool_input": {"questions": [{}]}})


def test_async_has_no_two_minute_cutoff(tmp_path, monkeypatch):
    class Clock:
        now = 0.0
        def monotonic(self):
            return self.now
        def sleep(self, seconds):
            self.now += seconds
    clock = Clock()
    monkeypatch.setattr(alert, "time", clock)
    cues = []
    def cue():
        cues.append(clock.now)
        if clock.now > 125:
            (alert.async_directory(tmp_path, "s", "call") / "0.done").touch()
    monkeypatch.setattr(alert, "play_cue", cue)
    alert.run_async("start-async", tmp_path, {"session_id": "s", "turn_id": "t",
                    "tool_use_id": "call", "tool_input": {"questions": [{}]}})
    assert cues[-1] > 125


def test_dismiss_obsolete_call_stops_only_matching_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(alert, "play_cue", lambda: None)
    def start(call):
        event = {"session_id": "s", "turn_id": "t", "tool_use_id": call,
                 "tool_input": {"questions": [{}]}}
        worker = threading.Thread(target=alert.run_async, args=("start-async", tmp_path, event),
                                  kwargs={"interval": .02}, daemon=True)
        worker.start()
        return worker
    first, other = start("obsolete"), start("still-relevant")
    alert.dismiss_async(tmp_path, "obsolete")
    first.join(timeout=1)
    assert not first.is_alive()
    assert other.is_alive()
    alert.dismiss_async(tmp_path, "still-relevant")
    other.join(timeout=1)
    assert not other.is_alive()


def test_dismiss_before_start_is_not_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(alert, "play_cue", lambda: (_ for _ in ()).throw(AssertionError()))
    alert.dismiss_async(tmp_path, "call")
    alert.run_async("start-async", tmp_path, {"session_id": "s", "turn_id": "t",
                    "tool_use_id": "call", "tool_input": {"questions": [{}]}})
