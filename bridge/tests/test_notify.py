"""Push notifications against the mock broker. Run: pytest -q"""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker
from app.notify import Notifier, Push

KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}


def b64(n):
    return base64.urlsafe_b64encode(bytes(range(n))).rstrip(b"=").decode()


@pytest.fixture
def env(tmp_path):
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD", "BTCUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=RuleConfig(max_lot=0.10, daily_loss_limit=100.0, profit_target_min=50.0, profit_target_max=100.0))
    broker = MockBroker(settings.symbols, seed=1)
    broker._set_mid("XAUUSD", 4000.0)
    main.init(settings, broker)
    sent = []
    main.S.push._sender = lambda sub, data: sent.append((sub["endpoint"], json.loads(data)))
    c = TestClient(main.app)
    sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": b64(65), "auth": b64(16)}, "label": "iPhone"}
    assert c.post("/notify/subscribe", json=sub, headers=H).status_code == 200
    main.S.notifier.tick(main.S.gate.status())  # first pass: start from now
    return c, broker, sent


def titles(sent):
    return [d["title"] for _, d in sent]


def test_open_close_and_sl(env):
    c, broker, sent = env
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.05, "sl": 3990}, headers=H).json()
    main.S.notifier.tick()
    assert titles(sent) == ["Öppnad: Köp 0.05 XAUUSD"]
    assert sent[0][1]["url"] == "/" and sent[0][1]["tag"].startswith("pos-")
    c.post(f"/positions/{r['result']['position']}/close", headers=H)
    main.S.notifier.tick()
    assert sent[1][1]["title"].startswith("Stängd: ") and "Köp 0.05 XAUUSD stängd" in sent[1][1]["body"]
    # stop loss hit by the market
    c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.05, "sl": 3995}, headers=H)
    broker._set_mid("XAUUSD", 3990.0)
    broker.positions()  # the mock closes at SL on the next tick
    main.S.notifier.tick()
    assert titles(sent)[-1].startswith("Stop loss: −")
    main.S.notifier.tick()
    assert len(sent) == 4  # nothing twice


def test_no_duplicates_across_processes_and_categories(env):
    c, broker, sent = env
    other = Notifier(broker, main.S.store, main.S.push)  # e.g. an agent terminal on the same account
    c.post("/orders", json={"symbol": "XAUUSD", "side": "sell", "volume": 0.01, "sl": 4010}, headers=H)
    main.S.notifier.tick()
    other.tick()
    assert len(sent) == 1
    assert c.put("/notify/settings", json={"position_open": False, "bogus": True}, headers=H).json()["position_open"] is False
    broker.market_order("BTCUSD", "buy", 0.01, 1.0, None, "app")
    main.S.notifier.tick()
    assert len(sent) == 1


def test_agent_and_ai_trades_are_named(env):
    c, broker, sent = env
    sid = c.post("/strategies", json={"name": "Guldkors", "template": "ema_cross", "symbol": "XAUUSD", "timeframe": "M5"},
                 headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    aid = c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H).json()["id"]
    broker.market_order("XAUUSD", "buy", 0.01, 3990.0, None, f"agent:{aid}")
    main.S.notifier.tick()
    assert sent[-1][1]["body"].endswith("· agent Guldkors")
    main.S.store.agent_log(aid, "error", "MT5 svarar inte")
    main.S.notifier.tick()
    assert sent[-1][1]["title"] == "Agentfel: Guldkors" and sent[-1][1]["url"] == "/agents"


def test_lock_target_risk_and_rejects(env):
    c, broker, sent = env
    login = broker.account()["login"]
    eng = main.S.gate.engine
    main.S.store.log(login, eng.today(), "lock", "DAILY_LOSS_LIMIT", "Daglig förlustgräns nådd (−100.00 USD)")
    main.S.store.log(login, eng.today(), "target", "PROFIT_TARGET", "Dagsmål nått")
    main.S.notifier.tick()
    assert titles(sent) == ["Handeln är låst för idag", "Dagsmål nått 🎯"]
    st = dict(main.S.gate.status(), pnl_today=-60.0, remaining_loss_allowance=40.0, locked=False)
    main.S.notifier.tick(st)
    main.S.notifier.tick(st)
    assert titles(sent).count("Riskvarning") == 1
    # rejects are opt-in
    c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.01}, headers=H)
    main.S.notifier.tick()
    assert "Order avvisad" not in titles(sent)
    c.put("/notify/settings", json={"reject": True}, headers=H)
    c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.5, "sl": 3990, "comment": "ai"}, headers=H)
    main.S.notifier.tick()
    assert titles(sent)[-1] == "Order avvisad (AI)"


def test_config_test_and_expired_subscription(env):
    c, _, sent = env
    cfg = c.get("/notify/config", headers=H).json()
    assert len(base64.urlsafe_b64decode(cfg["public_key"] + "==")) == 65  # uncompressed P-256 point
    assert cfg["devices"][0]["label"] == "iPhone" and cfg["settings"]["position_open"] is True
    assert c.post("/notify/test", headers=H).json()["sent"] == 1

    class Gone(Exception):
        response = type("R", (), {"status_code": 410})()

    def gone(sub, data):
        raise Gone("410")

    main.S.push._sender = gone
    assert c.post("/notify/test", headers=H).status_code == 400
    assert c.get("/notify/config", headers=H).json()["devices"] == []
    assert c.post("/notify/subscribe", json={"endpoint": "http://x", "keys": {}}, headers=H).status_code in (400, 422)
    assert c.post("/notify/subscribe", json={"endpoint": "http://push.example/abc", "keys": {"p256dh": "a", "auth": "b"}}, headers=H).status_code == 400
    tok = main.S.ai.issue_token(trading=True)
    assert c.get("/notify/config", headers={"Authorization": f"Bearer {tok}"}).status_code == 403


def test_real_webpush_encrypts_and_signs(env, monkeypatch):
    """The real pywebpush path with our VAPID keys; only the HTTP POST is intercepted."""
    import pywebpush
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    c, _, _ = env
    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = base64.urlsafe_b64encode(browser.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
    main.S.store.push_unsubscribe("https://push.example/abc")
    c.post("/notify/subscribe", json={"endpoint": "https://fcm.googleapis.com/fcm/send/xyz",
                                      "keys": {"p256dh": p256dh, "auth": b64(16)}}, headers=H)
    posted = {}

    class Resp:
        status_code = 201
        text = ""
        headers = {}

    def fake_post(url, data=None, headers=None, timeout=None, **kw):
        posted.update(url=url, headers=headers, body=data)
        return Resp()

    monkeypatch.setattr(pywebpush.requests, "post", fake_post)
    push = Push(main.S.store)
    assert push.send("Hej", "Testar") == 1
    assert posted["url"].startswith("https://fcm.googleapis.com/")
    auth = posted["headers"]["Authorization"]
    assert auth.startswith("vapid t=") and push.public_key() in auth
    assert posted["headers"]["Content-Encoding"] == "aes128gcm" and len(posted["body"]) > 50


def test_partial_take_profit_notification(env):
    c, broker, sent = env
    r = c.post("/orders", json={"symbol": "XAUUSD", "side": "buy", "volume": 0.04, "sl": 3995, "tp": 4020}, headers=H).json()
    t = r["result"]["position"]
    c.put(f"/positions/{t}/tp-plan", json={"levels": [{"price": 4005, "volume": 0.02}]}, headers=H)
    broker._set_mid("XAUUSD", 4006.0)
    main.S.tp.tick()
    main.S.notifier.tick()
    assert titles(sent)[-1].startswith("TP1 (delvis): +")


def test_price_alert_pushes_once_when_the_bid_reaches_it(env):
    c, broker, sent = env
    bid = c.get("/tick?symbol=XAUUSD", headers=H).json()["bid"]
    up = c.post("/alerts", json={"symbol": "XAUUSD", "price": round(bid + 10, 2), "note": "Asia high"}, headers=H).json()
    down = c.post("/alerts", json={"symbol": "XAUUSD", "price": round(bid - 10, 2)}, headers=H).json()
    assert up["direction"] == "above" and down["direction"] == "below"
    sent.clear()
    main.S.notifier.tick()
    assert not [m for _, m in sent if "🔔" in m["title"]]  # neither reached yet
    broker._set_mid("XAUUSD", bid + 12)
    main.S.notifier.tick()
    main.S.notifier.tick()
    hits = [m for _, m in sent if "🔔" in m["title"]]
    assert len(hits) == 1 and "XAUUSD ↑" in hits[0]["title"] and "Asia high" in hits[0]["body"]
    left = c.get("/alerts?symbol=XAUUSD", headers=H).json()
    assert [a["id"] for a in left] == [down["id"]]  # the reached one is gone from the chart
    # moving the other one above the price makes it wait for a rise instead
    moved = c.patch(f"/alerts/{down['id']}", json={"price": round(bid + 30, 2)}, headers=H).json()
    assert moved["direction"] == "above"
    assert c.delete(f"/alerts/{down['id']}", headers=H).json()["ok"] and c.get("/alerts", headers=H).json() == []


def test_price_alerts_are_owner_only(env):
    c, _, _ = env
    tok = main.S.ai.issue_token(trading=True)
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/alerts", headers=h).status_code == 403
    assert c.post("/alerts", json={"symbol": "XAUUSD", "price": 4000}, headers=h).status_code == 403


def test_no_pushes_while_the_app_is_in_use_except_price_alerts(env):
    c, broker, sent = env
    assert c.post("/presence", headers=H).json()["ok"]
    sent.clear()
    assert main.S.push.send("Köpt", "x", category="position_open") == 0  # sitting in the app: quiet
    assert main.S.push.send("🔔 XAUUSD", "x", category="price_alert") == 1  # asked for on purpose
    assert main.S.push.send("Test", "x") == 1  # the settings' test notification
    main.S.push.mark_active(now=1.0)  # last used long ago: pushes again
    assert main.S.push.send("Köpt", "x", category="position_open") == 1
    c.post("/presence", headers=H)
    main.S.push.set_settings({"quiet_active": False})  # the owner wants them anyway
    assert main.S.push.send("Köpt", "x", category="position_open") == 1
    tok = main.S.ai.issue_token(trading=True)
    assert c.post("/presence", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
