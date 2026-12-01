"""Interaction contract tests: no hardware or sleeping."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))

from lcd_engine.interaction import Decision, Interaction


def test_short_and_long_boundary():
    state = Interaction()
    state.press(0, "clock")
    assert state.release(.79, "clock") == Decision("short", "clock")
    state.press(10, "stats")
    assert state.release(10.8, "stats") == Decision("long", "stats")


def test_stale_or_unconfirmed_screen_is_not_actionable():
    state = Interaction()
    state.press(0, "old")
    assert state.release(1, "new") is None
    state.press(2, None)
    assert state.release(3, None) is None


def test_cancel_fires_before_release_without_long():
    state = Interaction()
    token = state.acquire(0)
    state.press(1, "modal")
    assert state.deadline == 1.8
    assert state.advance(1.8) is None
    assert state.deadline == 5
    assert state.advance(4.99) is None
    assert state.advance(5) == Decision("cancel", token=token)
    assert not state.owns(token)
    assert state.release(6, "clock") is None


def test_cancel_boundary_even_when_timer_is_late():
    state = Interaction()
    token = state.acquire(0)
    state.press(1, "modal")
    assert state.release(5, "modal") == Decision("cancel", token=token)


def test_very_long_outside_modal_is_noop():
    state = Interaction()
    state.press(0, "stats")
    assert state.advance(4) is None
    assert state.release(5, "stats") is None


def test_modal_idle_and_owner_scoped_gestures():
    state = Interaction()
    token = state.acquire(0)
    state.press(299, "modal")
    assert state.release(300, "updated") == Decision("long", token=token)
    assert state.deadline == 600
    assert state.advance(599.99) is None
    assert state.advance(600) == Decision("timeout", token=token)


def test_stale_token_and_owner_exit_mid_press():
    state = Interaction()
    first = state.acquire(0)
    state.press(1, "modal")
    assert state.close(first, reason="owner-lost") == Decision("owner-lost", token=first)
    second = state.acquire(2)
    assert second != first
    assert state.close(first) is None
    assert state.release(3, "modal") is None
    assert state.owns(second)


def test_modal_does_not_steal_preexisting_gesture():
    state = Interaction()
    state.press(0, "normal")
    token = state.acquire(.1)
    assert state.release(1, "modal") is None
    assert state.owns(token)


def test_duplicate_edges_do_not_restart_press():
    state = Interaction()
    state.press(0, "stats")
    state.press(.5, "stats")
    assert state.release(1, "stats") == Decision("long", "stats")
    assert state.release(2, "stats") is None


def test_three_feedback_pulses_while_held():
    state = Interaction()
    token = state.acquire(0)
    state.press(1, "modal")
    assert state.take_feedback() == ("pressed",)
    state.press(1.1, "modal")
    assert state.take_feedback() == ()
    assert state.advance(1.79) is None
    assert state.take_feedback() == ()
    assert state.advance(1.8) is None
    assert state.take_feedback() == ("long-armed",)
    assert state.advance(3) is None
    assert state.take_feedback() == ()
    assert state.advance(5) == Decision("cancel", token=token)
    assert state.take_feedback() == ("cancel-threshold",)
    assert state.release(6, "clock") is None
    assert state.take_feedback() == ()


def test_short_and_long_feedback_without_cancel():
    state = Interaction()
    state.press(0, "clock")
    assert state.release(.2, "clock") == Decision("short", "clock")
    assert state.take_feedback() == ("pressed",)
    state.press(1, "clock")
    assert state.advance(1.8) is None
    assert state.take_feedback() == ("pressed", "long-armed")
    assert state.release(2, "clock") == Decision("long", "clock")
    assert state.take_feedback() == ()


def test_delayed_timer_still_classifies_cancel_once():
    state = Interaction()
    state.press(0, "clock")
    assert state.release(4, "clock") is None
    assert state.take_feedback() == ("pressed", "long-armed", "cancel-threshold")
    assert state.advance(5) is None
    assert state.take_feedback() == ()
