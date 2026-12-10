"""Hardware-free end-to-end CLI compatibility checks."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts/gway"

def cli(tmp_path, executable, *args):
    env = dict(os.environ,
               GWAY_SOUND_GPIO_MUTE_FILE=str(tmp_path/"run"/"gpio-muted"),
               CODEX_SOUND_HOOK_STATE_DIR=str(tmp_path/"codex"),
               XDG_RUNTIME_DIR=str(tmp_path/"run"),
               XDG_STATE_HOME=str(tmp_path/"state"))
    return subprocess.run(["bash", str(SCRIPTS/executable), *args],
                          env=env, text=True, capture_output=True)

def test_sound_and_legacy_dispatcher_share_state(tmp_path):
    assert cli(tmp_path, "sound.sh", "status").stdout.strip() == "unmuted"
    assert cli(tmp_path, "sound.sh", "mute").stdout.strip() == "muted"
    assert cli(tmp_path, "gway-lcd-sound", "mute", "toggle", "--status").stdout.strip() == "muted"
    assert cli(tmp_path, "sound.sh", "unmute").stdout.strip() == "unmuted"
    assert cli(tmp_path, "sound.sh", "toggle", "--json").returncode == 0
    assert json.loads(cli(tmp_path, "sound.sh", "status", "--json").stdout)["muted"]

def test_sound_legacy_vocabulary(tmp_path):
    assert "ok" in cli(tmp_path, "sound.sh", "list").stdout
    assert cli(tmp_path, "sound.sh", "ok", "--dry-run").returncode == 0
    assert cli(tmp_path, "sound.sh", "bogus").returncode == 2

def test_status_does_not_create_state(tmp_path):
    assert cli(tmp_path, "sound.sh", "status", "--json").returncode == 0
    assert not (tmp_path/"run").exists()

def test_lcd_notification_and_read_only_status(tmp_path):
    assert cli(tmp_path, "sound.sh", "status").returncode == 0
    lcd = tmp_path/"state"/"lcd-lockfiles"/"lcd-event-11.lck"
    assert not lcd.exists()
    assert cli(tmp_path, "sound.sh", "mute").returncode == 0
    assert lcd.exists()
    assert "MUTED" in lcd.read_text()
    assert cli(tmp_path, "sound.sh", "status", "--json").returncode == 0
    assert "MUTED" in lcd.read_text()
    assert cli(tmp_path, "sound.sh", "unmute").returncode == 0
    assert "UNMUTED" in lcd.read_text()


def test_button_cues_are_listed_and_playable(tmp_path):
    listing = cli(tmp_path, "sound.sh", "list")
    assert listing.returncode == 0
    names = {line.split()[0] for line in listing.stdout.splitlines() if line.strip()}
    for name in ("button", "button-long", "button-cancel"):
        assert name in names
        assert cli(tmp_path, "sound.sh", name, "--dry-run").returncode == 0


def test_alert_alias_and_catalogue(tmp_path):
    listing = cli(tmp_path, "sound.sh", "list")
    assert "alert" in listing.stdout and "noise" in listing.stdout
    assert cli(tmp_path, "sound.sh", "alert", "--dry-run").returncode == 0
