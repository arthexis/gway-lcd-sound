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


def test_installed_manifest_binds_exact_artifact_and_existing_tools(tmp_path):
    import hashlib
    import os
    import pytest

    revision = "a" * 40
    release = tmp_path / "mcp-releases" / revision
    executable = release / "scripts/gway/lcd-sound-mcp"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"inert fixture")
    executable.chmod(0o755)
    with patch.object(lcd_sound_mcp, "execute", side_effect=AssertionError("no invocation")):
        result = provider_descriptor.installed_manifest(revision, release)
    assert result["tools"] == provider_descriptor.descriptor()["tools"]
    assert result["transport"] == {
        "type": "stdio", "executable": str(executable), "argv": [str(executable)],
        "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
    }
    assert result["revision"] == revision
    if os.environ.get("GWAY_REMOTE_SOURCE"):
        # Use the pinned, reviewed Remote declaration parser and generic
        # existing-binding reconciliation against disposable registry evidence.
        code = """
import json, sys
from pathlib import Path
from unittest.mock import patch
from gway_remote.provider_manifest import validate
from gway_remote.provider_registration_evidence import verify_installed
from gway_remote.mcp_source_registry import SourceRegistration
raw=sys.stdin.buffer.read()
m=json.loads(raw)
s=validate(raw)
assert s["read_count"] == 0 and s["execute_count"] == 2
t=m["transport"]
entry=SourceRegistration(m["source_id"],m["revision"],t["executable"],tuple(t["argv"]),"arthe",True)
with patch("gway_remote.provider_registration_evidence.discover_installed_providers",return_value=(entry,)):
    receipt=verify_installed(raw)
    assert receipt["registered"] and not receipt["changed"]
    assert receipt["runtime_catalog_verification"] == "not_checked"

# A missing or changed administrative binding must not be silently accepted.
artifact=Path(t["executable"])
before=artifact.read_bytes()
wrong_revision=SourceRegistration(m["source_id"],"b"*40,t["executable"],tuple(t["argv"]),"arthe",True)
disabled=SourceRegistration(m["source_id"],m["revision"],t["executable"],tuple(t["argv"]),"arthe",False)
for entries in ((), (entry, entry), (wrong_revision,), (disabled,)):
    with patch("gway_remote.provider_registration_evidence.discover_installed_providers",return_value=entries):
        try:
            verify_installed(raw)
        except ValueError:
            pass
        else:
            raise AssertionError("unverified binding accepted")
    assert artifact.read_bytes() == before

# Verification of a digest mismatch is non-mutating as well.
changed=json.loads(raw)
changed["transport"]["executable_sha256"]="0"*64
with patch("gway_remote.provider_registration_evidence.discover_installed_providers",return_value=(entry,)):
    try:
        verify_installed(json.dumps(changed).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("mismatched artifact accepted")
assert artifact.read_bytes() == before
"""
        subprocess.run([sys.executable, "-c", code], input=json.dumps(result).encode(),
                       env={**os.environ, "PYTHONPATH": os.environ["GWAY_REMOTE_SOURCE"]},
                       check=True, timeout=10)
    executable.chmod(0o775)
    with pytest.raises(ValueError):
        provider_descriptor.installed_manifest(revision, release)
    executable.unlink()
    executable.symlink_to(tmp_path / "missing")
    with pytest.raises(OSError):
        provider_descriptor.installed_manifest(revision, release)


def test_publisher_keeps_existing_authority_and_rolls_back_reconciliation_failure():
    import yaml
    tasks = yaml.safe_load((ROOT / "ansible/playbooks/publish-mcp.yml").read_text())[0]["tasks"]
    publication = next(t for t in tasks if t["name"].startswith("Publish and verify pinned manifest"))
    names = [t["name"] for t in publication["block"]]
    assert names.index("Publish pinned manifest atomically and idempotently") < names.index("Reconcile the already authorized provider with Remote")
    receipt = next(t for t in publication["block"] if t.get("register") == "lcd_sound_registration_evidence")
    assert "registered" in receipt["failed_when"]
    assert "changed" in receipt["failed_when"]
    assert any(t["name"] == "Restore previous manifest atomically" for t in publication["rescue"])
    assert any(t["name"] == "Remove new manifest if no previous state existed" for t in publication["rescue"])
    declaration = next(t for t in tasks if t.get("register") == "lcd_sound_declared_provider")
    assert declaration["become_user"] == "arthe"
    assert declaration["when"] == "lcd_sound_remote_contract | bool"
