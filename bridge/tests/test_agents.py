"""Strategies, backtests and agents against the mock broker. Run: pytest -q"""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agents import AgentRunner
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker
from app.oslock import file_lock
from app.strategy import Signals, StrategyError, atr, backtest, ema, normalize, rsi, volume

KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}
T0 = 1_764_064_800  # 2025-11-25 10:00 Europe/Stockholm (Tuesday)
TF = 900


def bars_from(closes, end=T0, rng=1.0):
    """M15 bars ending with the one that closed at `end`, plus one forming bar."""
    n = len(closes)
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append({"time": end - (n - i) * TF, "open": o, "high": max(o, c) + rng, "low": min(o, c) - rng,
                    "close": c, "volume": 10})
    out.append({"time": end, "open": closes[-1], "high": closes[-1], "low": closes[-1], "close": closes[-1], "volume": 1})
    return out


def cross_up(n=60, base=4000.0):
    """Falls steadily, then the last closed bar jumps: fast EMA crosses up through slow on that bar."""
    closes = [base - i * 0.5 for i in range(n - 1)]
    return closes + [closes[-1] + 12]


EMA = {"name": "Test", "template": "ema_cross", "symbol": "XAUUSD", "timeframe": "M15",
       "params": {"fast": 2, "slow": 4, "trend": 0},
       "risk": {"atr_period": 2, "sl_atr": 1.5, "tp_atr": 3, "sizing": "fixed", "lot": 0.01, "risk_usd": 20},
       "filters": {"hours_from": 0, "hours_to": 24, "weekdays": [0, 1, 2, 3, 4, 5, 6], "close_on_opposite": False}}


# ---- indicators & strategy ------------------------------------------------------
def test_indicators():
    assert ema([5.0] * 10, 3)[-1] == pytest.approx(5.0)
    assert ema([1.0, 2.0], 3) == [None, None]
    assert rsi([float(i) for i in range(30)], 14)[-1] == 100.0
    r = rsi([10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10.0], 14)[-1]
    assert 40 < r < 60
    bars = [{"high": 11.0, "low": 9.0, "close": 10.0} for _ in range(20)]
    assert atr(bars, 14)[-1] == pytest.approx(2.0)


def test_normalize_validates():
    s = normalize(EMA, ["XAUUSD"])
    assert s["params"] == {"fast": 2, "slow": 4, "trend": 0} and s["ai_filter"]["enabled"] is False
    with pytest.raises(StrategyError):
        normalize({**EMA, "params": {"fast": 10, "slow": 5}}, ["XAUUSD"])
    with pytest.raises(StrategyError):
        normalize({**EMA, "symbol": "EURUSD"}, ["XAUUSD"])
    with pytest.raises(StrategyError):
        normalize({**EMA, "template": "magic"}, ["XAUUSD"])
    with pytest.raises(StrategyError):
        normalize({**EMA, "risk": {**EMA["risk"], "sl_atr": 0}}, ["XAUUSD"])


def test_signals_each_template():
    s = normalize(EMA, ["XAUUSD"])
    closed = bars_from(cross_up())[:-1]
    sig = Signals(s, closed)
    assert sig.at(len(closed) - 1)["side"] == "buy"
    assert sig.at(len(closed) - 2) is None
    # mirrored -> sell
    down = bars_from([8000 - c for c in cross_up()])[:-1]
    assert Signals(s, down).at(len(down) - 1)["side"] == "sell"
    # trend filter against the move blocks it
    st = normalize({**EMA, "params": {"fast": 2, "slow": 4, "trend": 50}}, ["XAUUSD"])
    assert Signals(st, closed).at(len(closed) - 1) is None
    # breakout
    flat = [4000.0 + (i % 2) for i in range(59)] + [4010.0]
    sb = normalize({**EMA, "template": "breakout", "params": {"lookback": 20, "trend": 0}}, ["XAUUSD"])
    b = bars_from(flat, rng=0.2)[:-1]
    assert Signals(sb, b).at(len(b) - 1)["side"] == "buy"
    # RSI turning up out of oversold
    rs = normalize({**EMA, "template": "rsi_reversion", "params": {"period": 5, "low": 30, "high": 70, "trend": 0}}, ["XAUUSD"])
    r = bars_from([4000.0 - i * 2 for i in range(59)] + [3900.0])[:-1]
    assert Signals(rs, r).at(len(r) - 1)["side"] == "buy"


def test_volume_sizing_never_above_max_lot():
    spec = {"volume_step": 0.01, "volume_min": 0.01}
    s = normalize({**EMA, "risk": {**EMA["risk"], "sizing": "risk", "risk_usd": 50}}, ["XAUUSD"])
    assert volume(s, loss_per_lot=100, spec=spec, max_lot=0.10) == 0.10   # 0.5 wanted, capped
    assert volume(s, loss_per_lot=1000, spec=spec, max_lot=0.10) == 0.05
    assert volume(s, loss_per_lot=100000, spec=spec, max_lot=0.10) == 0.0  # too small


def test_backtest_tp_and_daily_limit():
    s = normalize(EMA, ["XAUUSD"])
    closed = bars_from(cross_up())[:-1]
    # after the signal the market rallies far enough to hit TP
    rally = [{"time": closed[-1]["time"] + (k + 1) * TF, "open": closed[-1]["close"] + k * 3,
              "high": closed[-1]["close"] + k * 3 + 2, "low": closed[-1]["close"] + k * 3 - 1,
              "close": closed[-1]["close"] + k * 3 + 1, "volume": 1} for k in range(12)]
    res = backtest(s, closed + rally, {"digits": 2, "volume_step": 0.01, "volume_min": 0.01}, spread=0.2,
                   profit=lambda side, v, o, c: (c - o) * v * 100 * (1 if side == "buy" else -1),
                   tz="Europe/Stockholm", max_lot=0.10, daily_loss_limit=100)
    t = res["trades"][-1]
    assert t["side"] == "buy" and t["exit_reason"] == "TP" and t["pnl"] > 0
    st = res["stats"]
    assert st["count"] == len(res["trades"]) and st["net"] == pytest.approx(sum(x["pnl"] for x in res["trades"]))


def test_backtest_on_mock_history_is_consistent():
    b = MockBroker(["XAUUSD"], seed=3)
    s = normalize({**EMA, "params": {"fast": 9, "slow": 21, "trend": 0}, "timeframe": "M5"}, ["XAUUSD"])
    bars = b.candles("XAUUSD", "M5", 1500)[:-1]
    res = backtest(s, bars, b.symbol_spec("XAUUSD"), 0.25, lambda side, v, o, c: b.calc_profit("XAUUSD", side, v, o, c),
                   "Europe/Stockholm", 0.10, 100)
    st = res["stats"]
    assert st["count"] > 0 and st["wins"] <= st["count"]
    assert all(t["volume"] <= 0.10 for t in res["trades"])
    assert st["net"] == pytest.approx(sum(t["pnl"] for t in res["trades"]), abs=0.05)


# ---- agents ---------------------------------------------------------------------
class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class ScriptedBroker(MockBroker):
    """Mock broker whose candles come from a script (the price feed still works for ticks/orders)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.script = None

    def candles(self, symbol, timeframe, count, before=None):
        if self.script is None:
            return super().candles(symbol, timeframe, count, before)
        return self.script[-count:]


class FakeAI:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def ask(self, provider, prompt, system, model=None, key=""):
        self.prompts.append(json.loads(prompt))
        return self.answer


@pytest.fixture
def env(tmp_path):
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD", "BTCUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=RuleConfig(max_lot=0.10, daily_loss_limit=100.0, profit_target_min=50.0, profit_target_max=100.0))
    broker = ScriptedBroker(settings.symbols, seed=1)
    clock = Clock(T0 + 20)
    main.init(settings, broker, now=clock)
    c = TestClient(main.app)
    c.get("/accounts", headers=H)  # saves the current (mock) account
    return c, broker, clock


def make_agent(c, strategy=EMA):
    sid = c.post("/strategies", json=strategy, headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    aid = c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H).json()["id"]
    assert c.patch(f"/agents/{aid}", json={"enabled": True}, headers=H).json()["enabled"]
    return aid


def arm(broker, clock, closes):
    """Script the candles so the last closed bar closed just now; first pass only remembers a bar."""
    broker.script = bars_from(closes, end=clock.t - 20)
    broker._set_mid("XAUUSD", closes[-1])


def test_agent_trades_once_per_signal(env):
    c, broker, clock = env
    aid = make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    pre = cross_up()[:-1]
    arm(broker, clock, pre[:-1])
    runner.tick()  # first pass: remembers the bar, never trades
    assert broker.positions() == []
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    pos = broker.positions()
    assert len(pos) == 1 and pos[0]["side"] == "buy" and pos[0]["comment"] == f"agent:{aid}"
    assert pos[0]["sl"] < pos[0]["price_open"] < pos[0]["tp"]
    runner.tick()  # same bar again: nothing new
    assert len(broker.positions()) == 1
    kinds = [e["kind"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()]
    assert "order" in kinds and "signal" in kinds
    # the order went through the rule engine's log too
    assert any(e["code"] == "ORDER_PLACED" for e in c.get("/rules/events", headers=H).json())
    a = c.get("/agents", headers=H).json()[0]
    assert a["snapshot"]["positions"][0]["ticket"] == pos[0]["ticket"]
    assert a["last_tick"] and a["last_tick"] > 0  # lets the app tell a closed market from a stalled agent
    raw = main.S.store.agent(aid)
    assert raw["runner_role"] == "main" and raw["lease_until"] > clock.t  # (the list uses wall-clock time)


def test_agent_ignores_manual_positions_and_has_its_own_position_cap(env):
    c, broker, clock = env
    aid = make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    broker.market_order("BTCUSD", "buy", 0.01, 1.0, None, "app")  # a manual position: the .env rules' business
    broker.market_order("XAUUSD", "buy", 0.01, 3900.0, None, f"agent:{aid}")  # the agent's own (max 1)
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    assert len(broker.positions()) == 2
    ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    assert ev[0]["kind"] == "skip" and "max 1" in ev[0]["message"]


def test_manual_day_lock_does_not_stop_agents_and_agent_orders_use_agent_limits(env):
    c, broker, clock = env
    aid = make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    # manual trading is locked for the day (.env rules)
    main.S.gate.status()
    main.S.store.update_day(main.S.gate.engine.login, main.S.gate.engine.today(), locked=1, lock_reason="test")
    assert order_rejected(c) == "DAY_LOCKED"
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    assert [p["comment"] for p in broker.positions()] == [f"agent:{aid}"]  # the agent still trades
    # an agent order is checked against the agent's limits: its max lot, not the manual one
    ga = {"id": aid, "limits": {"max_lot": 0.02, "max_positions": 3}}
    mid = (broker.tick("XAUUSD")["bid"] + broker.tick("XAUUSD")["ask"]) / 2
    r = main.S.gate.preview({"symbol": "XAUUSD", "side": "buy", "volume": 0.05, "sl": mid - 5}, agent=ga)
    assert not r["ok"] and r["code"] == "MAX_LOT"
    r = main.S.gate.preview({"symbol": "XAUUSD", "side": "buy", "volume": 0.02}, agent=ga)
    assert not r["ok"] and r["code"] == "SL_REQUIRED"  # SL is required for everyone


def order_rejected(c):
    t = c.get("/tick?symbol=XAUUSD", headers=H).json()
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": round(t["bid"] - 5, 2)}, headers=H)
    return r.json().get("error")


def test_agent_stale_bar_is_not_traded(env):
    c, broker, clock = env
    make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    clock.t += TF
    broker.script = bars_from(cross_up(), end=clock.t - TF)  # the signal bar closed a whole bar ago
    clock.t += 1
    runner.tick()
    assert broker.positions() == []


def test_no_stale_alarm_right_after_a_market_break(env):
    c, broker, clock = env
    aid = make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    runner._market_live = lambda sym: True
    # 00:10 after gold's daily pause: the last closed bar ended an hour ago, the first new bar is forming
    bars = bars_from(cross_up(), end=clock.t - 3600)
    bars[-1]["time"] = clock.t - 600
    broker.script = bars
    runner.tick()
    ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    assert not any("levererar inga nya" in e["message"] for e in ev)
    broker.script = bars[:-1]  # no forming bar either: the terminal really is stuck
    runner.tick()
    ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    assert any("levererar inga nya" in e["message"] for e in ev)


def test_ai_filter_can_veto(env):
    c, broker, clock = env
    aid = make_agent(c, {**EMA, "ai_filter": {"enabled": True, "provider": "claude", "instructions": "Var försiktig"}})
    ai = FakeAI('Okej: {"approve": false, "reason": "Svag volym"}')
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    assert broker.positions() == []
    assert ai.prompts[0]["signal"]["riktning"] == "buy" and ai.prompts[0]["agarens_instruktioner"] == "Var försiktig"
    ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    assert ev[0]["kind"] == "ai" and "Svag volym" in ev[0]["message"]
    # garbage answer = no trade
    ai.answer = "jag vet inte"
    clock.t += TF
    arm(broker, clock, cross_up() + [cross_up()[-1] - 30, cross_up()[-1] + 40])
    runner.tick()
    assert broker.positions() == []


def test_lease_one_runner_and_agent_terminal_wins(env):
    c, broker, clock = env
    aid = make_agent(c)
    store = main.S.store
    assert store.agent_claim(aid, "main-1", "main", clock.t + 45, clock.t)
    assert not store.agent_claim(aid, "main-2", "main", clock.t + 45, clock.t)   # held
    assert store.agent_claim(aid, "worker-1", "agent", clock.t + 45, clock.t)    # agent terminal takes over
    assert not store.agent_claim(aid, "main-1", "main", clock.t + 45, clock.t)
    assert store.agent_claim(aid, "main-1", "main", clock.t + 100, clock.t + 50)  # worker died: lease expired


def test_agent_api_guards(env):
    c, _, _ = env
    assert c.post("/strategies", json={**EMA, "params": {"fast": 30, "slow": 10}}, headers=H).status_code == 400
    aid = make_agent(c)
    sid = c.get("/strategies", headers=H).json()[0]["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    other = c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H).json()["id"]
    # several agents may run on one account: each has its own limits
    assert c.patch(f"/agents/{other}", json={"enabled": True}, headers=H).status_code == 200
    assert c.patch(f"/agents/{other}", json={"enabled": False}, headers=H).status_code == 200
    assert c.delete(f"/strategies/{sid}", headers=H).status_code == 409
    assert c.delete(f"/agents/{aid}", headers=H).status_code == 409  # stop first
    assert c.post("/agents", json={"strategy_id": sid, "login": 42}, headers=H).status_code == 400
    # the AI may read with any token, but only manage strategies/agents when it may trade; never delete
    ro = {"Authorization": f"Bearer {main.S.ai.issue_token(trading=False)}"}
    rw = {"Authorization": f"Bearer {main.S.ai.issue_token(trading=True)}"}
    assert c.get("/agents", headers=ro).status_code == 200
    assert c.post("/strategies", json=EMA, headers=ro).status_code == 403
    assert c.post("/strategies", json=EMA, headers=rw).status_code == 200
    assert c.patch(f"/agents/{aid}", json={"enabled": False}, headers=rw).status_code == 200
    assert c.delete(f"/agents/{aid}", headers=rw).status_code == 403
    assert c.delete(f"/strategies/{sid}", headers=rw).status_code == 403
    tpl = c.get("/strategies/templates", headers=ro).json()
    assert set(tpl["templates"]) == {"ema_cross", "rsi_reversion", "breakout", "custom", "ai", "asia_sweep"}
    assert tpl["accounts"][0]["current"] is True and "password" not in str(tpl["accounts"])


def test_backtest_endpoint(env):
    c, broker, _ = env
    broker.script = None
    r = c.post("/strategies/backtest", json={"strategy": {**EMA, "timeframe": "M5", "params": {"fast": 9, "slow": 21, "trend": 0}},
                                             "bars": 1000}, headers=H)
    assert r.status_code == 200
    d = r.json()
    assert d["stats"]["count"] == len(d["trades"]) and d["equity"]


def test_file_lock_serialises(tmp_path):
    order = []
    p = tmp_path / "x.lock"

    def other():
        with file_lock(p):
            order.append("other")

    with file_lock(p):
        t = threading.Thread(target=other)
        t.start()
        time.sleep(0.2)
        order.append("first")
    t.join(5)
    assert order == ["first", "other"]


def test_worker_takes_over_from_main(env, tmp_path):
    from app import worker
    c, broker, clock = env
    aid = make_agent(c)
    login = c.get("/accounts", headers=H).json()["current"]
    main_runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    main_runner.tick()
    assert main.S.store.agent(aid)["runner_role"] == "main"
    with pytest.raises(SystemExit):
        worker.build(999, "x.exe", main.S.settings)  # unknown account
    _, wbroker, _, wrunner = worker.build(login, "C:/x/terminal64.exe", main.S.settings, broker=broker)
    wrunner.now = clock
    wrunner.tick()
    assert main.S.store.agent(aid)["runner_role"] == "agent"
    main_runner.tick()  # main can't take it back while the worker's lease is valid
    assert main.S.store.agent(aid)["runner"] == wrunner.id


def test_agent_trade_keeps_signal_and_ai_reasoning(env):
    c, broker, clock = env
    aid = make_agent(c, {**EMA, "ai_filter": {"enabled": True, "provider": "claude", "instructions": ""}})
    ai = FakeAI('{"approve": true, "reason": "Stark vändning", "analysis": "Priset bröt nedtrenden med volym."}')
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    pos = broker.positions()
    assert len(pos) == 1
    clock.t += 1
    runner.tick()
    open_pos = c.get("/agents", headers=H).json()[0]["snapshot"]["positions"][0]
    assert open_pos["ai"]["reason"] == "Stark vändning" and open_pos["signal"]["indicators"]
    main.S.gate.close(pos[0]["ticket"])
    runner._trades.clear()
    clock.t += 5
    runner.tick()
    t = c.get("/agents", headers=H).json()[0]["snapshot"]["trades"][0]
    assert t["position_id"] == pos[0]["ticket"] and t["closed"]
    assert t["signal"]["reason"].startswith("EMA 2 korsade upp")
    assert t["ai"]["approve"] and t["ai"]["analysis"] == "Priset bröt nedtrenden med volym."
    ai_ev = next(e for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json() if e["kind"] == "ai")
    assert ai_ev["payload"]["analysis"]


@pytest.mark.parametrize("cap,expected", [(1, 1), (2, 2)])
def test_strategy_caps_its_own_positions(env, monkeypatch, cap, expected):
    import dataclasses
    c, broker, clock = env
    # the strategy's own cap decides for this agent (the manual .env rule doesn't apply to agents)
    aid = make_agent(c, {**EMA, "filters": {**EMA.get("filters", {}), "max_positions": cap}})
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    mid = cross_up()[-1]
    broker.market_order("XAUUSD", "buy", 0.01, mid - 3, None, f"agent:{aid}")  # the agent already holds one
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    own = [p for p in broker.positions() if p["comment"] == f"agent:{aid}"]
    assert len(own) == expected, [e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()[:3]]
    if cap == 1:
        ev = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
        assert ev[0]["kind"] == "skip" and "max 1" in ev[0]["message"]


def test_agent_limits_are_validated(env):
    c, _, _ = env
    sid = c.post("/strategies", json=EMA, headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    bad = c.post("/agents", json={"strategy_id": sid, "login": login, "config": {"limits": {"max_lot": 500}}}, headers=H)
    assert bad.status_code == 400 and "Max lot" in bad.json()["detail"]
    ok = c.post("/agents", json={"strategy_id": sid, "login": login, "name": "Guld-trend",
                                 "config": {"limits": {"max_lot": 0.5, "max_positions": 3, "max_daily_loss": 40},
                                            "ai": {"provider": "codex", "model": "gpt-5.5"}}},
                headers=H).json()
    # not bound by the manual rules in .env (max 0.10 lot, 1 position)
    assert ok["name"] == "Guld-trend" and ok["config"]["limits"]["max_lot"] == 0.5 and ok["config"]["limits"]["max_positions"] == 3
    assert ok["config"]["ai"]["provider"] == "codex"
    r = c.patch(f"/agents/{ok['id']}", json={"name": "Nytt namn", "config": {"limits": {"max_total_loss": 200}}}, headers=H).json()
    assert r["name"] == "Nytt namn" and r["config"]["limits"]["max_total_loss"] == 200


def test_agent_stops_itself_at_its_daily_loss_limit(env):
    c, broker, clock = env
    aid = make_agent(c)
    main.S.store.agent_update(aid, config={"limits": {"max_daily_loss": 5}})
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    pos = broker.market_order("XAUUSD", "buy", 0.10, 3900.0, None, f"agent:{aid}")
    clock.t += TF
    arm(broker, clock, cross_up())
    opened = broker.positions()[0]["price_open"]
    broker._set_mid("XAUUSD", opened - 1)  # ~ -$10 floating on the agent's own position
    runner.tick()
    a = main.S.store.agent(aid)
    assert not a["enabled"] and "max förlust per dag" in a["last_error"], (
        broker.positions(), [e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()[:4]])
    assert len(broker.positions()) == 1  # the open position keeps its SL; nothing new was opened


def test_agent_positions_and_losses_do_not_count_for_manual_trading(env):
    c, broker, clock = env
    main.S.gate.status()  # the manual day starts (start equity recorded)
    # an agent holds a position that is down ~$150 (more than the manual daily limit of $100)
    broker.market_order("XAUUSD", "buy", 0.10, 3800.0, None, "agent:7")
    opened = broker.positions()[0]["price_open"]
    broker._set_mid("XAUUSD", opened - 15)
    st = c.get("/rules/status", headers=H).json()
    assert not st["locked"] and abs(st["pnl_today"]) < 5 and st["agents_pnl_today"] < -100
    # and its position doesn't use up the manual "max 1 position": a manual order still fits
    t = c.get("/tick?symbol=XAUUSD", headers=H).json()
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": round(t["bid"] - 5, 2)}, headers=H)
    assert r.status_code == 200, r.json()
    # a manual order can't pretend to be an agent's
    assert [p["comment"] for p in broker.positions()].count("agent:7") == 1


def test_agent_with_bars_from_the_future_remeasures_instead_of_waiting_silently(env):
    """An agent terminal started without live prices got server-time offset 0 instead of +2 h; its newest bars
    looked like they were in the future, never counted as closed, and the agent waited forever without a word."""
    c, broker, clock = env
    aid = make_agent(c)
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    good = bars_from(cross_up()[:-1], end=clock.t - 20)
    broker.script = [dict(b, time=b["time"] + 7200) for b in good]  # wrong offset: shifted 2 h forward

    def refresh_offset():
        broker.script = good
    broker.refresh_offset = refresh_offset
    runner.tick()
    events = c.get(f"/agents/events?agent_id={aid}", headers=H).json()
    assert any("fram i tiden" in e["message"] for e in events)
    last_closed = max(b["time"] for b in good if b["time"] + TF <= clock.t)
    assert main.S.store.agent(aid)["last_bar"] == last_closed  # re-measured and carried on with the right bar


def test_strategy_saved_before_new_fields_still_trades(env):
    """Strategies saved by an older release lack fields added later (risk.sl_buffer_atr, filters.news, ...).
    Every order then crashed with KeyError 'sl_buffer_atr'. Stored configs are upgraded with defaults on read."""
    c, broker, clock = env
    aid = make_agent(c)
    sid = main.S.store.agent(aid)["strategy_id"]
    old = dict(main.S.store.strategy(sid)["config"])
    old["risk"] = {k: v for k, v in old["risk"].items() if k not in ("sl_mode", "swing_bars", "sl_buffer_atr", "tp_r")}
    old["filters"] = {k: v for k, v in old["filters"].items() if k not in ("max_positions", "close_hour", "cooldown_bars", "news")}
    with main.S.store._lock:  # write the raw old-format JSON, bypassing validation, like an old database row
        main.S.store._db.execute("UPDATE strategies SET config=? WHERE id=?", (json.dumps(old), sid))
    cfg = main.S.store.strategy(sid)["config"]
    assert cfg["risk"]["sl_buffer_atr"] == 0.1 and cfg["filters"]["news"]["enabled"] in (True, False)

    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    arm(broker, clock, cross_up()[:-2])
    runner.tick()
    clock.t += TF
    arm(broker, clock, cross_up())
    runner.tick()
    assert len(broker.positions()) == 1
    assert not any(e["kind"] == "error" for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json())


def test_an_agent_can_have_its_own_icon_and_colour():
    from app.agents import normalize_agent_config
    out = normalize_agent_config({"look": {"emoji": "🦊", "color": "orange"}})
    assert out["look"] == {"emoji": "🦊", "color": "orange"}
    assert normalize_agent_config({"look": {"emoji": "x" * 50, "color": "neon"}})["look"] == {"emoji": "x" * 8, "color": None}


def test_order_margin_says_what_fits(env):
    c, broker, _ = env
    r = c.get("/orders/margin?symbol=XAUUSD&side=buy&volume=0.10", headers=H).json()
    assert r["required"] > 0 and r["free"] > 0 and r["ok"] is (r["required"] <= r["free"])
    big = c.get("/orders/margin?symbol=XAUUSD&side=buy&volume=100", headers=H).json()
    assert big["ok"] is False and 0 < big["max_volume"] < 100
    assert abs(big["max_volume"] * big["per_lot"] - big["free"]) <= big["per_lot"] * 0.011 + 0.01


def test_agent_loss_limits_count_every_trade_not_just_the_latest_fifty(env, monkeypatch):
    """The trade history behind the snapshot used to keep only the latest 50 trades, so an agent that traded a lot
    could pass its total loss limit without stopping (and the app showed too small losses for 7/30 days)."""
    c, broker, clock = env
    aid = make_agent(c)
    main.S.store.agent_update(aid, config={"limits": {"max_total_loss": 550}})
    made = int(main.S.store.agent(aid)["created_at"])
    deals = []
    for i in range(60):  # 60 closed trades of -$10 = -$600 since the agent was made
        base = dict(position_id=1000 + i, symbol="XAUUSD", side="buy", volume=0.01, price=3900.0,
                    commission=0.0, swap=0.0, fee=0.0)
        deals.append(dict(base, entry="in", time=made + 60 * i + 1, profit=0.0, comment=f"agent:{aid}"))
        deals.append(dict(base, entry="out", time=made + 60 * i + 30, profit=-10.0, comment=""))
    monkeypatch.setattr(broker, "deals", lambda a, b: [d for d in deals if a <= d["time"] <= b])
    runner = AgentRunner(main.S.gate, main.S.store, None, "Europe/Stockholm", now=clock)
    assert len(runner._trade_history(aid)) == 60
    assert runner._loss_limit_hit(main.S.store.agent(aid), [])
    a = main.S.store.agent(aid)
    assert not a["enabled"] and "max förlust totalt" in a["last_error"]
    stats = runner._trade_stats(aid)
    assert stats["count_30d"] == 60 and stats["net_30d"] == pytest.approx(-600)
