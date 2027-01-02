"""Export LCD/Sound's code-owned MCP tool descriptor without invoking a tool.

This is an input to future installer manifest construction, not a provider
manifest and not an activation or registration command.
"""
import json

from lcd_sound_mcp import TOOLS


def descriptor():
    return {"schema_version": 1, "kind": "provider_tool_descriptor",
            "source_id": "lcd_sound", "tools": list(TOOLS)}


def main():
    print(json.dumps(descriptor(), sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
