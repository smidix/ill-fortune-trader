"""Nattforskning: an unattended search for rule strategies (and supervision of AI-strategy blind tests).

Rule track - a loop until the deadline:
  * the AI (one-shot, no tools) reads what has been tried and proposes new strategies (templates, parameters,
    custom rules, risk and filters), each is backtested on the SEARCH period and scored; between AI rounds the best
    ones are mutated locally (cheap, many per minute);
  * the score is out-of-sample based (the backtest's last 30 % of the search period), needs enough trades and is cut
    when a 1.5x spread kills it;
  * the last `holdout_days` of the data are LOCKED: the loop never sees them. At the end only the few best candidates
    are run there once - the result the owner should trust. Hundreds of tries on the same data always find something
    that looks good by chance; the locked period is what shows whether it holds.
AI track - blind tests of AI strategies, which take many hours each: the loop starts them, and every `check_hours`
(and when one finishes) asks the AI whether to continue, stop, or adjust (a variant is saved and tested instead).

Nothing here trades or creates agents. Everything is injected (backtest, ask, the blind-test hooks), so the engine is
tested without MT5 or an AI CLI.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from .aitrader import parse_json
from .expr import HELP as EXPR_HELP
from .strategy import TEMPLATES, StrategyError

log = logging.getLogger("research")

RULE_TEMPLATES = ("ema_cross", "rsi_reversion", "breakout", "asia_sweep", "custom")
STRESS_SPREAD = 1.5
LOG_KEEP = 80
NOTES_KEEP = 25
MAX_PROPOSALS = 6        # strategies per AI round
MUTATIONS_PER_ROUND = 8  # local tweaks of the best ones between AI rounds
FINAL_TOP = 5            # candidates run on the locked period at the end
FAMILIES = 8             # tweaks are spread over the best of this many template/symbol/timeframe families
MONTH_S = 30.44 * 86400
AI_EVERY_S = 120         # at most one AI round per 2 minutes (the subscription's limits); tweaks fill the time between

SEED_MAX = 30             # best earlier strategies (one per family) re-run on a new night's period as its starting point
LOTTERY_R = 8.0           # winners averaging more than this many R: a few lucky trades carry it - scored down
SE_K = 0.5                # score subtracts this many standard errors from each half's expectancy
MIN_WINS_OOS = 5          # fewer winners than this in the out-of-sample part: scored down
MEMORY_OVERLAP = 0.8      # an earlier night is remembered when its search period covers this much of the new one
RISK_USD = 30.0           # every candidate risks the same per trade, so results compare (in R and money)
DEFAULTS = {
    "hours": 8.0, "symbols": [], "timeframes": ["M5", "M15", "M30", "H1", "H4"], "templates": list(RULE_TEMPLATES),
    "date_from": None, "date_to": None, "holdout_days": 60, "min_trades": 60, "risk_usd": RISK_USD,
    "goal_usd": 1000.0, "focus": "", "provider": None, "model": None, "ai_strategy_ids": [], "ai_auto": True,
    "check_hours": 3.0, "max_variants": 3, "rule_track": True,
}

PROPOSE_SYSTEM = """Du är en kvantitativ forskare som letar efter regelstrategier som håller på riktigt. Du arbetar i en
loop under natten: du får se vad som redan testats och föreslår nya strategier som backtestas automatiskt.

Viktigt om hur resultaten räknas:
- Poängen bygger på out-of-sample (sista 30 % av sökperioden), inte på hela perioden. Strategin måste också vara plus
  i första delen, ha tillräckligt många affärer och tåla 1,5x spread. Poängen är försiktig: förväntat R minus
  osäkerheten. Få affärer, få vinnare i sista delen eller mycket långa mål som sällan nås (snitt över 8 R per vinst)
  ger låg poäng även om snittet ser högt ut.
- Det som testats tidigare nätter (samma period) testas inte igen; de bästa därifrån finns med bland "bästa_hittills".
- Det finns en LÅST slutperiod som varken du eller loopen ser. De bästa kandidaterna körs där en gång på morgonen.
  Överanpassning (många villkor, exakta tal som råkar passa) avslöjas där – föredra enkla, robusta idéer med få
  parametrar och en logisk anledning att fungera (struktur, sessioner, trend, volatilitet).
- Kostnader (spread) är redan med. Korta mål på låga tidsramar äts ofta upp av spreaden.
- Variera: prova olika mallar, tidsramar och symboler, inte bara små justeringar av samma sak (det gör loopen själv
  mellan dina rundor). Lär av det som misslyckats och skriv korta lärdomar.

Svara ENDAST med JSON:
{"tankar": "kort: vad du ser i resultaten och vad du provar nu",
 "lärdomar": ["kort lärdom om vad som fungerar/inte fungerar", ...],
 "strategier": [{"idé": "en mening om varför den kan fungera", "template": "...", "symbol": "...", "timeframe": "...",
                 "params": {...}, "rules": {"long": "...", "short": "...", "exit_long": "", "exit_short": ""},
                 "risk": {"sl_mode": "atr"|"swing", "sl_atr": 1.5, "tp_atr": 3, "tp_r": 0, "swing_bars": 10,
                          "sl_buffer_atr": 0.1, "atr_period": 14},
                 "filters": {"hours_from": 8, "hours_to": 22, "weekdays": [0,1,2,3,4], "cooldown_bars": 0,
                             "close_hour": 0, "close_on_opposite": false}}]}
"rules" bara för template "custom". tp_r > 0 sätter TP i R (multipel av SL-avståndet) i stället för tp_atr."""

FINAL_SYSTEM = """Du sammanfattar en natts automatiska strategisökning för ägaren, på svenska, kort och ärligt.
Det viktigaste är resultatet i den LÅSTA slutperioden (data loopen aldrig såg). Säg rakt ut om inget håller.
Svara ENDAST med JSON: {"rubrik": "max 80 tecken", "sammanfattning": "3-6 meningar", "nästa_steg": ["...", "..."]}"""

AI_CREATE_SYSTEM = """Du skriver en AI-styrd tradingstrategi som en annan AI sedan handlar efter, stapel för stapel (den ser
priser, indikatorer, struktur och högre/lägre tidsramar, och bestämmer köp/sälj/stäng/avvakta med SL och TP). Den
blindtestas: instrument och datum döljs, första halvan lär den sig, andra halvan är det riktiga testet.

Bygg på det som fungerat i regelsökningen (om det finns något) men skriv instruktionerna som en erfaren trader:
konkreta villkor för när den ska gå in och inte, var SL och TP ligger, och hur positionen hanteras. Undvik
limitordrar mot trenden och för korta stopp. Skriv på svenska, 8-25 rader.

Svara ENDAST med JSON:
{"namn": "max 40 tecken", "symbol": "...", "timeframe": "M15"|"M30"|"H1",
 "instruktioner": "...", "min_rr": 1.5, "no_limit": true}"""

AI_CHECK_SYSTEM = """Du övervakar ett blindtest av en AI-strategi (AI:n handlar historik stapel för stapel utan att veta
instrument eller datum; första delen lär den sig, andra delen är det riktiga testet). Bedöm om testet är värt att köra
vidare. Var inte för snabb att döma: under ~20 affärer är resultatet mest slump. Om strategin uppenbart gör samma misstag
om och om igen (t.ex. går in för tidigt, för korta stopp, mot trenden) är det bättre att justera än att låta den bränna tid.

Svara ENDAST med JSON:
{"beslut": "fortsätt" | "stoppa" | "justera",
 "motivering": "1-3 meningar",
 "ny_instruktion": "hela den nya instruktionstexten om du justerar, annars tom",
 "ändringar": {"risk.min_rr": 1.5, "risk.min_sl_atr": 1, "filters.max_positions": 1, ...}}
"justera" stoppar testet, sparar en ny version av strategin med dina ändringar och testar den på samma period."""


# ---- scoring ----------------------------------------------------------------
def _se(rs: List[float]) -> float:
    """Standard error of the mean R: how much the expectancy could be luck."""
    n = len(rs)
    if n < 2:
        return 0.0
    mu = sum(rs) / n
    return math.sqrt(sum((r - mu) ** 2 for r in rs) / (n - 1) / n)


def metrics(res: Dict) -> Dict:
    """The numbers a candidate is judged by, in R (independent of the lot size)."""
    st, sp = res["stats"], res["split"]
    trades = sorted([t for t in res.get("trades") or [] if t.get("risk")], key=lambda t: t["exit_time"])
    eq = peak = dd = 0.0
    streak = worst = 0
    months: Dict[str, float] = {}
    r_in: List[float] = []
    r_oos: List[float] = []
    at = sp.get("at")
    for t in trades:
        r = t["pnl"] / t["risk"]
        if at:
            (r_in if t["time"] < at else r_oos).append(r)
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if r <= 0 else 0
        worst = max(worst, streak)
        m = datetime.fromtimestamp(t["exit_time"], timezone.utc).strftime("%Y-%m")
        months[m] = months.get(m, 0.0) + r
    span_m = max((res["to"] - res["from"]) / MONTH_S, 0.25) if res.get("from") and res.get("to") else 1.0
    ins, oos = sp["in_sample"], sp["out_of_sample"]
    wins = [t["pnl"] / t["risk"] for t in trades if t["pnl"] > 0]
    return {
        "count": st["count"], "win_rate": st["win_rate"], "exp_r": st["expectancy_r"], "pf": st["profit_factor"],
        "exp_in": ins["expectancy_r"], "n_in": ins["count"], "exp_oos": oos["expectancy_r"], "n_oos": oos["count"],
        "se_in": round(_se(r_in), 3) if at else None, "se_oos": round(_se(r_oos), 3) if at else None,
        "wins_oos": sum(r > 0 for r in r_oos) if at else None,
        "avg_win_r": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "r_total": round(eq, 2), "dd_r": round(dd, 2), "losing_streak": worst,
        "trades_month": round(st["count"] / span_m, 1), "r_month": round(eq / span_m, 2),
        "months_up": sum(v > 0 for v in months.values()), "months": len(months),
    }


def score(m: Dict, min_trades: int) -> float:
    """A cautious out-of-sample expectancy: each half's expectancy minus half its standard error (what could be luck - few
    trades, or a few huge winners among many losers), only as good as the weaker half, scaled down for few trades and
    for lottery-like payoffs; negative stays negative."""
    e_in, e_oos = m.get("exp_in"), m.get("exp_oos")
    if e_in is None or e_oos is None or not m["count"]:
        return -9.0
    base = min(e_in - SE_K * (m.get("se_in") or 0), e_oos - SE_K * (m.get("se_oos") or 0))
    if base <= 0:
        return round(base, 4)
    conf = min(1.0, m["count"] / min_trades) * min(1.0, m["n_oos"] / max(1.0, min_trades * 0.3))
    s = base * math.sqrt(conf)
    if m.get("wins_oos") is not None and m["wins_oos"] < MIN_WINS_OOS:
        s *= max(m["wins_oos"], 1) / MIN_WINS_OOS  # a handful of winners in the test part decided it
    if (m.get("avg_win_r") or 0) > LOTTERY_R:
        s *= math.sqrt(LOTTERY_R / m["avg_win_r"])  # far targets hit rarely: a few lucky trades carry it
    if m.get("stress_exp") is not None and m["stress_exp"] <= 0:
        s *= 0.3  # only works with a perfect spread
    if m["months"] >= 3 and m["months_up"] / m["months"] < 0.5:
        s *= 0.6  # one good month carried it
    return round(s, 4)


def remembers(old: Dict, new: Dict) -> bool:
    """May a new night skip what an earlier one tested? Only when the earlier search period covers most of the new
    one (the results still apply) and didn't look into the new locked period (its findings would leak into it)."""
    a, b = max(old.get("since", 0), new["since"]), min(old.get("holdout_from", 0), new["holdout_from"])
    span = new["holdout_from"] - new["since"]
    return span > 0 and (b - a) / span >= MEMORY_OVERLAP and old.get("holdout_from", 0) <= new["holdout_from"] + 7 * 86400


def verdict(final: Dict) -> str:
    """Judgement on the locked period."""
    if final.get("count", 0) < 15:
        return "för lite data"
    e = final.get("exp_r") or 0
    if e >= 0.1 and (final.get("pf") or 0) >= 1.15:
        return "lovande"
    return "osäker" if e > 0 else "håller inte"


def economics(m: Dict, goal_usd: float) -> Optional[Dict]:
    """What the monthly goal (USD) would need: risk per trade, and the worst drawdown at that risk."""
    rm = m.get("r_month") or 0
    if rm <= 0 or goal_usd <= 0:
        return None
    risk_usd = goal_usd / rm
    return {"risk_usd": round(risk_usd, 1), "drawdown_usd": round(m.get("dd_r", 0) * risk_usd), "r_month": rm}


def key_of(cfg: Dict) -> str:
    keep = {k: cfg.get(k) for k in ("template", "symbol", "timeframe", "params", "rules", "risk", "filters")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ---- candidates -------------------------------------------------------------
def candidate(raw: Dict, cfg: Dict) -> Dict:
    """A proposal from the AI as a strategy config: fixed risk sizing (so R and money compare), wide sessions unless set."""
    tpl = raw.get("template")
    if tpl not in cfg["templates"]:
        raise StrategyError(f"Mallen {tpl!r} är inte med i sökningen.")
    if raw.get("symbol") not in cfg["symbols"]:
        raise StrategyError(f"Symbolen {raw.get('symbol')!r} är inte med i sökningen.")
    if raw.get("timeframe") not in cfg["timeframes"]:
        raise StrategyError(f"Tidsramen {raw.get('timeframe')!r} är inte med i sökningen.")
    risk = {k: v for k, v in (raw.get("risk") or {}).items()
            if k in ("sl_mode", "sl_atr", "tp_atr", "tp_r", "swing_bars", "sl_buffer_atr", "atr_period")}
    filters = {k: v for k, v in (raw.get("filters") or {}).items()
               if k in ("hours_from", "hours_to", "weekdays", "cooldown_bars", "close_hour", "close_on_opposite")}
    out = {"name": str(raw.get("namn") or raw.get("idé") or TEMPLATES[tpl]["label"])[:60], "template": tpl,
           "symbol": raw["symbol"], "timeframe": raw["timeframe"], "params": raw.get("params") or {},
           "risk": {"sizing": "risk", "risk_usd": cfg["risk_usd"], "lot": 0.01, **risk},
           "filters": {"hours_from": 0, "hours_to": 24, "weekdays": [0, 1, 2, 3, 4], **filters, "max_positions": 1}}
    if tpl == "custom":
        out["rules"] = raw.get("rules") or {}
    return out


MUTABLE_RISK = {"sl_atr": (0.5, 6, 0.25), "tp_atr": (0.5, 12, 0.5), "tp_r": (1, 6, 0.25), "swing_bars": (3, 60, 1)}
MUTABLE_FILTERS = {"hours_from": (0, 23, 1), "hours_to": (1, 24, 1), "cooldown_bars": (0, 40, 1)}


def mutate(cfg: Dict, rng: random.Random, space: Optional[Dict] = None) -> Dict:
    """A small local change: one or two numbers (parameters, SL/TP, hours, cooldown) within their bounds, and now and
    then a structural one from `space` - the same idea on another symbol or timeframe, swing vs ATR stop, TP in R vs
    ATR, weekends/Fridays off."""
    out = json.loads(json.dumps(cfg))
    if space and rng.random() < 0.3:
        moves = ["sl_mode", "tp_mode", "weekdays"]
        if len(space.get("symbols") or []) > 1:
            moves.append("symbol")
        if len(space.get("timeframes") or []) > 1:
            moves += ["timeframe", "timeframe"]
        mv = rng.choice(moves)
        if mv == "symbol":
            out["symbol"] = rng.choice([x for x in space["symbols"] if x != cfg["symbol"]])
        elif mv == "timeframe":
            out["timeframe"] = rng.choice([x for x in space["timeframes"] if x != cfg["timeframe"]])
        elif mv == "sl_mode":
            out["risk"]["sl_mode"] = "atr" if cfg["risk"].get("sl_mode") == "swing" else "swing"
        elif mv == "tp_mode":
            if cfg["risk"].get("tp_r"):
                out["risk"]["tp_r"], out["risk"]["tp_atr"] = 0, round(cfg["risk"]["tp_r"] * cfg["risk"].get("sl_atr", 1.5) * 4) / 4
            else:
                out["risk"]["tp_r"] = rng.choice((1.5, 2, 2.5, 3))
        else:
            out["filters"]["weekdays"] = rng.choice(([0, 1, 2, 3, 4], [0, 1, 2, 3], [1, 2, 3], [1, 2, 3, 4]))
        return out
    knobs = [("params", p["key"], (p["min"], p["max"], p["step"])) for p in TEMPLATES[cfg["template"]]["params"]]
    knobs += [("risk", k, b) for k, b in MUTABLE_RISK.items()
              if not (k == "swing_bars" and cfg["risk"].get("sl_mode") != "swing")
              and not (k == "tp_r" and not cfg["risk"].get("tp_r")) and not (k == "tp_atr" and cfg["risk"].get("tp_r"))]
    knobs += [("filters", k, b) for k, b in MUTABLE_FILTERS.items()]
    for sec, k, (lo, hi, step) in rng.sample(knobs, min(len(knobs), rng.choice((1, 1, 2)))):
        cur = float(out[sec].get(k, lo) or 0)
        delta = rng.choice((-1, 1)) * step * rng.choice((1, 1, 2, 3)) * (1 if step < 1 else max(1, round(abs(cur) * 0.15 / step)))
        v = min(hi, max(lo, cur + delta))
        out[sec][k] = int(round(v)) if float(step).is_integer() else round(v, 2)
    return out


def _compact(it: Dict) -> Dict:
    c = it["config"]
    m = it.get("metrics") or {}
    d = {"id": it["id"], "template": c["template"], "symbol": c["symbol"], "tf": c["timeframe"], "params": c.get("params"),
         "risk": {k: c["risk"].get(k) for k in ("sl_mode", "sl_atr", "tp_atr", "tp_r") if c["risk"].get(k) not in (None, 0)},
         "timmar": [c["filters"].get("hours_from"), c["filters"].get("hours_to")], "poäng": it.get("score")}
    if c.get("rules"):
        d["rules"] = {k: v for k, v in c["rules"].items() if v}
    if it.get("error"):
        d["fel"] = it["error"][:160]
    else:
        d.update({k: m.get(k) for k in ("count", "win_rate", "exp_in", "exp_oos", "pf", "dd_r", "trades_month", "stress_exp")})
    return d


def propose_prompt(cfg: Dict, best: List[Dict], recent: List[Dict], notes: List[str], tried: int, earlier: int = 0) -> str:
    tpls = {k: {"beskrivning": TEMPLATES[k]["description"],
                "params": {p["key"]: [p["min"], p["max"], p["default"]] for p in TEMPLATES[k]["params"]}}
            for k in cfg["templates"]}
    return json.dumps({
        "uppgift": f"Föreslå upp till {MAX_PROPOSALS} nya strategier att backtesta.",
        "ägarens_fokus": cfg.get("focus") or "Inget särskilt – hitta något som håller.",
        "symboler": cfg["symbols"], "tidsramar": cfg["timeframes"],
        "mallar": tpls, "egen_regel_syntax": EXPR_HELP if "custom" in cfg["templates"] else None,
        "risk": f"Fast risk {cfg['risk_usd']} USD per affär (lotstorleken räknas fram), en affär i taget.",
        "krav": f"Minst {cfg['min_trades']} affärer i sökperioden för full poäng.",
        "provade_hittills": tried, "provade_tidigare_nätter": earlier, "bästa_hittills": [_compact(x) for x in best],
        "senaste": [_compact(x) for x in recent], "dina_lärdomar": notes,
    }, ensure_ascii=False, default=str)


# ---- the loop ---------------------------------------------------------------
class AITrack:
    """Blind tests of AI strategies, supervised: started, checked every `check_hours`, stopped or adjusted."""

    def __init__(self, cfg: Dict, *, start_test: Callable[[int], int], test: Callable[[int], Optional[Dict]],
                 cancel_test: Callable[[int], None], make_variant: Callable[[int, Dict], int],
                 strategy: Callable[[int], Optional[Dict]], ask: Callable[[str, str], str],
                 note: Callable[[str], None], decide: Callable[[Dict], None], now: Callable[[], float] = time.time,
                 create: Optional[Callable[[Dict], int]] = None, context: Optional[Callable[[], Dict]] = None):
        self.cfg, self.start_test, self.test, self.cancel_test = cfg, start_test, test, cancel_test
        self.make_variant, self.strategy, self.ask, self.note, self.decide, self.now = (
            make_variant, strategy, ask, note, decide, now)
        self.create, self.context = create, context
        self.slots = [self._slot(sid) for sid in cfg["ai_strategy_ids"]]
        # "ai_auto": the AI writes its own AI strategy (once the rule search has taught it something) and tests it
        self.auto_pending = bool(cfg.get("ai_auto") and create)
        self.auto_tries = 0

    @staticmethod
    def _slot(sid: int) -> Dict:
        return {"root": sid, "sid": sid, "rid": None, "variants": 0, "checked": 0.0, "state": "waiting", "decisions": []}

    def _auto(self) -> None:
        ctx = self.context() if self.context else {}
        if not ctx.get("ready", True) or self.auto_tries >= 3:
            return
        self.auto_tries += 1
        try:
            d = parse_json(self.ask(json.dumps(dict(ctx, symboler=self.cfg.get("symbols") or []), ensure_ascii=False, default=str),
                                    AI_CREATE_SYSTEM))
            sid = self.create(d)
        except Exception as e:
            self.note(f"AI:n kunde inte skriva en egen AI-strategi: {str(e)[:200]}")
            return
        self.auto_pending = False
        self.slots.append(self._slot(sid))
        self.note(f"AI:n skrev en egen AI-strategi: {self._name(sid)}.")

    def state(self) -> List[Dict]:
        return [{k: s[k] for k in ("root", "sid", "rid", "variants", "state", "decisions")} for s in self.slots]

    def tick(self, accepting: bool) -> None:
        if accepting and self.auto_pending:
            self._auto()
        for s in self.slots:
            try:
                self._tick(s, accepting)
            except Exception as e:  # one slot failing must not stop the night
                log.exception("research AI slot %s", s["sid"])
                self.note(f"AI-strategi {s['sid']}: fel – {e}")

    def _start(self, s: Dict) -> None:
        try:
            s["rid"] = self.start_test(s["sid"])
        except Exception as e:  # e.g. three tests already running: try again on the next tick
            s["state"] = "waiting"
            if "körs redan" not in str(e):
                self.note(f"Kunde inte starta blindtest för strategi {s['sid']}: {e}")
            return
        s["state"], s["checked"] = "running", self.now()
        self.note(f"Startade blindtest #{s['rid']} för {self._name(s['sid'])}.")

    def _name(self, sid: int) -> str:
        st = self.strategy(sid)
        return (st or {}).get("name") or f"strategi {sid}"

    def _tick(self, s: Dict, accepting: bool) -> None:
        if s["state"] in ("done", "stopped"):
            return
        if s["state"] == "waiting":
            if accepting:
                self._start(s)
            return
        run = self.test(s["rid"]) or {}
        finished = run.get("status") in ("done", "cancelled", "error")
        if not finished and self.now() - s["checked"] < self.cfg["check_hours"] * 3600:
            return
        s["checked"] = self.now()
        if run.get("status") == "error":
            s["state"] = "stopped"
            self.note(f"Blindtest #{s['rid']} fick fel: {((run.get('result') or {}).get('error') or '')[:200]}")
            return
        d = self._ask(s, run, finished)
        d.update(rid=s["rid"], sid=s["sid"], at=int(self.now()), finished=finished)
        s["decisions"].append(d)
        self.decide(d)
        if d["beslut"] == "fortsätt":
            if finished:
                s["state"] = "done"
            return
        if not finished:
            self.cancel_test(s["rid"])
        if d["beslut"] == "stoppa" or not accepting or s["variants"] >= self.cfg["max_variants"]:
            s["state"] = "stopped" if d["beslut"] == "stoppa" or not finished else "done"
            return
        new_sid = self.make_variant(s["sid"], d)
        s["variants"] += 1
        s["sid"], s["rid"], s["state"] = new_sid, None, "waiting"
        self.note(f"Sparade {self._name(new_sid)} med AI:ns ändringar.")
        self._start(s)

    def _ask(self, s: Dict, run: Dict, finished: bool) -> Dict:
        st = self.strategy(s["sid"]) or {}
        p = run.get("progress") or {}
        res = run.get("result") or {}
        info = {"strategi": {"namn": st.get("name"), "instruktioner": (st.get("ai_strategy") or {}).get("instructions"),
                             "risk": st.get("risk"), "filters": {k: (st.get("filters") or {}).get(k) for k in ("max_positions", "cooldown_bars")}},
                "klart": finished, "andel_klar": round(p.get("done", 0) / max(1, p.get("total", 1)), 2),
                "affärer": p.get("trades"), "vinster": p.get("wins"), "R": p.get("r"),
                "senaste_händelser": [f.get("text") for f in (p.get("feed") or [])[-12:]],
                "variant_nummer": s["variants"], "max_varianter": self.cfg["max_variants"]}
        if finished:
            info["resultat"] = {"inlärning": res.get("train"), "test": res.get("test"),
                                "affärer": [{k: t.get(k) for k in ("phase", "side", "r", "exit_reason", "reason")}
                                            for t in (res.get("trades") or [])[:30]]}
        try:
            d = parse_json(self.ask(json.dumps(info, ensure_ascii=False, default=str), AI_CHECK_SYSTEM))
        except Exception as e:
            self.note(f"AI-bedömningen av #{s['rid']} misslyckades ({e}) – testet fortsätter.")
            return {"beslut": "fortsätt", "motivering": "Bedömningen misslyckades.", "ändringar": {}, "ny_instruktion": ""}
        b = d.get("beslut") if d.get("beslut") in ("fortsätt", "stoppa", "justera") else "fortsätt"
        ch = d.get("ändringar") if isinstance(d.get("ändringar"), dict) else {}
        ch = {k: v for k, v in ch.items() if isinstance(k, str) and len(k.split(".")) == 2
              and k.split(".")[0] in ("risk", "filters") and isinstance(v, (int, float)) and not isinstance(v, bool)}
        ins = d.get("ny_instruktion")
        return {"beslut": b, "motivering": str(d.get("motivering") or "")[:600], "ändringar": ch,
                "ny_instruktion": ins.strip()[:4000] if isinstance(ins, str) and len(ins.strip()) >= 20 else ""}


class Research:
    """One night's search. `backtest(cfg, part, spread_mult)` returns a strategy.backtest result for part
    "search" or "final"; `normalize(cfg)` validates (raises StrategyError); `ask(prompt, system)` is the AI."""

    def __init__(self, cfg: Dict, *, backtest: Callable[[Dict, str, float], Dict], normalize: Callable[[Dict], Dict],
                 ask: Callable[[str, str], str], add_item: Callable[[Dict], int], update_item: Callable[[int, Dict], None],
                 progress: Callable[[Dict], None], cancel: threading.Event, ai_track: Optional[AITrack] = None,
                 now: Callable[[], float] = time.time, seed: int = 0, max_items: Optional[int] = None,
                 known: Optional[Dict] = None, remember: Optional[Callable[[str], None]] = None):
        self.cfg, self.backtest, self.normalize, self.ask = cfg, backtest, normalize, ask
        self.add_item, self.update_item, self.progress, self.cancel = add_item, update_item, progress, cancel
        self.ai_track, self.now, self.rng, self.max_items = ai_track, now, random.Random(seed), max_items
        self.items: List[Dict] = []
        self.seen: set = set()
        self.outcomes: set = set()   # results already seen (same trades from another config)
        self.same = 0
        self.notes: List[str] = []
        self.log: List[Dict] = []
        self.started = now()
        self.deadline = self.started + cfg["hours"] * 3600
        self.ai_rounds = self.ai_errors = 0
        self.ai_fails = 0          # failures in a row: back off (rate limit, AI down)
        self.next_ai = 0.0
        self.thought = ""
        # earlier nights: {"keys": tested config keys, "seed": best configs, "notes": lessons, "runs": ids}
        self.known = known or {}
        self.remember = remember or (lambda k: None)
        self.earlier = len(self.known.get("keys") or ())

    # -- bookkeeping --
    def note(self, text: str) -> None:
        self.log.append({"t": int(self.now()), "text": text})
        self.log = self.log[-LOG_KEEP:]
        self.emit()

    def emit(self, phase: str = "search") -> None:
        ok = [x for x in self.items if not x.get("error")]
        best = max(ok, key=lambda x: x["score"], default=None)
        self.progress({"phase": phase, "tried": len(self.items), "ok": len(ok), "positive": sum(x["score"] > 0 for x in ok),
                       "best": {"id": best["id"], "score": best["score"], "name": best["config"]["name"]} if best else None,
                       "ai_rounds": self.ai_rounds, "ai_errors": self.ai_errors, "same": self.same, "earlier": self.earlier,
                       "earlier_runs": self.known.get("runs") or [], "started": int(self.started),
                       "deadline": int(self.deadline), "thought": self.thought, "notes": self.notes, "log": self.log,
                       "ai_track": self.ai_track.state() if self.ai_track else []})

    def findings(self) -> Dict:
        """What the rule search has found so far - the starting point when the AI writes its own AI strategy."""
        ok = sorted([x for x in self.items if not x.get("error")], key=lambda x: -x["score"])[:5]
        return {"ready": self.ai_rounds >= 3 or not self.cfg.get("rule_track", True) or self.now() - self.started > 3600,
                "lärdomar": self.notes, "bästa_regelstrategier": [_compact(x) for x in ok]}

    def _time_left(self) -> bool:
        if self.cancel.is_set() or self.now() >= self.deadline:
            return False
        return self.max_items is None or len(self.items) < self.max_items

    # -- one candidate --
    def _record_error(self, raw: Dict, source: str, idea: str, error: str, parent: Optional[int] = None) -> Optional[Dict]:
        k = "err:" + hashlib.sha1(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()[:16]
        if k in self.seen:  # the AI repeating a broken proposal: recorded once
            return None
        self.seen.add(k)
        cfg = {"name": str(raw.get("name") or "Ogiltig")[:60], "template": raw.get("template"), "symbol": raw.get("symbol"),
               "timeframe": raw.get("timeframe"), "params": raw.get("params") or {}, "rules": raw.get("rules"),
               "risk": {}, "filters": {}}
        it = {"config": cfg, "source": source, "idea": idea, "parent": parent, "error": error, "score": -10.0, "metrics": None}
        it["id"] = self.add_item(it)
        self.items.append(it)
        return it

    def evaluate(self, raw_cfg: Dict, source: str, idea: str = "", parent: Optional[int] = None) -> Optional[Dict]:
        try:
            cfg = self.normalize(raw_cfg)
        except StrategyError as e:
            return self._record_error(raw_cfg, source, idea, str(e), parent)
        except Exception as e:  # a malformed proposal (wrong types) is the AI's mistake, not the night's end
            return self._record_error(raw_cfg if isinstance(raw_cfg, dict) else {}, source, idea, f"Ogiltigt förslag: {e}", parent)
        k = key_of(cfg)
        if k in self.seen:
            return None
        self.seen.add(k)
        self.remember(k)
        it = {"config": cfg, "source": source, "idea": idea, "parent": parent, "error": None}
        try:
            res = self.backtest(cfg, "search", 1.0)
            m = metrics(res)
            # a tweak that changes nothing (an hour without trades, a parameter past where it matters) gives the very
            # same trades: not a new strategy - counted, not stored or ranked
            fp = (cfg["symbol"], cfg["timeframe"], m["count"], m["r_total"], m["exp_in"], m["exp_oos"], m["dd_r"])
            if fp in self.outcomes:
                self.same += 1
                return None
            self.outcomes.add(fp)
            if score(m, self.cfg["min_trades"]) > 0:
                m["stress_exp"] = metrics(self.backtest(cfg, "search", STRESS_SPREAD))["exp_oos"]
            it["metrics"], it["warnings"] = m, (res.get("warnings") or [])[:4]
            it["score"] = score(m, self.cfg["min_trades"])
        except StrategyError as e:
            it.update(error=str(e), score=-10.0, metrics=None)
        except Exception as e:
            log.exception("research backtest failed")
            it.update(error=f"Backtestet misslyckades: {e}", score=-10.0, metrics=None)
        it["id"] = self.add_item(it)
        self.items.append(it)
        return it

    # -- AI round --
    def ai_round(self) -> None:
        if self.now() < self.next_ai:
            return
        self.next_ai = self.now() + AI_EVERY_S
        ok = sorted([x for x in self.items if not x.get("error")], key=lambda x: -x["score"])
        prompt = propose_prompt(self.cfg, ok[:12], self.items[-15:], self.notes, len(self.items), self.earlier)
        try:
            d = parse_json(self.ask(prompt, PROPOSE_SYSTEM))
        except Exception as e:
            self.ai_errors += 1
            self.ai_fails += 1
            self.next_ai = self.now() + min(3600, AI_EVERY_S * 2 ** self.ai_fails)
            self.note(f"AI-rundan misslyckades: {str(e)[:200]}")
            return
        self.ai_fails = 0
        self.ai_rounds += 1
        self.thought = str(d.get("tankar") or "")[:600]
        for n in d.get("lärdomar") or []:
            n = str(n).strip()[:240]
            if n and n not in self.notes:
                self.notes.append(n)
        self.notes = self.notes[-NOTES_KEEP:]
        props = [p for p in (d.get("strategier") or []) if isinstance(p, dict)][:MAX_PROPOSALS]
        if self.thought:
            self.note(f"AI: {self.thought}")
        for p in props:
            if not self._time_left():
                return
            idea = str(p.get("idé") or "")[:300]
            try:
                raw = candidate(p, self.cfg)
            except (StrategyError, TypeError, ValueError, KeyError) as e:
                self._record_error(dict(p, name=idea or "Förslag"), "ai", idea, str(e))
                continue
            self.evaluate(raw, "ai", idea)
            self.emit()

    def families(self, n: int = FAMILIES) -> List[Dict]:
        """The best of each family (template, symbol, timeframe), best family first."""
        best: Dict[tuple, Dict] = {}
        for x in self.items:
            if x.get("error") or x["score"] <= -9:
                continue
            fam = (x["config"]["template"], x["config"]["symbol"], x["config"]["timeframe"])
            if fam not in best or x["score"] > best[fam]["score"]:
                best[fam] = x
        return sorted(best.values(), key=lambda x: -x["score"])[:n]

    def mutate_round(self) -> None:
        """Tweaks spread over the best of several families - not the whole night polishing one idea (which only
        fits it ever closer to the search period). Better families get more tries (weights 1, 1/2, 1/3 ...)."""
        ok = self.families()
        if not ok:
            return
        weights = [1 / (i + 1) for i in range(len(ok))]
        for _ in range(MUTATIONS_PER_ROUND):
            if not self._time_left():
                return
            parent = self.rng.choices(ok, weights)[0]
            child = mutate(parent["config"], self.rng, self.cfg)
            child["name"] = parent["config"]["name"][:52] + " (just.)" if "(just.)" not in parent["config"]["name"] else parent["config"]["name"]
            self.evaluate(child, "mutation", parent=parent["id"])
        self.emit()

    # -- the night --
    def run(self) -> Dict:
        self.note("Nattforskningen startade.")
        self._recall()
        while self._time_left():
            if self.ai_track:
                self.ai_track.tick(accepting=True)
            if not self.cfg.get("rule_track", True):
                if not self.ai_track or (not self.ai_track.auto_pending
                                         and all(s["state"] in ("done", "stopped") for s in self.ai_track.slots)):
                    break
                self.cancel.wait(60)
                continue
            before = sum(1 for x in self.items if not x.get("error"))
            self.ai_round()
            self.mutate_round()
            if sum(1 for x in self.items if not x.get("error")) == before:
                # nothing new could be scored (AI down or repeating itself, every tweak already tried): don't spin
                self.cancel.wait(30)
        if self.ai_track:
            self.ai_track.tick(accepting=False)
        return self.finish()

    def _recall(self) -> None:
        """Start from earlier nights: their best (one per family) re-run on this period, their lessons kept, and
        everything they tested skipped - a new night doesn't redo the same work."""
        k = self.known
        if not k.get("keys"):
            return
        self.notes = [str(n)[:240] for n in (k.get("notes") or [])][-NOTES_KEEP:]
        seeds = (k.get("seed") or [])[:SEED_MAX]
        runs = ", ".join(f"#{r}" for r in (k.get("runs") or [])[:5])
        self.note(f"Minns {len(k['keys'])} strategier från tidigare nätter ({runs}) – de hoppas över. "
                  f"Testar om de {len(seeds)} bästa på den nya perioden som startpunkt.")
        for c in seeds:
            if not self._time_left():
                break
            self.evaluate(c, "earlier")
        self.seen |= set(k["keys"])
        self.emit()

    def finish(self) -> Dict:
        self.emit("final")
        cancelled = self.cancel.is_set()
        ok = sorted([x for x in self.items if not x.get("error")], key=lambda x: -x["score"])
        picks, families = [], set()
        for it in ok:  # the best of each family (template/symbol/timeframe), so the top isn't five copies
            fam = (it["config"]["template"], it["config"]["symbol"], it["config"]["timeframe"])
            if fam in families and len(ok) > FINAL_TOP:
                continue
            families.add(fam)
            picks.append(it)
            if len(picks) >= FINAL_TOP:
                break
        finals = []
        if not cancelled:
            for it in picks:
                try:
                    fm = metrics(self.backtest(it["config"], "final", 1.0))
                except Exception as e:
                    fm = {"error": str(e)}
                it["final"] = fm
                it["verdict"] = verdict(fm) if "error" not in fm else "fel"
                it["economics"] = economics(fm if fm.get("r_month") else it["metrics"], self.cfg["goal_usd"])
                self.update_item(it["id"], {"final": fm, "verdict": it["verdict"], "economics": it["economics"]})
                finals.append(it)
        report = {"tried": len(self.items), "ok": len(ok), "positive": sum(x["score"] > 0 for x in ok),
                  "ai_rounds": self.ai_rounds, "finals": [x["id"] for x in finals],
                  "promising": sum(x.get("verdict") == "lovande" for x in finals), "notes": self.notes,
                  "ai_track": self.ai_track.state() if self.ai_track else [], "cancelled": cancelled}
        if finals and not cancelled:
            try:
                d = parse_json(self.ask(json.dumps({
                    "provade": len(self.items), "mål_usd_per_månad": self.cfg["goal_usd"],
                    "kandidater": [dict(_compact(x), slutperiod=x["final"], omdöme=x["verdict"], ekonomi=x["economics"])
                                   for x in finals],
                    "lärdomar": self.notes, "ai_strategier": report["ai_track"]}, ensure_ascii=False, default=str), FINAL_SYSTEM))
                report["summary"] = {"rubrik": str(d.get("rubrik") or "")[:80], "sammanfattning": str(d.get("sammanfattning") or "")[:1200],
                                     "nästa_steg": [str(x)[:240] for x in (d.get("nästa_steg") or [])][:4]}
            except Exception as e:
                report["summary"] = {"error": f"Sammanfattningen misslyckades: {e}"}
        self.note("Klar." if not cancelled else "Stoppad.")
        return report
