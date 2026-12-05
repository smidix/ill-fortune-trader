"""Strategies: templates, indicators, signals, position sizing and backtests.

A strategy is plain data (stored as JSON) so the web app can edit it without code:
    {"name", "template", "symbol", "timeframe", "params": {...},
     "risk": {"atr_period", "sl_atr", "tp_atr", "sizing": "fixed"|"risk", "lot", "risk_usd"},
     "filters": {"hours_from", "hours_to", "weekdays": [0..6], "close_on_opposite", "max_positions"},
     "ai_filter": {"enabled", "provider", "instructions"}}

Signals are only ever evaluated on CLOSED bars. Live and backtest use the same `Signals` code.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Callable, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

from .broker import TIMEFRAMES
from .expr import HELP as EXPR_HELP
from .expr import Compiled, ExprError, _bar_seconds, _htf_structure, _swings
from .news import normalize_filter as normalize_news

# ---- templates --------------------------------------------------------------
def _p(key, label, default, lo, hi, step=1):
    return {"key": key, "label": label, "default": default, "min": lo, "max": hi, "step": step}


TEMPLATES: Dict[str, Dict] = {
    "ema_cross": {
        "label": "EMA-kors",
        "description": "Köp när den snabba EMA:n korsar upp genom den långsamma, sälj när den korsar ner. "
                       "Valfritt trendfilter: handla bara i trendens riktning.",
        "params": [_p("fast", "Snabb EMA", 9, 2, 100), _p("slow", "Långsam EMA", 21, 3, 300),
                   _p("trend", "Trendfilter EMA (0 = av)", 200, 0, 500)],
    },
    "rsi_reversion": {
        "label": "RSI-reversion",
        "description": "Köp när RSI vänder upp ur översålt, sälj när den vänder ner ur överköpt. "
                       "Trendfilter rekommenderas.",
        "params": [_p("period", "RSI-period", 14, 2, 50), _p("low", "Översålt", 30, 5, 50),
                   _p("high", "Överköpt", 70, 50, 95), _p("trend", "Trendfilter EMA (0 = av)", 200, 0, 500)],
    },
    "custom": {
        "label": "Egen regel",
        "description": "Skriv egna villkor för köp och sälj (och valfritt när positionen ska stängas), t.ex. "
                       "crosses_above(ema(9), ema(21)) and rsi(14) < 70. Går att backtesta.",
        "params": [],
        "syntax": EXPR_HELP,
    },
    "ai": {
        "label": "AI-styrd",
        "description": "Beskriv strategin med egna ord. Vid varje stängd stapel tittar AI:n på marknaden och "
                       "bestämmer själv: köp, sälj, stäng eller avvakta – med SL och TP. Alla regler gäller. "
                       "Har en kunskapsbank, lär sig av sina affärer och testas med ett blint test (dolt instrument, "
                       "datum och prisnivå; lärande i första delen, fryst i testdelen).",
        "params": [],
    },
    "asia_sweep": {
        "label": "Asia-svep + CHOCH",
        "description": "Smart money-setup: Asia-sessionens topp/botten tas ut (likviditetssvep) och priset stänger "
                       "tillbaka. Entry när strukturen vänder (CHOCH: stängning bortom senaste swing före svepet), i "
                       "riktning med H1-strukturen. SL vid svepets extrempunkt, TP i R. Svepet räknas som misslyckat om "
                       "en stapel stänger bortom Asia-nivån före CHOCH. En affär per riktning och dag.",
        "params": [_p("asia_from", "Asia från kl (svensk tid)", 1, 0, 23), _p("asia_to", "Asia till kl", 9, 1, 24),
                   _p("swing", "Swing-styrka (staplar på var sida)", 2, 1, 10),
                   _p("max_wait", "Max staplar från svep till CHOCH", 36, 3, 300),
                   _p("bias", "H1-bias (0 av, 1 inte emot, 2 måste stämma)", 1, 0, 2),
                   _p("fvg", "Kräv FVG i vändningen (0/1)", 0, 0, 1)],
    },
    "breakout": {
        "label": "Utbrott",
        "description": "Köp när stängningen bryter över högsta high för de senaste N staplarna, sälj när den "
                       "bryter under lägsta low (Donchian).",
        "params": [_p("lookback", "Antal staplar", 20, 5, 200), _p("trend", "Trendfilter EMA (0 = av)", 0, 0, 500)],
    },
}

DEFAULT_RISK = {"atr_period": 14, "sl_atr": 1.5, "tp_atr": 3.0, "sizing": "fixed", "lot": 0.01, "risk_usd": 20.0,
                "sl_mode": "atr", "swing_bars": 10, "sl_buffer_atr": 0.1, "tp_r": 0.0, "min_rr": 0.0, "min_sl_atr": 1.0,
                "no_limit": False}
# sl_mode: "atr" = sl_atr × ATR from entry; "swing" = beyond the lowest low / highest high of the last swing_bars bars
# (+ sl_buffer_atr × ATR) - usually closer than an ATR stop, so a small risk still fits the minimum lot.
# tp_r > 0: TP at that many times the SL distance (R), instead of tp_atr.
DEFAULT_FILTERS = {"hours_from": 8, "hours_to": 22, "weekdays": [0, 1, 2, 3, 4], "close_on_opposite": False,
                   "max_positions": 1, "close_hour": 0, "cooldown_bars": 0}  # cooldown: bars to wait after an entry  # close_hour: close open positions at this hour (0 = never)  # how many of this agent's positions (and pending orders) may be open at once
DEFAULT_AI = {"enabled": False, "provider": "claude", "instructions": ""}


class StrategyError(ValueError):
    pass


def upgrade(cfg: Dict) -> Dict:
    """Fill in fields added after a strategy was saved, with their defaults (no validation).

    Strategies are stored as JSON; when a release adds a field (e.g. risk.sl_buffer_atr) the old rows don't have it,
    and code reading cfg[...]["field"] crashed with a KeyError on every order. Applied whenever a strategy is
    read from the store, so every reader sees a complete config. Existing values are never changed."""
    if not isinstance(cfg, dict):
        return cfg
    out = dict(cfg)
    out["risk"] = {**DEFAULT_RISK, **(cfg.get("risk") or {})}
    filters = {**DEFAULT_FILTERS, **(cfg.get("filters") or {})}
    try:
        filters["news"] = normalize_news(filters.get("news"))
    except ValueError:
        pass  # keep what was saved; the strategy editor reports it when the owner saves again
    out["filters"] = filters
    out["ai_filter"] = {**DEFAULT_AI, **(cfg.get("ai_filter") or {})}
    tpl = TEMPLATES.get(cfg.get("template", ""))
    if tpl:
        out["params"] = {**{p["key"]: p["default"] for p in tpl["params"]}, **(cfg.get("params") or {})}
    if cfg.get("template") == "ai" and isinstance(cfg.get("ai_strategy"), dict):
        from .aitrader import AI_EXTRAS_DEFAULTS
        out["ai_strategy"] = {**AI_EXTRAS_DEFAULTS, **cfg["ai_strategy"]}
    if cfg.get("template") == "custom":
        out["rules"] = {**{k: "" for k in ("long", "short", "exit_long", "exit_short")}, **(cfg.get("rules") or {})}
    return out


def normalize(s: Dict, symbols: List[str]) -> Dict:
    """Validate and fill defaults. Raises StrategyError with a Swedish message."""
    tpl = TEMPLATES.get(s.get("template", ""))
    if not tpl:
        raise StrategyError("Okänd strategimall.")
    if s.get("symbol") not in symbols:
        raise StrategyError(f"Symbol måste vara en av {', '.join(symbols)}.")
    if s.get("timeframe") not in TIMEFRAMES:
        raise StrategyError("Ogiltig tidsram.")
    name = str(s.get("name") or tpl["label"]).strip()[:60]
    rules = None
    ai_strategy = None
    if s["template"] == "custom":
        raw = s.get("rules") or {}
        rules = {k: str(raw.get(k) or "").strip() for k in ("long", "short", "exit_long", "exit_short")}
        if not rules["long"] and not rules["short"]:
            raise StrategyError("Skriv minst en regel: för köp eller för sälj.")
        labels = {"long": "Köpregeln", "short": "Säljregeln", "exit_long": "Exit för köp", "exit_short": "Exit för sälj"}
        for k, v in rules.items():
            if v:
                try:
                    Compiled(v)
                except ExprError as e:
                    raise StrategyError(f"{labels[k]}: {e}")
    if s["template"] == "ai":
        raw = s.get("ai_strategy") or {}
        ins = str(raw.get("instructions") or "").strip()[:4000]
        if len(ins) < 20:
            raise StrategyError("Beskriv strategin för AI:n (minst några meningar).")
        if s["timeframe"] == "M1":
            raise StrategyError("AI-styrda strategier kräver M5 eller längre tidsram (ett AI-anrop per stapel).")
        from .aitrader import normalize_ai_extras
        try:
            extras = normalize_ai_extras(raw)
        except ValueError as e:
            raise StrategyError(str(e))
        ai_strategy = {"provider": raw.get("provider") if raw.get("provider") in ("claude", "codex") else "claude",
                       "instructions": ins, **extras}
    params = {}
    for p in tpl["params"]:
        v = (s.get("params") or {}).get(p["key"], p["default"])
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise StrategyError(f"{p['label']}: ogiltigt värde.")
        if not p["min"] <= v <= p["max"]:
            raise StrategyError(f"{p['label']} måste vara mellan {p['min']} och {p['max']}.")
        params[p["key"]] = int(v) if float(p["step"]).is_integer() else v
    if s["template"] == "ema_cross" and params["fast"] >= params["slow"]:
        raise StrategyError("Snabb EMA måste vara kortare än långsam EMA.")
    if s["template"] == "asia_sweep" and params["asia_from"] >= params["asia_to"]:
        raise StrategyError("Asia-fönstret måste börja före det slutar.")
    if s["template"] == "rsi_reversion" and params["low"] >= params["high"]:
        raise StrategyError("Översålt måste vara lägre än överköpt.")

    risk = {**DEFAULT_RISK, **(s.get("risk") or {})}
    risk = {"atr_period": int(risk["atr_period"]), "sl_atr": float(risk["sl_atr"]), "tp_atr": float(risk["tp_atr"]),
            "sizing": risk["sizing"], "lot": round(float(risk["lot"]), 2), "risk_usd": float(risk["risk_usd"]),
            "sl_mode": risk.get("sl_mode") or "atr", "swing_bars": int(risk.get("swing_bars") or 10),
            "sl_buffer_atr": float(risk.get("sl_buffer_atr") or 0), "tp_r": float(risk.get("tp_r") or 0),
            "min_rr": float(risk.get("min_rr") or 0),  # AI strategies: skip entries whose TP is closer than this many R
            # AI strategies: skip entries whose SL is closer than this many ATR (a stop inside normal noise); 0 = off
            "min_sl_atr": float(DEFAULT_RISK["min_sl_atr"] if risk.get("min_sl_atr") is None else risk["min_sl_atr"]),
            # AI strategies: no limit entries (a buy below / sell above the price) - only market or stop entries that
            # wait for the price to confirm by moving the trade's way
            "no_limit": bool(risk.get("no_limit"))}
    if risk["sl_mode"] not in ("atr", "swing"):
        raise StrategyError("SL-läge måste vara atr eller swing.")
    if not 2 <= risk["swing_bars"] <= 200:
        raise StrategyError("Antal staplar för swing-SL måste vara 2–200.")
    if not 0 <= risk["sl_buffer_atr"] <= 5:
        raise StrategyError("SL-marginal måste vara 0–5 × ATR.")
    if not 0 <= risk["min_rr"] <= 10:
        raise StrategyError("Minsta vinst/risk måste vara mellan 0 och 10")
    if not 0 <= risk["min_sl_atr"] <= 10:
        raise StrategyError("Minsta SL-avstånd måste vara 0–10 × ATR.")
    if not 0 <= risk["tp_r"] <= 20:
        raise StrategyError("TP i R måste vara 0 (av) eller upp till 20.")
    if not 2 <= risk["atr_period"] <= 100:
        raise StrategyError("ATR-period måste vara 2–100.")
    if not 0.2 <= risk["sl_atr"] <= 20:
        raise StrategyError("SL måste vara 0,2–20 × ATR.")
    if not (risk["tp_atr"] == 0 or 0.2 <= risk["tp_atr"] <= 50):
        raise StrategyError("TP måste vara 0 (av) eller 0,2–50 × ATR.")
    if risk["sizing"] not in ("fixed", "risk"):
        raise StrategyError("Lotstorlek måste vara fast eller risk.")
    if risk["lot"] <= 0 or risk["risk_usd"] <= 0:
        raise StrategyError("Lot och risk måste vara större än 0.")

    f = {**DEFAULT_FILTERS, **(s.get("filters") or {})}
    q = lambda v: round(float(v) * 4) / 4  # noqa: E731  (quarter hours: 9.5 = 09:30)
    filters = {"hours_from": q(f["hours_from"]), "hours_to": q(f["hours_to"]),
               "weekdays": sorted({int(d) for d in f["weekdays"] if 0 <= int(d) <= 6}),
               "close_on_opposite": bool(f["close_on_opposite"]),
               "max_positions": int(f.get("max_positions") or 1),
               "close_hour": int(f.get("close_hour") or 0),
               "cooldown_bars": int(f.get("cooldown_bars") or 0)}
    if not 0 <= filters["cooldown_bars"] <= 1000:
        raise StrategyError("Väntetid mellan affärer måste vara 0–1000 staplar.")
    if not 0 <= filters["close_hour"] <= 24:
        raise StrategyError("Stängningstid måste vara 0 (av) eller 1–24.")
    try:
        filters["news"] = normalize_news(f.get("news"))
    except ValueError as e:
        raise StrategyError(str(e))
    if not 1 <= filters["max_positions"] <= 10:
        raise StrategyError("Max positioner samtidigt måste vara 1–10.")
    if not (0 <= filters["hours_from"] <= 24 and 0 <= filters["hours_to"] <= 24):
        raise StrategyError("Handelstider måste vara 0–24.")
    if not filters["weekdays"]:
        raise StrategyError("Välj minst en veckodag.")

    a = {**DEFAULT_AI, **(s.get("ai_filter") or {})}
    ai = {"enabled": bool(a["enabled"]), "provider": a["provider"] if a["provider"] in ("claude", "codex") else "claude",
          "instructions": str(a.get("instructions") or "")[:2000]}
    out = {"name": name, "template": s["template"], "symbol": s["symbol"], "timeframe": s["timeframe"],
           "params": params, "risk": risk, "filters": filters, "ai_filter": ai}
    if rules is not None:
        out["rules"] = rules
    if ai_strategy is not None:
        out["ai_strategy"] = ai_strategy
        out["ai_filter"] = dict(ai, enabled=False)  # the AI already decides every trade
    return out


def lookback(s: Dict) -> int:
    """Bars needed before the first valid signal (EMA warm-up included)."""
    if s["template"] == "custom":
        lb = max([Compiled(v).lookback for v in s["rules"].values() if v] + [1])
        return max(lb, s["risk"]["atr_period"] * 3, 50) + 2
    if s["template"] == "ai":
        return 400  # EMA 200 and H1/H4 structure in the AI's market data (aitrader.Market)
    if s["template"] == "asia_sweep":
        return 700  # from before today's Asia session, and enough for the H1 structure
    p = s["params"]
    longest = max([int(v) for k, v in p.items() if k in ("fast", "slow", "trend", "period", "lookback")] + [1])
    return max(longest * 3, s["risk"]["atr_period"] * 3, 50) + 2


# ---- indicators -------------------------------------------------------------
def ema(xs: List[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(xs)
    if n <= 0 or len(xs) < n:
        return out
    k = 2 / (n + 1)
    e = sum(xs[:n]) / n
    out[n - 1] = e
    for i in range(n, len(xs)):
        e = xs[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi(xs: List[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(xs)
    if len(xs) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = xs[i] - xs[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(xs)):
        d = xs[i] - xs[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(bars: List[Dict], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(bars)
    if len(bars) <= n:
        return out
    tr = [bars[0]["high"] - bars[0]["low"]]
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(bars)):
        a = (a * (n - 1) + tr[i]) / n  # Wilder
        out[i] = a
    return out


# ---- signals ----------------------------------------------------------------
class Signals:
    """Indicator arrays for one strategy over a list of closed bars; `at(i)` gives the signal on bar i."""

    def __init__(self, s: Dict, bars: List[Dict], tz: str = "Europe/Stockholm"):
        self.s, self.bars, self.tz = s, bars, tz
        p = s["params"]
        closes = [b["close"] for b in bars]
        self.closes = closes
        self.atr = atr(bars, s["risk"]["atr_period"])
        self.trend = ema(closes, int(p["trend"])) if p.get("trend") else None
        t = s["template"]
        self.rules: Dict[str, List[bool]] = {}
        if t == "custom":
            self.rules = {k: Compiled(v).evaluate(bars) for k, v in s["rules"].items() if v}
        if t == "ema_cross":
            self.fast, self.slow = ema(closes, int(p["fast"])), ema(closes, int(p["slow"]))
        elif t == "rsi_reversion":
            self.rsi = rsi(closes, int(p["period"]))
        elif t == "asia_sweep":
            self.sweep = asia_sweep_signals(bars, p, tz)

    def exit_at(self, i: int, side: str) -> bool:
        """Custom exit rule for an open position on this side."""
        r = self.rules.get("exit_long" if side == "buy" else "exit_short")
        return bool(r and r[i])

    def _trend_ok(self, i: int, side: str) -> bool:
        if not self.trend:
            return True
        t = self.trend[i]
        if t is None:
            return False
        return self.closes[i] > t if side == "buy" else self.closes[i] < t

    def at(self, i: int) -> Optional[Dict]:
        """{'side', 'reason', 'atr', 'indicators'} or None. Needs i >= 1."""
        if i < 1 or self.atr[i] is None:
            return None
        s, p, c = self.s, self.s["params"], self.closes
        side, reason, ind = None, "", {}
        if s["template"] == "custom":
            long, short = self.rules.get("long"), self.rules.get("short")
            if long and long[i] and not (short and short[i]):
                side, reason = "buy", f"Köpregeln uppfylld: {s['rules']['long']}"
            elif short and short[i] and not (long and long[i]):
                side, reason = "sell", f"Säljregeln uppfylld: {s['rules']['short']}"
        elif s["template"] == "ema_cross":
            f0, f1, s0, s1 = self.fast[i - 1], self.fast[i], self.slow[i - 1], self.slow[i]
            if None in (f0, f1, s0, s1):
                return None
            ind = {"ema_fast": round(f1, 5), "ema_slow": round(s1, 5)}
            if f0 <= s0 and f1 > s1:
                side, reason = "buy", f"EMA {p['fast']} korsade upp genom EMA {p['slow']}"
            elif f0 >= s0 and f1 < s1:
                side, reason = "sell", f"EMA {p['fast']} korsade ner genom EMA {p['slow']}"
        elif s["template"] == "rsi_reversion":
            r0, r1 = self.rsi[i - 1], self.rsi[i]
            if r0 is None or r1 is None:
                return None
            ind = {"rsi": round(r1, 1)}
            if r0 < p["low"] <= r1:
                side, reason = "buy", f"RSI vände upp ur översålt ({r0:.0f} → {r1:.0f})"
            elif r0 > p["high"] >= r1:
                side, reason = "sell", f"RSI vände ner ur överköpt ({r0:.0f} → {r1:.0f})"
        elif s["template"] == "asia_sweep":
            x = self.sweep[i]
            if x:
                side, reason, ind = x["side"], x["reason"], dict(x["ind"])
        elif s["template"] == "breakout":
            n = int(p["lookback"])
            if i < n:
                return None
            hi = max(b["high"] for b in self.bars[i - n:i])
            lo = min(b["low"] for b in self.bars[i - n:i])
            ind = {"donchian_high": hi, "donchian_low": lo}
            if c[i] > hi and c[i - 1] <= hi:
                side, reason = "buy", f"Stängde över {n}-staplars high ({hi})"
            elif c[i] < lo and c[i - 1] >= lo:
                side, reason = "sell", f"Stängde under {n}-staplars low ({lo})"
        if not side or not self._trend_ok(i, side):
            return None
        if self.trend:
            ind["ema_trend"] = round(self.trend[i], 5)  # type: ignore[arg-type]
        ind["atr"] = round(self.atr[i], 5)  # type: ignore[arg-type]
        out = {"side": side, "reason": reason, "atr": self.atr[i], "indicators": ind, "time": self.bars[i]["time"]}
        r = s["risk"]
        buf = r["sl_buffer_atr"] * self.atr[i]  # type: ignore[operator]
        if s["template"] == "asia_sweep":  # the sweep's extreme is the stop
            ext = self.sweep[i]["extreme"]
            out["sl_price"] = ext - buf if side == "buy" else ext + buf
        elif r["sl_mode"] == "swing":
            w = self.bars[max(0, i - r["swing_bars"] + 1):i + 1]
            out["sl_price"] = (min(b["low"] for b in w) - buf) if side == "buy" else (max(b["high"] for b in w) + buf)
        return out


def asia_sweep_signals(bars: List[Dict], p: Dict, tz: str) -> List[Optional[Dict]]:
    """One entry per bar or None. Per Swedish trading day:
      1. Asia range = high/low of the bars in [asia_from, asia_to).
      2. Sweep: after the range, a bar trades beyond it (above the high -> look for a short, below the low -> long).
         The extreme beyond the level is tracked; a bar that CLOSES beyond the level before the CHOCH kills the sweep.
      3. CHOCH: a close beyond the last confirmed swing (fractal, `swing` bars each side) that formed before the
         sweep - e.g. after a sweep of the high, a close below the swing low.  Within max_wait bars of the sweep.
      4. Filters: H1 structure (bias 1 = not against, 2 = must agree), optional fair value gap in the move.
    One trade per direction and day. No look-ahead: everything uses closed bars only."""
    z = ZoneInfo(tz)
    n = len(bars)
    out: List[Optional[Dict]] = [None] * n
    if n < 10:
        return out
    k, wait = int(p["swing"]), int(p["max_wait"])
    a_from, a_to = float(p["asia_from"]), float(p["asia_to"])
    highs, lows = [b["high"] for b in bars], [b["low"] for b in bars]
    sw_hi, sw_lo = _swings(highs, lows, k)
    h1 = _htf_structure(bars, 3600, 2) if int(p["bias"]) else [None] * n
    step = _bar_seconds(bars)
    day = None
    rng_hi = rng_lo = None
    rng_done = False
    sweeps: Dict[str, Optional[Dict]] = {}
    traded: set = set()
    for i, b in enumerate(bars):
        d = datetime.fromtimestamp(b["time"], z)
        if d.date() != day:
            day, rng_hi, rng_lo, rng_done, sweeps, traded = d.date(), None, None, False, {"sell": None, "buy": None}, set()
        h = d.hour + d.minute / 60
        if a_from <= h < a_to:
            rng_hi = b["high"] if rng_hi is None else max(rng_hi, b["high"])
            rng_lo = b["low"] if rng_lo is None else min(rng_lo, b["low"])
            end = datetime.fromtimestamp(b["time"] + step, z)
            if end.date() != day or end.hour + end.minute / 60 >= a_to:
                rng_done = True
            continue
        if not rng_done or rng_hi is None or h < a_to:
            continue
        for side, level, beyond in (("sell", rng_hi, lambda x, lv: x > lv), ("buy", rng_lo, lambda x, lv: x < lv)):
            if side in traded:
                continue
            sw = sweeps[side]
            extreme_px = b["high"] if side == "sell" else b["low"]
            if sw is None:
                if beyond(extreme_px, level):  # liquidity taken
                    ref = sw_lo[i - 1] if side == "sell" else sw_hi[i - 1]  # the swing that formed before the sweep
                    if ref is None or beyond(b["close"], level):  # closed beyond on the sweep bar: breakout, not sweep
                        continue
                    sweeps[side] = sw = {"start": i, "extreme": extreme_px, "ref": ref, "fvg": False}
                continue
            # an active sweep
            if beyond(b["close"], level):  # accepted beyond the Asia level: the sweep failed
                sweeps[side] = None
                continue
            if i - sw["start"] > wait:
                sweeps[side] = None
                continue
            sw["extreme"] = max(sw["extreme"], b["high"]) if side == "sell" else min(sw["extreme"], b["low"])
            if i >= 2:  # fair value gap in the reversal
                if side == "sell" and b["high"] < bars[i - 2]["low"]:
                    sw["fvg"] = True
                if side == "buy" and b["low"] > bars[i - 2]["high"]:
                    sw["fvg"] = True
            choch = b["close"] < sw["ref"] if side == "sell" else b["close"] > sw["ref"]
            if not choch:
                continue
            sweeps[side] = None
            bias = h1[i]
            want = -1 if side == "sell" else 1
            if int(p["bias"]) == 1 and bias is not None and bias == -want:
                continue
            if int(p["bias"]) == 2 and bias != want:
                continue
            if int(p["fvg"]) and not sw["fvg"]:
                continue
            traded.add(side)
            name = "toppen" if side == "sell" else "botten"
            out[i] = {"side": side, "extreme": sw["extreme"],
                      "reason": f"Svep av Asia-{name} {level} (extrem {sw['extreme']}) och CHOCH: stängde "
                                f"{'under' if side == 'sell' else 'över'} swing {sw['ref']}",
                      "ind": {"asia_high": rng_hi, "asia_low": rng_lo, "choch_level": sw["ref"],
                              "sweep_extreme": sw["extreme"], "h1_structure": bias}}
    return out


def in_session(s: Dict, ts: float, tz: str) -> bool:
    d = datetime.fromtimestamp(ts, ZoneInfo(tz))
    f = s["filters"]
    if d.weekday() not in f["weekdays"]:
        return False
    h = d.hour + d.minute / 60
    a, b = f["hours_from"], f["hours_to"]
    return a <= h < b if a <= b else (h >= a or h < b)  # window may wrap midnight


def levels(s: Dict, side: str, entry: float, atr_value: float, digits: int, sig: Optional[Dict] = None) -> Dict:
    """SL from the signal's structure level (swing / sweep extreme) when it has one on the right side of entry,
    else sl_atr × ATR. TP at tp_r × the SL distance (R) when set, else tp_atr × ATR."""
    r = s["risk"]
    sl = None
    if sig and sig.get("sl_price") is not None:
        x = float(sig["sl_price"])
        if (side == "buy" and x < entry) or (side == "sell" and x > entry):
            sl = x
    if sl is None:
        d = r["sl_atr"] * atr_value
        sl = entry - d if side == "buy" else entry + d
    tp = None
    dist = abs(entry - sl)
    if r.get("tp_r"):
        tp = round(entry + r["tp_r"] * dist if side == "buy" else entry - r["tp_r"] * dist, digits)
    elif r["tp_atr"]:
        t = r["tp_atr"] * atr_value
        tp = round(entry + t if side == "buy" else entry - t, digits)
    return {"sl": round(sl, digits), "tp": tp}


def volume(s: Dict, loss_per_lot: float, spec: Dict, max_lot: float) -> float:
    """Lot size: fixed, or sized so the loss at SL is about risk_usd. Never above max_lot; 0 if too small."""
    r = s["risk"]
    step, vmin = spec["volume_step"], spec["volume_min"]
    raw = r["lot"] if r["sizing"] == "fixed" else (r["risk_usd"] / loss_per_lot if loss_per_lot > 0 else 0)
    v = math.floor(min(raw, max_lot) / step + 1e-9) * step
    return round(v, 2) if v >= vmin - 1e-9 else 0.0


# ---- backtest ---------------------------------------------------------------
def _stats(trades: List[Dict], start_balance: float) -> Dict:
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gp, gl = sum(t["pnl"] for t in wins), -sum(t["pnl"] for t in losses)
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda t: t["exit_time"]):
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    rs = [t["pnl"] / t["risk"] for t in trades if t.get("risk")]
    held = [(t["exit_time"] - t["time"]) / 60 for t in trades if t.get("time") and t.get("exit_time")]
    return {
        "avg_hold_min": round(sum(held) / len(held), 1) if held else None,
        "count": len(trades), "wins": len(wins),
        "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
        "net": round(eq, 2), "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "avg_win": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
        "expectancy_r": round(sum(rs) / len(rs), 3) if rs else None,  # average result in R (risk units)
        "max_drawdown": round(dd, 2), "return_pct": round(eq / start_balance, 4),
    }


MIN_TRADES = 30


def backtest(s: Dict, bars: List[Dict], spec: Dict, spread: float, profit: Callable[[str, float, float, float], float],
             tz: str, max_lot: float, daily_loss_limit: float, start_balance: float = 10_000.0,
             spread_mult: float = 1.0, news_blocked: Optional[Callable[[float], Optional[Dict]]] = None,
             news_covered: Optional[bool] = None, oos_share: float = 0.3) -> Dict:
    """Simulate on closed bars with the live rules: entry at the next bar's open (+spread for buys), SL/TP against
    each bar's high/low (SL first when both are hit in one bar - pessimistic), one position at a time, the daily
    loss limit, session/news filters, cooldown and the close hour. A bar's own MT5 spread is used when it has one
    (× spread_mult as a stress test). Stats for the whole run plus in-sample (first part) vs out-of-sample (last
    oos_share) so an over-fitted strategy shows. `profit(side, vol, open, close)`."""
    if s["template"] == "ai":
        raise StrategyError("AI-styrda strategier backtestas inte så här – kör ett blindtest.")
    sig = Signals(s, bars, tz)
    start = lookback(s)
    digits = spec.get("digits", 2)
    trades: List[Dict] = []
    pos: Optional[Dict] = None
    day_pnl: Dict[str, float] = {}
    equity = 0.0
    curve = []
    skipped = {"session": 0, "daily_limit": 0, "size": 0, "news": 0, "cooldown": 0}
    step = _bar_seconds(bars) if bars else 0
    z = ZoneInfo(tz)
    close_hour = int(s["filters"].get("close_hour") or 0)
    cooldown = int(s["filters"].get("cooldown_bars") or 0)
    last_entry = -10 ** 9
    spreads = []

    def sp(b: Dict) -> float:
        v = b.get("spread")
        x = (v if v else spread) * spread_mult
        spreads.append(x)
        return x

    def day_of(ts):
        return datetime.fromtimestamp(ts, z).strftime("%Y-%m-%d")

    def close(price: float, why: str, ts: int):
        nonlocal pos, equity
        assert pos
        pnl = round(profit(pos["side"], pos["volume"], pos["entry"], price), 2)
        trades.append({**pos, "exit": round(price, digits), "exit_time": ts, "pnl": pnl, "exit_reason": why})
        d = day_of(ts)
        day_pnl[d] = day_pnl.get(d, 0.0) + pnl
        equity += pnl
        curve.append([ts, round(equity, 2)])
        pos = None

    for i in range(start, len(bars) - 1):
        b = bars[i]
        bs = sp(b)
        if pos and i > pos["bar"]:
            buy = pos["side"] == "buy"
            # a buy's SL/TP trigger on bid (bar prices), a sell's on ask (bar + spread)
            lo, hi = (b["low"], b["high"]) if buy else (b["low"] + bs, b["high"] + bs)
            if (buy and lo <= pos["sl"]) or (not buy and hi >= pos["sl"]):
                close(pos["sl"], "SL", b["time"])
            elif pos["tp"] and ((buy and hi >= pos["tp"]) or (not buy and lo <= pos["tp"])):
                close(pos["tp"], "TP", b["time"])
        if pos and close_hour and close_hour < 24:
            end = datetime.fromtimestamp(b["time"] + step, z)
            opened = datetime.fromtimestamp(pos["time"], z)
            cut = end.replace(hour=close_hour, minute=0, second=0, microsecond=0)
            if opened < cut <= end:
                close(b["close"] + (bs if pos["side"] == "sell" else 0), f"Stängningstid kl {close_hour}", b["time"] + step)
        if pos and i >= pos["bar"] and sig.exit_at(i, pos["side"]):
            nb = bars[i + 1]
            close(nb["open"] + (sp(nb) if pos["side"] == "sell" else 0), "Exit-regel", nb["time"])
        x = sig.at(i)
        if not x:
            continue
        nxt = bars[i + 1]
        ns = sp(nxt)
        if pos and s["filters"]["close_on_opposite"] and x["side"] != pos["side"]:
            close(nxt["open"] + (ns if pos["side"] == "sell" else 0), "Motsignal", nxt["time"])
        if pos:
            continue
        if not in_session(s, nxt["time"], tz):
            skipped["session"] += 1
            continue
        if cooldown and i + 1 - last_entry < cooldown:
            skipped["cooldown"] += 1
            continue
        if news_blocked and news_blocked(nxt["time"]):
            skipped["news"] += 1
            continue
        today = day_pnl.get(day_of(nxt["time"]), 0.0)
        if today <= -daily_loss_limit:
            skipped["daily_limit"] += 1
            continue
        entry = nxt["open"] + (ns if x["side"] == "buy" else 0)
        lv = levels(s, x["side"], entry, x["atr"], digits, x)
        loss_per_lot = abs(profit(x["side"], 1.0, entry, lv["sl"]))
        vol = volume(s, loss_per_lot, spec, max_lot)
        if vol <= 0 or loss_per_lot * vol > daily_loss_limit + today + 1e-9:
            skipped["size" if vol <= 0 else "daily_limit"] += 1
            continue
        last_entry = i + 1
        pos = {"side": x["side"], "volume": vol, "entry": round(entry, digits), "sl": lv["sl"], "tp": lv["tp"],
               "time": nxt["time"], "bar": i + 1, "reason": x["reason"], "risk": round(loss_per_lot * vol, 2)}
    if pos:
        last = bars[-1]
        close(last["close"] + (spread * spread_mult if pos["side"] == "sell" else 0), "Slut på data", last["time"])

    for t in trades:
        t.pop("bar", None)
    stats = _stats(trades, start_balance)
    stats["skipped"] = skipped
    first, last_t = (bars[start]["time"] if len(bars) > start else None), (bars[-1]["time"] if bars else None)
    split = None
    if first and last_t:
        split = int(first + (last_t - first) * (1 - oos_share))
    ins = [t for t in trades if split and t["time"] < split]
    oos = [t for t in trades if split and t["time"] >= split]
    warnings = []
    if len(trades) < MIN_TRADES:
        warnings.append(f"Bara {len(trades)} affärer – under {MIN_TRADES} säger resultatet nästan ingenting.")
    if skipped["size"] and skipped["size"] >= max(3, len(trades) // 3):
        warnings.append(f"{skipped['size']} signaler hoppades över för att risken inte räckte till minsta lot – "
                        "höj risken per affär eller använd swing-SL (oftast närmare).")
    if news_blocked is None or news_covered is False:
        warnings.append("Nyhetsdata saknas för perioden – nyhetsfiltret kunde inte testas.")
    ins_s, oos_s = _stats(ins, start_balance), _stats(oos, start_balance)
    if ins_s["count"] >= 10 and oos_s["count"] >= 5 and (ins_s["expectancy_r"] or 0) > 0 >= (oos_s["expectancy_r"] or 0):
        warnings.append("Lönsam i första delen men inte i sista (out-of-sample) – troligen överanpassad.")
    return {
        "from": first, "to": last_t, "bars": len(bars), "bar_seconds": step,
        "trades": trades[::-1],
        "equity": curve,
        "stats": stats,
        "split": {"at": split, "in_sample": ins_s, "out_of_sample": oos_s, "oos_share": oos_share},
        "spread": {"mult": spread_mult, "avg": round(sum(spreads) / len(spreads), 6) if spreads else spread,
                   "from_bars": any(b.get("spread") for b in bars[:50])},
        "warnings": warnings,
    }
