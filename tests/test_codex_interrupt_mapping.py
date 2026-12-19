import json
from pathlib import Path
import subprocess


def test_codex_interrupt_maps_to_warning(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/gway/sound.sh"
    database = tmp_path / "private" / "events.sqlite3"
    for event, expected in (("Interrupt", "warning"), ("Stop", "ok")):
        result = subprocess.run(
            ["bash", str(script), "--event", event, "--source", "codex", "--resolve",
             "--event-db", str(database)],
            capture_output=True, text=True, check=True, timeout=10,
        )
        assert json.loads(result.stdout) == {
            "source": "codex", "event": event, "sound": expected, "matched_source": "codex",
        }
