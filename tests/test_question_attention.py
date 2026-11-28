import importlib.util
from pathlib import Path
import threading
import time

SOURCE = Path(__file__).parents[1] / "scripts/gway/question_attention.py"
SPEC = importlib.util.spec_from_file_location("question_attention", SOURCE)
alert = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(alert)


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
