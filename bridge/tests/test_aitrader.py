"""AI trader: blind test (no look-ahead, hidden instrument/dates/prices, learn then frozen), triggers, lessons."""
import json
import math
import threading
import time
from datetime import date, timedelta

import pytest

from app import main
from app.agents import AgentRunner
from app.agents import AI_DECIDE_SYSTEM
from app.aitrader import (CONSOLIDATE_SYSTEM, REVIEW_SYSTEM, Market, estimate_calls, normalize_ai_extras,
                          run_blind_test)
from app.strategy import normalize
from tests.test_agents import EMA, H, TF, bars_from, env  # noqa: F401

SPEC = {"digits": 2, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 50.0}
AI = {**EMA, "template": "ai", "params": {}, "timeframe": "M15",
      "filters": {"hours_from": 0, "hours_to": 24, "weekdays": [0, 1, 2, 3, 4, 5, 6]},
      "ai_strategy": {"provider": "claude", "instructions": "Köp rekyler i upptrend med SL under senaste swing low."}}


def wave_bars(n=900, start=1_767_225_600, base=3500.0):
    """Trending, wavy M15 bars (2026-01-01 onwards) so trades hit both SL and TP."""
    out, prev = [], base
    for i in range(n):
        c = base + i * 0.4 + 25 * math.sin(i / 9)
        out.append({"time": start + i * TF, "open": prev, "high": max(prev, c) + 1.5, "low": min(prev, c) - 1.5,
                    "close": c, "spread": 0.3})
        prev = c
    return out


class Script:
    """Fake AI: buys with a stop 2 ATR below, writes a lesson per review, principles when asked."""

    def __init__(self):
        self.calls = []

    def __call__(self, prompt, system):
        d = json.loads(prompt)
        self.calls.append((system, d))
        if system == REVIEW_SYSTEM:
            return json.dumps({"verdict": "otur", "tags": ["mot-trenden"], "lesson": "Vänta på bekräftelse."})
        if system == CONSOLIDATE_SYSTEM:
            return json.dumps({"principles": ["Handla bara med H1-trenden.", "SL bakom swingen."]})
        if "pris_nu" not in d:  # a missed-setup review
            return json.dumps({"verdict": "missat läge", "tags": ["missat-läge"], "lesson": "Gå in tidigare."})
        if d.get("min_position"):
            return json.dumps({"action": "hold", "reason": "låt den gå", "analysis": "."})
        px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
        return json.dumps({"action": "buy", "sl": px - 2 * a, "tp": px + 2 * a, "reason": "rekyl", "analysis": "."})


def run(s, bars, ask, **kw):
    args = dict(start=300, bar_seconds=TF, spec=SPEC, spread=0.3,
                profit=lambda side, vol, o, c: (c - o) * vol * 100 * (1 if side == "buy" else -1), ask=ask,
                tz="Europe/Stockholm", max_lot=1.0, daily_loss_limit=10_000, split_ts=bars[600]["time"], max_calls=400,
                start_lessons=[], symbol="XAUUSD", seed=3)
    args.update(kw)
    return run_blind_test(s, bars, **args)


def strat(**extra):
    cfg = json.loads(json.dumps(AI))
    cfg["ai_strategy"].update(extra)
    return normalize(cfg, ["XAUUSD", "BTCUSD"])


def test_blind_prompts_hide_instrument_dates_and_price_level():
    bars, ask = wave_bars(), Script()
    run(strat(), bars, ask, max_calls=40)
    decisions = [d for sysm, d in ask.calls if sysm not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM)]
    assert decisions
    for d in decisions:
        text = json.dumps(d, ensure_ascii=False)
        assert "XAUUSD" not in text and "2026" not in text and d["instrument"].startswith("dolt")
        closes = [r[4] for r in d["senaste_staplar"]["rader"]]
        assert all(not 3000 < c < 4500 for c in closes)  # the real price level never shows
        assert len(d["senaste_staplar"]["rader"]) <= 60


def test_the_ai_only_sees_bars_that_have_closed():
    bars, ask = wave_bars(), Script()
    run(strat(), bars, ask, max_calls=60, blind=False)
    seen = []
    for sysm, d in ask.calls:
        if sysm in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM):
            continue
        last = d["senaste_staplar"]["rader"][-1][0]
        # "now" is exactly the close of the last bar it is shown - nothing after it
        lt = next(b["time"] for b in bars if time.strftime("%Y-%m-%d %H:%M", time.gmtime(b["time"])) == last)
        assert d["tid_nu_utc"] == time.strftime("%Y-%m-%d %H:%M", time.gmtime(lt + TF))
        seen.append(lt)
    assert seen == sorted(seen) and len(set(seen)) == len(seen)


def test_learns_in_the_first_part_then_frozen_principles_in_the_test():
    bars, ask = wave_bars(), Script()
    saved = []
    res = run(strat(), bars, ask, save_lesson=saved.append)
    train = [t for t in res["trades"] if t["phase"] == "train"]
    test = [t for t in res["trades"] if t["phase"] == "test"]
    assert train and test and res["lessons"] and saved
    assert res["principles"] == ["Handla bara med H1-trenden.", "SL bakom swingen."]
    reviews = [d for sysm, d in ask.calls if sysm == REVIEW_SYSTEM]
    assert len(reviews) <= len(train)  # test-part trades are never reviewed: the test stays frozen
    test_prompts = [d for sysm, d in ask.calls if sysm not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM)
                    and "Handla bara med H1-trenden." in (d.get("lärdomar_från_tidigare_affärer") or [])]
    assert test_prompts  # after the split it decides with the condensed principles
    assert res["test"]["count"] == len(test) and res["calls"]["train"] + res["calls"]["test"] <= 400 + 25


def test_budget_is_split_so_the_test_part_always_runs():
    bars, ask = wave_bars(), Script()
    res = run(strat(), bars, ask, max_calls=20)
    assert res["budget"]["test"] >= 5 and res["calls"]["test"] > 0
    assert any("budget" in w for w in res["warnings"])


def test_event_trigger_asks_far_less_often_than_every_bar():
    bars = wave_bars()
    every = estimate_calls(strat(trigger="every_bar"), bars, 300, TF)["decisions"]
    events = estimate_calls(strat(trigger="events"), bars, 300, TF)["decisions"]
    assert every == len(bars) - 301 and 0 < events < every / 2
    m = Market(bars)
    assert any(m.triggers(i) for i in range(300, 900))


def test_knowledge_bank_validation():
    out = normalize_ai_extras({"knowledge": [{"title": "FVG", "text": "Gå in vid återtest."}, {"title": "tom", "text": ""}],
                               "trigger": "events"})
    assert out["knowledge"] == [{"title": "FVG", "text": "Gå in vid återtest."}] and out["learn"] is True
    with pytest.raises(ValueError):
        normalize_ai_extras({"trigger": "sometimes"})
    with pytest.raises(ValueError):
        normalize_ai_extras({"knowledge": [{"title": "x", "text": "a" * 5000}]})


class FakeService:
    def __init__(self):
        self.script = Script()

    def ask(self, provider, prompt, system, model=None, key="", effort=None):
        return self.script(prompt, system)


def test_blind_test_api_runs_and_its_principles_can_be_adopted(env):  # noqa: F811
    c, broker, clock = env
    broker.script = None
    sid = c.post("/strategies", json={**AI, "ai_strategy": {**AI["ai_strategy"], "trigger": "events"}},
                 headers=H).json()["id"]
    main.S.ai = FakeService()
    since = (date.today() - timedelta(days=20)).isoformat()
    est = c.post("/ai-tests/estimate", json={"strategy_id": sid, "date_from": since}, headers=H).json()
    assert est["decisions"] > 0 and est["trigger"] == "events"
    r = c.post("/ai-tests", json={"strategy_id": sid, "date_from": since, "max_calls": 120}, headers=H)
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    for _ in range(200):
        run_ = c.get(f"/ai-tests/{rid}", headers=H).json()
        if run_["status"] != "running":
            break
        time.sleep(0.05)
    assert run_["status"] == "done", run_
    assert c.get("/ai-tests", headers=H).json()[0]["id"] == rid
    lessons = c.get(f"/strategies/{sid}/lessons", headers=H).json()
    if run_["result"]["principles"]:
        assert c.post(f"/ai-tests/{rid}/adopt", json={"principles": True, "lessons": True}, headers=H).status_code == 200
        kb = c.get("/strategies", headers=H).json()[0]["config"]["ai_strategy"]["knowledge"]
        assert kb[-1]["title"] == f"Lärdomar från blindtest #{rid}"
        assert all(x["active"] for x in c.get(f"/strategies/{sid}/lessons", headers=H).json())
    if lessons:
        lid = lessons[0]["id"]
        assert c.patch(f"/lessons/{lid}", json={"active": False}, headers=H).status_code == 200
        assert c.delete(f"/lessons/{lid}", headers=H).status_code == 200


def wait_done(c, rid):
    for _ in range(300):
        r = c.get(f"/ai-tests/{rid}", headers=H).json()
        if r["status"] != "running" and (r.get("result") or {}).get("summary") not in (None, {"pending": True}):
            return r
        time.sleep(0.05)
    return r


SUMMARY = json.dumps({"verdict": "justera", "headline": "Bra träffar men för få affärer",
                      "summary": "Den avstår nästan alltid.", "few_trades_because": "Kräver minst 1,5R.",
                      "suggestions": ["Sänk kravet till 1R"], "revised_instructions": "Köp rekyler i upptrend, kräv bara 1R.",
                      "changes": {"risk.tp_r": 1.5, "bad": 3}})


class SummaryAI(FakeService):
    def ask(self, provider, prompt, system, model=None, key="", effort=None):
        from app.aitrader import SUMMARY_SYSTEM
        return SUMMARY if system == SUMMARY_SYSTEM else self.script(prompt, system)


def test_rule_strategies_are_backtested_in_the_labb_and_summarized(env):  # noqa: F811
    c, broker, _ = env
    broker.script = None
    main.S.ai = SummaryAI()
    since = (date.today() - timedelta(days=20)).isoformat()
    est = c.post("/ai-tests/estimate", json={"strategy": EMA, "date_from": since}, headers=H).json()
    assert est["kind"] == "backtest" and est["calls"] == 0
    rid = c.post("/ai-tests", json={"strategy": EMA, "date_from": since}, headers=H).json()["id"]
    r = wait_done(c, rid)
    assert r["status"] == "done" and r["result"]["kind"] == "backtest"
    assert r["result"]["summary"]["verdict"] == "justera" and r["result"]["summary"]["changes"] == {"risk.tp_r": 1.5}
    card = c.get("/ai-tests", headers=H).json()[0]["progress"]["card"]
    assert card["kind"] == "backtest" and card["verdict"] == "justera" and "test" in card


def test_a_suggestion_becomes_a_new_strategy_tested_on_the_same_period(env):  # noqa: F811
    c, broker, _ = env
    broker.script = None
    main.S.ai = SummaryAI()
    sid = c.post("/strategies", json={**AI, "ai_strategy": {**AI["ai_strategy"], "trigger": "events"}}, headers=H).json()["id"]
    since = (date.today() - timedelta(days=12)).isoformat()
    rid = c.post("/ai-tests", json={"strategy_id": sid, "date_from": since, "max_calls": 40}, headers=H).json()["id"]
    assert wait_done(c, rid)["result"]["summary"]["verdict"] == "justera"
    v = c.post(f"/ai-tests/{rid}/variant", headers=H)
    assert v.status_code == 200, v.text
    names = [x["name"] for x in c.get("/strategies", headers=H).json()]
    assert any(n.endswith(" v2") for n in names)
    new = next(x for x in c.get("/strategies", headers=H).json() if x["name"].endswith(" v2"))
    assert new["config"]["ai_strategy"]["instructions"].startswith("Köp rekyler i upptrend, kräv bara 1R")
    assert v.json()["params"]["date_from"] == since
    wait_done(c, v.json()["id"])


def test_missed_setups_are_reviewed_in_the_learning_part():
    from app.aitrader import MISSED_SYSTEM

    class Holder(Script):
        def __call__(self, prompt, system):
            if system == MISSED_SYSTEM:
                self.calls.append((system, json.loads(prompt)))
                return json.dumps({"verdict": "missat läge", "tags": ["för-sträng"], "lesson": "Gå in på första rekylen."})
            self.calls.append((system, json.loads(prompt)))
            return json.dumps({"action": "hold", "reason": "väntar", "analysis": "."})
    bars = wave_bars()
    for k in range(320, 900, 60):  # sudden clean rallies of ~8 ATR
        for j in range(1, 8):
            b = bars[k + j]
            bump = j * 6.0
            bars[k + j] = dict(b, open=b["open"] + bump - 6, high=b["high"] + bump, low=b["low"] + bump - 6, close=b["close"] + bump)
    ask = Holder()
    res = run(strat(), bars, ask, max_calls=None)
    missed = [d for sysm, d in ask.calls if sysm == MISSED_SYSTEM]
    assert missed and res["missed"]["reviewed"] == len(missed) <= 30
    assert all(d["rörelsen_efteråt"] in ("uppåt", "nedåt") for d in missed)
    assert any("missat-läge" in l["tags"] for l in res["lessons"])


def test_agents_report_their_trading_hours(env):  # noqa: F811
    c, _, clock = env
    strat_ = {**EMA, "filters": {"hours_from": 14, "hours_to": 22, "weekdays": [0, 1, 2, 3, 4]}}
    sid = c.post("/strategies", json=strat_, headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H)
    sess = c.get("/agents", headers=H).json()[0]["session"]
    assert sess["hours"] == "14:00–22:00" and set(sess) >= {"open", "next_open", "weekdays"}
    assert sess["open"] or sess["next_open"]


def test_live_agent_reviews_a_closed_trade_once(env):  # noqa: F811
    c, broker, clock = env
    sid = c.post("/strategies", json=AI, headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    aid = c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H).json()["id"]

    class Rev:
        n = 0

        def ask(self, provider, prompt, system, model=None, key=""):
            Rev.n += 1
            assert system == REVIEW_SYSTEM and json.loads(prompt)["utfall"]["resultat_R"] == -1.0
            return json.dumps({"verdict": "dåligt beslut", "tags": ["sen-entry"], "lesson": "Gå inte in efter en lång stapel."})

    runner = AgentRunner(main.S.gate, main.S.store, Rev(), "Europe/Stockholm", now=clock)
    bars = bars_from([3500 + i * 0.1 for i in range(200)], end=clock.t - 20)[:-1]
    t = {"position_id": 77, "side": "buy", "open_price": 3510.0, "close_price": 3505.0, "sl0": 3505.0,
         "open_time": bars[100]["time"], "close_time": bars[150]["time"], "closed": True,
         "ai": {"reason": "rekyl", "analysis": "."}}
    runner._trade_history = lambda _aid: [t]
    a = main.S.store.agent(aid)
    s = main.S.store.strategy(sid)["config"]
    runner._review_closed(a, s, bars)
    runner._review_closed(a, s, bars)
    rows = main.S.store.lessons(sid, active=True)
    assert Rev.n == 1 and len(rows) == 1 and rows[0]["lesson"].startswith("Gå inte in") and rows[0]["result_r"] == -1.0


def test_without_a_cap_the_whole_period_is_tested():
    bars, ask = wave_bars(), Script()
    res = run(strat(trigger="events"), bars, ask, max_calls=None)
    assert res["budget"] == {"train": None, "test": None} and not any("budget" in w for w in res["warnings"])
    est = estimate_calls(strat(trigger="events"), bars, 300, TF)
    assert res["calls"]["train"] + res["calls"]["test"] >= est["decisions"] * 0.8
    assert est["calls"] >= est["decisions"] and est["minutes"] >= 1
    json.dumps(res, allow_nan=False)  # the result is stored and sent as plain JSON


def test_progress_is_plain_json_and_a_paused_test_makes_no_calls():
    import threading
    bars, ask = wave_bars(), Script()
    seen, paused = [], threading.Event()
    paused.set()
    out = {}
    th = threading.Thread(target=lambda: out.update(run(strat(trigger="events"), bars, ask, max_calls=None,
                                                         progress=seen.append, paused=paused)))
    th.start()
    time.sleep(0.4)
    assert ask.calls == [] and seen and seen[-1]["paused"]
    paused.clear()
    th.join(20)
    assert out["status"] == "done" and ask.calls
    for p in seen:
        json.dumps(p, allow_nan=False)
    assert {"wins", "r", "bar_time"} <= set(seen[-1])


def test_old_runs_with_infinity_can_still_be_listed(env):  # noqa: F811
    c, _, _ = env
    rid = main.S.store.run_create(None, {"date_from": "2026-01-01"})
    main.S.store.run_update(rid, progress='{"budget": {"train": Infinity}}')
    r = c.get("/ai-tests", headers=H)
    assert r.status_code == 200 and r.json()[0]["progress"]["budget"]["train"] is None


def test_the_feed_shows_decisions_trades_and_lessons_in_order():
    bars, ask = wave_bars(), Script()
    seen = []
    res = run(strat(), bars, ask, progress=seen.append)
    kinds = {f["kind"] for p in seen for f in p["feed"]}  # the feed keeps the latest 150, so look along the way
    assert {"ai", "trade", "lesson"} <= kinds and len(res["feed"]) <= 150
    ts = [f["t"] for f in res["feed"]]
    assert ts == sorted(ts)
    assert seen[-1]["feed"] and seen[-1]["feed"][-1]["kind"] in ("ai", "trade", "lesson", "info")


def test_old_finished_tests_get_their_numbers_for_the_labb(env):  # noqa: F811
    c, _, _ = env
    rid = main.S.store.run_create(None, {"date_from": "2026-01-01", "strategy": {"name": "Gammal", "template": "ai",
                                                                                  "symbol": "XAUUSD", "timeframe": "M15"}})
    stats = {"count": 2, "wins": 2, "win_rate": 1.0, "net": 38.1, "profit_factor": None, "expectancy_r": 1.35, "max_drawdown": 0}
    main.S.store.run_update(rid, status="done", result={"train": stats, "test": dict(stats, count=0, expectancy_r=None),
                                                        "period": {"from": 1, "to": 8 * 86400, "split": 4 * 86400}})
    main._backfill_cards()
    card = c.get("/ai-tests", headers=H).json()[0]["progress"]["card"]
    assert card["train"]["count"] == 2 and card["test"]["count"] == 0 and card["verdict"] is None


def test_lab_status_and_where_a_variant_came_from(env):  # noqa: F811
    c, broker, _ = env
    broker.script = None
    main.S.ai = SummaryAI()
    sid = c.post("/strategies", json={**AI, "ai_strategy": {**AI["ai_strategy"], "trigger": "events"}}, headers=H).json()["id"]
    assert c.put(f"/lab/{sid}", json={"status": "winner"}, headers=H).json()["status"] == "winner"
    assert c.put(f"/lab/{sid}", json={"status": "bogus"}, headers=H).status_code == 422
    since = (date.today() - timedelta(days=12)).isoformat()
    rid = c.post("/ai-tests", json={"strategy_id": sid, "date_from": since, "max_calls": 30}, headers=H).json()["id"]
    wait_done(c, rid)
    v = c.post(f"/ai-tests/{rid}/variant", headers=H).json()
    lab = c.get("/lab", headers=H).json()
    assert lab[str(sid)]["status"] == "winner" and lab[str(v["strategy_id"])] == {"parent": sid, "status": "review"}
    wait_done(c, v["id"])


def test_settings_changes_are_logged_on_the_agent(env):  # noqa: F811
    c, _, _ = env
    sid = c.post("/strategies", json=EMA, headers=H).json()["id"]
    login = c.get("/accounts", headers=H).json()["current"]
    aid = c.post("/agents", json={"strategy_id": sid, "login": login}, headers=H).json()["id"]
    c.patch(f"/agents/{aid}", json={"name": "Erik", "config": {"limits": {"max_lot": 0.05}}}, headers=H)
    cfg = c.get("/strategies", headers=H).json()[0]["config"]
    cfg["risk"]["sl_atr"] = 2.0
    cfg["filters"]["hours_from"] = 14
    c.put(f"/strategies/{sid}", json=cfg, headers=H)
    msgs = [e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()]
    assert any(m.startswith("Inställningar ändrade") and "namn" in m and "max lot – → 0.05" in m for m in msgs), msgs
    assert any(m.startswith("Strategin ändrades") and "SL × ATR 1.5 → 2.0" in m and "handlar från kl 00:00 → 14:00" in m for m in msgs), msgs


def test_trading_hours_can_be_half_and_quarter_hours():
    from app.strategy import in_session
    cfg = json.loads(json.dumps(EMA))
    cfg["filters"] = {"hours_from": 9.5, "hours_to": 17.25, "weekdays": [0, 1, 2, 3, 4]}
    s = normalize(cfg, ["XAUUSD", "BTCUSD"])
    assert s["filters"]["hours_from"] == 9.5 and s["filters"]["hours_to"] == 17.25
    from datetime import datetime
    from zoneinfo import ZoneInfo
    at = lambda hh, mm: datetime(2026, 11, 25, hh, mm, tzinfo=ZoneInfo("Europe/Stockholm")).timestamp()  # a Wednesday
    assert not in_session(s, at(9, 15), "Europe/Stockholm") and in_session(s, at(9, 30), "Europe/Stockholm")
    assert in_session(s, at(17, 10), "Europe/Stockholm") and not in_session(s, at(17, 15), "Europe/Stockholm")


def test_what_a_test_learned_follows_the_strategy_to_v2_and_to_the_winner(env):  # noqa: F811
    c, broker, _ = env
    broker.script = None
    main.S.ai = SummaryAI()
    sid = c.post("/strategies", json={**AI, "ai_strategy": {**AI["ai_strategy"], "trigger": "events"}}, headers=H).json()["id"]
    main.S.store.lesson_add(sid, "live", "Vänta på bekräftelse efter nyheter.", active=True)
    since = (date.today() - timedelta(days=12)).isoformat()
    rid = c.post("/ai-tests", json={"strategy_id": sid, "date_from": since}, headers=H).json()["id"]
    r = wait_done(c, rid)
    assert r["params"]["max_calls"] is None
    v = c.post(f"/ai-tests/{rid}/variant", headers=H).json()
    v2 = v["strategy_id"]
    lessons = [x["lesson"] for x in c.get(f"/strategies/{v2}/lessons?active=true", headers=H).json()]
    assert "Vänta på bekräftelse efter nyheter." in lessons  # v1's lesson came along
    wait_done(c, v["id"])
    res = c.put(f"/lab/{sid}", json={"status": "winner"}, headers=H).json()
    assert "adopted" in res
    if r["result"]["principles"]:
        kb = next(x for x in c.get("/strategies", headers=H).json() if x["id"] == sid)["config"]["ai_strategy"]["knowledge"]
        assert any(k["title"].startswith("Lärdomar från blindtest") for k in kb)


def test_labb_tests_are_not_limited_by_the_manual_rules():
    bars, ask = wave_bars(), Script()
    cfg = json.loads(json.dumps(AI))
    cfg["risk"] = {**cfg["risk"], "lot": 0.3}
    res = run(normalize(cfg, ["XAUUSD", "BTCUSD"]), bars, ask, max_lot=100.0, daily_loss_limit=1e12, max_calls=60)
    assert res["trades"] and all(t["volume"] == 0.3 for t in res["trades"])
    prompt = next(d for sysm, d in ask.calls if "regler" in d)
    assert "max_lot" not in prompt["regler"] and "kvar_av_forlustgrans" not in prompt["dagens_status"]


def test_the_ai_sees_higher_and_lower_timeframes_but_nothing_ahead():
    def bars_every(step, start, n, base=3500.0):
        out, prev = [], base
        for i in range(n):
            c = base + i * step / 900 * 0.4 + 25 * math.sin(i * step / 900 / 9)
            out.append({"time": start + i * step, "open": prev, "high": max(prev, c) + 1, "low": min(prev, c) - 1, "close": c, "spread": 0.3})
            prev = c
        return out
    bars = wave_bars()
    t0 = bars[0]["time"] - 300 * 14400
    views = {"H1": bars_every(3600, t0, 600), "H4": bars_every(14400, t0, 400), "M5": bars_every(300, bars[0]["time"], 2700)}
    ask = Script()
    run(strat(), bars, ask, max_calls=30, blind=False, views=views)
    decisions = [d for sysm, d in ask.calls if sysm not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM)]
    assert decisions
    for d in decisions:
        tfs = d["andra_tidsramar"]
        assert set(tfs) == {"H1", "H4", "M5"} and tfs["M5"]["syfte"] == "exakt entry"
        now = d["tid_nu_utc"]
        for tf, v in tfs.items():  # every bar shown had closed by now
            last = v["staplar"]["rader"][-1][0]
            sec = {"H1": 3600, "H4": 14400, "M5": 300}[tf]
            close = time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.mktime(time.strptime(last, "%Y-%m-%d %H:%M")) - time.timezone + sec))
            assert close <= now, (tf, last, now)
        assert len(tfs["H1"]["staplar"]["rader"]) <= 40 and tfs["H1"]["ema50"] is not None


def test_the_pre_screen_spares_the_main_model_when_nothing_is_there():
    from app.aitrader import SCREEN_SYSTEM
    bars, ask = wave_bars(), Script()
    screened = []

    def screen(prompt, system):
        assert system == SCREEN_SYSTEM
        screened.append(1)
        return json.dumps({"look": len(screened) % 4 == 0})  # 3 of 4 bars: nothing worth a look
    res = run(strat(), bars, ask, max_calls=None, screen=screen)
    flat = [1 for sysm, d in ask.calls if sysm not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM) and "pris_nu" in d and not d.get("min_position")]
    assert res["decisions"]["screened"] > 0 and res["screens"] == len(screened)
    # without a position the big model only saw the bars the screen let through (1 in 4)
    assert len(flat) <= len(screened) // 4 + 1


def test_the_test_part_runs_in_parallel_chunks_with_frozen_principles():
    from app.aitrader import run_blind_test_fast
    bars, ask = wave_bars(1400), Script()
    args = dict(start=300, bar_seconds=TF, spec=SPEC, spread=0.3,
                profit=lambda side, vol, o, c: (c - o) * vol * 100 * (1 if side == "buy" else -1), ask=ask,
                tz="Europe/Stockholm", max_lot=1.0, daily_loss_limit=1e12, split_ts=bars[800]["time"],
                start_lessons=[], symbol="XAUUSD", seed=3)
    seen = []
    res = run_blind_test_fast(strat(), bars, chunks=3, progress=seen.append, **args)
    assert res["status"] == "done" and res["parallel"] == 3
    assert res["train"]["count"] > 0 and res["test"]["count"] > 0
    assert all(t["phase"] in ("train", "test") for t in res["trades"])
    assert res["period"]["split"] == bars[800]["time"] and res["principles"]
    test_prompts = [d for sysm, d in ask.calls if sysm not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM)
                    and "Handla bara med H1-trenden." in (d.get("lärdomar_från_tidigare_affärer") or [])]
    assert test_prompts  # every chunk decided with the frozen principles
    reviews_after_split = [d for sysm, d in ask.calls if sysm == REVIEW_SYSTEM]
    assert len(reviews_after_split) <= res["train"]["count"]  # nothing was learnt in the test part
    assert seen[-1]["total"] == len(bars) - 301 and seen[-1]["done"] <= seen[-1]["total"]
    json.dumps(res, allow_nan=False)


def test_trend_is_read_from_the_emas_like_a_trader_does():
    from app.aitrader import Market, trend_label
    up = [{"time": i * 3600, "open": 100 + i * 0.5, "high": 101 + i * 0.5 + (3 if i % 7 == 0 else 0), "low": 99 + i * 0.5 - (3 if i % 5 == 0 else 0),
           "close": 100.4 + i * 0.5} for i in range(300)]
    m = Market(up)
    assert trend_label(m, 299).startswith("upp")
    down = [dict(b, open=400 - b["open"], close=400 - b["close"], high=400 - b["low"], low=400 - b["high"]) for b in up]
    assert trend_label(Market(down), 299).startswith("ner")


class Adder(Script):
    """Buys again while it holds (DCA), each time with its own stop."""

    def __call__(self, prompt, system):
        d = json.loads(prompt)
        if system == AI_DECIDE_SYSTEM and "pris_nu" in d:
            self.calls.append((system, d))
            px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
            return json.dumps({"action": "buy", "sl": px - 3 * a, "tp": None, "reason": "lägger till", "analysis": "."})
        return super().__call__(prompt, system)


def test_several_positions_each_with_its_own_stop_up_to_the_strategys_max():
    bars = wave_bars()
    cfg = json.loads(json.dumps(AI))
    cfg["filters"]["max_positions"] = 3
    ask = Adder()
    res = run(normalize(cfg, ["XAUUSD", "BTCUSD"]), bars, ask, max_calls=80, learn=False)
    seen = [d for _, d in ask.calls]
    assert max(len(d.get("mina_positioner") or ([1] if d.get("min_position") else [])) for d in seen) == 3
    assert all(d["regler"]["max_positioner_samtidigt"] == 3 for d in seen)
    assert len({t["time"] for t in res["trades"]}) > len(res["trades"]) / 3  # different entries ...
    assert len({t["sl0"] for t in res["trades"]}) > 3                         # ... each with its own stop
    single = Adder()
    one = run(strat(), bars, single, max_calls=80, learn=False)                # default: one at a time
    assert one["trades"] and not any(d.get("mina_positioner") for _, d in single.calls)


class Waiter(Script):
    """Never buys at market: 'buy if the price breaks 1 ATR higher', valid 3 bars."""

    def __call__(self, prompt, system):
        d = json.loads(prompt)
        if system == AI_DECIDE_SYSTEM and "pris_nu" in d:
            self.calls.append((system, d))
            if d.get("min_position") or d.get("min_väntande_entry"):
                return json.dumps({"action": "hold", "reason": "väntar", "analysis": "."})
            px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
            return json.dumps({"action": "buy", "entry": px + a, "sl": px - a, "tp": px + 3 * a, "giltig_staplar": 3,
                               "reason": "köp på utbrott", "analysis": "."})
        return super().__call__(prompt, system)


def test_a_pending_entry_fills_at_its_level_or_expires():
    bars, ask = wave_bars(), Waiter()
    res = run(strat(), bars, ask, max_calls=120, learn=False)
    dec = res["decisions"]
    assert dec["pending"] > 0 and dec["filled"] > 0 and dec["expired"] > 0
    assert dec["filled"] + dec["expired"] <= dec["pending"]
    stops = [t for t in res["trades"] if t["entry_type"] == "stop"]
    assert stops and all(t["sl0"] < t["entry"] for t in stops)
    shown = [d["min_väntande_entry"] for _, d in ask.calls if d.get("min_väntande_entry")]
    assert shown and shown[0]["typ"] == "stop" and shown[0]["staplar_kvar"] <= 3


def test_live_agent_places_a_pending_entry_that_expires(env):  # noqa: F811
    from tests.test_agents import FakeAI, arm, cross_up, make_agent
    c, broker, clock = env
    strat_ = {**EMA, "template": "ai", "params": {}, "ai_strategy": {"provider": "claude", "screen": False,
              "instructions": "Köp när priset bryter upp över närmaste topp, med SL under senaste botten."}}
    aid = make_agent(c, strat_)
    closes = cross_up(450)
    ai = FakeAI(json.dumps({"action": "hold", "reason": "-", "analysis": "."}))
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, closes[:-1])
    runner.tick()  # first pass only remembers
    clock.t += TF
    arm(broker, clock, closes)
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps({"action": "buy", "entry": round(px + 5, 2), "sl": round(px - 6, 2), "tp": round(px + 20, 2),
                            "giltig_staplar": 2, "reason": "Köp på utbrott", "analysis": "."})
    runner.tick()
    orders = broker.orders()
    assert broker.positions() == [] and len(orders) == 1, [e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json()][:4]
    assert orders[0]["kind"] == "stop" and orders[0]["price"] == round(px + 5, 2) and orders[0]["comment"] == f"agent:{aid}"
    ai.answer = json.dumps({"action": "hold", "reason": "väntar på fyllning", "analysis": "."})
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]])
    runner.tick()
    assert ai.prompts[-1]["min_väntande_entry"]["typ"] == "stop" and len(broker.orders()) == 1
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]] * 2)
    runner.tick()
    assert broker.orders() == []  # two bars passed: cancelled
    assert any("gick ut" in e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json())


class Planner(Script):
    """Buys with a plan and a target 1 R or 3 R away (alternating); holds while in."""

    def __init__(self):
        super().__init__()
        self.k = 0

    def __call__(self, prompt, system):
        d = json.loads(prompt)
        if system == AI_DECIDE_SYSTEM and "pris_nu" in d:
            self.calls.append((system, d))
            if d.get("min_position") or d.get("mina_positioner"):
                return json.dumps({"action": "hold", "reason": "följer planen", "analysis": "."})
            self.k += 1
            px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
            return json.dumps({"action": "buy", "sl": px - a, "tp": px + (3 if self.k % 2 else 1) * a, "reason": f"köp {self.k}",
                               "analysis": ".", "plan": {"ogiltig_om": "stängning under swing low", "mål": "nästa topp",
                                                         "hantering": "flytta SL till entry vid 1R"}})
        return super().__call__(prompt, system)


def test_the_ai_sees_its_plan_and_latest_decisions_and_trades_respect_min_rr():
    bars = wave_bars()
    cfg = json.loads(json.dumps(AI))
    cfg["risk"]["min_rr"] = 2
    ask = Planner()
    res = run(normalize(cfg, ["XAUUSD", "BTCUSD"]), bars, ask, max_calls=80, learn=False)
    seen = [d for _, d in ask.calls]
    held = [d for d in seen if d.get("min_position")]
    assert held and held[0]["min_plan"]["ogiltig_om"] == "stängning under swing low"
    assert all(len(d.get("mina_senaste_beslut") or []) <= 3 for d in seen) and seen[-1]["mina_senaste_beslut"]
    assert "minsta_vinst_risk" in seen[0]["regler"]
    assert res["skipped"]["rr"] > 0 and res["trades"]
    assert all(abs(t["tp"] - t["entry"]) >= 2 * abs(t["entry"] - t["sl0"]) - 0.02 for t in res["trades"] if t["tp"])
    assert res["trades"][0]["plan"]["mål"] == "nästa topp"
    assert res["train"]["avg_hold_min"] > 0


def test_starting_capital_margin_and_running_out_of_cash():
    bars = wave_bars()
    cfg = json.loads(json.dumps(AI))
    cfg["risk"]["lot"] = 0.5
    s = normalize(cfg, ["XAUUSD", "BTCUSD"])
    margin = lambda side, vol, px: vol * 100 * px / 100  # noqa: E731  (1:100)
    ask = Script()
    res = run(s, bars, ask, max_calls=120, capital=2000.0, margin=margin, max_lot=100.0, daily_loss_limit=1e12)
    status = next(d["dagens_status"] for _, d in ask.calls if "dagens_status" in d)
    assert status["startkapital"] == 2000.0 and "fri_marginal" in status
    assert res["capital"] == 2000.0 and res["train"]["start_balance"] == 2000.0
    assert res["train"]["end_balance"] == round(2000.0 + res["train"]["net"], 2)
    closed = [t for t in res["trades"] if t["balance"] is not None]
    assert closed
    # too little cash for even the margin of one trade: nothing is opened, the test says why
    poor = run(s, bars, Script(), max_calls=40, capital=100.0, margin=margin, max_lot=100.0, daily_loss_limit=1e12)
    assert not poor["trades"] and (poor["skipped"]["margin"] > 0 or poor["busted"])


def test_live_agent_remembers_its_plan_and_trades_within_its_budget(env):  # noqa: F811
    from tests.test_agents import FakeAI, arm, cross_up, make_agent
    c, broker, clock = env
    strat_ = {**EMA, "template": "ai", "params": {}, "ai_strategy": {"provider": "claude", "screen": False,
              "instructions": "Köp när priset tar fart uppåt efter en nedgång, med SL under senaste botten."}}
    aid = make_agent(c, strat_)
    assert c.patch(f"/agents/{aid}", json={"config": {"limits": {"capital": 10}}}, headers=H).json()["config"]["limits"]["capital"] == 10
    closes = cross_up(450)
    ai = FakeAI(json.dumps({"action": "hold", "reason": "-", "analysis": "."}))
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, closes[:-1])
    runner.tick()
    clock.t += TF
    arm(broker, clock, closes)
    px = broker.tick("XAUUSD")["ask"]
    buy = {"action": "buy", "sl": round(px - 6, 2), "tp": round(px + 12, 2), "reason": "Vändning upp", "analysis": ".",
           "plan": {"ogiltig_om": "stängning under botten", "mål": "förra toppen", "hantering": "SL till entry vid 1R"}}
    ai.answer = json.dumps(buy)
    runner.tick()
    assert broker.positions() == [] and ai.prompts[-1]["dagens_status"]["budget"] == 10
    assert any("Budgeten räcker inte" in e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json())
    c.patch(f"/agents/{aid}", json={"config": {"limits": {"capital": 100000}}}, headers=H)
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]])
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps(dict(buy, sl=round(px - 6, 2), tp=round(px + 12, 2)))
    runner.tick()
    assert len(broker.positions()) == 1
    ai.answer = json.dumps({"action": "hold", "reason": "planen gäller", "analysis": "."})
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]] * 2)
    runner.tick()
    last = ai.prompts[-1]
    assert last["min_plan"]["mål"] == "förra toppen"
    assert [r["beslut"] for r in last["mina_senaste_beslut"]][-1] == "buy"


def test_entries_with_a_stop_inside_the_noise_are_skipped():
    class Tight(Script):
        def __call__(self, prompt, system):
            d = json.loads(prompt)
            if "pris_nu" in d and not d.get("min_position") and system not in (REVIEW_SYSTEM, CONSOLIDATE_SYSTEM):
                self.calls.append((system, d))
                px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
                return json.dumps({"action": "buy", "sl": px - 0.3 * a, "tp": px + 3 * a, "reason": "snävt", "analysis": "."})
            return super().__call__(prompt, system)
    bars = wave_bars()
    ask = Tight()
    res = run(strat(), bars, ask, max_calls=60, learn=False)  # default floor: 1 ATR
    assert not res["trades"] and res["skipped"]["sl"] > 0
    assert "minsta_sl_avstånd" in ask.calls[0][1]["regler"]
    cfg = json.loads(json.dumps(AI))
    cfg["risk"]["min_sl_atr"] = 0
    off = run(normalize(cfg, ["XAUUSD", "BTCUSD"]), bars, Tight(), max_calls=60, learn=False)
    assert off["trades"] and off["skipped"]["sl"] == 0
    with pytest.raises(Exception):
        cfg["risk"]["min_sl_atr"] = 11
        normalize(cfg, ["XAUUSD", "BTCUSD"])


def test_missed_setup_lessons_are_capped_in_the_prompt():
    from app.aitrader import format_lessons
    rows = [{"lesson": f"missat {k}", "tags": ["missat-läge"], "verdict": "missat läge", "result_r": None} for k in range(10)]
    rows += [{"lesson": f"affär {k}", "tags": ["sen-entry"], "verdict": "otur", "result_r": -1.0} for k in range(5)]
    out = format_lessons(rows, 12)
    assert sum("missat" in x for x in out) == 3 and sum("affär" in x for x in out) == 5


def test_missed_moves_against_the_trend_are_not_reviewed():
    from app.aitrader import MISSED_SYSTEM
    bars = wave_bars()
    for i, b in enumerate(bars):  # mirror the series: a downtrend with the same waves
        bars[i] = dict(b, open=7000 - b["open"], close=7000 - b["close"], high=7000 - b["low"], low=7000 - b["high"])
    for k in range(320, 600, 60):  # sudden clean rallies against it
        for j in range(1, 8):
            b = bars[k + j]
            bump = j * 6.0
            bars[k + j] = dict(b, open=b["open"] + bump - 6, high=b["high"] + bump, low=b["low"] + bump - 6, close=b["close"] + bump)

    class Holder(Script):
        def __call__(self, prompt, system):
            self.calls.append((system, json.loads(prompt)))
            if system == MISSED_SYSTEM:
                return json.dumps({"verdict": "missat läge", "tags": ["för-sträng"], "lesson": "."})
            return json.dumps({"action": "hold", "reason": "väntar", "analysis": "."})
    ask = Holder()
    res = run(strat(), bars, ask, max_calls=None)
    ups = [d for s_, d in ask.calls if s_ == MISSED_SYSTEM and d["rörelsen_efteråt"] == "uppåt"]
    assert not ups and res["missed"]["against_trend"] > 0


def test_live_agent_skips_a_stop_inside_the_noise(env):  # noqa: F811
    from tests.test_agents import FakeAI, arm, cross_up, make_agent
    c, broker, clock = env
    strat_ = {**EMA, "template": "ai", "params": {}, "ai_strategy": {"provider": "claude", "screen": False,
              "instructions": "Köp när priset tar fart uppåt."}}
    aid = make_agent(c, strat_)
    closes = cross_up(450)
    ai = FakeAI(json.dumps({"action": "hold", "reason": "-", "analysis": "."}))
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, closes[:-1])
    runner.tick()
    clock.t += TF
    arm(broker, clock, closes)
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps({"action": "buy", "sl": round(px - 0.05, 2), "tp": round(px + 30, 2), "reason": "-", "analysis": "."})
    runner.tick()
    a = ai.prompts[-1]["indikatorer"]["atr14"]
    assert "minsta_sl_avstånd" in ai.prompts[-1]["regler"] and 0.05 < a
    assert broker.positions() == []
    assert any("ATR bort" in e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json())
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]])
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps({"action": "buy", "sl": round(px - 2 * a, 2), "tp": round(px + 4 * a, 2), "reason": "-", "analysis": "."})
    runner.tick()
    assert len(broker.positions()) == 1


def test_the_ai_is_told_to_let_winners_reach_min_rr_and_the_reviewer_knows_about_the_spread():
    bars = wave_bars()
    cfg = json.loads(json.dumps(AI))
    cfg["risk"]["min_rr"] = 1.2  # the fake AI's trades are 1 R: skipped, so reviews come from a run without the floor
    ask = Script()
    run(normalize(cfg, ["XAUUSD", "BTCUSD"]), bars, ask, max_calls=120)
    rule = next(d["regler"]["minsta_vinst_risk"] for s_, d in ask.calls if "regler" in d)
    assert "Stäng inte en vinnande affär före 1.2 R" in rule
    ask = Script()
    run(strat(), bars, ask, max_calls=120)
    reviews = [d for s_, d in ask.calls if s_ == REVIEW_SYSTEM]
    assert reviews and "ask = bid + spread" in reviews[0]["priser"]


class OneAtATimeService(FakeService):
    """Like the real AIService: a key that is already answering refuses a second call."""
    def __init__(self):
        super().__init__()
        self.busy, self.lock, self.keys = set(), threading.Lock(), set()

    def ask(self, provider, prompt, system, model=None, key="", effort=None):
        with self.lock:
            if key in self.busy:
                raise RuntimeError("Samtalet svarar redan – vänta tills det är klart.")
            self.busy.add(key)
            self.keys.add(key)
        try:
            time.sleep(0.001)
            return self.script(prompt, system)
        finally:
            with self.lock:
                self.busy.discard(key)


def test_parallel_test_chunks_dont_share_one_ai_conversation(env):  # noqa: F811
    c, broker, clock = env
    broker.script = None
    sid = c.post("/strategies", json={**AI, "ai_strategy": {**AI["ai_strategy"], "trigger": "events"}},
                 headers=H).json()["id"]
    main.S.ai = svc = OneAtATimeService()
    since = (date.today() - timedelta(days=20)).isoformat()
    rid = c.post("/ai-tests", json={"strategy_id": sid, "date_from": since}, headers=H).json()["id"]
    for _ in range(1200):
        run_ = c.get(f"/ai-tests/{rid}", headers=H).json()
        if run_["status"] != "running":
            break
        time.sleep(0.05)
    assert run_["status"] == "done", run_
    assert run_["result"]["parallel"] > 1
    assert run_["result"]["decisions"]["failed"] == 0
    assert len({k for k in svc.keys if not k.endswith("screen")}) > 1


class Dipper(Script):
    """Buys a dip with a limit order half an ATR under the price, TP close above the entry (reachable inside one bar)."""

    def __call__(self, prompt, system):
        d = json.loads(prompt)
        if system == AI_DECIDE_SYSTEM and "pris_nu" in d:
            self.calls.append((system, d))
            if d.get("min_position") or d.get("min_väntande_entry"):
                return json.dumps({"action": "hold", "reason": "väntar", "analysis": "."})
            px, a = d["pris_nu"]["ask"], d["indikatorer"]["atr14"] or 1
            e = px - 0.5 * a
            return json.dumps({"action": "buy", "entry": e, "sl": e - 1.2 * a, "tp": e + 0.3 * a, "giltig_staplar": 2,
                               "reason": "köp rekylen", "analysis": "."})
        return super().__call__(prompt, system)


def test_a_limit_fill_never_takes_profit_in_the_bar_it_filled():
    res = run(strat(), wave_bars(), Dipper(), max_calls=200, learn=False)
    limits = [t for t in res["trades"] if t["entry_type"] == "limit"]
    assert limits and res["decisions"]["filled"] > 0
    assert not [t for t in limits if t["exit_reason"] == "TP" and t["exit_time"] == t["time"]]


def test_no_limit_strategy_refuses_limit_entries_and_tells_the_ai():
    s = strat()
    s["risk"]["no_limit"] = True
    ask = Dipper()
    res = run(s, wave_bars(), ask, max_calls=200, learn=False)
    assert not [t for t in res["trades"] if t["entry_type"] == "limit"]
    assert res["skipped"]["limit"] > 0 and res["decisions"]["filled"] == 0
    assert all("ingångar" in d["regler"] for _, d in ask.calls)
    # without the setting the same decisions become limit orders (and nothing about entries is said)
    ask2 = Dipper()
    res2 = run(strat(), wave_bars(), ask2, max_calls=200, learn=False)
    assert res2["decisions"]["filled"] > 0
    assert not any("ingångar" in d["regler"] for _, d in ask2.calls)


def test_no_limit_is_normalised_as_a_bool():
    s = strat()
    assert s["risk"]["no_limit"] is False
    cfg = json.loads(json.dumps(AI))
    cfg["risk"] = {**(cfg.get("risk") or {}), "no_limit": 1}
    assert normalize(cfg, ["XAUUSD", "BTCUSD"])["risk"]["no_limit"] is True


def test_live_agent_refuses_a_limit_entry_when_the_strategy_forbids_them(env):  # noqa: F811
    from tests.test_agents import FakeAI, arm, cross_up, make_agent
    c, broker, clock = env
    strat_ = {**EMA, "template": "ai", "params": {}, "risk": {**EMA.get("risk", {}), "no_limit": True},
              "ai_strategy": {"provider": "claude", "screen": False, "instructions": "Köp när priset tar fart uppåt."}}
    aid = make_agent(c, strat_)
    closes = cross_up(450)
    ai = FakeAI(json.dumps({"action": "hold", "reason": "-", "analysis": "."}))
    runner = AgentRunner(main.S.gate, main.S.store, ai, "Europe/Stockholm", now=clock)
    arm(broker, clock, closes[:-1])
    runner.tick()
    clock.t += TF
    arm(broker, clock, closes)
    px = broker.tick("XAUUSD")["ask"]
    a = 3.0
    ai.answer = json.dumps({"action": "buy", "entry": round(px - a, 2), "sl": round(px - 4 * a, 2), "tp": round(px + 3 * a, 2),
                            "reason": "-", "analysis": "."})
    runner.tick()
    assert "ingångar" in ai.prompts[-1]["regler"]
    assert broker.orders() == [] and broker.positions() == []
    assert any("Limitentry" in e["message"] for e in c.get(f"/agents/events?agent_id={aid}", headers=H).json())
    clock.t += TF
    arm(broker, clock, closes + [closes[-1]])
    px = broker.tick("XAUUSD")["ask"]
    ai.answer = json.dumps({"action": "buy", "entry": round(px + a, 2), "sl": round(px - 3 * a, 2), "tp": round(px + 9 * a, 2),
                            "reason": "-", "analysis": "."})
    runner.tick()
    assert [o["kind"] for o in broker.orders()] == ["stop"]  # a stop entry is still fine
