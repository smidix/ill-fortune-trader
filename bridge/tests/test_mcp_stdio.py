import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "app" / "mcp_server.py"


def test_mcp_server_speaks_utf8_even_with_a_windows_code_page():
    # On Windows a piped stdout defaults to cp1252; Codex then dropped the server (invalid UTF-8) and the AI had no tools.
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "BRIDGE_MCP_TOKEN": "x"}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    out = subprocess.run([sys.executable, str(SCRIPT)], input="".join(json.dumps(m) + "\n" for m in msgs).encode(),
                         capture_output=True, env=env, timeout=20).stdout
    text = out.decode("utf-8")  # raises if the server wrote cp1252 bytes
    lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert "\r" not in text and "ägarens" in lines[0]["result"]["instructions"]
    assert any(t["name"] == "get_overview" for t in lines[1]["result"]["tools"])
