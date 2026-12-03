import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))
import lcd_operator_requests as m

RID = "a" * 32


def record(**fields):
    return {"state": "pending", "answer": None, "request": {
        "id": RID, "title": "Deployment", "question": "Which target?",
        "multiple": False, "allow_text": True,
        "choices": [{"id": "canary", "label": "Canary"}, {"id": "hold", "label": "Hold"}],
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), **fields}}


class LCDOperatorRequestTests(unittest.TestCase):
    def test_confirmation_and_cancel(self):
        panel = m.Panel(record())
        self.assertIsNone(panel.gesture("long"))
        self.assertIsNone(panel.choice)
        panel.gesture("short")
        self.assertEqual(panel.choice["id"], "canary")
        self.assertIsNone(panel.gesture("long"))
        self.assertTrue(panel.confirm)
        panel.gesture("short")
        self.assertFalse(panel.confirm)
        panel.gesture("short")
        self.assertEqual(panel.choice["id"], "hold")
        self.assertIsNone(panel.gesture("long"))
        self.assertEqual(panel.gesture("long"), "hold")
        panel.gesture("short")
        panel.gesture("short")
        self.assertIsNone(panel.choice)

    def test_complex_or_ambiguous_content_is_android_only(self):
        for fields in ({"multiple": True}, {"choices": []}, {"question": "Qué?"},
                       {"question": "Q" * 129}, {"choices": [{"id": "a", "label": "é"}]},
                       {"choices": [{"id": "a", "label": "Same"}, {"id": "b", "label": "Same"}]}):
            with self.assertRaises(ValueError):
                m.Panel(record(**fields))

    def test_closed_or_changed_request_never_submits(self):
        panel = m.Panel(record())
        panel.gesture("short")
        panel.gesture("long")
        for changed in ({"state": "answered", "request": panel.request}, record(question="Different?")):
            client = Mock(return_value=changed)
            self.assertEqual(m.submit("config", panel, "canary", client=client), "NO LONGER OPEN")
            client.assert_called_once_with("config", "get", RID)

    def test_answer_receipt_and_uncertain_post_reconciliation(self):
        panel = m.Panel(record())
        panel.gesture("short")
        with self.assertRaises(ValueError):
            m.submit("config", panel, "canary", client=Mock())
        panel.gesture("long")
        calls = []
        answered = copy.deepcopy(panel.record)
        def client(config, *args):
            calls.append(args)
            if args[0] == "answer":
                answered.update(state="answered", answer={"id": args[3], "selected": ["canary"], "text": None})
                raise OSError("lost response")
            return answered
        self.assertEqual(m.submit("config", panel, "canary", client=client), "ANSWER ACCEPTED")
        self.assertEqual([a[0] for a in calls], ["get", "answer", "get"])
        self.assertEqual(calls[1][4:], ("--select", "canary"))

    def test_alert_generic_sound_dedup_and_action_opt_in(self):
        broker, play = Mock(), Mock()
        client = Mock(return_value={"items": [record()]})
        rows = m.poll(broker, "config", set(), client=client, play=play)
        call = broker.operation.call_args
        self.assertEqual(call.args, ("publish",))
        self.assertNotIn("action", call.kwargs)
        self.assertEqual(call.kwargs["lines"], ["OPERATOR QUESTION", "ANSWER IN ANDROID"])
        self.assertNotIn("Which target?", str(call))
        m.poll(broker, "config", set(rows), allow_answer=True, client=client, play=play)
        self.assertEqual(broker.operation.call_args.kwargs["action"]["args"], {"request_id": RID})
        play.assert_called_once()

    def test_modal_requires_two_long_releases_and_honors_cancel(self):
        row = record()
        broker = Mock()
        broker.operation.return_value = {"token": "opaque"}
        broker.event.side_effect = [{"type": "gesture", "gesture": "short"},
            {"type": "gesture", "gesture": "long"}, {"type": "terminal", "reason": "cancel"}]
        client = Mock()
        event = {"type": "invoke", "invocation_id": "invoke", "action": m.ACTION,
                 "args": {"request_id": RID}}
        m.modal(broker, "config", event, {RID: row}, client=client)
        client.assert_not_called()
        broker.operation.assert_any_call("release", token="opaque")

    def test_default_reuses_existing_feed_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "operator-responder.json"
            with patch.object(m, "CONFIG", missing), patch.object(m.subprocess, "run") as run:
                run.return_value = Mock(returncode=0, stdout=b'{"items":[]}')
                self.assertEqual(m.call(missing, "pending"), {"items": []})
                self.assertEqual(run.call_args.args[0], [m.REMOTE, "request", "--local-reply", "pending"])
                with self.assertRaises(FileNotFoundError):
                    m.call(Path(temp) / "other.json", "pending")

    def test_config_requires_private_responder_role(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(json.dumps({"role": "responder"}))
            path.chmod(0o600)
            self.assertEqual(m.private_config(path), path)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                m.private_config(path)
            path.chmod(0o600)
            path.write_text(json.dumps({"role": "producer"}))
            with self.assertRaises(ValueError):
                m.private_config(path)


if __name__ == "__main__":
    unittest.main()
