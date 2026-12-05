"""Partial take profits (TP1, TP2 ...) and partial closes against the mock broker. Run: pytest -q"""
import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker
from app.tpplan import TPPlans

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
    return TestClient(main.app), broker


def open_buy(c, volume=0.10, sl=3995.0, tp=4020.0):
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": volume, "sl": sl, "tp": tp}, headers=H)
    assert r.status_code == 200, r.json()
    return r.json()["result"]["position"]


def plan(c, ticket, levels, breakeven=False, headers=H):
    return c.put(f"/positions/{ticket}/tp-plan", json={"levels": levels, "breakeven": breakeven}, headers=headers)


def test_validation(env):
    c, _ = env
    t = open_buy(c)
    assert "vinstsidan" in plan(c, t, [{"price": 3998, "volume": 0.05}]).json()["detail"]
    assert "slut-TP" in plan(c, t, [{"price": 4025, "volume": 0.05}]).json()["detail"]
    assert "högst 0.09" in plan(c, t, [{"price": 4005, "volume": 0.05}, {"price": 4010, "volume": 0.05}]).json()["detail"]
    assert "minst" in plan(c, t, [{"price": 4005, "volume": 0.001}]).json()["detail"]
    assert plan(c, 999, [{"price": 4005, "volume": 0.05}]).status_code == 400
    r = plan(c, t, [{"price": 4010, "volume": 0.03}, {"price": 4005, "volume": 0.05}])
    assert [(lv["idx"], lv["price"]) for lv in r.json()["levels"]] == [(1, 4005.0), (2, 4010.0)]  # sorted
    assert len(c.get("/tp-plans", headers=H).json()) == 1


def test_tp1_partial_close_breakeven_then_tp2(env):
    c, broker = env
    t = open_buy(c)
    plan(c, t, [{"price": 4005, "volume": 0.05}, {"price": 4010, "volume": 0.03}], breakeven=True)
    assert main.S.tp.tick() == 0
    broker._set_mid("XAUUSD", 4006.0)
    assert main.S.tp.tick() == 1
    p = broker.positions()[0]
    assert p["volume"] == 0.05 and p["sl"] == p["price_open"]  # half out, SL to entry
    assert main.S.tp.tick() == 0  # never twice
    other = TPPlans(main.S.gate, main.S.store)  # e.g. an agent terminal on the same account
    broker._set_mid("XAUUSD", 4011.0)
    assert main.S.tp.tick() + other.tick() == 1
    assert broker.positions()[0]["volume"] == 0.02  # the rest runs to the broker-side TP
    levels = c.get("/tp-plans", headers=H).json()[0]["levels"]
    assert all(lv["done"] for lv in levels)
    out = [d for d in broker.deals(0, 2**31) if d["entry"] == "out"]
    assert [d["comment"] for d in out] == ["tp1 delstängning", "tp2 delstängning"] and all(d["profit"] > 0 for d in out)
    codes = [e["code"] for e in c.get("/rules/events", headers=H).json()]
    assert codes.count("POSITION_PARTIAL") == 2 and "POSITION_MODIFIED" in codes
    # the plan disappears with the position
    c.post(f"/positions/{t}/close", headers=H)
    main.S.tp.tick()
    assert c.get("/tp-plans", headers=H).json() == []


def test_replacing_keeps_taken_levels(env):
    c, broker = env
    t = open_buy(c)
    plan(c, t, [{"price": 4005, "volume": 0.04}])
    broker._set_mid("XAUUSD", 4006.0)
    main.S.tp.tick()
    r = plan(c, t, [{"price": 4012, "volume": 0.03}]).json()  # e.g. dragged on the chart
    assert [(lv["idx"], lv["done"]) for lv in r["levels"]] == [(1, True), (2, False)]
    assert "högst 0.05" in plan(c, t, [{"price": 4012, "volume": 0.06}]).json()["detail"]  # 0.06 left now


def test_pending_order_plan_survives_until_cancelled(env):
    c, broker = env
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "kind": "limit", "price": 3990, "volume": 0.10,
                                "sl": 3985, "tp": 4010}, headers=H).json()
    ticket = r["result"]["order"] if "order" in r["result"] else r["result"]["ticket"]
    assert plan(c, ticket, [{"price": 3995, "volume": 0.05}]).status_code == 200
    main.S.tp.tick()
    assert len(c.get("/tp-plans", headers=H).json()) == 1
    c.delete(f"/orders/{ticket}", headers=H)
    main.S.tp.tick()
    assert c.get("/tp-plans", headers=H).json() == []


def test_partial_close_endpoint_and_token_scopes(env):
    c, broker = env
    t = open_buy(c, volume=0.06)
    assert c.post(f"/positions/{t}/close", json={"volume": 0.02}, headers=H).status_code == 200
    assert broker.positions()[0]["volume"] == 0.04
    ro = {"Authorization": f"Bearer {main.S.ai.issue_token(trading=False)}"}
    rw = {"Authorization": f"Bearer {main.S.ai.issue_token(trading=True)}"}
    assert plan(c, t, [{"price": 4005, "volume": 0.02}], headers=ro).status_code == 403
    assert plan(c, t, [{"price": 4005, "volume": 0.02}], headers=rw).status_code == 200
    assert c.get("/tp-plans", headers=ro).status_code == 200
