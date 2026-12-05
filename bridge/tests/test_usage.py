from app import main
from tests.test_ai import H, env  # noqa: F401


def test_ai_usage_and_limits_are_recorded(env):  # noqa: F811
    c, _, _ = env
    sink = main.S.ai.usage_sink
    sink("chat", "claude", "sonnet", {"type": "usage", "input": 1200, "output": 300, "cached": 5000, "cost_usd": 0.021})
    sink("agent", "codex", None, {"type": "usage", "input": 800, "output": 100, "cached": 0, "cost_usd": 0})
    sink("chat", "claude", None, {"type": "limits", "info": {"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.42}})
    u = c.get("/usage", headers=H).json()
    today = {(r["kind"], r["provider"]): r for r in u["periods"]["today"]}
    assert today[("chat", "claude")]["output"] == 300 and abs(today[("chat", "claude")]["cost"] - 0.021) < 1e-9
    assert today[("agent", "codex")]["n"] == 1
    assert u["limits"]["claude"]["info"]["utilization"] == 0.42 and u["limits"]["codex"] is None


def test_realtime_usage_is_priced(env):  # noqa: F811
    c, _, _ = env
    usage = {"input_tokens": 1000, "output_tokens": 2000,
             "input_token_details": {"audio_tokens": 1000, "text_tokens": 0, "cached_tokens": 0},
             "output_token_details": {"audio_tokens": 2000, "text_tokens": 0}}
    r = c.post("/usage/realtime", json={"model": "gpt-realtime", "usage": usage}, headers=H).json()
    assert abs(r["cost_usd"] - (1000 * 32 + 2000 * 64) / 1e6) < 1e-9  # $0.16
    mini = c.post("/usage/realtime", json={"model": "gpt-realtime-mini", "usage": usage}, headers=H).json()
    assert mini["cost_usd"] < r["cost_usd"]
    rows = {(x["kind"], x["provider"]): x for x in c.get("/usage", headers=H).json()["periods"]["d30"]}
    assert rows[("realtime", "openai")]["n"] == 2


def test_claude_result_reports_usage():
    from app.ai import ClaudeProvider
    ev = {"type": "result", "subtype": "success", "session_id": "s", "total_cost_usd": 0.05,
          "usage": {"input_tokens": 10, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 20},
          "modelUsage": {"claude-haiku": {}}}
    out = list(ClaudeProvider().parse(ev, {}))
    u = next(e for e in out if e["type"] == "usage")
    assert u["input"] == 15 and u["cached"] == 100 and u["output"] == 20 and u["model"] == "claude-haiku"
    assert out[-1]["type"] == "done"
