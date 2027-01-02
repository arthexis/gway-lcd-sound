"""Offline tool declaration is exactly the already published provider contract."""
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/gway"))
try:
    import lcd_sound_mcp
    import provider_descriptor
finally:
    sys.path.pop(0)


def test_descriptor_preserves_existing_tool_list_and_scopes():
    with patch.object(lcd_sound_mcp, "execute", side_effect=AssertionError("no invocation")):
        tools = lcd_sound_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        record = provider_descriptor.descriptor()
    assert record == {"schema_version": 1, "kind": "provider_tool_descriptor",
                      "source_id": "lcd_sound", "tools": tools}
    assert {t["name"] for t in tools} == {"lcd", "sound"}
    assert all(t["annotations"]["readOnlyHint"] is False for t in tools)
    assert tools[0]["inputSchema"]["properties"]["seconds"]["maximum"] == 300


def test_cli_prints_only_descriptor():
    result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/gway/provider_descriptor.py")],
                            check=True, capture_output=True, text=True, timeout=5)
    assert not result.stderr
    assert json.loads(result.stdout) == provider_descriptor.descriptor()
