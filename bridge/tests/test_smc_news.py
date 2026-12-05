"""Asia sweep + CHOCH template, swing SL / R targets, news filter, cooldown and the backtest/sweep API."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import RuleConfig, Settings
from app.mock_client import MockBroker
from app.news import NewsCalendar, blocker, parse_csv, parse_feed, symbol_currencies
from app.store import Store
from app.strategy import Signals, asia_sweep_signals, backtest, levels, normalize
from tests.test_agents import H, env  # noqa: F401

Z = ZoneInfo("Europe/Stockholm")
KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}


def m5_day(path):
    """M5 bars from 00:00 Stockholm on a Tuesday; `path` = list of (hour, minute, o, h, l, c)."""
    out = []
    for hh, mm, o, h, l, c in path:
        t = int(datetime(2026, 11, 24, hh, mm, tzinfo=Z).timestamp())
        out.append({"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 1})
    return out


def sweep_of_high():
    p = []
    t = 0
    # Asia 01:00-09:00: range 100-110 with a swing low at 104 around 08:00
    for i in range(12 * 9):  # 00:00 .. 08:55
        hh, mm = divmod(i * 5, 60)
        x = 105 + (5 if i % 24 == 12 else 0) - (1 if hh == 8 and mm == 10 else 0)
        p.append((hh, mm, x, x + 0.5 if x < 110 else 110, x - 0.5 if not (hh == 8 and mm == 10) else 104, x))
    p.append((9, 0, 106, 107, 105.5, 106.5))
    p.append((9, 5, 106.5, 108, 106, 107.5))
    p.append((9, 10, 107.5, 111.5, 107, 109.5))   # sweep: above 110, closes back inside
    p.append((9, 15, 109.5, 110.5, 107, 107.5))
    p.append((9, 20, 107.5, 108, 103, 103.5))     # CHOCH: closes below the 104 swing low
    p.append((9, 25, 103.5, 104, 102, 102.5))
    return m5_day(p)


ASIA = {"name": "Asia", "template": "asia_sweep", "symbol": "XAUUSD", "timeframe": "M5",
        "params": {"asia_from": 1, "asia_to": 9, "swing": 2, "max_wait": 36, "bias": 0, "fvg": 0},
        "risk": {"atr_period": 3, "sl_atr": 1.5, "tp_atr": 0, "tp_r": 2, "sizing": "fixed", "lot": 0.01, "risk_usd": 20,
                 "sl_buffer_atr": 0},
        "filters": {"hours_from": 0, "hours_to": 24, "weekdays": [0, 1, 2, 3, 4, 5, 6]}}


def test_asia_sweep_then_choch_gives_a_short_with_the_sweep_extreme_as_sl():
    s = normalize(ASIA, ["XAUUSD"])
    bars = sweep_of_high()
    sig = asia_sweep_signals(bars, s["params"], "Europe/Stockholm")
    hits = [(i, x) for i, x in enumerate(sig) if x]
    assert len(hits) == 1
    i, x = hits[0]
    assert x["side"] == "sell" and x["extreme"] == 111.5
    assert datetime.fromtimestamp(bars[i]["time"], Z).strftime("%H:%M") == "09:20"
    full = Signals(s, bars).at(i)
    lv = levels(s, "sell", 103.0, full["atr"], 2, full)
    assert lv["sl"] == 111.5 and lv["tp"] == pytest.approx(103.0 - 2 * 8.5)


def test_a_sweep_that_closes_beyond_the_level_fails():
    s = normalize(ASIA, ["XAUUSD"])
    bars = sweep_of_high()
    k = next(i for i, b in enumerate(bars) if b["high"] == 110.5)
    bars[k] = dict(bars[k], close=110.4, high=110.6)  # accepted above the Asia high before the CHOCH
    assert not any(asia_sweep_signals(bars, s["params"], "Europe/Stockholm"))


def test_swing_sl_is_used_when_on_the_right_side():
    s = normalize({**ASIA, "template": "breakout", "params": {"lookback": 5, "trend": 0},
                   "risk": {**ASIA["risk"], "sl_mode": "swing", "swing_bars": 5}}, ["XAUUSD"])
    assert levels(s, "buy", 100, 2, 2, {"sl_price": 98.5})["sl"] == 98.5
    assert levels(s, "buy", 100, 2, 2, {"sl_price": 101})["sl"] == 97.0  # wrong side: ATR fallback (1.5 × 2)


def test_news_currencies_feed_csv_and_blocker(tmp_path):
    assert symbol_currencies("XAUUSD.s") == ["USD"] and symbol_currencies("EURUSD") == ["EUR", "USD"]
    rows = parse_feed([{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
                        "impact": "High", "forecast": "150K", "previous": "120K"},
                       {"title": "Bank Holiday", "country": "JPY", "date": "2026-12-04T00:00:00-05:00", "impact": "Holiday"}])
    assert rows[0]["ts"] == int(datetime(2026, 12, 4, 13, 30, tzinfo=ZoneInfo("UTC")).timestamp()) and rows[0]["impact"] == "high"
    csv_rows = parse_csv("datetime_utc,currency,impact,title\n2024-03-08 13:30,USD,High,NFP\nbad,USD,High,x\n")
    assert len(csv_rows) == 1 and csv_rows[0]["source"] == "csv"
    store = Store(str(tmp_path / "n.db"))
    cal = NewsCalendar(store, fetch=lambda: [], now=lambda: 0)
    store.news_upsert(rows + csv_rows)
    f = {"enabled": True, "before": 30, "after": 15, "impact": "high"}
    nfp = rows[0]["ts"]
    assert cal.blocking("XAUUSD", nfp - 20 * 60, f)["title"].startswith("Non-Farm")
    assert cal.blocking("XAUUSD", nfp + 20 * 60, f) is None
    assert cal.blocking("EURJPY", nfp, f) is None  # no USD in the symbol
    b = blocker(cal.events(0, 2 ** 31, "XAUUSD", "high"), f)
    assert b(nfp + 10 * 60) and not b(nfp - 40 * 60)


def test_backtest_skips_news_and_cooldown():
    s = normalize({"name": "B", "template": "breakout", "symbol": "XAUUSD", "timeframe": "M5",
                   "params": {"lookback": 5, "trend": 0},
                   "risk": {"atr_period": 3, "sl_atr": 1, "tp_atr": 1, "sizing": "fixed", "lot": 0.01, "risk_usd": 20},
                   "filters": {"hours_from": 0, "hours_to": 24, "weekdays": list(range(7)), "cooldown_bars": 50}},
                  ["XAUUSD"])
    t0 = int(datetime(2026, 11, 24, 0, 0, tzinfo=Z).timestamp())
    bars, p = [], 100.0
    for i in range(600):  # staircase up: a breakout every few bars
        o = p
        p += 0.6 if i % 4 else -1.0
        bars.append({"time": t0 + i * 300, "open": o, "high": max(o, p) + 0.1, "low": min(o, p) - 0.1, "close": p, "volume": 1})
    prof = lambda side, vol, o, c: (c - o if side == "buy" else o - c) * vol * 100  # noqa: E731
    spec = {"digits": 2, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100}
    r = backtest(s, bars, spec, 0.1, prof, "Europe/Stockholm", 1.0, 10_000)
    assert r["stats"]["skipped"]["cooldown"] > 0
    ts = [t["time"] for t in r["trades"]]
    assert all(abs(a - b) >= 50 * 300 for a, b in zip(ts, ts[1:]))
    r2 = backtest(s, bars, spec, 0.1, prof, "Europe/Stockholm", 1.0, 10_000, news_blocked=lambda ts: {"x": 1})
    assert r2["stats"]["count"] == 0 and r2["stats"]["skipped"]["news"] > 0
    assert "in_sample" in r["split"] and r["warnings"]


@pytest.fixture
def client(tmp_path):
    settings = Settings(mode="mock", api_key=KEY, symbols=["XAUUSD", "BTCUSD"], trading_tz="Europe/Stockholm",
                        db_path=str(tmp_path / "t.db"), allowed_origins=["http://localhost:3000"],
                        mt5_path=None, mt5_login=None, mt5_password=None, mt5_server=None, rules=RuleConfig(max_lot=0.10, daily_loss_limit=100.0, profit_target_min=50.0, profit_target_max=100.0))
    main.init(settings, MockBroker(settings.symbols, seed=2))
    main.S.news = NewsCalendar(main.S.store, fetch=lambda: [], now=lambda: 0)
    return TestClient(main.app)


def test_sweep_and_news_api(client):
    strat = {"name": "E", "template": "ema_cross", "symbol": "XAUUSD", "timeframe": "M5",
             "params": {"fast": 5, "slow": 20, "trend": 0},
             "risk": {"atr_period": 14, "sl_atr": 1.5, "tp_atr": 3, "sizing": "fixed", "lot": 0.01, "risk_usd": 20}}
    r = client.post("/strategies/sweep", json={"strategy": strat, "bars": 1500,
                                               "grid": {"params.fast": [3, 5], "risk.tp_r": [1, 2]}}, headers=H)
    assert r.status_code == 200, r.text
    assert len(r.json()["results"]) == 4
    assert client.post("/strategies/sweep", json={"strategy": strat, "grid": {"bad": [1]}}, headers=H).status_code == 400
    imp = client.post("/news/import", json={"csv": "datetime_utc,currency,impact,title\n2026-12-04 13:30,USD,High,NFP\n"},
                      headers=H)
    assert imp.json()["imported"] == 1
    assert client.get("/news", params={"symbol": "XAUUSD", "days": 31, "past_hours": 10 ** 6}, headers=H).status_code == 200


def test_news_for_my_symbols_is_the_dollar_news_for_gold_and_bitcoin(env):  # noqa: F811
    c, _, _ = env  # env from tests.test_agents (XAUUSD and BTCUSD)
    import time as _t
    from app import main as _m
    now = int(_t.time())
    _m.S.news.last_fetch = now  # no network in tests
    _m.S.store.news_upsert([
        {"ts": now + 3600, "currency": "USD", "impact": "high", "title": "Non-Farm Employment Change", "forecast": None, "previous": None, "source": "ff"},
        {"ts": now + 7200, "currency": "JPY", "impact": "high", "title": "BOJ Policy Rate", "forecast": None, "previous": None, "source": "ff"},
    ])
    mine = c.get("/news?mine=true", headers=H).json()
    assert mine["currencies"] == ["USD"] and [e["currency"] for e in mine["events"]] == ["USD"]
    assert {e["currency"] for e in c.get("/news", headers=H).json()["events"]} == {"USD", "JPY"}
