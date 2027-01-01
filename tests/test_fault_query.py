"""Local operator fault view; no actual sudo, SQLite production store or node."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

GWAY = Path(__file__).resolve().parents[1] / "scripts/gway"
sys.path.insert(0, str(GWAY))
import fault_query as f  # noqa: E402
from lcd_engine.system_info import collectors  # noqa: E402
import lcd_sound_mcp  # noqa: E402


def fixtures(tmp_path, monkeypatch):
    monkeypatch.setattr(collectors.socket, "gethostname", lambda: "gway-001")
    p = tmp_path / "faults.sqlite3"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE faults (key TEXT PRIMARY KEY, epoch_us INTEGER, boot TEXT, unit TEXT, kind TEXT, detail TEXT)")
        db.executemany("INSERT INTO faults VALUES(?,?,?,?,?,?)", [
            ("a", 100*10**6, "boot", "old", "error", "outside"),
            ("b", 110*10**6, "boot", "session-1.scope", "error", "first"),
            ("c", 500*10**6, "boot", "session-2.scope", "error", "second"),
            ("d", 900*10**6, "boot", "codec", "hardware", "hello\x1b[31m"),
            ("e", 1011*10**6, "boot", "future", "error", "after projection"),
        ])
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"schema":"gway-remote/fault-summary/v1", "node":"gway-001",
                                   "window_seconds":900,"fault_count":3,"observed_at_epoch":1010}))
    return p, summary


def test_exact_lcd_window_and_bounded_entries(tmp_path, monkeypatch, capsys):
    db, summary = fixtures(tmp_path, monkeypatch)
    before = db.read_bytes()
    result = f.query(15, 2, now=1030, store=db, summary_path=summary)
    assert result["count"] == result["summary"]["fault_count"] == 3
    assert result["groups"][0] == {"unit":"session-*.scope","kind":"error","count":2}
    assert [r["unit"] for r in result["entries"]] == ["codec","session-2.scope"]
    f.render(result)
    output = capsys.readouterr().out
    assert "Showing 2/3" in output and "\\u001b" in output and "\x1b" not in output
    assert db.read_bytes() == before
    assert f.query(15, 50, now=1300, store=db, summary_path=summary)["last_known"]
    custom = f.query(1, 50, now=1030, store=db, summary_path=summary)
    assert custom["count"] == 1 and custom["entries"][0]["unit"] == "future"


def test_missing_store_is_not_zero_or_created(tmp_path):
    missing = tmp_path/"missing.sqlite3"
    r = f.query(store=missing, summary_path=tmp_path/"missing.json", now=999)
    assert r["status"] == "unavailable" and r["count"] is None
    assert not missing.exists()


def test_fixed_privileged_query_uses_existing_sudo_and_no_network(tmp_path, monkeypatch):
    _, summary = fixtures(tmp_path, monkeypatch)
    def fail(*args):
        raise sqlite3.OperationalError("access denied")
    monkeypatch.setattr(f,"read_records",fail)
    calls=[]
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"count":3,"groups":[],"entries":[]}), "")
    monkeypatch.setattr(f.subprocess,"run",runner)
    assert f.query(now=1030, summary_path=summary)["count"] == 3
    argv = calls[0]
    assert argv[:8] == ["/usr/bin/sudo","-n","/usr/bin/sqlite3","-readonly","-batch","-noheader","-init","/dev/null"]
    assert argv[8] == str(f.STORE) and argv[9].lstrip().startswith("WITH window AS")
    assert f.query(now=1030, summary_path=summary, allow_sudo=False)["status"] == "unavailable"
    assert len(calls) == 1
    assert f.query(now=1030, summary_path=tmp_path/"missing")["status"] == "unavailable"
    assert len(calls) == 1


def test_aliases_and_no_remote_fault_action(monkeypatch):
    for script, args in [
        ("gway-lcd-route",["faults","--help"]),
        ("gway-lcd-sound",["faults","--help"]),
        ("gway-lcd-sound",["lcd","faults","--help"]),
        ("lcd",["faults","--help"]),
    ]:
        r=subprocess.run(["bash",str(GWAY/script),*args],text=True,capture_output=True,env=os.environ)
        assert r.returncode == 0 and "--minutes" in r.stdout and "--no-sudo" in r.stdout
    for action in ("faults",):
        with pytest.raises(ValueError):
            lcd_sound_mcp.command_for("lcd",{"action":action})


def test_json_exit_and_limits(monkeypatch,capsys):
    monkeypatch.setattr(f,"query",lambda *a,**kw:{"status":"unavailable","count":None})
    assert f.main(["-j"]) == 1
    assert json.loads(capsys.readouterr().out)["count"] is None
    for args in (["--minutes","0"], ["--limit","201"], ["--minutes","not-number"]):
        with pytest.raises(SystemExit) as error:
            f.main(args)
        assert error.value.code == 2
