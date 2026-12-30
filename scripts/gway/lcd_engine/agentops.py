"""Local, bounded AgentOps display and fixed voice commands; no GPIO ownership."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .model import Payload
from .voice import read_voice

AGENT = Path.home() / ".local/bin/agent"
START = "base.agentops.voice.start"
STOP = "base.agentops.voice.stop"


def budget_percent(window, now):
    try:
        value = window["remaining_percent"]
        observed = datetime.fromisoformat(window["observed_at"].replace("Z", "+00:00"))
        reset = datetime.fromisoformat(window["resets_at"].replace("Z", "+00:00"))
        if (window["available"] is True and type(value) in (int, float)
                and 0 <= value <= 100 and 0 <= (now-observed).total_seconds() <= 900
                and now < reset):
            return f"{int(value)}%"
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    return "?"


def native_wait_label(wait, now):
    """Redacted snapshot only; the operator-request notifier owns sound/modal."""
    if not isinstance(wait, dict):
        return "Reply unknown"
    state = wait.get("state")
    if state == "unavailable":
        return "Reply unknown"
    generation, sequence, count = (wait.get(k) for k in ("generation", "sequence", "request_count"))
    try:
        if (type(generation) is not int or not 0 <= generation <= 256
                or type(sequence) is not int or not 1 <= sequence <= 128
                or type(count) is not int or not 1 <= count <= 4
                or type(wait.get("delivery_confirmed")) is not bool):
            return "Reply unknown"
        updated = datetime.fromisoformat(wait["updated_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(wait["expires_at"].replace("Z", "+00:00"))
        if updated.tzinfo is None or expires.tzinfo is None or updated > now:
            return "Reply unknown"
        if state == "waiting" and now >= expires:
            return "Reply expired?"
        if state == "resolved":
            return "Reply confirmed" if wait["delivery_confirmed"] else "Reply unknown"
        if wait["delivery_confirmed"] and state != "turn_ended":
            return "Reply unknown"
        return {"waiting": "Question pending", "reply_pending": "Reply uncertain",
                "reply_sent": "Reply sent?",
                "abandoned": "Wait abandoned", "expired_unconfirmed": "Reply expired?",
                "turn_ended": "Turn ended"}.get(state, "Reply unknown")
    except (TypeError, ValueError, KeyError, AttributeError):
        return "Reply unknown"


def budget_values(data, now):
    data = data if isinstance(data, dict) else {}
    budget = data.get("budget", {})
    if not isinstance(budget, dict):
        budget = {}
    quota = data.get("quota", {})
    short = budget.get("five_hour", {})
    weekly = budget.get("weekly", {})
    short_na = (isinstance(quota, dict) and quota.get("plan") in ("pro", "prolite")
                and quota.get("applicable_windows") == ["weekly"]
                and isinstance(short, dict) and short.get("applicable") is False
                and short.get("available") is False)
    pacing = data.get("budget_pacing")
    def expected_percent(key, window):
        row = pacing.get(key) if isinstance(pacing, dict) else None
        if not isinstance(row, dict) or budget_percent(window, now) == "?":
            return "N/A"
        used, expected = row.get("actual_used_percent"), row.get("working_linear_expected_used_percent")
        if (type(used) in (int, float) and type(expected) in (int, float)
                and 0 <= used <= 100 and 0 <= expected <= 100
                and abs(used - (100 - window["remaining_percent"])) <= .02):
            return f"{int(expected + 0.5)}%"
        return "N/A"
    weekly_percent = budget_percent(weekly, now)
    weekly_wle = expected_percent("weekly", weekly)
    return short_na, budget_percent(short, now), weekly_percent, weekly_wle, expected_percent("five_hour", short)


def compact_budget(data, now):
    short_na, short, weekly, wle, _ = budget_values(data, now)
    line = f"5H{'NA' if short_na else short} W{weekly} WLE{wle}"
    # On this one-line summary WLE always corresponds to the weekly window.
    if len(line) > 16:
        line = line.replace("%", "")
    if len(line) > 16:
        line = line.replace(" WLE", "WLE")
    return line


def combined_frame(data, remote, *, now=None, feedback=None):
    now = now or datetime.now(timezone.utc)
    admission = data.get("admission") if isinstance(data, dict) else None
    agent = "?"
    if isinstance(admission, dict):
        count, capacity = admission.get("active_count"), admission.get("capacity")
        if type(count) is int and type(capacity) is int and 0 <= count <= capacity <= 999:
            agent = f"{count}/{capacity}"
    remote_text = f"{remote[0]}/{remote[1]}" if remote is not None else "?"
    line1 = f"REM {remote_text} AOP {agent}"
    if len(line1) > 16:
        line1 = f"REM{remote_text} AOP{agent}"
    if len(line1) > 16:
        line1 = f"R{remote_text} AOP{agent}"
    return Payload(line1, feedback or compact_budget(data, now), "remote")


def frame(data, index=0, *, now=None, feedback=None):
    now = now or datetime.now(timezone.utc)
    admission = data.get("admission", {}) if isinstance(data, dict) else {}
    if not isinstance(admission, dict):
        admission = {}
    count, capacity = admission.get("active_count"), admission.get("capacity")
    if type(count) is not int or type(capacity) is not int or not 0 <= count <= capacity <= 999:
        return Payload("AGENT OPS", feedback or "Status unknown", "agentops")
    rows = ["Hold for voice"] if admission.get("available") is True else ["Admission busy"]
    if count >= capacity:
        rows.append("Capacity full")
    else:
        rows.append(f"{capacity-count} slots free")
    short_na, short_percent, weekly_percent, weekly_wle, short_wle = budget_values(data, now)
    if short_na:
        rows.append(compact_budget(data, now))
    else:
        rows.append((f"5H{short_percent} WLE{short_wle}",
                     f"W{weekly_percent} WLE{weekly_wle}"))
    reservations = admission.get("reservations")
    if isinstance(reservations, list):
        seen = set()
        for reservation in reservations[:min(count, capacity, 8)]:
            if not isinstance(reservation, dict):
                continue
            issue = reservation.get("issue")
            at = reservation.get("at")
            if isinstance(issue, str) and isinstance(at, str):
                try:
                    identity = (issue.casefold(), datetime.fromisoformat(at.replace("Z", "+00:00")))
                    if identity[1].tzinfo is None or identity in seen:
                        continue
                    seen.add(identity)
                except ValueError:
                    continue
            if isinstance(issue, str) and "/" in issue:
                rows.append(issue.split("/", 1)[1][:16])
            if "native_wait" in reservation:
                rows.append(native_wait_label(reservation["native_wait"], now))
                continue
            phase = reservation.get("progress")
            if isinstance(phase, dict) and phase.get("freshness") == "fresh":
                label = {"executing": "Agent executing", "waiting_for_operator": "Awaiting reply", "provisioning": "Agent preparing",
                         "delivering": "Agent reporting"}.get(phase.get("phase"))
                if label:
                    rows.append(label)
    elif isinstance(admission.get("active_issue"), str):
        rows.append(admission["active_issue"].split("/")[-1][:16])
    row = rows[index % len(rows)]
    if isinstance(row, tuple) and not feedback:
        return Payload(row[0], row[1], "agentops")
    return Payload(f"AGENT OPS {count}/{capacity}"[:16],
                   feedback or row, "agentops")


class AgentConsole:
    def __init__(self, executable=AGENT, *, clock=time.monotonic, run=subprocess.run):
        self.executable, self.clock, self.run = executable, clock, run
        self.lock = threading.Lock()
        self.data = None
        self.updated = float("-inf")
        self.next_refresh = float("-inf")
        self.refreshing = False
        self.index = 0
        self.working = False
        self.stop_pending = False
        self.feedback = None
        self.feedback_until = 0.

    def available(self):
        return self.executable.is_file()

    def _command(self, args, timeout):
        return self.run(args, capture_output=True, text=True, timeout=timeout,
                        stdin=subprocess.DEVNULL, check=True)

    def _refresh(self):
        try:
            doc = json.loads(self._command([str(self.executable), "status", "--json"], 8).stdout)
            data = doc["data"] if doc["status"] == "ok" else None
            if not isinstance(data, dict):
                data = None
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            data = None
        with self.lock:
            self.data, self.updated = data, self.clock()
            self.refreshing = False

    def refresh_if_due(self):
        """Schedule a bounded refresh without waiting for an LCD frame."""
        with self.lock:
            now = self.clock()
            if now >= self.next_refresh and not self.refreshing:
                self.next_refresh = now + 60
                self.refreshing = True
                threading.Thread(target=self._refresh, daemon=True).start()

    def payload(self):
        self.refresh_if_due()
        with self.lock:
            now = self.clock()
            data = self.data if now-self.updated <= 120 else None
            message = self.feedback if now < self.feedback_until else None
            if self.working:
                message = "Voice switching"
            result = frame(data, self.index, feedback=message)
            self.index += 1
            return result

    def combined_payload(self, remote, *, now=None):
        self.refresh_if_due()
        with self.lock:
            tick = self.clock()
            data = self.data if tick-self.updated <= 120 else None
            message = self.feedback if tick < self.feedback_until else None
            if self.working:
                message = "Voice switching"
            return combined_frame(data, remote, now=now, feedback=message)

    def detail_pages(self, now=None):
        """Build cached detail pages for optional operator interaction."""
        with self.lock:
            data = self.data if self.clock()-self.updated <= 120 else None
        # At most 3 summary rows and 2 per each of 8 reservations.
        pages = (frame(data, index, now=now) for index in range(19))
        return tuple(dict.fromkeys((page.line1, page.line2) for page in pages))

    def request(self, action, lock_dirs):
        """One worker; explicit stop can follow an in-flight start."""
        if action not in (START, STOP):
            return
        with self.lock:
            if self.working:
                if action == STOP:
                    self.stop_pending = True
                return
            self.working = True
            threading.Thread(target=self._voice, args=(action, lock_dirs), daemon=True).start()

    def _voice(self, action, lock_dirs):
        while True:
            feedback = None
            try:
                if action == START:
                    # The existing monitor owns the 80s capture limit.
                    try:
                        self._command(["systemctl", "--user", "is-active",
                                       "codex-voice-monitor.service"], 3)
                    except (OSError, subprocess.SubprocessError):
                        feedback = "Monitor inactive"
                        raise RuntimeError("monitor inactive")
                    observed = read_voice(lock_dirs, self.clock())
                    if observed and observed.mode == "on":
                        feedback = "Voice active"
                    else:
                        with self.lock:
                            admission = (self.data or {}).get("admission", {})
                            available = (self.clock()-self.updated <= 120 and
                                         isinstance(admission, dict) and
                                         admission.get("available") is True)
                        if not available:
                            feedback = "Admission busy"
                        else:
                            self._command([str(self.executable), "voice", "start"], 90)
                            feedback = "Voice started"
                else:
                    self._command([str(self.executable), "voice", "stop"], 40)
                    feedback = "Voice stopped"
            except (OSError, subprocess.SubprocessError, RuntimeError):
                feedback = feedback or ("Voice unavailable" if action == START else "Voice stop error")
            with self.lock:
                self.feedback, self.feedback_until = feedback[:16], self.clock()+30
                if self.stop_pending:
                    self.stop_pending = False
                    action = STOP
                else:
                    self.working = False
                    return
