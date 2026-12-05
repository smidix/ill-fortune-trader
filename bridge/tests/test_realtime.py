from app import main, mcp_server, realtime

from tests.test_ai import H, env  # noqa: F401  (same app fixture)


def test_realtime_needs_a_key(env, monkeypatch):  # noqa: F811
    c, _, _ = env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert c.get("/ai/realtime", headers=H).json()["available"] is False
    r = c.post("/ai/realtime/session", headers=H)
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"]


def test_session_has_the_assistants_prompt_tools_and_voice(env, monkeypatch):  # noqa: F811
    c, _, _ = env
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    sent = {}

    def post(url, body, timeout=15):
        sent.update(url=url, body=body)
        return {"value": "ek_123", "expires_at": 1}

    monkeypatch.setattr(realtime, "_post", post)
    assert c.put("/ai/realtime", json={"voice": "cedar"}, headers=H).json()["voice"] == "cedar"
    c.put("/ai/settings", json={"allow_trading": False}, headers=H)
    out = c.post("/ai/realtime/session", headers=H).json()
    assert out["client_secret"] == "ek_123"
    s = sent["body"]["session"]
    names = {t["name"] for t in s["tools"]}
    assert "get_overview" in names and "place_order" not in names  # AI trading off: read-only tools only
    assert s["audio"]["output"]["voice"] == "cedar" and "Ill Fortune" in s["instructions"]
    assert "sk-test" not in str(out)  # the API key never reaches the browser


def test_tools_run_with_a_scoped_ai_token(env, monkeypatch):  # noqa: F811
    c, _, _ = env
    seen = []

    def call(method, path, body=None, query=None):
        tok = getattr(mcp_server._local, "key", None)
        seen.append((path, main.S.ai.token_scope(tok)))
        return {"ok": True}

    monkeypatch.setattr(mcp_server, "call", call)
    c.put("/ai/settings", json={"allow_trading": False}, headers=H)
    assert c.post("/ai/realtime/tool", json={"name": "get_overview", "arguments": "{}"}, headers=H).json()["result"]["ok"] is True
    assert seen and all(scope == "ai_read" for _, scope in seen)
    # writes are not even offered without the trading setting
    assert c.post("/ai/realtime/tool", json={"name": "place_order", "arguments": {}}, headers=H).json()["error"] == "UNKNOWN_TOOL"
    c.put("/ai/settings", json={"allow_trading": True}, headers=H)
    seen.clear()
    c.post("/ai/realtime/tool", json={"name": "get_overview", "arguments": {}}, headers=H)
    assert seen[0][1] == "ai_trade" and getattr(mcp_server._local, "key", None) is None


def test_realtime_call_is_kept_as_a_conversation(env):  # noqa: F811
    c, _, _ = env
    cid = c.post("/ai/realtime/log", json={"role": "user", "text": "Hur ser kontot ut?"}, headers=H).json()["conversation_id"]
    c.post("/ai/realtime/log", json={"conversation_id": cid, "role": "assistant", "text": "Tiotusen dollar."}, headers=H)
    msgs = c.get(f"/ai/conversations/{cid}", headers=H).json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["parts"][0]["text"] == "Tiotusen dollar."
