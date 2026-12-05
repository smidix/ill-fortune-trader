"""Nattforskning: scoring, the search loop (locked final period never seen while searching) and the AI-test supervisor."""
import json
import threading

from app import main
from app.research import FINAL_TOP, AITrack, Research, economics, key_of, metrics, mutate, remembers, score, verdict
from app.strategy import normalize
from tests.test_agents import H, env  # noqa: F401

SYMS = ["XAUUSD", "BTCUSD"]
DAY = 86400
T0 = 1_767_225_600


def fake_result(rs, start=T0, gap=DAY, oos_share=0.3):
    """A strategy.backtest-shaped result whose trades have the given R results (risk 30 USD each)."""
    trades = [{"time": start + i * gap, "exit_time": start + i * gap + 3600, "pnl": r * 30, "risk": 30.0}
              for i, r in enumerate(rs)]
    end = start + len(rs) * gap
    split = int(start + (end - start) * (1 - oos_share))

    def st(ts):
        n = len(ts)
        wins = [t for t in ts if t["pnl"] > 0]
        gl = -sum(t["pnl"] for t in ts if t["pnl"] <= 0)
        return {"count": n, "win_rate": len(wins) / n if n else 0, "expectancy_r": (sum(t["pnl"] / 30 for t in ts) / n) if n else None,
                "profit_factor": (sum(t["pnl"] for t in wins) / gl) if gl else None, "max_drawdown": 0, "net": sum(t["pnl"] for t in ts)}
    return {"from": start, "to": end, "trades": trades[::-1], "stats": st(trades), "warnings": [],
            "split": {"at": split, "in_sample": st([t for t in trades if t["time"] < split]),
                      "out_of_sample": st([t for t in trades if t["time"] >= split])}}


def test_metrics_and_score_reward_a_steady_edge_and_punish_a_lucky_one():
    steady = metrics(fake_result([1.5, -1, -1, 1.5, 1.5, -1] * 20))  # +0.25 R both halves, 120 trades
    assert steady["count"] == 120 and abs(steady["exp_oos"] - 0.25) < 0.05
    assert steady["losing_streak"] == 2 and steady["dd_r"] >= 1
    assert score(steady, 60) > 0.1
    # great first part, losing out-of-sample: overfit -> negative
    fit = metrics(fake_result([2] * 70 + [-1] * 30))
    assert score(fit, 60) < 0
    # same edge on only 12 trades: scaled down hard (or not positive at all - it could be luck)
    few = metrics(fake_result([1.5, -1, -1, 1.5, 1.5, -1] * 2))
    assert score(few, 60) < score(steady, 60) / 2
    # a lottery: 18 R targets hit one time in five - a huge average carried by a few trades in the test part
    lottery = metrics(fake_result(([18] + [-1] * 4) * 13))
    assert lottery["avg_win_r"] == 18 and lottery["wins_oos"] <= 4 and lottery["exp_oos"] > 1.5
    assert 0 < score(lottery, 60) < lottery["exp_oos"] * 0.35
    # dies with a wider spread
    assert score(dict(steady, stress_exp=-0.05), 60) < score(steady, 60) * 0.5


def test_verdict_and_monthly_goal_economics():
    assert verdict({"count": 10, "exp_r": 1}) == "för lite data"
    assert verdict({"count": 40, "exp_r": 0.2, "pf": 1.4}) == "lovande"
    assert verdict({"count": 40, "exp_r": 0.03, "pf": 1.05}) == "osäker"
    assert verdict({"count": 40, "exp_r": -0.1, "pf": 0.8}) == "håller inte"
    e = economics({"r_month": 10, "dd_r": 8}, 1000)  # 1000 USD/month at 10 R -> 100 USD per trade
    assert e == {"risk_usd": 100.0, "drawdown_usd": 800, "r_month": 10}
    assert economics({"r_month": -1, "dd_r": 3}, 1000) is None


def test_mutate_stays_within_the_templates_bounds():
    import random
    base = normalize({"name": "B", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1",
                      "params": {"lookback": 20, "trend": 0}, "risk": {"sizing": "risk", "risk_usd": 30}}, SYMS)
    rng = random.Random(3)
    changed = 0
    for _ in range(200):
        m = normalize(mutate(base, rng), SYMS)  # always valid
        assert 5 <= m["params"]["lookback"] <= 200
        changed += m != base
    assert changed > 150
    # with the search space: sometimes the same idea on another symbol/timeframe or another SL/TP mode
    space = {"symbols": SYMS, "timeframes": ["M15", "H1", "H4"]}
    seen = {"symbol": 0, "timeframe": 0, "sl_mode": 0}
    for _ in range(300):
        m = normalize(mutate(base, rng, space), SYMS)
        seen["symbol"] += m["symbol"] != base["symbol"]
        seen["timeframe"] += m["timeframe"] != base["timeframe"]
        seen["sl_mode"] += m["risk"]["sl_mode"] != base["risk"]["sl_mode"]
        assert m["timeframe"] in space["timeframes"]
    assert all(v > 5 for v in seen.values()), seen


class FakeAI:
    """Proposes breakouts on H1 (good) and EMA crosses on M15 (bad), plus one invalid strategy."""

    def __init__(self):
        self.prompts = []

    def __call__(self, prompt, system):
        self.prompts.append((prompt, system))
        if "sammanfattar" in system:
            return json.dumps({"rubrik": "1 lovande", "sammanfattning": "Utbrott på H1 höll.", "nästa_steg": ["Blindtesta"]})
        n = len(self.prompts)
        return json.dumps({"tankar": f"runda {n}", "lärdomar": ["Utbrott fungerar bättre på H1"], "strategier": [
            {"idé": "utbrott", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1", "params": {"lookback": 10 + n, "trend": 0},
             "risk": {"sl_atr": 2, "tp_atr": 4}},
            {"idé": "ema", "template": "ema_cross", "symbol": "XAUUSD", "timeframe": "M15", "params": {"fast": 5 + n, "slow": 40}},
            {"idé": "trasig", "template": "custom", "symbol": "XAUUSD", "timeframe": "H1", "rules": {"long": "close >>> 3"}},
        ]})


def make(cfg_over=None, max_items=40, **kw):
    calls = []
    configs = {}

    def bt(s, part, mult):
        calls.append((s["template"], part, mult))
        good = s["template"] == "breakout"
        # every config trades a little differently (else a tweak gives the same trades and isn't a new strategy)
        k = configs.setdefault(json.dumps(s, sort_keys=True), len(configs))
        return fake_result(([1.5, -1, -1, 1.5, 1.5, -1] if good else [-1, 0.5, -1]) * 25 + [0.1] * k)
    items, updates, progress = {}, {}, []

    def add(it):
        items[len(items) + 1] = it
        return len(items)
    cfg = {"hours": 8, "symbols": ["XAUUSD"], "timeframes": ["M15", "H1"],
           "templates": ["ema_cross", "breakout", "custom", "rsi_reversion", "asia_sweep"], "min_trades": 60,
           "risk_usd": 30, "goal_usd": 1000, "focus": "guld", "rule_track": True, **(cfg_over or {})}
    ai = FakeAI()
    clock = iter(range(0, 10 ** 9, 40))  # 40 s per look at the clock: AI rounds come every few tweaks
    r = Research(cfg, backtest=bt, normalize=lambda c: normalize(c, SYMS), ask=ai, add_item=add,
                 update_item=lambda i, f: updates.setdefault(i, {}).update(f), progress=progress.append,
                 cancel=threading.Event(), max_items=max_items, seed=1, now=lambda: next(clock), **kw)
    return r, calls, items, updates, progress, ai


def test_search_never_touches_the_locked_period_until_the_end():
    r, calls, items, updates, progress, ai = make()
    rep = r.run()
    search_calls = [c for c in calls if c[1] == "search"]
    final_calls = [c for c in calls if c[1] == "final"]
    assert len(items) >= 40 and len(search_calls) >= 30
    assert 1 <= len(final_calls) <= FINAL_TOP
    # every final run happened after all searching
    assert calls.index(final_calls[0]) > max(i for i, c in enumerate(calls) if c[1] == "search")
    # good ones were stress-tested with a wider spread
    assert any(c == ("breakout", "search", 1.5) for c in calls)
    # the invalid rule was recorded as an error, not crashed on
    assert any(it.get("error") and "custom" == it["config"].get("template") for it in items.values())
    # local tweaks of the best happened between AI rounds
    assert any(it["source"] == "mutation" for it in items.values())
    best = items[rep["finals"][0]]
    assert best["config"]["template"] == "breakout" and updates[rep["finals"][0]]["verdict"] == "lovande"
    assert updates[rep["finals"][0]]["economics"]["risk_usd"] > 0
    assert rep["summary"]["rubrik"] == "1 lovande" and rep["promising"] >= 1
    # the AI saw its own lessons and the history in later rounds
    later = json.loads(ai.prompts[2][0])
    assert later["dina_lärdomar"] == ["Utbrott fungerar bättre på H1"] and later["bästa_hittills"]
    assert progress[-1]["tried"] == len(items)


def test_stopping_skips_the_final_test():
    r, calls, items, updates, progress, ai = make(max_items=None)
    r.cancel.set()
    rep = r.run()
    assert rep["cancelled"] and not [c for c in calls if c[1] == "final"] and "summary" not in rep


def test_proposals_outside_the_search_are_refused():
    r, calls, items, *_ = make({"timeframes": ["M15"]}, max_items=6)
    r.run()
    assert all(c[0] != "breakout" for c in calls)  # H1 wasn't chosen: never backtested
    assert any("Tidsramen" in (it.get("error") or "") for it in items.values())


# ---- AI strategies: supervised blind tests -------------------------------------------------------------
class Lab:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.runs, self.cancelled, self.variants, self.started = {}, [], [], []
        self.t = 0.0

    def start(self, sid):
        rid = len(self.runs) + 1
        self.runs[rid] = {"id": rid, "status": "running", "progress": {"done": 10, "total": 100, "trades": {"train": 4}}}
        self.started.append(sid)
        return rid

    def ask(self, prompt, system):
        return json.dumps(self.decisions.pop(0))

    def track(self, cfg_over=None):
        cfg = {"ai_strategy_ids": [5], "check_hours": 3, "max_variants": 1, **(cfg_over or {})}
        return AITrack(cfg, start_test=self.start, test=self.runs.get, cancel_test=self.cancelled.append,
                       make_variant=lambda sid, d: self.variants.append((sid, d)) or 50 + len(self.variants),
                       strategy=lambda sid: {"name": f"S{sid}", "ai_strategy": {"instructions": "x"}}, ask=self.ask,
                       note=lambda t: None, decide=lambda d: None, now=lambda: self.t)


def test_ai_track_checks_every_few_hours_and_adjusts_once():
    lab = Lab([{"beslut": "fortsätt", "motivering": "för tidigt"},
               {"beslut": "justera", "motivering": "går in mot trenden", "ny_instruktion": "Handla bara med H1-trenden, vänta på stängning.",
                "ändringar": {"risk.min_rr": 2, "konto.x": 1, "filters.max_positions": True}},
               {"beslut": "justera", "motivering": "fortfarande dåligt"}])
    tr = lab.track()
    tr.tick(True)
    assert lab.started == [5] and tr.slots[0]["state"] == "running"
    lab.t = 3600
    tr.tick(True)  # not time yet
    assert not lab.decisions[0].get("checked") and len(lab.decisions) == 3
    lab.t = 3 * 3600 + 1
    tr.tick(True)  # continue
    lab.t = 6 * 3600 + 2
    tr.tick(True)  # adjust: cancel #1, variant of 5 with only valid numeric changes, start it
    assert lab.cancelled == [1]
    sid, d = lab.variants[0]
    assert sid == 5 and d["ändringar"] == {"risk.min_rr": 2} and d["ny_instruktion"].startswith("Handla")
    assert lab.started == [5, 51] and tr.slots[0]["sid"] == 51
    lab.t = 9 * 3600 + 3
    tr.tick(True)  # adjust again, but only one variant allowed -> stopped
    assert lab.cancelled == [1, 2] and len(lab.variants) == 1 and tr.slots[0]["state"] == "stopped"


def test_the_ai_writes_its_own_ai_strategy_once_the_search_has_findings_and_tests_it():
    lab = Lab([{"namn": "Trendrekyl", "symbol": "XAUUSD", "timeframe": "H1", "instruktioner": "Köp rekyler i upptrend..."}])
    made = []
    ready = {"v": False}
    tr = lab.track({"ai_strategy_ids": [], "ai_auto": True})
    tr.create = lambda d: made.append(d) or 77
    tr.context = lambda: {"ready": ready["v"], "lärdomar": ["Utbrott på H1 håller"]}
    tr.auto_pending = True
    tr.tick(True)
    assert not made and not lab.started  # waits until the rule search has taught it something
    ready["v"] = True
    tr.tick(True)
    assert made[0]["namn"] == "Trendrekyl" and lab.started == [77] and not tr.auto_pending
    tr.tick(True)
    assert len(made) == 1  # only one


def test_ai_track_judges_a_finished_test_and_a_failed_ai_keeps_it_running():
    lab = Lab([{"beslut": "fortsätt", "motivering": "håller"}])
    tr = lab.track()
    tr.tick(True)
    lab.runs[1]["status"] = "done"
    tr.tick(True)  # finished: judged at once, "continue" = keep it, done
    assert tr.slots[0]["state"] == "done" and not lab.cancelled

    lab2 = Lab([])
    lab2.ask = lambda p, s: (_ for _ in ()).throw(RuntimeError("AI nere"))
    tr2 = lab2.track()
    tr2.tick(True)
    lab2.t = 4 * 3600
    tr2.tick(True)
    assert tr2.slots[0]["state"] == "running" and tr2.slots[0]["decisions"][0]["beslut"] == "fortsätt"


# ---- endpoints ------------------------------------------------------------------------------------------
def test_research_endpoints_validate_and_save_a_candidate(env):  # noqa: F811
    c, broker, clock = env
    assert c.post("/research", json={"hours": 1, "date_from": "2026-01-01", "date_to": "2026-02-01"},
                  headers=H).status_code == 400  # shorter than holdout + 30 days
    assert c.post("/research", json={"rule_track": False, "ai_auto": False}, headers=H).status_code == 400  # nothing to do
    rid = main.S.store.research_create({"hours": 1})
    cfg = normalize({"name": "Utbrott H1", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1",
                     "risk": {"sizing": "risk", "risk_usd": 30}}, SYMS)
    iid = main.S.store.research_item_add(rid, {"config": cfg, "source": "ai", "score": 0.3, "metrics": {"count": 80}})
    main.S.store.research_item_add(rid, {"config": cfg, "source": "ai", "score": -10, "error": "x"})
    got = c.get(f"/research/{rid}", headers=H).json()
    assert [x["score"] for x in got["items"]] == [0.3, -10]
    st = c.post(f"/research/items/{iid}/save", headers=H).json()
    assert st["name"] == "Utbrott H1" and st["config"]["template"] == "breakout"
    assert c.post(f"/research/items/{iid}/save", headers=H).json()["name"] == "Utbrott H1 (2)"
    assert c.get("/lab", headers=H).json()[str(st["id"])]["status"] == "idea"
    assert main.S.store.research_item(iid)["saved_as"] is not None
    assert c.get("/research", headers=H).json()[0]["id"] == rid


def test_a_failing_ai_backs_off_while_tweaks_go_on():
    r, calls, items, *_ = make(max_items=30)
    seeded = r.evaluate({"name": "B", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1",
                         "params": {"lookback": 20}, "risk": {"sizing": "risk", "risk_usd": 30}}, "ai")
    assert seeded["score"] > 0
    r.ask = lambda p, s: (_ for _ in ()).throw(RuntimeError("rate limit"))
    rep = r.run()
    assert rep["tried"] >= 30 and r.ai_errors <= 4 and r.ai_rounds == 0  # backed off, kept tweaking


def test_a_night_runs_end_to_end_on_the_mock_broker_and_stops(env, monkeypatch):  # noqa: F811
    import math
    import time as _t
    c, broker, clock = env
    end = int(_t.time()) // 3600 * 3600 - 3600
    n = 24 * 200
    bars = []
    for i in range(n):
        ts = end - (n - i) * 3600
        p = 3000 + 400 * math.sin(i / 30) + 150 * math.sin(i / 7)
        bars.append({"time": ts, "open": p, "high": p + 4, "low": p - 4, "close": p + 1, "spread": 0.3})
    monkeypatch.setattr(broker, "candles_range", lambda sym, tf, a, b: [x for x in bars if a <= x["time"] <= b], raising=False)
    monkeypatch.setattr(main.S.ai, "ask", lambda prov, prompt, system, **kw: FakeAI()(prompt, system))
    got = c.post("/research", json={"hours": 1, "symbols": ["XAUUSD"], "timeframes": ["H1"],
                                     "templates": ["breakout", "ema_cross", "custom"], "ai_auto": False}, headers=H)
    assert got.status_code == 200, got.text
    rid = got.json()["id"]
    assert c.post("/research", json={"hours": 1}, headers=H).status_code == 409  # one at a time
    for _ in range(200):
        p = (c.get(f"/research/{rid}", headers=H).json().get("progress") or {})
        if p.get("ok", 0) >= 5:
            break
        _t.sleep(0.05)
    assert p.get("ok", 0) >= 5, p
    c.post(f"/research/{rid}/stop", headers=H)
    for _ in range(200):
        r = c.get(f"/research/{rid}", headers=H).json()
        if r["status"] != "running":
            break
        _t.sleep(0.05)
    assert r["status"] == "cancelled" and r["report"]["cancelled"]
    assert any(x["metrics"] and x["config"]["template"] == "breakout" for x in r["items"])


def test_tweaks_that_give_the_same_trades_are_not_new_strategies_and_tweaks_spread_over_families():
    import random
    from app.research import FAMILIES
    r, calls, items, *_ = make(max_items=None)
    r.max_items = 10 ** 6

    def bt(s, part, mult):  # every config of a family gives identical trades; families differ
        good = {"breakout": 0.3, "ema_cross": 0.2, "rsi_reversion": 0.1}.get(s["template"], -0.1)
        return fake_result(([1.5, -1, -1, 1.5, 1.5, -1] if good > 0 else [-1, 0.5, -1]) * (20 + int(good * 30)))
    r.backtest = bt
    for tpl, tf, p in (("breakout", "H1", {"lookback": 20}), ("ema_cross", "M15", {"fast": 9, "slow": 21}),
                       ("rsi_reversion", "H1", {"period": 14})):
        assert r.evaluate({"name": tpl, "template": tpl, "symbol": "XAUUSD", "timeframe": tf, "params": p,
                           "risk": {"sizing": "risk", "risk_usd": 30}}, "ai")
    assert r.evaluate({"name": "b2", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1",
                       "params": {"lookback": 21}, "risk": {"sizing": "risk", "risk_usd": 30}}, "ai") is None
    assert r.same == 1 and len(items) == 3
    r.rng = random.Random(5)
    parents = []
    orig = r.evaluate
    r.evaluate = lambda cfg, src, idea="", parent=None: parents.append(parent)
    for _ in range(20):
        r.mutate_round()
    r.evaluate = orig
    fams = {p: parents.count(p) for p in set(parents)}
    assert len(fams) == 3 and min(fams.values()) >= 10  # every family gets tweaked, not only the best
    assert len(r.families()) <= FAMILIES


def test_until_seven_is_counted_on_the_server_when_the_search_starts(env, monkeypatch):  # noqa: F811
    c, broker, clock = env
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    cfg = main._research_cfg(main.ResearchIn(until_hour=7, rule_track=True))
    assert 0.25 < cfg["hours"] <= 24.25
    end = datetime.now(ZoneInfo("Europe/Stockholm")) + timedelta(hours=cfg["hours"])
    assert (end.hour, end.minute) in ((7, 0), (6, 59))  # 07:00 Swedish time, whatever the server's clock says


# ---- memory between nights ------------------------------------------------------------------------------
def test_a_new_night_skips_what_earlier_nights_tested_and_starts_from_their_best():
    keys1 = []
    r1, _, items1, *_ = make(max_items=40, remember=keys1.append)
    r1.run()
    ok1 = sorted([x for x in items1.values() if not x.get("error")], key=lambda x: -x["score"])
    assert len(set(keys1)) == len(keys1) and len(keys1) >= len(ok1)  # every tested config remembered once
    best = ok1[0]["config"]
    keys2 = []
    r2, calls2, items2, _, progress2, ai2 = make(
        max_items=40, remember=keys2.append,
        known={"keys": set(keys1), "seed": [best], "notes": ["Gammal lärdom"], "runs": [7]})
    r2.run()
    first = items2[1]
    assert first["source"] == "earlier" and key_of(first["config"]) == key_of(best)  # re-run on the new period
    fresh = [x for x in items2.values() if not x.get("error") and x["source"] != "earlier"]
    assert fresh and all(key_of(x["config"]) not in set(keys1) for x in fresh)  # nothing tested before is redone
    assert "Gammal lärdom" in r2.notes and any("Minns" in x["text"] for x in progress2[-1]["log"])
    assert json.loads(ai2.prompts[0][0])["provade_tidigare_nätter"] == len(set(keys1))
    assert progress2[-1]["earlier"] == len(set(keys1)) and progress2[-1]["earlier_runs"] == [7]


def test_memory_only_applies_to_the_same_period_and_never_from_the_locked_one():
    new = {"since": 100 * DAY, "holdout_from": 400 * DAY}
    assert remembers({"since": 99 * DAY, "holdout_from": 399 * DAY}, new)          # last night, one day earlier
    assert not remembers({"since": 300 * DAY, "holdout_from": 600 * DAY}, new)     # searched the new locked period
    assert not remembers({"since": 0, "holdout_from": 200 * DAY}, new)             # mostly another period


def test_the_server_remembers_earlier_nights(env):  # noqa: F811
    c, broker, clock = env
    old_cfg = {"since": 99 * DAY, "holdout_from": 399 * DAY}
    rid = main.S.store.research_create(old_cfg)
    good = normalize({"name": "Utbrott H1", "template": "breakout", "symbol": "XAUUSD", "timeframe": "H1",
                      "risk": {"sizing": "risk", "risk_usd": 30}}, SYMS)
    bad = normalize({"name": "EMA", "template": "ema_cross", "symbol": "XAUUSD", "timeframe": "H1",
                     "risk": {"sizing": "risk", "risk_usd": 30}}, SYMS)
    main.S.store.research_item_add(rid, {"config": good, "source": "ai", "score": 0.4})
    main.S.store.research_item_add(rid, {"config": bad, "source": "ai", "score": -0.2})
    for k in (key_of(good), key_of(bad), "samma-affärer"):
        main.S.store.research_tried_add(rid, k)
    main.S.store.research_update(rid, status="done", progress={"notes": ["H1 bäst"]})
    cfg = {"since": 100 * DAY, "holdout_from": 400 * DAY, "symbols": ["XAUUSD"], "timeframes": ["H1"],
           "templates": ["breakout", "ema_cross"]}
    mem = main._research_memory(cfg, rid + 1)
    assert mem["keys"] == {key_of(good), key_of(bad), "samma-affärer"} and mem["runs"] == [rid]
    assert [key_of(x) for x in mem["seed"]] == [key_of(good)] and mem["notes"] == ["H1 bäst"]
    assert main._research_memory(dict(cfg, fresh=True), rid + 1) == {}
    assert main._research_memory(dict(cfg, symbols=["BTCUSD"]), rid + 1)["seed"] == []  # not in this search
