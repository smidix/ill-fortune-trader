"""Rule engine tests against the mock broker. Run: pytest -q"""
import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker

KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}


class Clock:
    def __init__(self):
        self.t = 1_764_064_800.0  # 2025-11-25 10:00 Europe/Stockholm

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD", "BTCUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=RuleConfig(max_lot=0.10, daily_loss_limit=100.0, profit_target_min=50.0, profit_target_max=100.0))
    broker = MockBroker(settings.symbols, seed=1)
    broker._set_mid("XAUUSD", 4000.0)
    clock = Clock()
    main.init(settings, broker, now=clock)
    return TestClient(main.app), broker, clock


def mid(broker):
    t = broker.tick("XAUUSD")
    return (t["bid"] + t["ask"]) / 2


def order(c, **kw):
    body = {"symbol": "XAUUSD", "side": "buy", "volume": 0.10}
    body.update(kw)
    return c.post("/orders", json=body, headers=H)


def codes(c):
    return [e["code"] for e in c.get("/rules/events", headers=H).json()]


def test_requires_api_key(env):
    c, _, _ = env
    assert c.get("/account").status_code == 401
    assert c.get("/account", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/health").status_code == 200


def test_sl_required_and_logged(env):
    c, _, _ = env
    r = order(c)
    assert r.status_code == 422 and r.json()["error"] == "SL_REQUIRED"
    assert "SL_REQUIRED" in codes(c)


def test_max_lot(env):
    c, b, _ = env
    r = order(c, volume=0.11, sl=mid(b) - 3)
    assert r.json()["error"] == "MAX_LOT"


def test_sl_wrong_side(env):
    c, b, _ = env
    assert order(c, sl=mid(b) + 5).json()["error"] == "SL_WRONG_SIDE"
    assert order(c, side="sell", sl=mid(b) - 5).json()["error"] == "SL_WRONG_SIDE"


def test_one_position_at_a_time(env):
    c, b, _ = env
    assert order(c, sl=mid(b) - 3).status_code == 200
    r = order(c, side="sell", sl=mid(b) + 3)
    assert r.json()["error"] == "MAX_POSITIONS"


def test_risk_must_fit_daily_allowance(env):
    c, b, _ = env
    # 0.10 lot gold = $10 per $1. SL $15 away = ~$150 risk > $100 allowance
    r = order(c, sl=mid(b) - 15)
    assert r.json()["error"] == "RISK_EXCEEDS_DAILY_LIMIT"


def test_daily_loss_locks_for_rest_of_day(env):
    c, b, clock = env
    c.get("/account", headers=H)  # records start equity
    assert order(c, sl=mid(b) - 9).status_code == 200
    ticket = c.get("/positions", headers=H).json()[0]["ticket"]
    b._set_mid("XAUUSD", mid(b) - 8)
    b.modify(ticket, sl=mid(b) - 50, tp=None)  # broker-side only, so the loss can exceed $100 in this test
    b._set_mid("XAUUSD", mid(b) - 4)  # ~ -$120
    st = c.get("/rules/status", headers=H).json()
    assert st["locked"] and st["pnl_today"] <= -100
    # closing is always allowed
    assert c.post(f"/positions/{ticket}/close", headers=H).status_code == 200
    # lock stays even if equity recovers
    b._set_mid("XAUUSD", mid(b) + 30)
    r = order(c, sl=mid(b) - 1)
    assert r.json()["error"] == "DAY_LOCKED"
    assert "DAILY_LOSS_LIMIT" in codes(c)
    # next trading day: unlocked, new start equity
    clock.t += 86400
    st = c.get("/rules/status", headers=H).json()
    assert not st["locked"] and abs(st["pnl_today"]) < 1


def test_profit_target_marks_done(env):
    c, b, _ = env
    c.get("/account", headers=H)
    assert order(c, sl=mid(b) - 3).status_code == 200
    b._set_mid("XAUUSD", mid(b) + 6)
    st = c.get("/rules/status", headers=H).json()
    assert st["target_reached"] and st["done_for_today"] and not st["locked"]


def test_modify_rules(env):
    c, b, _ = env
    m = mid(b)
    assert order(c, sl=m - 3).status_code == 200
    p = c.get("/positions", headers=H).json()[0]
    url = f"/positions/{p['ticket']}"
    assert c.patch(url, json={"sl": None}, headers=H).json()["error"] == "SL_REQUIRED"
    assert c.patch(url, json={"sl": p["sl"] - 2}, headers=H).json()["error"] == "SL_WIDENING"
    assert c.patch(url, json={"sl": p["sl"] + 1, "tp": m + 10}, headers=H).status_code == 200


def test_real_account_blocked(env, monkeypatch):
    c, b, _ = env
    orig = b.account
    monkeypatch.setattr(b, "account", lambda: {**orig(), "is_demo": False})
    assert order(c, sl=mid(b) - 3).json()["error"] == "REAL_ACCOUNT_DISABLED"


def test_preview_does_not_log(env):
    c, b, _ = env
    r = c.post("/orders/preview", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.1}, headers=H).json()
    assert r["ok"] is False and r["code"] == "SL_REQUIRED"
    ok = c.post("/orders/preview", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.1, "sl": mid(b) - 3},
                headers=H).json()
    assert ok["ok"] and 25 < ok["risk_at_sl"] < 35
    assert codes(c) == []


def test_trades_grouping(env):
    c, b, _ = env
    order(c, sl=mid(b) - 3)
    t = c.get("/positions", headers=H).json()[0]["ticket"]
    c.post(f"/positions/{t}/close", headers=H)
    trades = c.get("/trades", headers=H).json()
    assert len(trades) == 1 and trades[0]["position_id"] == t and trades[0]["side"] == "buy"


def test_ws_ticket_single_use(env):
    c, _, _ = env
    tk = c.post("/ws-ticket", headers=H).json()["ticket"]
    with c.websocket_connect(f"/ws?ticket={tk}") as ws:
        ws.send_json({"type": "subscribe", "symbols": ["XAUUSD"]})
        types = {ws.receive_json()["type"] for _ in range(3)}
        assert "snapshot" in types
    with pytest.raises(Exception):
        with c.websocket_connect(f"/ws?ticket={tk}") as ws:
            ws.receive_json()


def test_day_state_is_per_account(env, monkeypatch):
    c, b, _ = env
    assert c.get("/rules/status", headers=H).json()["start_equity"] == 10_000
    orig = b.account
    # a different MT5 login with a different balance must not inherit the first account's start equity
    monkeypatch.setattr(b, "account", lambda: {**orig(), "login": 42, "equity": 1000.0})
    st = c.get("/rules/status", headers=H).json()
    assert st["login"] == 42 and st["start_equity"] == 1000.0 and not st["locked"]


def test_pending_orders_follow_rules(env):
    c, b, _ = env
    m = mid(b)
    lim = {"symbol": "XAUUSD", "side": "buy", "kind": "limit", "volume": 0.05}
    assert order(c, **lim, sl=m - 8).json()["error"] == "PRICE_REQUIRED"
    assert order(c, **lim, price=m + 2, sl=m - 1).json()["error"] == "PRICE_WRONG_SIDE"      # buy limit above market
    assert order(c, **lim, price=m - 2, sl=m - 1).json()["error"] == "SL_WRONG_SIDE"         # SL above order price
    r = order(c, **lim, price=m - 2, sl=m - 4)
    assert r.status_code == 200 and 9 < r.json()["risk_at_sl"] < 11                           # risk from order price
    pend = c.get("/orders", headers=H).json()
    assert len(pend) == 1 and pend[0]["kind"] == "limit"
    # a pending order counts toward the one-position limit
    assert order(c, side="sell", sl=m + 3).json()["error"] == "MAX_POSITIONS"
    assert c.delete(f"/orders/{pend[0]['ticket']}", headers=H).status_code == 200
    assert c.get("/orders", headers=H).json() == []
    assert order(c, symbol="XAUUSD", side="sell", kind="stop", volume=0.01, price=m - 2, sl=m + 1).status_code == 200


def test_pending_order_fills_into_position(env):
    c, b, _ = env
    m = mid(b)
    assert order(c, kind="stop", price=m + 1, sl=m - 2).status_code == 200
    b._set_mid("XAUUSD", m + 2)
    pos = c.get("/positions", headers=H).json()
    assert len(pos) == 1 and c.get("/orders", headers=H).json() == []


def test_candles_before_pages_back(env):
    c, _, _ = env
    latest = c.get("/candles?symbol=XAUUSD&timeframe=M5&count=50", headers=H).json()
    older = c.get(f"/candles?symbol=XAUUSD&timeframe=M5&count=50&before={latest[0]['time']}", headers=H).json()
    assert len(older) == 50 and older[-1]["time"] < latest[0]["time"]


def test_accounts_add_switch_and_state(env):
    c, _, _ = env
    first = c.get("/accounts", headers=H).json()
    assert first["current"] == 9999999 and len(first["accounts"]) == 1
    r = c.post("/accounts", json={"login": 123, "server": "Other-Demo", "password": "x" * 10, "label": "Test"}, headers=H)
    assert r.status_code == 200 and r.json()["account"]["login"] == 123
    listed = c.get("/accounts", headers=H).json()
    assert listed["current"] == 123 and {a["login"] for a in listed["accounts"]} == {9999999, 123}
    assert all("password" not in a and "password_enc" not in a for a in listed["accounts"])
    assert c.delete("/accounts/123", headers=H).status_code == 400          # can't delete the active account
    assert c.post("/accounts/9999999/switch", headers=H).json()["account"]["login"] == 9999999
    assert c.delete("/accounts/123", headers=H).status_code == 200


def test_risk_of_open_positions_counts_against_the_allowance(env, monkeypatch):
    c, b, _ = env
    # several positions allowed: each new order must fit what is left after the risk already at stake
    import dataclasses
    monkeypatch.setattr(main.S.gate.engine, "cfg", dataclasses.replace(main.S.gate.engine.cfg, max_open_positions=5))
    assert order(c, sl=mid(b) - 6).status_code == 200      # ~ $60 at risk, $40 left
    r = order(c, sl=mid(b) - 6)                              # another ~ $60 does not fit
    assert r.json()["error"] == "RISK_EXCEEDS_DAILY_LIMIT"
    assert order(c, sl=mid(b) - 3).status_code == 200      # ~ $30 does


def test_a_day_started_at_zero_equity_starts_over(env):
    c, b, _ = env
    eng = main.S.gate.engine
    acct = b.account()
    eng.evaluate(dict(acct, equity=0.0))  # a just added account before MT5 loaded its data
    st = eng.evaluate(acct)
    assert abs(st["pnl_today"]) < 1e-6 and not st["target_reached"] and not st["locked"]


def test_deposits_and_withdrawals_are_not_todays_result(env):
    c, b, clock = env
    c.get("/account", headers=H)  # records start equity
    b.deposit(500.0, at=clock.t)
    st = c.get("/rules/status", headers=H).json()
    assert st["pnl_today"] == 0 and not st["target_reached"]
    assert st["cash_flows_today"] == 500.0
    b.deposit(-650.0, at=clock.t)  # a withdrawal is no loss: manual trading stays open
    st = c.get("/rules/status", headers=H).json()
    assert st["pnl_today"] == 0 and not st["locked"]


def test_yesterdays_deposit_is_not_todays_result(env):
    # a transfer in yesterday, then midnight: the new day starts from the whole equity (it once started from
    # equity minus yesterday's deposit - the cached cash flow of the old day - so the deposit showed as today's P/L)
    c, b, clock = env
    c.get("/account", headers=H)
    b.deposit(252.03, at=clock.t)
    assert c.get("/rules/status", headers=H).json()["pnl_today"] == 0
    clock.t += 86400
    st = c.get("/rules/status", headers=H).json()
    assert st["pnl_today"] == 0 and st["cash_flows_today"] == 0
    assert st["start_equity"] == b.account()["equity"]


def test_max_lot_per_symbol(tmp_path):
    rules = RuleConfig(max_lot=0.10, max_lot_by_symbol={"XAUUSD": 0.30, "BTCUSD": 0.50})
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD.s", "BTCUSD", "EURUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=rules)
    assert rules.lot_cap("XAUUSD.s") == 0.30 and rules.lot_cap("BTCUSD") == 0.50 and rules.lot_cap("EURUSD") == 0.10
    broker = MockBroker(["XAUUSD", "BTCUSD"], seed=1)
    broker._set_mid("XAUUSD", 4000.0)
    main.init(dataclasses.replace(settings, symbols=["XAUUSD", "BTCUSD"]), broker, now=Clock())
    c = TestClient(main.app)
    st = c.get("/rules/status", headers=H).json()
    assert st["rules"]["max_lot_by_symbol"] == {"XAUUSD": 0.30, "BTCUSD": 0.50}
    assert order(c, volume=0.31, sl=mid(broker) - 1).json()["error"] == "MAX_LOT"
    r = order(c, volume=0.30, sl=mid(broker) - 1)
    assert r.json().get("error") != "MAX_LOT", r.text


def test_max_lot_by_symbol_from_env(monkeypatch):
    monkeypatch.setenv("RULE_MAX_LOT_BY_SYMBOL", "XAUUSD.s=0.3, BTCUSD=0.5")
    cfg = RuleConfig.from_env()
    assert cfg.max_lot_by_symbol == {"XAUUSD.s": 0.3, "BTCUSD": 0.5} and cfg.lot_cap("XAUUSD") == 0.3


def test_a_tightened_sl_may_go_back_to_where_it_started_but_no_further(env):
    c, b, _ = env
    m = mid(b)
    assert order(c, sl=m - 5).status_code == 200
    p = c.get("/positions", headers=H).json()[0]
    url, start = f"/positions/{p['ticket']}", p["sl"]
    assert c.patch(url, json={"sl": start + 2}, headers=H).status_code == 200      # tighter
    assert c.patch(url, json={"sl": start + 1}, headers=H).status_code == 200      # part of the way back
    assert c.patch(url, json={"sl": start}, headers=H).status_code == 200          # back where it started
    r = c.patch(url, json={"sl": start - 0.5}, headers=H).json()                    # beyond: never
    assert r["error"] == "SL_WIDENING" and "när du gick in" in r["message"]


def test_moving_sl_back_out_must_fit_the_days_allowance(env):
    c, b, clock = env
    c.get("/account", headers=H)
    m = mid(b)
    assert order(c, sl=m - 9).status_code == 200                                   # ~$90 at risk of $100
    p = c.get("/positions", headers=H).json()[0]
    url, start = f"/positions/{p['ticket']}", p["sl"]
    assert c.patch(url, json={"sl": start + 6}, headers=H).status_code == 200
    b.balance -= 40                                                                 # a $40 loss earlier today
    r = c.patch(url, json={"sl": start}, headers=H).json()                          # back out: $40 + ~$90 > $100
    assert r["error"] == "RISK_EXCEEDS_DAILY_LIMIT"


def test_an_agents_sl_never_moves_further_away(env):
    c, b, _ = env
    m = mid(b)
    res = main.S.gate.place({"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": m - 5}, agent={"id": 7, "limits": {}})
    t = res["result"]["position"]
    pos = next(x for x in b.positions() if x["ticket"] == t)
    main.S.gate.modify(t, pos["sl"] + 2, None)
    with pytest.raises(Exception):
        main.S.gate.modify(t, pos["sl"], None)


def test_locking_own_trading_for_the_rest_of_the_day(env):
    c, b, clock = env
    assert order(c, sl=mid(b) - 3).status_code == 200
    ticket = c.get("/positions", headers=H).json()[0]["ticket"]
    st = c.post("/rules/lock-today", headers=H).json()
    assert st["locked"] and "egen handel" in st["lock_reason"]
    assert order(c, sl=mid(b) - 3).json()["error"] == "DAY_LOCKED"
    assert c.post(f"/positions/{ticket}/close", headers=H).status_code == 200   # closing still works
    assert main.S.gate.place({"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": mid(b) - 5},
                             agent={"id": 3, "limits": {}})["result"]["position"]  # agents keep trading
    clock.t += 86400                                                            # next day: open again
    assert not c.get("/rules/status", headers=H).json()["locked"]


def test_ai_tokens_cant_lock_or_unlock_the_day(env):
    c, _, _ = env
    tok = main.S.ai.issue_token(True)
    assert c.post("/rules/lock-today", headers={"Authorization": f"Bearer {tok}"}).status_code in (401, 403)


def test_screen_time_is_summed_per_day_and_tab(env):
    c, _, clock = env
    main._screen_last["ts"] = 0
    assert c.post("/screen-time", json={"section": "trading", "seconds": 30}, headers=H).json()["counted"] == 30
    main._screen_last["ts"] = 0
    c.post("/screen-time", json={"section": "trading", "seconds": 30}, headers=H)
    main._screen_last["ts"] = 0
    c.post("/screen-time", json={"section": "agents", "seconds": 20}, headers=H)
    # a second window sending at the same moment is not counted again
    assert c.post("/screen-time", json={"section": "trading", "seconds": 30}, headers=H).json()["counted"] == 0
    st = c.get("/screen-time?days=7", headers=H).json()
    today = [d for d in st["days"] if d["day"] == st["today"]][0]
    assert today["trading"] == 60 and today["agents"] == 20
    assert c.post("/screen-time", json={"section": "secret", "seconds": 30}, headers=H).status_code == 422
    tok = main.S.ai.issue_token(True)
    assert c.get("/screen-time", headers={"Authorization": f"Bearer {tok}"}).status_code in (401, 403)


def test_the_manual_daily_loss_limit_counts_every_account_together(env):
    c, b, clock = env
    eng = main.S.gate.engine  # limit 100 USD
    a, z = {"login": 111, "equity": 1000.0}, {"login": 222, "equity": 500.0}
    eng.evaluate(a)
    eng.evaluate(z)
    st = eng.evaluate(dict(a, equity=940.0))           # -60 on the first account
    assert st["pnl_today"] == -60 and st["pnl_today_all"] == -60 and not st["locked"]
    st = eng.evaluate(dict(z, equity=470.0), risk=5)    # -30 on the second, 5 USD more at stake there
    assert st["pnl_today_all"] == -90 and st["remaining_loss_allowance"] == 10 and not st["locked"]
    st = eng.evaluate(dict(a, equity=940.0))            # the other account's risk is off this one's allowance too
    assert st["remaining_loss_allowance"] == 5 and st["other_accounts"][0]["login"] == 222
    st = eng.evaluate(dict(z, equity=455.0))            # together -105: every account locked
    assert st["locked"] and "alla konton" in st["lock_reason"]
    st = eng.evaluate(dict(a, equity=990.0))            # also the first, even though it has recovered
    assert st["locked"] and "alla konton" in st["lock_reason"]
    clock.t += 86400                                    # a new day: each account starts over
    assert not eng.evaluate(dict(a, equity=990.0))["locked"]
    assert eng.evaluate(dict(z, equity=455.0))["pnl_today_all"] == 0


def test_demo_accounts_are_left_out_of_the_real_accounts_day(env):
    c, b, clock = env
    eng = main.S.gate.engine  # limit 100 USD
    real, demo = {"login": 111, "equity": 1000.0, "is_demo": False}, {"login": 333, "equity": 5000.0, "is_demo": True}
    eng.evaluate(real)
    eng.evaluate(demo)
    st = eng.evaluate(dict(demo, equity=5141.25))       # a demo profit doesn't show up on the real account
    assert st["pnl_today"] == 141.25 and st["other_accounts"] == []
    st = eng.evaluate(dict(real, equity=960.0))
    assert st["pnl_today_all"] == -40 and st["other_accounts"] == [] and st["remaining_loss_allowance"] == 60
    st = eng.evaluate(dict(demo, equity=4890.0))        # -110 on the demo: only the demo is locked
    assert st["locked"] and "demokontot" in st["lock_reason"]
    assert not eng.evaluate(dict(real, equity=960.0))["locked"]
    st = eng.evaluate(dict(real, equity=890.0))         # the real limit doesn't lock the demo either
    assert st["locked"]
    other = {"login": 444, "equity": 3000.0, "is_demo": True}
    assert not eng.evaluate(other)["locked"]


def test_locking_my_own_trading_locks_every_account(env):
    c, b, clock = env
    c.get("/rules/status", headers=H)
    assert c.post("/rules/lock-today", headers=H).json()["locked"]
    other = main.S.gate.engine.evaluate({"login": 999, "equity": 2000.0})
    assert other["locked"] and "egen handel" in other["lock_reason"]
    demo = main.S.gate.engine.evaluate({"login": 998, "equity": 2000.0, "is_demo": True})  # demo accounts too
    assert demo["locked"] and "egen handel" in demo["lock_reason"]
    b.login(999, None, "Demo")  # switched account in the app: still locked
    assert order(c, sl=mid(b) - 3).json()["error"] == "DAY_LOCKED"
