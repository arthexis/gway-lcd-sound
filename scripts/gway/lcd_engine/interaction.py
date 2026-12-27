"""Pure LCD interaction state; host supplies monotonic edge/deadline times.

No GPIO, I/O, sleeps, subprocesses or callbacks. The host serializes calls,
consumes decisions and owns authorization, rendering and producer queues.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import isfinite
from secrets import token_urlsafe


@dataclass(frozen=True)
class Decision:
    kind: str
    screen_id: str | None = None
    token: str | None = None


@dataclass
class Modal:
    token: str
    idle_until: float
    acquired_at: float


class Interaction:
    def __init__(self, *, long_seconds: float = .8,
                 cancel_seconds: float = 4., idle_seconds: float = 300.):
        if not all(isfinite(x) for x in (long_seconds, cancel_seconds, idle_seconds)):
            raise ValueError("nonfinite timing")
        if not 0 < long_seconds < cancel_seconds < idle_seconds:
            raise ValueError("invalid timing thresholds")
        self.long_seconds = long_seconds
        self.cancel_seconds = cancel_seconds
        self.idle_seconds = idle_seconds
        self.modal: Modal | None = None
        self._pressed_at: float | None = None
        self._screen: str | None = None
        self._owner: str | None = None
        self._consumed = False
        self._long_armed = False
        self._cancel_base = False
        self._feedback: deque[str] = deque(maxlen=3)

    def discard_press(self) -> None:
        """Forget an incomplete gesture without dispatch or lease renewal."""
        self._pressed_at = self._screen = self._owner = None
        self._consumed = self._long_armed = self._cancel_base = False
        self._feedback.clear()

    def take_feedback(self) -> tuple[str, ...]:
        """Drain threshold cues; host dispatches the same earcon asynchronously."""
        feedback = tuple(self._feedback)
        self._feedback.clear()
        return feedback

    @property
    def held(self) -> bool:
        return self._pressed_at is not None and not self._consumed

    @property
    def deadline(self) -> float | None:
        deadlines = []
        if self.modal:
            deadlines.append(self.modal.idle_until)
        if self._pressed_at is not None and not self._consumed:
            if not self._long_armed:
                deadlines.append(self._pressed_at + self.long_seconds)
            deadlines.append(self._pressed_at + self.cancel_seconds)
        return min(deadlines, default=None)

    def acquire(self, now: float) -> str:
        """Host calls only after authorizing an invocation; no takeover."""
        if self.modal:
            raise ValueError("modal already active")
        token = token_urlsafe(24)
        self.modal = Modal(token, now + self.idle_seconds, now)
        return token

    def owns(self, token: str) -> bool:
        return self.modal is not None and self.modal.token == token

    def close(self, token: str, *, reason: str = "exit") -> Decision | None:
        if not self.owns(token):
            return None
        self.modal = None
        if self._pressed_at is not None:
            self._consumed = True
        return Decision(reason, token=token)

    def advance(self, now: float) -> Decision | None:
        """Call at the next deadline (one-shot timer), not via GPIO polling."""
        if (self._pressed_at is not None and not self._consumed
                and not self._long_armed
                and now >= self._pressed_at + self.long_seconds):
            self._long_armed = True
            self._feedback.append("long-armed")
        if (self._pressed_at is not None and not self._consumed
                and now >= self._pressed_at + self.cancel_seconds):
            self._feedback.append("cancel-threshold")
            self._consumed = True
            if self.modal and self.modal.token == self._owner:
                return self.close(self._owner, reason="cancel")
            if self._cancel_base and self._screen is not None:
                return Decision("cancel-base", screen_id=self._screen)
        if self.modal and now >= self.modal.idle_until:
            return self.close(self.modal.token, reason="timeout")
        return None

    def press(self, now: float, screen_id: str | None, *, cancel_base=False) -> Decision | None:
        """Accept a debounced falling edge and capture the confirmed frame."""
        decision = self.advance(now)
        if self._pressed_at is None:
            self._pressed_at = now
            self._screen = screen_id
            self._cancel_base = cancel_base and self.modal is None
            self._owner = self.modal.token if self.modal else None
            self._consumed = False
            self._long_armed = False
            self._feedback.append("pressed")
            if self.modal:
                self.modal.idle_until = now + self.idle_seconds
        return decision

    def release(self, now: float, screen_id: str | None) -> Decision | None:
        """Accept a debounced rising edge; never emit long before release."""
        decision = self.advance(now)
        if self._pressed_at is None:
            return decision
        start, captured, owner, consumed = (
            self._pressed_at, self._screen, self._owner, self._consumed)
        self._pressed_at = None
        self._screen = self._owner = None
        self._consumed = False
        if decision or consumed:
            return decision
        kind = "long" if now >= start + self.long_seconds else "short"
        if owner is not None:
            if not self.owns(owner):
                return None
            self.modal.idle_until = now + self.idle_seconds
            return Decision(kind, token=owner)
        if self.modal or captured is None or captured != screen_id:
            return None  # no action on a replaced/unconfirmed screen
        return Decision(kind, screen_id=captured)
