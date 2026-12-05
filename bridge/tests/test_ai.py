"""AI assistant: token scopes, MCP tools and chat turns against fake CLIs. Run: pytest -q"""
import json
import os
import stat
import sys
import textwrap

import pytest
from fastapi.testclient import TestClient

from app import main, mcp_server
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker

KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def env(tmp_path):
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD", "BTCUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=RuleConfig(max_lot=0.10, daily_loss_limit=100.0, profit_target_min=50.0, profit_target_max=100.0))
    broker = MockBroker(settings.symbols, seed=1)
    broker._set_mid("XAUUSD", 4000.0)
    main.init(settings, broker)
    main.S.ai.workdir = tmp_path / "work"
    main.S.ai.workdir.mkdir()
    return TestClient(main.app), broker, tmp_path


def bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


# ---- token scopes -------------------------------------------------------------
def test_ai_read_token_scope(env):
    c, _, _ = env
    tok = main.S.ai.issue_token(trading=False)
    assert c.get("/snapshot", headers=bearer(tok)).status_code == 200
    assert c.get("/candles?symbol=XAUUSD&count=20", headers=bearer(tok)).status_code == 200
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": 3990}, headers=bearer(tok))
    assert r.status_code == 403
    assert c.post("/positions/1/close", headers=bearer(tok)).status_code == 403
    # never: accounts, AI routes, websocket tickets
    assert c.get("/accounts", headers=bearer(tok)).status_code == 403
    assert c.get("/ai/status", headers=bearer(tok)).status_code == 403
    assert c.post("/ws-ticket", headers=bearer(tok)).status_code == 403
    assert c.post("/accounts/1/switch", headers=bearer(tok)).status_code == 403


def test_ai_trade_token_still_obeys_rules(env):
    c, broker, _ = env
    tok = main.S.ai.issue_token(trading=True)
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.10}, headers=bearer(tok))
    assert r.status_code == 422 and r.json()["error"] == "SL_REQUIRED"
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.5, "sl": 3995}, headers=bearer(tok))
    assert r.json()["error"] == "MAX_LOT"
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": 3995}, headers=bearer(tok))
    assert r.status_code == 200
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": 3995}, headers=bearer(tok))
    assert r.json()["error"] == "MAX_POSITIONS"
    assert c.get("/ai/status", headers=bearer(tok)).status_code == 403


def test_revoked_and_unknown_tokens(env):
    c, _, _ = env
    tok = main.S.ai.issue_token(trading=True)
    main.S.ai.revoke(tok)
    assert c.get("/snapshot", headers=bearer(tok)).status_code == 401
    assert c.get("/snapshot", headers=bearer("ai_made_up")).status_code == 401
    expired = main.S.ai.issue_token(trading=False, ttl=-1)
    assert c.get("/snapshot", headers=bearer(expired)).status_code == 401


# ---- MCP server ---------------------------------------------------------------
def _route_mcp_through(c, tok, monkeypatch):
    def call(method, path, body=None, query=None, timeout=30):
        r = c.request(method, path, json=body, params=query, headers=bearer(tok))
        d = r.json()
        if r.status_code >= 400:
            raise mcp_server.ToolError(d.get("message") or d.get("detail"), d.get("error"))
        return d
    monkeypatch.setattr(mcp_server, "call", call)  # the tools look up `call` at call time


def rpc(tools, method, params=None, mid=1):
    return mcp_server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}, tools)


def test_mcp_lists_write_tools_only_when_trading():
    names = lambda tools: {t["name"] for t in rpc(tools, "tools/list")["result"]["tools"]}  # noqa: E731
    ro, rw = names(mcp_server.tools_for(False)), names(mcp_server.tools_for(True))
    assert "place_order" not in ro and "close_position" not in ro and "get_overview" in ro
    assert {"place_order", "modify_position", "close_position", "cancel_order"} <= rw
    assert rpc(mcp_server.tools_for(False), "initialize", {"protocolVersion": "2025-06-18"})["result"]["serverInfo"]
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, []) is None
    # a write tool can't be called through a read-only server even by name
    r = rpc(mcp_server.tools_for(False), "tools/call", {"name": "place_order", "arguments": {}})
    assert "error" in r


def test_mcp_server_over_stdio():
    import subprocess
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    r = subprocess.run([sys.executable, "-I", mcp_server.__file__], input="".join(json.dumps(m) + "\n" for m in msgs),
                       capture_output=True, text=True, timeout=20)
    out = [json.loads(line) for line in r.stdout.splitlines()]
    assert [o["id"] for o in out] == [1, 2]
    assert "place_order" not in {t["name"] for t in out[1]["result"]["tools"]}


def test_mcp_place_order_goes_through_rules(env, monkeypatch):
    c, _, _ = env
    _route_mcp_through(c, main.S.ai.issue_token(trading=True), monkeypatch)
    tools = mcp_server.tools_for(True)
    r = rpc(tools, "tools/call", {"name": "place_order",
                                  "arguments": {"symbol": "XAUUSD", "side": "buy", "volume": 0.5, "sl": 3995}})
    out = json.loads(r["result"]["content"][0]["text"])
    assert r["result"]["isError"] and out["error"] == "MAX_LOT"
    r = rpc(tools, "tools/call", {"name": "place_order",
                                  "arguments": {"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": 3995}})
    assert not r["result"]["isError"]
    events = c.get("/rules/events", headers=H).json()
    placed = [e for e in events if e["code"] == "ORDER_PLACED"]
    assert placed and placed[0]["payload"]["request"]["comment"] == "ai"
    r = rpc(tools, "tools/call", {"name": "get_candles", "arguments": {"symbol": "XAUUSD", "count": 20}})
    assert len(json.loads(r["result"]["content"][0]["text"])["rows"]) == 20


# ---- chat turns with fake CLIs ------------------------------------------------
FAKE_CLAUDE = r'''
import json, sys
args = sys.argv[1:]
open(ARGS_FILE, "a").write(json.dumps(args) + "\n")
assert args[args.index("--tools") + 1] == ""
assert "--strict-mcp-config" in args
cfg = json.load(open(args[args.index("--mcp-config") + 1]))
srv = cfg["mcpServers"]["trader"]
assert srv["env"]["BRIDGE_MCP_TOKEN"].startswith("ai_")
assert "BRIDGE_API_KEY" not in __import__("os").environ
def out(o): print(json.dumps(o), flush=True)
def turn(prompt, first):
    if first:
        out({"type": "system", "subtype": "init", "session_id": "sess-1"})
    out({"type": "stream_event", "event": {"type": "message_start"}})
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "Behöver kontot."}}})
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Kollar "}}})
    out({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "Behöver kontot."}, {"type": "text", "text": "Kollar "},
        {"type": "tool_use", "id": "t1", "name": "mcp__trader__get_overview", "input": {}}]}})
    out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
        "content": [{"type": "text", "text": "{\"equity\": 1000}"}]}]}})
    out({"type": "stream_event", "event": {"type": "message_start"}})
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Du fick: " + prompt}}})
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": "Du fick: " + prompt}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "x", "session_id": "sess-1"})
if "--input-format" in args and not globals().get("NO_STREAM"):
    for i, line in enumerate(sys.stdin):  # a warm process: one message per line, stays alive
        msg = json.loads(line)
        out({"type": "user", "message": msg["message"]})  # echo, like --replay-user-messages
        turn(msg["message"]["content"][0]["text"], i == 0)
else:
    turn(sys.stdin.read(), True)
'''

FAKE_CODEX = r'''
import json, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
open(ARGS_FILE, "a").write(json.dumps(args) + "\n")
for feat in ("shell_tool", "unified_exec"):
    assert args[args.index(feat) - 1] == "--disable"
assert args[-1] == "-"
def out(o): print(json.dumps(o), flush=True)
out({"type": "thread.started", "thread_id": "th-1"})
out({"type": "item.started", "item": {"id": "i1", "type": "mcp_tool_call", "server": "trader", "tool": "place_order",
     "arguments": {"symbol": "XAUUSD"}, "status": "in_progress"}})
out({"type": "item.completed", "item": {"id": "i1", "type": "mcp_tool_call", "server": "trader", "tool": "place_order",
     "arguments": {"symbol": "XAUUSD"}, "status": "failed", "error": {"message": "MAX_LOT"}}})
out({"type": "item.completed", "item": {"id": "r1", "type": "reasoning", "text": "Lot för stor."}})
out({"type": "item.completed", "item": {"id": "i2", "type": "agent_message", "text": "Avvisad: max lot."}})
out({"type": "turn.completed", "usage": {}})
'''


def fake_cli(tmp_path, name, body, monkeypatch, env_var):
    args_file = tmp_path / f"{name}-args.jsonl"
    p = tmp_path / name
    p.write_text(f"#!{sys.executable}\nARGS_FILE = {str(args_file)!r}\n" + textwrap.dedent(body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv(env_var, str(p))
    monkeypatch.setenv("BRIDGE_API_KEY", KEY)  # must be stripped before the CLI starts
    return args_file


def chat(c, **body):
    with c.stream("POST", "/ai/chat", json=body, headers=H) as r:
        assert r.status_code == 200
        return [json.loads(line) for line in r.iter_lines() if line]


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_claude_chat_turn_and_resume(env, monkeypatch):
    c, _, tmp = env
    args_file = fake_cli(tmp, "claude", FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    evs = chat(c, message="hej", provider="claude")
    assert evs[0]["type"] == "conversation"
    cid = evs[0]["id"]
    kinds = [e["type"] for e in evs]
    assert kinds[-1] == "done" and "tool" in kinds and "tool_result" in kinds
    conv = c.get(f"/ai/conversations/{cid}", headers=H).json()
    assert not conv["running"] and "session_id" not in conv
    user, bot = conv["messages"]
    assert user["parts"][0]["text"] == "hej"
    assert [p["type"] for p in bot["parts"]] == ["thinking", "text", "tool", "text"]
    assert bot["parts"][0]["text"] == "Behöver kontot."
    assert bot["parts"][1]["text"] == "Kollar "  # streamed once, not duplicated by the full message
    assert bot["parts"][2]["name"] == "get_overview" and bot["parts"][2]["ok"] is True
    assert bot["parts"][3]["text"] == "Du fick: hej"
    # trading allowed by default -> MCP server started with --trading
    first = json.loads(args_file.read_text().splitlines()[0])
    assert "--resume" not in first and "--input-format" in first
    evs2 = chat(c, message="igen", conversation_id=cid)
    assert evs2[-1]["type"] == "done"
    assert len(args_file.read_text().splitlines()) == 1  # the same warm Claude process answered again
    bot2 = c.get(f"/ai/conversations/{cid}", headers=H).json()["messages"][3]
    assert bot2["parts"][-1]["text"] == "Du fick: igen"
    # an idle warm process is closed; the next message resumes the session in a new one
    main.S.ai.close_idle(idle=0)
    chat(c, message="tredje", conversation_id=cid)
    third = json.loads(args_file.read_text().splitlines()[1])
    assert third[third.index("--resume") + 1] == "sess-1"
    main.S.ai.close_idle(idle=0)
    assert not list(main.S.ai.workdir.glob("mcp-*.json"))  # temp MCP config cleaned up
    assert not main.S.ai._tokens  # tokens revoked with the process


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_codex_chat_turn_trading_off(env, monkeypatch):
    c, _, tmp = env
    args_file = fake_cli(tmp, "codex", FAKE_CODEX, monkeypatch, "CODEX_BIN")
    r = c.put("/ai/settings", json={"allow_trading": False, "default_provider": "codex"}, headers=H)
    assert r.json()["allow_trading"] is False
    evs = chat(c, message="köp guld")
    cid = evs[0]["id"]
    assert evs[0]["provider"] == "codex"
    bot = c.get(f"/ai/conversations/{cid}", headers=H).json()["messages"][1]
    assert bot["parts"][0]["type"] == "tool" and bot["parts"][0]["ok"] is False
    assert bot["parts"][1] == {"type": "thinking", "text": "Lot för stor."}
    assert bot["parts"][2]["text"] == "Avvisad: max lot."
    args = json.loads(args_file.read_text().splitlines()[0])
    mcp_args = next(a for a in args if a.startswith("mcp_servers.trader.args="))
    assert "--trading" not in mcp_args
    chat(c, message="igen", conversation_id=cid)
    args = json.loads(args_file.read_text().splitlines()[1])
    assert args[args.index("resume") + 1] == "th-1"


def test_chat_missing_cli_reports_error(env, monkeypatch):
    c, _, tmp = env
    monkeypatch.setenv("CLAUDE_BIN", str(tmp / "nope"))
    evs = chat(c, message="hej", provider="claude")
    assert evs[-1]["type"] == "error" and "inte installerat" in evs[-1]["message"]
    conv = c.get(f"/ai/conversations/{evs[0]['id']}", headers=H).json()
    assert conv["messages"][1]["error"]
    assert c.delete(f"/ai/conversations/{evs[0]['id']}", headers=H).json()["ok"]
    assert c.get("/ai/conversations", headers=H).json() == []


def test_journal_merges_notes_and_survives_web_down(env, monkeypatch):
    c, broker, _ = env
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": 3990}, headers=H)
    pid = r.json()["result"]["position"]
    broker.close(pid)
    calls = []

    def fake_web(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET":
            return [{"position_id": pid, "setup": "Pullback", "emotion": 2, "rule_breaks": ["FOMO"], "notes": "För tidigt in"}]
        return {"ok": True}

    monkeypatch.setattr(main, "_web", fake_web)
    tok = main.S.ai.issue_token(trading=False)  # notes don't need trading rights
    d = c.get("/journal?days=5", headers=bearer(tok)).json()
    t = next(x for x in d["trades"] if x["position_id"] == pid)
    assert t["journal"]["rule_breaks"] == ["FOMO"] and d["warning"] is None
    assert c.post(f"/journal/{pid}/note", json={"note": "Lärdom: vänta på stängning"}, headers=bearer(tok)).status_code == 200
    assert calls[-1] == ("POST", "/api/internal/journal", {"position_id": pid, "note": "Lärdom: vänta på stängning", "setup": None})

    def down(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(main, "_web", down)
    d = c.get("/journal?days=5", headers=H).json()
    assert d["warning"] and d["trades"][0]["journal"] is None
    assert c.post(f"/journal/{pid}/note", json={"note": "x"}, headers=H).status_code == 502
    names = {t[0] for t in mcp_server.tools_for(False)}
    assert {"get_journal", "add_journal_note"} <= names


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_voice_turn_gets_voice_instructions_but_stores_plain_text(env, monkeypatch):
    c, _, tmp = env
    fake_cli(tmp, "claude", FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    evs = chat(c, message="köp guld", provider="claude", voice=True)
    conv = c.get(f"/ai/conversations/{evs[0]['id']}", headers=H).json()
    assert conv["messages"][0]["parts"][0]["text"] == "köp guld"
    reply = conv["messages"][1]["parts"][-1]["text"]
    assert reply.startswith("Du fick: [Röstsamtal") and reply.endswith("köp guld")  # the fake echoes the prompt


def test_ai_can_build_and_backtest_a_custom_strategy(env, monkeypatch):
    c, _, _ = env
    custom = {"name": "AI-regel", "template": "custom", "symbol": "XAUUSD", "timeframe": "M5",
              "rules": {"long": "crosses_above(ema(9), ema(21))", "short": "crosses_below(ema(9), ema(21))"}}
    _route_mcp_through(c, main.S.ai.issue_token(trading=False), monkeypatch)
    r = rpc(mcp_server.tools_for(False), "tools/call", {"name": "save_strategy", "arguments": {"config": custom}})
    assert "error" in r  # not even listed without trading rights
    opts = json.loads(rpc(mcp_server.tools_for(False), "tools/call", {"name": "get_strategy_options", "arguments": {}})
                      ["result"]["content"][0]["text"])
    assert "crosses_above" in opts["templates"]["custom"]["syntax"]
    bt = rpc(mcp_server.tools_for(False), "tools/call", {"name": "backtest_strategy", "arguments": {"config": custom, "bars": 1000}})
    assert not bt["result"]["isError"] and "stats" in json.loads(bt["result"]["content"][0]["text"])
    _route_mcp_through(c, main.S.ai.issue_token(trading=True), monkeypatch)
    r = rpc(mcp_server.tools_for(True), "tools/call", {"name": "save_strategy", "arguments": {"config": custom}})
    sid = json.loads(r["result"]["content"][0]["text"])["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    r = rpc(mcp_server.tools_for(True), "tools/call", {"name": "create_agent", "arguments": {"strategy_id": sid, "login": login}})
    aid = json.loads(r["result"]["content"][0]["text"])["id"]
    r = rpc(mcp_server.tools_for(True), "tools/call", {"name": "set_agent_enabled", "arguments": {"agent_id": aid, "enabled": True}})
    assert json.loads(r["result"]["content"][0]["text"])["enabled"] is True


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_cli_without_streaming_input_falls_back(env, monkeypatch):
    c, _, tmp = env
    from app import ai
    monkeypatch.setattr(ai, "FIRST_EVENT", 0.5)
    args_file = fake_cli(tmp, "claude", "NO_STREAM = True\n" + FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    evs = chat(c, message="hej", provider="claude")
    assert evs[-1]["type"] == "done"  # answered by an ordinary process after the warm one stayed silent
    runs = [json.loads(x) for x in args_file.read_text().splitlines()]
    assert len(runs) == 2 and "--input-format" in runs[0] and "--input-format" not in runs[1]


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_voice_turn_uses_fast_model_low_effort_and_context(env, monkeypatch):
    c, _, tmp = env
    args_file = fake_cli(tmp, "claude", FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    evs = chat(c, message="hur går det", provider="claude", voice=True)
    args = json.loads(args_file.read_text().splitlines()[0])
    assert args[args.index("--model") + 1] == "haiku" and args[args.index("--effort") + 1] == "low"
    reply = c.get(f"/ai/conversations/{evs[0]['id']}", headers=H).json()["messages"][1]["parts"][-1]["text"]
    assert "Läget just nu" in reply and "equity" in reply  # the account picture rode along with the question


@pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a shebang")
def test_warm_starts_the_process_before_the_first_message(env, monkeypatch):
    c, _, tmp = env
    args_file = fake_cli(tmp, "claude", FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    r = c.post("/ai/warm", json={"provider": "claude"}, headers=H).json()
    cid = r["conversation_id"]
    import time as _t
    for _ in range(100):  # the process is registered before it has written its arguments: wait for both
        if cid in main.S.ai._live and args_file.exists() and args_file.read_text().strip():
            break
        _t.sleep(0.05)
    assert cid in main.S.ai._live and len(args_file.read_text().splitlines()) == 1
    evs = chat(c, message="hej", conversation_id=cid, voice=True)
    assert evs[-1]["type"] == "done"
    assert len(args_file.read_text().splitlines()) == 1  # the warmed process answered; nothing new started
    assert c.post("/ai/warm", json={"conversation_id": cid}, headers=H).json()["conversation_id"] == cid


def test_voice_calls_use_the_voice_provider(env):
    c = env[0] if isinstance(env, tuple) else env
    assert c.put("/ai/settings", json={"default_provider": "codex"}, headers=H).json()["voice_provider"] == "claude"
    r = c.post("/ai/warm", json={}, headers=H).json()
    assert r["provider"] == "claude"
    # an old ChatGPT voice conversation is left for a fresh Claude one; an explicit provider is respected
    codex = c.post("/ai/warm", json={"provider": "codex"}, headers=H).json()
    assert codex["provider"] == "codex"
    again = c.post("/ai/warm", json={"conversation_id": codex["conversation_id"]}, headers=H).json()
    assert again["provider"] == "claude" and again["conversation_id"] != codex["conversation_id"]
    assert c.put("/ai/settings", json={"voice_provider": "codex"}, headers=H).json()["voice_provider"] == "codex"


def test_switch_model_in_a_conversation(env, monkeypatch):
    c, _, tmp = env
    args_file = fake_cli(tmp, "claude", FAKE_CLAUDE, monkeypatch, "CLAUDE_BIN")
    evs = chat(c, message="hej", provider="claude", model="sonnet")
    cid = next(e["id"] for e in evs if e["type"] == "conversation")
    assert c.get(f"/ai/conversations/{cid}", headers=H).json()["model"] == "sonnet"
    assert c.patch(f"/ai/conversations/{cid}", json={"model": "opus"}, headers=H).json()["model"] == "opus"
    chat(c, message="igen", conversation_id=cid)
    last = args_file.read_text().splitlines()[-1]
    assert "opus" in last


def test_rename_conversation(env):
    c, _, _ = env
    cid = c.post("/ai/realtime/log", json={"role": "user", "text": "hej"}, headers=H).json()["conversation_id"]
    r = c.patch(f"/ai/conversations/{cid}", json={"title": "  Guld   setup  "}, headers=H).json()
    assert r["title"] == "Guld setup" and c.get(f"/ai/conversations/{cid}", headers=H).json()["title"] == "Guld setup"
