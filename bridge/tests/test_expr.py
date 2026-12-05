"""Custom strategy rules (expression language) and AI-driven agents. Run: pytest -q"""
import json

import pytest

from app import main
from app.agents import AgentRunner
from app.expr import Compiled, ExprError
from app.strategy import StrategyError, backtest, normalize
from tests.test_agents import EMA, TF, FakeAI, arm, bars_from, cross_up, env, make_agent  # noqa: F401

H = {"Authorization": "Bearer " + "k" * 40}


def test_parse_and_evaluate():
    bars = bars_from(cross_up())[:-1]
    r = Compiled("crosses_above(ema(2), ema(4))").evaluate(bars)
    assert r[-1] is True and not any(r[:-1])
    assert Compiled("close > prev(close) and not (rsi(5) > 99)").evaluate(bars)[-1] is True
    assert Compiled("abs(change(close, 1)) >= 12").evaluate(bars)[-1] is True
    assert Compiled("close > highest(high, 5) - 100 or volume < 0").evaluate(bars)[-1] is True
    assert Compiled("hour >= 0 and weekday <= 6").evaluate(bars)[-1] is True
    assert Compiled("macd() > macd_signal() or macd() <= macd_signal()").evaluate(bars)[-1] is True
    assert Compiled("bb_upper(close, 20, 2) > bb_lower(close, 20, 2)").evaluate(bars)[-1] is True
    assert Compiled("close / 0 > 1").evaluate(bars)[-1] is False  # division by zero = no
    assert Compiled("ema(200) > 0").evaluate(bars)[-1] is False  # not warmed up = no
    assert Compiled("rsi(14) < 30").lookback >= 42


@pytest.mark.parametrize("src,msg", [
    ("", "Tomt"), ("close >", "Förväntade"), ("foo > 1", "Okänt namn"), ("bar(3)", "Okänd funktion"),
    ("ema(close, 2.5) > 1", "heltal"), ("ema(close, 5000) > 1", "1–1000"), ("close > 1 1", "Oväntat"),
    ("close $ 1", "Okänt tecken"), ("crosses_above(close)", "argument"), ("close > " + "1+" * 400 + "1", "för lång"),
    ("__import__('os')", "Okänt"), ("open.__class__", "Okänt"),
])
def test_errors(src, msg):
    with pytest.raises(ExprError) as e:
        Compiled(src)
    assert msg in str(e.value)


def test_custom_strategy_normalize_and_backtest_with_exit_rule():
    custom = {**EMA, "template": "custom", "params": {}, "rules": {"long": "crosses_above(ema(2), ema(4))",
                                                                  "exit_long": "close < prev(close)"}}
    s = normalize(custom, ["XAUUSD"])
    assert s["rules"]["short"] == "" and s["rules"]["exit_long"]
    with pytest.raises(StrategyError, match="Köpregeln"):
        normalize({**custom, "rules": {"long": "close >"}}, ["XAUUSD"])
    with pytest.raises(StrategyError, match="minst en regel"):
        normalize({**custom, "rules": {}}, ["XAUUSD"])
    closed = bars_from(cross_up())[:-1]
    nxt = closed[-1]["close"]
    tail = [{"time": closed[-1]["time"] + (k + 1) * TF, "open": nxt + 1, "high": nxt + 2, "low": nxt, "close": nxt + 1 - k * 0.5,
             "volume": 1} for k in range(4)]
    res = backtest(s, closed + tail, {"digits": 2, "volume_step": 0.01, "volume_min": 0.01}, 0.1,
                   lambda side, v, o, c: (c - o) * v * 100, "Europe/Stockholm", 0.10, 100)
    assert res["trades"][0]["exit_reason"] == "Exit-regel"


def test_ai_strategy_validation_and_no_backtest(env):
    c, _, _ = env
    ai = {**EMA, "template": "ai", "params": {}, "ai_strategy": {"provider": "claude", "instructions": "kort"}}
    assert "Beskriv" in c.post("/strategies", json=ai, headers=H).json()["detail"]
    ai["ai_strategy"]["instructions"] = "Köp guld vid tydlig upptrend på M15, sälj vid nedtrend. SL under senaste swing."
    assert "M5" in c.post("/strategies", json={**ai, "timeframe": "M1"}, headers=H).json()["detail"]  # M1 not allowed
    r = c.post("/strategies", json={**ai, "timeframe": "M15"}, headers=H)
    assert r.status_code == 200 and r.json()["config"]["ai_filter"]["enabled"] is False
    assert "backtestas" in c.post("/strategies/backtest", json={"strategy": {**ai, "timeframe": "M15"}}, headers=H).json()["detail"]


def test_ai_driven_agent_decides(env):
    c, broker, clock = env
    strat = {**EMA, "template": "ai", "params": {}, "ai_strategy": {"provider": "claude",
             "instructions": "Köp när priset tar fart uppåt efter en nedgång. Stäng om det vänder ner igen."}}
    aid = make_agent(c, strat)
    closes = cross_up(450)
    ai = FakeAI(json.dumps({"action": "hold", "reason": "Inget läge", "analysis": "Väntar."}))
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, closes[:-2])
    runner.tick()  # first pass only remembers
    clock.t += TF
    arm(broker, clock, closes[:-1])
    runner.tick()
    assert broker.positions() == [] and ai.prompts[-1]["strategi"].startswith("Köp när")
    # buy with the AI's own SL/TP
    clock.t += TF
    arm(broker, clock, closes)
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps({"action": "buy", "sl": round(px - 6, 2), "tp": round(px + 12, 2), "reason": "Vändning upp",
                            "analysis": "Högre botten och stark sista stapel."})
    runner.tick()
    pos = broker.positions()
    assert len(pos) == 1, [e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()][:4]
    assert pos[0]["side"] == "buy" and pos[0]["comment"] == f"agent:{aid}"
    ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    order = next(e for e in ev if e["kind"] == "order")
    assert order["payload"]["ai"]["analysis"] == "Högre botten och stark sista stapel."
    # tighten the SL, then close
    clock.t += TF
    arm(broker, clock, closes + [closes[-1] + 1])
    new_sl = round(broker.tick("XAUUSD")["bid"] - 3, 2)
    ai.answer = json.dumps({"action": "move_sl", "sl": new_sl, "reason": "Säkra", "analysis": "."})
    runner.tick()
    assert broker.positions()[0]["sl"] == new_sl
    ai.answer = json.dumps({"action": "close", "reason": "Vände ner", "analysis": "."})
    clock.t += TF
    arm(broker, clock, closes + [closes[-1] + 1, closes[-1]])
    runner.tick()
    assert broker.positions() == []
    # garbage = nothing happens
    ai.answer = "vet inte"
    clock.t += TF
    arm(broker, clock, closes + [closes[-1] + 1, closes[-1], closes[-1] - 1])
    runner.tick()
    assert c.get(f"/agents/events?agent_id={aid}", headers=H).json()[0]["message"].startswith("Oläsbart")


def test_hour_is_the_bar_close_time_like_the_session_filter():
    """H1 bar opening 08:00 Stockholm closes 09:00: 'hour' must say 9, the time the session filter sees."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    t0 = int(datetime(2026, 11, 25, 8, 0, tzinfo=ZoneInfo("Europe/Stockholm")).timestamp())
    bars = [{"time": t0 + i * 3600, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1} for i in range(3)]
    assert Compiled("hour == 9").evaluate(bars)[0] is True


def test_a_long_flat_rule_is_not_too_deep_but_real_nesting_is():
    """Many terms side by side (an FVG check over five bars) used to count as nesting depth."""
    long_rule = "ema(50) > ema(200) and (" + " or ".join(
        f"(prev(low,{k}) > prev(high,{k + 2}) and low <= prev(low,{k}) and close > prev(high,{k + 2}))" for k in range(1, 6)) + ")"
    Compiled(long_rule)
    with pytest.raises(ExprError, match="djupt"):
        Compiled("(" * 45 + "close" + ")" * 45)
