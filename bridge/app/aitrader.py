"""AI trader (strategy template "ai"): knowledge bank, event triggers, the decision prompt shared by live agents and
the blind test, self-review of closed trades (lessons), and the blind test itself.

Blind test: the AI trades history bar by bar without being able to know the outcome -
  * it only ever sees closed bars up to "now" (entries at the next bar's open, SL/TP simulated like the backtest);
  * the instrument's name, the dates and the price level are hidden (prices are scaled by a random factor, times
    shown as weekday + clock), so it can't recall what happened on a given day from its training data;
  * the period is split: in the first part it trades and writes lessons from its closed trades; at the split the
    lessons are condensed into principles and FROZEN; only the second part (out-of-sample) tells if it works.
Live agents use the same prompt, the same triggers and the same lessons, so a test and live behave alike.
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import random
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from .expr import _htf_structure, _structure, _swings
from .strategy import _stats, atr, ema, in_session, levels, rsi, volume

log = logging.getLogger("bridge.aitrader")

AI_EXTRAS_DEFAULTS = {"knowledge": [], "trigger": "every_bar", "learn": True, "lessons_in_prompt": 12, "screen": True}
TRIGGERS = ("every_bar", "events")
MAX_SECTIONS, MAX_SECTION_CHARS, MAX_KNOWLEDGE_CHARS = 20, 4000, 24000
WEEKDAYS = ["mån", "tis", "ons", "tor", "fre", "lör", "sön"]
BARS_SHOWN = 60          # OHLC bars in each decision prompt
REVIEW_AFTER = 12        # a trade is reviewed this many bars after it closed (so "what happened next" is history)
SECS_PER_CALL = 10       # a main-model CLI call with no tools, roughly (for the time estimate)
HEARTBEAT_S = 4 * 3600
PENDING_BARS = 6         # a pending entry ("köp om priset når X") is valid this many bars unless the AI says otherwise
PENDING_MAX_BARS = 24
RECENT_SHOWN = 3         # the AI's own latest decisions (with reasons) shown in the next prompt
STOP_OUT = 0.5           # like the broker: positions are closed when equity falls to 50 % of the margin in use
FEED_KEEP = 150          # decisions/trades/lessons kept for the live feed
MISS_AHEAD = 16          # a "hold" is checked this many bars later: did a big move start right there?
MISS_MOVE_ATR = 3.0      # ... at least this many ATR one way
MISS_ADVERSE_ATR = 1.0   # ... without first going this far the other way (a stop would have survived)
MISS_MAX = 12            # missed setups reviewed per test (each is one AI call)
MISS_GAP = 12            # at least this many bars between two reviewed missed setups ...
MISS_GAP_S = 4 * 3600    # ... and at least this much time (on M5 a 3 ATR move happens nearly every hour)


def normalize_ai_extras(raw: Dict) -> Dict:
    """Knowledge bank, trigger and learning options of an AI strategy. ValueError with a Swedish message."""
    kb = []
    for sec in (raw.get("knowledge") or [])[:MAX_SECTIONS + 1]:
        if not isinstance(sec, dict):
            continue
        title, text = str(sec.get("title") or "").strip()[:80], str(sec.get("text") or "").strip()
        if not text:
            continue
        if len(text) > MAX_SECTION_CHARS:
            raise ValueError(f"Kunskapsavsnittet '{title or 'utan namn'}' är för långt (max {MAX_SECTION_CHARS} tecken).")
        kb.append({"title": title or f"Avsnitt {len(kb) + 1}", "text": text})
    if len(kb) > MAX_SECTIONS:
        raise ValueError(f"Högst {MAX_SECTIONS} avsnitt i kunskapsbanken.")
    if sum(len(s["text"]) for s in kb) > MAX_KNOWLEDGE_CHARS:
        raise ValueError(f"Kunskapsbanken är för stor (max {MAX_KNOWLEDGE_CHARS} tecken totalt).")
    trig = raw.get("trigger") or "every_bar"
    if trig not in TRIGGERS:
        raise ValueError("trigger måste vara every_bar (varje stapel) eller events (vid händelser).")
    n = raw.get("lessons_in_prompt", 12)
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ValueError("lessons_in_prompt måste vara ett heltal 0–30.")
    if not 0 <= n <= 30:
        raise ValueError("lessons_in_prompt måste vara 0–30.")
    return {"knowledge": kb, "trigger": trig, "learn": bool(raw.get("learn", True)), "lessons_in_prompt": n,
            "screen": bool(raw.get("screen", True))}


# ---- market context ---------------------------------------------------------------
class Market:
    """Indicator/structure series over a bar list. All causal: index i only uses bars 0..i."""

    def __init__(self, bars: List[Dict]):
        self.bars = bars
        c = [b["close"] for b in bars]
        h, l = [b["high"] for b in bars], [b["low"] for b in bars]
        self.close, self.high, self.low = c, h, l
        self.ema20, self.ema50, self.ema200 = ema(c, 20), ema(c, 50), ema(c, 200)
        self.rsi = rsi(c, 14)
        self.atr = atr(bars, 14)
        self.sh, self.sl = _swings(h, l, 2)
        self.st = _structure(h, l, 2)
        self.h1 = _htf_structure(bars, 3600, 2)
        self.h4 = _htf_structure(bars, 4 * 3600, 2)

    def triggers(self, i: int) -> List[str]:
        """Why bar i is worth a look (trigger "events"): structure break, new or retested fair value gap, EMA 50 touch."""
        if i < 3:
            return []
        out = []
        c, h, l, a = self.close, self.high, self.low, (self.atr[i] or 0)
        if self.sh[i - 1] is not None and c[i] > self.sh[i - 1] >= c[i - 1]:
            out.append("strukturbrott upp (stängning över senaste swing high)")
        if self.sl[i - 1] is not None and c[i] < self.sl[i - 1] <= c[i - 1]:
            out.append("strukturbrott ner (stängning under senaste swing low)")
        if l[i] > h[i - 2] + 0.1 * a:
            out.append("ny lucka (FVG) uppåt")
        if h[i] < l[i - 2] - 0.1 * a:
            out.append("ny lucka (FVG) nedåt")
        lo_min, hi_max = math.inf, -math.inf  # lows/highs of the bars between the gap and bar i
        for j in range(i - 1, max(2, i - 30) - 1, -1):
            if j + 1 <= i - 1:
                lo_min, hi_max = min(lo_min, l[j + 1]), max(hi_max, h[j + 1])
            if l[j] > h[j - 2] and lo_min > l[j] and l[i] <= l[j]:
                out.append("priset tillbaka i en lucka (FVG) uppåt")
                break
            if h[j] < l[j - 2] and hi_max < h[j] and h[i] >= h[j]:
                out.append("priset tillbaka i en lucka (FVG) nedåt")
                break
        e, ep = self.ema50[i], self.ema50[i - 1]
        if e is not None and ep is not None and l[i] <= e <= h[i] and not (l[i - 1] <= ep <= h[i - 1]):
            out.append("priset rör EMA 50")
        return out


class Blind:
    """Hides the price level: every price is multiplied by a random factor (percent moves stay the same)."""

    def __init__(self, base: float, atr_value: float, seed: int):
        rnd = random.Random(seed)
        self.f = rnd.uniform(300, 4000) / base
        scaled_atr = max(atr_value * self.f, 1e-9)
        self.digits = max(0, min(6, 3 - math.floor(math.log10(scaled_atr))))

    def p(self, x: Optional[float]) -> Optional[float]:
        return None if x is None else round(x * self.f, self.digits)

    def un(self, x: float) -> float:
        return x / self.f


def min_rr_text(min_rr: float) -> str:
    """The reward/risk rule as the AI sees it: TP at least `min_rr` R away, and winners are not cut before that."""
    return (f"TP krävs och måste ligga minst {min_rr:g} R bort. Stäng inte en vinnande affär före {min_rr:g} R "
            f"(se resultat_nu_R) så länge planens ogiltig_om inte har inträffat – annars blir vinnarna mindre än "
            f"förlusterna. Ett mål i dollar i strategitexten ändrar inte det")


NO_LIMIT_TEXT = ("Inga limitordrar: köp inte under priset och sälj inte över det i väntan på en rekyl. Gå in direkt "
                 "eller med en stoppentry bortom en nivå (köp över, sälj under), så att priset först bekräftar riktningen – "
                 "en limitentry avvisas")


def sl_floor_text(min_sl_atr: float, atr_value: float, blind: Optional["Blind"] = None) -> str:
    """The SL floor as the AI sees it: in ATR and as a price distance (scaled like every price in a blind test)."""
    d = min_sl_atr * atr_value
    shown = blind.p(d) if blind else round(d, 6)
    return (f"SL måste ligga minst {min_sl_atr:g} ATR (≈ {shown:g} i pris) från entry, annars hoppas affären över. "
            f"Lägg den bortom en nivå som tål en normal swing – inte strax ovanför/under senaste veken")


def _tlabel(ts: int, blind: bool) -> str:
    d = datetime.fromtimestamp(ts, timezone.utc)
    return f"{WEEKDAYS[d.weekday()]} {d:%H:%M}" if blind else f"{d:%Y-%m-%d %H:%M}"


_LAB = {1.0: "upp (högre toppar och bottnar)", -1.0: "ner (lägre toppar och bottnar)", 0.0: "blandad", None: "okänd"}


def trend_dir(m: "Market", i: int, slope_bars: int = 5) -> int:
    """+1 up / -1 down / 0 unclear, by the same EMA 50/200 + slope reading as `trend_label`."""
    if i < slope_bars or i >= len(m.close):
        return 0
    e50, e200, prev = m.ema50[i], m.ema200[i], m.ema50[i - slope_bars]
    if e50 is None or e200 is None or prev is None:
        return 0
    return 1 if e50 > e200 and e50 > prev else -1 if e50 < e200 and e50 < prev else 0


def trend_label(m: "Market", i: int, slope_bars: int = 5) -> str:
    """The trend as a trader reads it off the chart: price against EMA 50/200 and which way EMA 50 slopes.
    (The swing structure - strictly higher highs AND higher lows - is 'mixed' most of the time on H1, which made the
    AI stay out of nearly every trade when told to follow the H1 trend.)"""
    c, e50, e200 = m.close[i], m.ema50[i], m.ema200[i]
    prev = m.ema50[i - slope_bars] if i >= slope_bars else None
    if e50 is None or prev is None:
        return "okänd (för lite historik)"
    rising, falling = e50 > prev, e50 < prev
    if e200 is not None:
        if c > e50 > e200 and rising:
            return "upp (pris över EMA 50 som ligger över EMA 200, EMA 50 stiger)"
        if c < e50 < e200 and falling:
            return "ner (pris under EMA 50 som ligger under EMA 200, EMA 50 faller)"
        if e50 > e200 and rising:
            return "upp men i rekyl (EMA 50 över EMA 200 och stiger, priset har dragit sig tillbaka)"
        if e50 < e200 and falling:
            return "ner men i rekyl (EMA 50 under EMA 200 och faller, priset har studsat upp)"
    elif c > e50 and rising:
        return "upp (pris över stigande EMA 50)"
    elif c < e50 and falling:
        return "ner (pris under fallande EMA 50)"
    return "sidled (inga tydliga EMA-signaler)"


def _is_missed(r: Dict) -> bool:
    return "missat-läge" in (r.get("tags") or []) or r.get("verdict") == "missat läge"


def format_lessons(rows: List[Dict], n: int) -> List[str]:
    """The lessons shown to the AI (rows newest first): at most `n`, of which at most a quarter come from missed-setup
    reviews. Those are written with hindsight and, left alone, crowd out what its real trades taught it."""
    out, missed_left = [], max(1, n // 4)
    for r in rows:
        if len(out) >= n:
            break
        if _is_missed(r):
            if missed_left <= 0:
                continue
            missed_left -= 1
        res = f"{r['result_r']:+.1f}R" if r.get("result_r") is not None else ""
        tags = ", ".join(r.get("tags") or [])
        head = " · ".join(x for x in (tags, res, r.get("verdict") or "") if x)
        out.append(f"[{head}] {r['lesson']}" if head else r["lesson"])
    return out


# ---- other timeframes: zoom out for direction and levels, zoom in for the entry ------------------------------
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
VIEW_ROWS = {"higher": 40, "lower": 30}
VIEW_HISTORY = 260  # bars per view the indicators are computed on (EMA 200 needs ~200)


def view_timeframes(tf: str) -> Dict[str, str]:
    """The timeframes shown next to the strategy's own: two higher ones (direction, levels) and one lower (entry)."""
    higher = {"M1": ["M15", "H1"], "M5": ["H1", "H4"], "M15": ["H1", "H4"], "M30": ["H4", "D1"],
              "H1": ["H4", "D1"], "H4": ["D1"], "D1": []}.get(tf, [])
    lower = {"M5": "M1", "M15": "M5", "M30": "M5", "H1": "M15", "H4": "H1", "D1": "H4"}.get(tf)
    out = {t: "higher" for t in higher}
    if lower:
        out[lower] = "lower"
    return out


def view_data(tf: str, kind: str, bars: List[Dict], now_ts: float, P, bl: bool) -> Optional[Dict]:
    """One extra timeframe as the AI sees it: its latest closed bars and where price is against its EMAs and swings.
    Only bars that had closed by `now_ts` (no look-ahead in the blind test)."""
    sec = TF_SECONDS[tf]
    closed = [b for b in bars if b["time"] + sec <= now_ts][-VIEW_HISTORY:]
    if len(closed) < 5:
        return None
    m = Market(closed)
    i = len(closed) - 1
    n = VIEW_ROWS[kind]
    return {
        "syfte": "riktning och viktiga nivåer" if kind == "higher" else "exakt entry",
        "trend": trend_label(m, i), "struktur": _LAB.get(m.st[i]), "ema50": P(m.ema50[i]), "ema200": P(m.ema200[i]),
        "senaste_swing_high": P(m.sh[i]), "senaste_swing_low": P(m.sl[i]), "atr14": P(m.atr[i]),
        "staplar": {"kolumner": ["tid_utc", "open", "high", "low", "close"],
                    "rader": [[_tlabel(b["time"], bl), P(b["open"]), P(b["high"]), P(b["low"]), P(b["close"])]
                              for b in closed[-n:]]},
    }


def decision_prompt(s: Dict, m: Market, i: int, *, bar_seconds: int, quote: Dict, position: Optional[Dict],
                    news: List[Dict], status: Dict, rules: Dict, lessons: List[str], reasons: List[str],
                    blind: Optional[Blind], symbol: str, other_exposure: bool = False,
                    views: Optional[Dict[str, List[Dict]]] = None, pending: Optional[Dict] = None,
                    plan: Optional[Dict] = None, recent: Optional[List[Dict]] = None) -> str:
    """The data the AI decides on at closed bar i (live and blind test). Prices in the blind test are scaled."""
    P = blind.p if blind else (lambda x: None if x is None else round(x, 6))
    bl = blind is not None
    b0 = max(0, i - BARS_SHOWN + 1)
    now_ts = m.bars[i]["time"] + bar_seconds
    ai = s["ai_strategy"]
    plist = [x for x in (position if isinstance(position, list) else [position]) if x]

    def shown(p):
        risk = abs(p["entry"] - p["sl0"]) or 1e-9
        px = m.close[i]
        open_r = ((px - p["entry"]) if p["side"] == "buy" else (p["entry"] - px)) / risk
        return {"riktning": "köp" if p["side"] == "buy" else "sälj", "entry": P(p["entry"]), "lot": p.get("volume"),
                "sl": P(p["sl"]), "tp": P(p.get("tp")), "resultat_nu_R": round(open_r, 2), "staplar_öppen": p.get("bars_held")}
    data = {
        "strategi": ai["instructions"],
        "kunskapsbank": [{"rubrik": k["title"], "text": k["text"]} for k in ai.get("knowledge") or []] or None,
        "lärdomar_från_tidigare_affärer": lessons or None,
        "instrument": "dolt (blindtest)" if bl else symbol,
        "tidsram": s["timeframe"],
        "tid_nu_utc": _tlabel(now_ts, bl),
        "varför_du_tillfrågas": reasons or ["ny stängd stapel"],
        "pris_nu": {"bid": P(quote["bid"]), "ask": P(quote["ask"])},
        "indikatorer": {"ema20": P(m.ema20[i]), "ema50": P(m.ema50[i]), "ema200": P(m.ema200[i]),
                        "rsi14": None if m.rsi[i] is None else round(m.rsi[i], 1), "atr14": P(m.atr[i])},
        "trend": trend_label(m, i),
        "struktur": {"senaste_swing_high": P(m.sh[i]), "senaste_swing_low": P(m.sl[i]), "denna_tidsram": _LAB.get(m.st[i]),
                     **({} if views else {"h1": _LAB.get(m.h1[i]), "h4": _LAB.get(m.h4[i])})},
        "andra_tidsramar": ({tf: v for tf, kind in view_timeframes(s["timeframe"]).items() if tf in (views or {})
                             for v in [view_data(tf, kind, views[tf], now_ts, P, bl)] if v} or None) if views else None,
        "senaste_staplar": {"kolumner": ["tid_utc", "open", "high", "low", "close"],
                            "rader": [[_tlabel(b["time"], bl), P(b["open"]), P(b["high"]), P(b["low"]), P(b["close"])]
                                      for b in m.bars[b0:i + 1]]},
        "min_position": shown(plist[0]) if len(plist) == 1 else None,
        "mina_positioner": [shown(p) for p in plist] if len(plist) > 1 else None,
        "min_väntande_entry": {"riktning": "köp" if pending["side"] == "buy" else "sälj", "typ": pending["kind"],
                               "entry": P(pending["entry"]), "sl": P(pending["sl"]), "tp": P(pending.get("tp")),
                               "staplar_kvar": pending.get("bars_left")} if pending else None,
        "min_plan": plan or None,
        "mina_senaste_beslut": recent or None,
        "annan_position_eller_order_på_kontot": other_exposure or None,
        "nyheter_närmaste_4h": news or None,
        "dagens_status": status,
        "regler": rules,
    }
    return json.dumps({k: v for k, v in data.items() if v is not None}, ensure_ascii=False)


def news_window(events: List[Dict], now_ts: float, blind: bool) -> List[Dict]:
    out = []
    for e in events:
        if now_ts - 1800 <= e["ts"] <= now_ts + 4 * 3600:
            out.append({"om_minuter": int((e["ts"] - now_ts) // 60), "valuta": e["currency"], "påverkan": e["impact"],
                        "titel": e["title"]} if blind else
                       {"tid_utc": _tlabel(e["ts"], False), "valuta": e["currency"], "påverkan": e["impact"],
                        "titel": e["title"]})
    return out[:10]


def parse_json(text: str) -> Dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        d = {}
    return d if isinstance(d, dict) else {}


def parse_decision(text: str) -> Optional[Dict]:
    d = parse_json(text)
    if d.get("action") not in ("buy", "sell", "close", "move_sl", "hold"):
        return None
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
    vb = num(d.get("giltig_staplar"))
    raw = d.get("plan")
    if isinstance(raw, dict):
        plan = {k: str(raw.get(k) or "")[:300] for k in ("ogiltig_om", "mål", "hantering") if str(raw.get(k) or "").strip()} or None
    else:
        plan = {"hantering": str(raw)[:300]} if isinstance(raw, str) and raw.strip() else None
    return {"action": d["action"], "sl": num(d.get("sl")), "tp": num(d.get("tp")), "entry": num(d.get("entry")),
            "valid_bars": max(1, min(PENDING_MAX_BARS, int(vb))) if vb else PENDING_BARS, "plan": plan,
            "reason": str(d.get("reason") or "")[:300], "analysis": str(d.get("analysis") or "")[:2000]}


# ---- self-review -------------------------------------------------------------------
REVIEW_SYSTEM = """Du granskar en avslutad affär som en AI-trader gjorde, för att den ska bli bättre. Du får beslutet
(motivering och analys när den gick in), utfallet i R (1R = risken vid SL), hur långt priset gick för och emot (MFE/MAE i
R) och staplarna före, under och en stund efter affären. Skilj på ett dåligt beslut och otur: en bra affär kan förlora
och en dålig kan vinna. Leta efter det som går att göra bättre nästa gång: entry (för tidigt/sent, mot trenden,
ingen bekräftelse), SL (för nära strukturen, för långt bort), TP (för ambitiöst, för snålt), hantering, eller att
låta bli. Lärdomen ska gälla generellt – inga priser, datum eller instrumentnamn.
Svara ENDAST med JSON: {"verdict": "bra beslut" | "dåligt beslut" | "otur" | "tur",
"tags": ["2–4 korta etiketter, t.ex. mot-trenden, sl-för-nära, bra-entry, sen-entry, tp-för-långt"],
"lesson": "1–3 meningar på svenska: vad den ska göra annorlunda (eller fortsätta göra) och när"}"""

MISSED_SYSTEM = """Du granskar ett läge där en AI-trader valde att AVVAKTA, men där priset direkt efteråt gjorde en
stor rörelse (minst 3 ATR) åt ett håll utan att först gå emot särskilt mycket – en affär som hade fungerat. Du får
motiveringen den gav, staplarna före och efter och åt vilket håll rörelsen gick. Målet är att den ska TA fler sådana
affärer, inte att lägga till fler villkor: ett krav på "mer bekräftelse" som aldrig blir uppfyllt kostar lika mycket som
en förlust. Avgör om läget gick att se i förväg. Om ja: beskriv den tidigaste rimliga entryn – vilket tecken i
staplarna som räckte, eller en väntande entry ("köp om priset bryter över den senaste toppen") som hade fyllts – och
var SL hade legat. SL ska ligga bortom den swing som skyddade affären så att den tål en normal rekyl – minst ungefär
1 ATR från entryn, aldrig "strax ovanför/under" senaste stapeln eller veken. Rörelsen gick med den högre tidsramens
trend. Om det verkligen var omöjligt att veta: säg det kort, då ska den inte ändra sig. Föreslå aldrig att den ska
vänta på ytterligare bekräftelse. Inga priser, datum eller instrumentnamn i lärdomen.
Svara ENDAST med JSON: {"verdict": "missat läge" | "rätt att avstå",
"tags": ["2–4 korta etiketter, t.ex. missat-läge, för-sträng, tidig-entry, väntande-entry"],
"lesson": "1–3 meningar på svenska: vilket tecken som räcker för att gå in nästa gång (eller varför det var rätt att avstå)"}"""

SUMMARY_SYSTEM = """Du sammanfattar ett test av en tradingstrategi för ägaren, som vill hitta strategier som tjänar
pengar och inte vill läsa mycket. Du får strategin, statistik för inlärningsdelen och testdelen (testdelen är den som
räknas: ny data), antal affärer per vecka, beslut, ett urval av motiveringar när den avstod, affärer och varningar.
Var ärlig: under 30 affärer i testdelen räcker inte för att säga att något fungerar. Förklara på enkel svenska.
Svara ENDAST med JSON:
{"verdict": "fortsätt" | "justera" | "släng" | "för lite data",
 "headline": "en kort mening, max 12 ord",
 "summary": "2–4 meningar: hur det gick och varför",
 "few_trades_because": "en mening om varför det blev så få affärer, eller null om antalet var bra",
 "suggestions": ["1–3 konkreta ändringar att testa härnäst"],
 "revised_instructions": "för AI-strategier: hela instruktionstexten omskriven med förslagen inbakade, annars null",
 "changes": {"risk.tp_r": 1.5}  (för regelstrategier: fält att ändra, t.ex. risk.sl_atr, risk.tp_r, filters.hours_from, params.x; annars {})}"""

SCREEN_SYSTEM = """Du förgranskar marknadsläget åt en AI-trader som inte har någon öppen position. Du får samma data som
den. Avgör bara om det finns något som kan vara ett läge enligt strategin och som är värt att bedöma noga just nu.
Vid tveksamhet: ja. Svara ENDAST med JSON: {"look": true | false}"""

# fast models for the pre-screen, per AI (None = no pre-screen: every bar goes to the main model)
SCREEN_MODELS = {"claude": "haiku", "codex": None}


def screen_model(provider: str, models: Optional[List[Dict]] = None) -> Optional[str]:
    m = SCREEN_MODELS.get(provider)
    if m or provider != "codex":
        return m
    ids = [x.get("id") or "" for x in models or []]
    return next((i for i in ids if "luna" in i or "mini" in i), None)  # the smallest ChatGPT model the CLI lists


def parse_screen(text: str) -> Optional[bool]:
    d = parse_json(text or "")
    return d["look"] if isinstance(d.get("look"), bool) else None


CONSOLIDATE_SYSTEM = """Du får lärdomar som en AI-trader skrev efter sina affärer, med resultat i R. Sammanfatta dem
till högst 10 principer som den ska följa framöver. Väg in hur ofta något återkommer och vad som faktiskt gav plus
eller minus; strunta i enstaka fall som ser ut som slump. Konkret och kort, inga priser eller datum.
Svara ENDAST med JSON: {"principles": ["en mening per princip, på svenska"]}"""


def review_prompt(t: Dict, bars: List[Dict], blind: Optional[Blind]) -> str:
    P = blind.p if blind else (lambda x: None if x is None else round(x, 6))
    bl = blind is not None
    spreads = sorted(b["spread"] for b in bars if b.get("spread"))
    spread = spreads[len(spreads) // 2] if spreads else None
    return json.dumps({
        "priser": ("Staplarna är bid-priser. Köp fylls och sälj stängs på ask = bid + spread"
                   + (f" (spread ≈ {P(spread):g})" if spread else "") + ", så en köpstopp kan fyllas och en "
                   "säljs SL nås fast stapelns high ligger strax under nivån. Det är inget fel i fyllnaden."),
        "beslut": {"riktning": "köp" if t["side"] == "buy" else "sälj", "tid": _tlabel(t["time"], bl),
                   "varför_tillfrågad": t.get("reasons"), "motivering": t.get("reason"), "analys": t.get("analysis"),
                   "plan": t.get("plan")},
        "nivåer": {"entry": P(t["entry"]), "sl": P(t["sl0"]), "tp": P(t.get("tp"))},
        "utfall": {"stängning": t["exit_reason"], "tid": _tlabel(t["exit_time"], bl), "resultat_R": t.get("r"),
                   "mfe_R": t.get("mfe_r"), "mae_R": t.get("mae_r")},
        "staplar": {"kolumner": ["tid_utc", "open", "high", "low", "close"],
                    "rader": [[_tlabel(b["time"], bl), P(b["open"]), P(b["high"]), P(b["low"]), P(b["close"])] for b in bars]},
    }, ensure_ascii=False)


def parse_review(text: str) -> Optional[Dict]:
    d = parse_json(text)
    lesson = str(d.get("lesson") or "").strip()
    if not lesson:
        return None
    tags = [str(x)[:30] for x in (d.get("tags") or []) if str(x).strip()][:4]
    verdict = str(d.get("verdict") or "")[:20] or None
    return {"lesson": lesson[:600], "tags": tags, "verdict": verdict}


def excursion(t: Dict, bars: List[Dict]) -> Dict:
    """Max favourable/adverse excursion of a trade in R over the bars it was open."""
    risk = abs(t["entry"] - t["sl0"]) or 1e-9
    if not bars:
        return {"mfe_r": 0.0, "mae_r": 0.0}
    if t["side"] == "buy":
        fav, adv = max(b["high"] for b in bars) - t["entry"], t["entry"] - min(b["low"] for b in bars)
    else:
        fav, adv = t["entry"] - min(b["low"] for b in bars), max(b["high"] for b in bars) - t["entry"]
    return {"mfe_r": round(max(fav, 0) / risk, 2), "mae_r": round(max(adv, 0) / risk, 2)}


# ---- blind test -------------------------------------------------------------------
class Cancelled(Exception):
    pass


TEST_CHUNKS = 4       # the test part runs as this many independent pieces at once (it no longer learns)
SCREEN_SECS, SCREEN_PASS = 4, 0.35  # a fast pre-screen call, and the share of bars it passes on (rough)


def estimate_calls(s: Dict, bars: List[Dict], start: int, bar_seconds: int, train_share: float = 0.5,
                   screen: bool = False, chunks: int = TEST_CHUNKS) -> Dict:
    """Rough number of AI calls a test makes: decisions without a position, plus ~25 % for bars with a position
    open and the reviews after trades. Shown before a test starts, with the time it takes."""
    m = Market(bars)
    trig = s["ai_strategy"].get("trigger", "every_bar")
    hb = max(1, HEARTBEAT_S // max(bar_seconds, 1))
    n, last = 0, -10 ** 9
    for i in range(start, len(bars) - 1):
        if trig == "every_bar" or m.triggers(i) or i - last >= hb:
            n, last = n + 1, i
    calls = round(n * 1.25)
    per = (SCREEN_SECS + SCREEN_PASS * SECS_PER_CALL) * 1.1 if screen else SECS_PER_CALL * 1.25  # per bar the AI looks at
    secs = n * train_share * per + n * (1 - train_share) * per / max(1, chunks)  # learning in order, test in parallel
    return {"decisions": n, "bars": max(0, len(bars) - 1 - start), "calls": round(n * (1 + SCREEN_PASS) * 1.1) if screen else calls,
            "minutes": max(1, round(secs / 60)), "screen": screen, "parallel": chunks}


def run_blind_test(s: Dict, bars: List[Dict], *, start: int, bar_seconds: int, spec: Dict, spread: float,
                   profit: Callable[[str, float, float, float], float], ask: Callable[[str, str], str],
                   tz: str, max_lot: float, daily_loss_limit: float, split_ts: int, max_calls: Optional[int] = None,
                   start_lessons: List[str], news: Optional[List[Dict]] = None,
                   news_blocked: Optional[Callable[[float], Optional[Dict]]] = None, blind: bool = True,
                   learn: bool = True, seed: int = 0, symbol: str = "",
                   save_lesson: Optional[Callable[[Dict], None]] = None,
                   progress: Optional[Callable[[Dict], None]] = None,
                   cancel: Optional[threading.Event] = None, paused: Optional[threading.Event] = None,
                   views: Optional[Dict[str, List[Dict]]] = None,
                   screen: Optional[Callable[[str, str], str]] = None, capital: Optional[float] = None,
                   margin: Optional[Callable[[str, float, float], float]] = None) -> Dict:
    """Trade `bars` with the AI, one closed bar at a time. ask(prompt, system) -> text. Calls are split between the
    learning part (before split_ts) and the frozen test part in proportion to their length; when a part's budget is
    spent the rest of it is skipped (open positions still run to SL/TP)."""
    from .agents import AI_DECIDE_SYSTEM
    ai_cfg = s["ai_strategy"]
    digits = spec.get("digits", 2)
    m = Market(bars)
    n = len(bars)
    a0 = next((x for x in m.atr[start:] if x), None) or (bars[start]["high"] - bars[start]["low"]) or 1.0
    bl = Blind(bars[start]["close"], a0, seed) if blind else None
    news = sorted(news or [], key=lambda e: e["ts"])
    view_times = {vtf: [b["time"] for b in vbars] for vtf, vbars in (views or {}).items()}
    # the higher timeframe whose trend a missed move must follow to be reviewed (hindsight lessons against the trend
    # taught it to buy in downtrends); without other timeframes the strategy's own EMA 50/200 trend
    htf = next((t for t, k in view_timeframes(s["timeframe"]).items() if k == "higher" and (views or {}).get(t)), None)
    htf_m = Market(views[htf]) if htf else None
    news_ts = [e["ts"] for e in news]
    hb = max(1, HEARTBEAT_S // max(bar_seconds, 1))
    split_i = next((i for i in range(start, n) if bars[i]["time"] >= split_ts), n - 1)
    share = (split_i - start) / max(1, n - 1 - start)
    if max_calls is None:  # the normal case: the whole period, however many calls it takes
        budget = {"train": math.inf, "test": math.inf}
    else:
        budget = {"train": max(1, round(max_calls * share)) if split_i > start else 0}
        budget["test"] = max(0, max_calls - budget["train"])
    shown_budget = {k: (None if v == math.inf else v) for k, v in budget.items()}  # JSON has no infinity
    used = {"train": 0, "test": 0}
    reached = {"train": None, "test": None}  # bar time where a part's budget ran out
    trades: List[Dict] = []
    pending: List[Dict] = []        # closed trades waiting to be reviewed
    run_lessons: List[Dict] = []
    principles: List[str] = []
    decisions = {"buy": 0, "sell": 0, "close": 0, "move_sl": 0, "hold": 0, "unreadable": 0, "failed": 0, "screened": 0,
                 "pending": 0, "filled": 0, "expired": 0}
    screens = {"calls": 0}
    skipped = {"session": 0, "news": 0, "daily_limit": 0, "size": 0, "rr": 0, "margin": 0, "sl": 0, "limit": 0}
    min_rr = float(s["risk"].get("min_rr") or 0)
    min_sl_atr = float(s["risk"].get("min_sl_atr") or 0)
    no_limit = bool(s["risk"].get("no_limit"))
    bal = float(capital or 0)       # the cash it trades with (capital mode); the test part starts again from `capital`
    busted: Optional[int] = None    # when the cash ran out
    recent: List[Dict] = []         # its own latest decisions, shown in the next prompt
    vol_min = float(spec.get("volume_min") or 0.01)

    def mg(side: str, vol: float, px: float) -> float:
        return margin(side, vol, px) if margin else 0.0

    def account(px_buy: float, px_sell: float) -> Dict:
        """Balance, equity and free margin with open positions valued at these prices (bid for buys, ask for sells)."""
        open_pnl = sum(profit(p["side"], p["volume"], p["entry"], px_buy if p["side"] == "buy" else px_sell) for p in ps)
        used = sum(mg(p["side"], p["volume"], p["entry"]) for p in ps)
        return {"saldo": round(bal, 2), "eget_kapital": round(bal + open_pnl, 2), "marginal": round(used, 2),
                "fri_marginal": round(bal + open_pnl - used, 2)}
    day_pnl: Dict[str, float] = {}
    ps: List[Dict] = []  # open positions (several when the strategy allows adding: each has its own SL/TP)
    pend: Optional[Dict] = None  # a pending entry: buy/sell when the price reaches a level within a few bars
    max_pos = max(1, min(10, int((s.get("filters") or {}).get("max_positions") or 1)))
    last_ask = -10 ** 9
    last_msg = ""
    feed: List[Dict] = []  # what happened, newest last: shown like a chat while the test runs

    def note(kind: str, text: str, ts: int, action: Optional[str] = None, **extra):
        feed.append({"t": ts, "kind": kind, "action": action, "text": text[:400], **extra})
        del feed[:-FEED_KEEP]
    consolidated = False
    from zoneinfo import ZoneInfo
    z = ZoneInfo(tz)

    def day_of(ts):
        return datetime.fromtimestamp(ts, z).strftime("%Y-%m-%d")

    def sp(b):
        return b.get("spread") or spread

    def close(pos: Dict, price: float, why: str, i: int, ts: int):
        nonlocal bal
        pnl = round(profit(pos["side"], pos["volume"], pos["entry"], price), 2)
        risk_px = abs(pos["entry"] - pos["sl0"]) or 1e-9
        r = ((price - pos["entry"]) if pos["side"] == "buy" else (pos["entry"] - price)) / risk_px
        t = {**pos, "exit": round(price, digits), "exit_time": ts, "exit_i": i, "pnl": pnl, "exit_reason": why,
             "r": round(r, 2), **excursion(pos, bars[pos["bar"]:i + 1])}
        trades.append(t)
        note("trade", f"{'Köp' if t['side'] == 'buy' else 'Sälj'} stängd ({why}): {t['r']:+.2f} R, {pnl:+.2f} USD", ts,
             phase=t["phase"], r=t["r"])
        day_pnl[day_of(ts)] = day_pnl.get(day_of(ts), 0.0) + pnl
        bal += pnl
        t["balance"] = round(bal, 2) if capital is not None else None
        if learn and t["phase"] == "train":
            pending.append(t)
        ps.remove(pos)

    def close_all(nb: Dict, why: str, i: int):
        for pos in list(ps):
            close(pos, nb["open"] + (sp(nb) if pos["side"] == "sell" else 0), why, i, nb["time"])

    def call(system: str, prompt: str, part: str) -> Optional[str]:
        if paused is not None and paused.is_set():
            report(i, "train" if i < split_i else "test")
            while paused.is_set() and not (cancel is not None and cancel.is_set()):
                time.sleep(0.5)
            report(i, "train" if i < split_i else "test")
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        used[part] += 1
        try:
            return ask(prompt, system)
        except Exception as e:  # one failed call never ends the test
            decisions["failed"] += 1
            log.warning("blind test AI call failed: %s", e)
            return None

    def lessons_now(phase: str) -> List[str]:
        k = ai_cfg.get("lessons_in_prompt", 12)
        if phase == "test" and principles:
            return start_lessons[:k] + principles
        return start_lessons[:k] + format_lessons(run_lessons[::-1], k)

    def review(t: Dict, part: str):
        lo = max(0, t["bar"] - 30)
        hi = min(n, t["exit_i"] + REVIEW_AFTER + 1)
        window = bars[lo:hi][-140:]
        text = call(REVIEW_SYSTEM, review_prompt(t, window, bl), part)
        rv = parse_review(text or "")
        if rv:
            row = dict(rv, result_r=t["r"])
            run_lessons.append(row)
            note("lesson", rv["lesson"], bars[min(i, n - 1)]["time"], r=t["r"])
            t["lesson"] = rv["lesson"]
            if save_lesson:
                save_lesson(row)

    holds: List[Dict] = []            # avvakta without a position, checked MISS_AHEAD bars later
    hold_samples: List[str] = []      # a spread of reasons it gave for staying out (for the summary)
    rnd_holds = random.Random(seed + 1)
    missed = {"found": 0, "reviewed": 0, "against_trend": 0}
    last_miss = -10 ** 9

    def with_trend(h: Dict, side: str) -> bool:
        if htf_m is not None:
            k = bisect.bisect_right(view_times[htf], bars[h["i"]]["time"] + bar_seconds - TF_SECONDS[htf]) - 1
            d = trend_dir(htf_m, k) if k >= 0 else 0
        else:
            d = trend_dir(m, h["i"])
        return d == (1 if side == "buy" else -1)

    def missed_move(h: Dict) -> Optional[str]:
        """'buy'/'sell' when a big move started right after this hold (and a stop would have survived)."""
        i0, a = h["i"], (m.atr[h["i"]] or a0)
        c0 = m.close[i0]
        hi = lo = c0
        for j in range(i0 + 1, min(n, i0 + 1 + MISS_AHEAD)):
            hi, lo = max(hi, m.high[j]), min(lo, m.low[j])
            if hi - c0 >= MISS_MOVE_ATR * a and c0 - lo < MISS_ADVERSE_ATR * a:
                return "buy"
            if c0 - lo >= MISS_MOVE_ATR * a and hi - c0 < MISS_ADVERSE_ATR * a:
                return "sell"
            if hi - c0 >= MISS_ADVERSE_ATR * a and c0 - lo >= MISS_ADVERSE_ATR * a:
                return None  # chopped both ways: no clean setup was missed
        return None

    def review_missed(h: Dict, side: str):
        nonlocal last_miss
        last_miss = h["i"]
        lo, hi = max(0, h["i"] - 40), min(n, h["i"] + MISS_AHEAD + 1)
        P = bl.p if bl else (lambda x: round(x, 6))
        data = {"motivering_när_den_avstod": h["reason"], "varför_tillfrågad": h["reasons"],
                "rörelsen_efteråt": "uppåt" if side == "buy" else "nedåt",
                "stapeln_då_den_avstod": _tlabel(bars[h["i"]]["time"], bl is not None),
                "staplar": {"kolumner": ["tid_utc", "open", "high", "low", "close"],
                            "rader": [[_tlabel(x["time"], bl is not None), P(x["open"]), P(x["high"]), P(x["low"]), P(x["close"])]
                                      for x in bars[lo:hi]]}}
        rv = parse_review(call(MISSED_SYSTEM, json.dumps(data, ensure_ascii=False), "train") or "")
        missed["reviewed"] += 1
        if rv:
            row = dict(rv, result_r=None, tags=(["missat-läge"] + [t for t in rv["tags"] if t != "missat-läge"])[:4])
            run_lessons.append(row)
            note("lesson", f"Missat läge ({'uppåt' if side == 'buy' else 'nedåt'}): {rv['lesson']}", bars[min(i, n - 1)]["time"])
            if save_lesson:
                save_lesson(row)

    def consolidate():
        nonlocal consolidated, principles
        consolidated = True
        if not learn or len(run_lessons) < 3:
            return
        text = call(CONSOLIDATE_SYSTEM, json.dumps({"lärdomar": format_lessons(run_lessons, 200)}, ensure_ascii=False),
                    "train" if used["train"] < budget["train"] else "test")
        d = parse_json(text or "")
        principles = [str(x)[:300] for x in (d.get("principles") or []) if str(x).strip()][:10]
        if principles:
            note("info", "Inlärningen klar – principer som gäller i testdelen: " + " · ".join(principles), bars[i]["time"])

    def report(i: int, phase: str):
        if progress:
            tr = [t for t in trades if t["phase"] == "train"]
            te = [t for t in trades if t["phase"] == "test"]
            progress({"done": i - start, "total": n - 1 - start, "phase": phase, "calls": used, "budget": shown_budget,
                      "trades": {"train": len(tr), "test": len(te)},
                      "wins": {"train": sum(t["pnl"] > 0 for t in tr), "test": sum(t["pnl"] > 0 for t in te)},
                      "r": {"train": round(sum(t["r"] for t in tr), 2), "test": round(sum(t["r"] for t in te), 2)},
                      "net": {"train": round(sum(t["pnl"] for t in tr), 2), "test": round(sum(t["pnl"] for t in te), 2)},
                      "lessons": len(run_lessons), "last": last_msg, "bar_time": bars[i]["time"], "feed": list(feed),
                      "open": None if not ps else {"side": ps[0]["side"], "phase": ps[0]["phase"], "count": len(ps)},
                      "paused": bool(paused is not None and paused.is_set())})

    def open_pos(side: str, entry: float, sl_d: Optional[float], tp_d: Optional[float], at: int, ts: int, phase: str,
                 d: Dict, reasons: List[str], kind: str = "market") -> bool:
        """Opens a position at `entry` on bar `at` (the same checks for a market entry and a filled pending one)."""
        if ps and ps[0]["side"] == side and len(ps) >= max_pos:
            return False  # already as many as allowed in this direction
        if ps and ps[0]["side"] != side:
            for pos in list(ps):
                close(pos, entry, "Vändning", at, ts)  # the new side's fill price is the old side's exit
        if news_blocked and news_blocked(ts):
            skipped["news"] += 1
            return False
        a_now = m.atr[min(at, n - 1) - 1] or a0
        if sl_d is None or (side == "buy" and sl_d >= entry) or (side == "sell" and sl_d <= entry):
            sl_d = levels(s, side, entry, a_now, digits)["sl"]  # same fallback as live
        if min_sl_atr > 0 and abs(entry - sl_d) + 1e-12 < min_sl_atr * a_now:  # a stop inside the normal noise
            skipped["sl"] += 1
            note("info", f"Hoppade över: SL bara {abs(entry - sl_d) / a_now:.1f} ATR bort (minst {min_sl_atr:g} ATR)", ts, phase=phase)
            return False
        tp = tp_d if tp_d is not None and ((side == "buy" and tp_d > entry) or (side == "sell" and tp_d < entry)) else None
        if min_rr > 0:  # the strategy's floor for reward vs. risk: no target, or too close a target = no trade
            rr = abs(tp - entry) / (abs(entry - sl_d) or 1e-9) if tp is not None else 0.0
            if rr + 1e-9 < min_rr:
                skipped["rr"] += 1
                note("info", f"Hoppade över: TP {'saknas' if tp is None else f'bara {rr:.1f} R'} (minst {min_rr:g} R)", ts, phase=phase)
                return False
        loss_per_lot = abs(profit(side, 1.0, entry, sl_d))
        vol = volume(s, loss_per_lot, spec, max_lot)
        if capital is not None and margin and vol > 0:
            acc = account(entry, entry)
            if mg(side, vol, entry) > acc["fri_marginal"]:
                skipped["margin"] += 1
                note("info", f"Hoppade över: marginalen räcker inte ({mg(side, vol, entry):.0f} USD behövs, "
                             f"{acc['fri_marginal']:.0f} USD fritt)", ts, phase=phase)
                return False
        today = day_pnl.get(day_of(ts), 0.0)
        at_stake = sum(max(0.0, -profit(p["side"], p["volume"], p["entry"], p["sl"])) for p in ps)
        if vol <= 0 or loss_per_lot * vol > daily_loss_limit + today - at_stake + 1e-9:
            skipped["size" if vol <= 0 else "daily_limit"] += 1
            return False
        ps.append({"side": side, "volume": vol, "entry": round(entry, digits), "sl": round(sl_d, digits),
                   "sl0": round(sl_d, digits), "tp": None if tp is None else round(tp, digits), "time": ts,
                   "bar": at, "bars_held": 0, "phase": phase, "reason": d["reason"], "analysis": d["analysis"],
                   "reasons": reasons, "risk": round(loss_per_lot * vol, 2), "added": len(ps), "entry_type": kind,
                   "plan": d.get("plan")})
        return True

    cancelled = False
    i = start
    try:
        for i in range(start, n - 1):
            b, nb = bars[i], bars[i + 1]
            phase = "train" if i < split_i else "test"
            if (i - start) % 500 == 0:
                report(i, phase)
            if phase == "test" and not consolidated:
                consolidate()
                if capital is not None:
                    bal = float(capital)  # the test part starts again from the same capital
            bs = sp(b)
            if pend and i > pend["bar"]:
                buy = pend["side"] == "buy"
                lo, hi = (b["low"] + bs, b["high"] + bs) if buy else (b["low"], b["high"])  # buys fill at ask
                o, e = (b["open"] + bs if buy else b["open"]), pend["entry"]
                stop = pend["kind"] == "stop"
                hit = (hi >= e if buy == stop else lo <= e)
                if hit:
                    # a gap past the level fills at the open (worse for a stop, better for a limit)
                    px = (max(e, o) if buy else min(e, o)) if stop else (min(e, o) if buy else max(e, o))
                    p0 = pend
                    pend = None
                    if open_pos(p0["side"], px, p0["sl"], p0["tp"], i, b["time"], phase, p0, p0["reasons"], p0["kind"]):
                        decisions["filled"] += 1
                        # SL can be hit in the bar that filled it; TP only after a stop entry (the move through the
                        # level carries on to it). A limit fill and its TP lie on opposite sides of the open, and the
                        # bar can't tell which came first - counting the TP would be optimistic.
                        ps[-1]["fresh"] = "sl" if p0["kind"] == "limit" else True
                        note("info", f"Väntande {'köp' if buy else 'sälj'} ({p0['kind']}) fylldes", b["time"], phase=phase)
                elif i >= pend["until"]:
                    decisions["expired"] += 1
                    note("info", f"Väntande {'köp' if buy else 'sälj'} gick ut utan att fyllas", b["time"], phase=phase)
                    pend = None
            # SL/TP inside this bar (SL first when both are hit: pessimistic, like the backtest)
            for pos in list(ps):
                fresh = pos.pop("fresh", False) if i == pos["bar"] else None
                if i < pos["bar"] or fresh is False:
                    continue
                buy = pos["side"] == "buy"
                lo, hi = (b["low"], b["high"]) if buy else (b["low"] + bs, b["high"] + bs)
                if (buy and lo <= pos["sl"]) or (not buy and hi >= pos["sl"]):
                    close(pos, pos["sl"], "SL", i, b["time"])
                elif pos["tp"] and fresh != "sl" and ((buy and hi >= pos["tp"]) or (not buy and lo <= pos["tp"])):
                    close(pos, pos["tp"], "TP", i, b["time"])
            if capital is not None and margin and ps:
                # stop out: equity at the bar's worst price for the open positions vs. the margin they use
                buy = ps[0]["side"] == "buy"
                worst = b["low"] if buy else b["high"] + bs
                in_use = sum(mg(p["side"], p["volume"], p["entry"]) for p in ps)
                eq = lambda px: bal + sum(profit(p["side"], p["volume"], p["entry"], px) for p in ps)  # noqa: E731
                if eq(worst) <= STOP_OUT * in_use:
                    p0 = b["close"] + (0 if buy else bs)
                    slope = (eq(p0 + 1) - eq(p0)) or 1e-9
                    px = p0 + (STOP_OUT * in_use - eq(p0)) / slope  # where equity hit the stop-out level
                    px = min(max(px, b["low"] + (0 if buy else bs)), b["high"] + (0 if buy else bs))
                    for pos in list(ps):
                        close(pos, px, "Stop out", i, b["time"])
                    note("info", "Stop out: eget kapital föll till hälften av marginalen", b["time"], phase=phase)
            if capital is not None and not ps and not pend and (bal <= 0 or (margin and mg("buy", vol_min, b["close"]) > bal)):
                busted = b["time"]
                note("info", f"Kassan är slut ({bal:.2f} USD) – testet stannar här", b["time"], phase=phase)
                report(i, phase)
                break
            for pos in ps:
                pos["bars_held"] = i - pos["bar"] + 1
            # reviews of trades that closed REVIEW_AFTER bars ago (learning part only)
            while pending and pending[0]["exit_i"] + REVIEW_AFTER <= i and used["train"] < budget["train"] + 20:
                review(pending.pop(0), "train")
            while holds and holds[0]["i"] + MISS_AHEAD <= i:
                h = holds.pop(0)
                side = missed_move(h)
                if side and not with_trend(h, side):
                    missed["against_trend"] = missed.get("against_trend", 0) + 1
                    side = None
                if side:
                    missed["found"] += 1
                    if (learn and h["i"] < split_i and missed["reviewed"] < MISS_MAX
                            and h["i"] - last_miss >= max(MISS_GAP, MISS_GAP_S // max(bar_seconds, 1))
                            and used["train"] < budget["train"] + 20):
                        review_missed(h, side)
            if used[phase] >= budget[phase]:
                if reached[phase] is None:
                    reached[phase] = b["time"]
                continue
            now_ts = b["time"] + bar_seconds
            reasons = (["öppen position"] if len(ps) == 1 else [f"{len(ps)} öppna positioner"]) if ps else []
            if ai_cfg.get("trigger") == "events":
                reasons += m.triggers(i)
                if not reasons and i - last_ask < hb:
                    continue
                reasons = reasons or ["rutinkoll (inget särskilt har hänt på ett tag)"]
            if not ps and not in_session(s, now_ts, tz):
                skipped["session"] += 1
                continue
            today = day_pnl.get(day_of(now_ts), 0.0)
            if not ps and today <= -daily_loss_limit:
                skipped["daily_limit"] += 1
                continue
            last_ask = i
            q = {"bid": b["close"], "ask": b["close"] + bs}
            k = bisect.bisect_left(news_ts, now_ts - 1800)
            nw = news_window(news[k:k + 40], now_ts, blind)
            status = {"pnl": round(today, 2)} if daily_loss_limit >= 1e11 else {
                "pnl": round(today, 2), "kvar_av_forlustgrans": round(daily_loss_limit + today, 2), "låst": today <= -daily_loss_limit}
            if capital is not None:
                status.update(account(b["close"], b["close"] + bs), startkapital=capital)
            rules = {"lotstorlek": s["risk"]["lot"] if s["risk"]["sizing"] == "fixed"
                     else f"risk {s['risk']['risk_usd']} USD per affär",
                     **({"max_positioner_samtidigt": max_pos} if max_pos > 1 else {}),
                     **({"minsta_vinst_risk": min_rr_text(min_rr)} if min_rr > 0 else {}),
                     **({"minsta_sl_avstånd": sl_floor_text(min_sl_atr, m.atr[i] or a0, bl)} if min_sl_atr > 0 else {}),
                     **({"ingångar": NO_LIMIT_TEXT} if no_limit else {})}
            seen = {}
            for vtf, vbars in (views or {}).items():  # the other timeframes up to now (closed bars only)
                k = bisect.bisect_right(view_times[vtf], now_ts - TF_SECONDS[vtf])
                seen[vtf] = vbars[max(0, k - VIEW_HISTORY):k]
            shown_pend = dict(pend, bars_left=pend["until"] - i) if pend else None
            prompt = decision_prompt(s, m, i, bar_seconds=bar_seconds, quote=q, position=ps, news=nw, status=status, views=seen,
                                     pending=shown_pend, rules=rules, recent=recent[-RECENT_SHOWN:] or None,
                                     plan=(ps[-1].get("plan") if ps else (pend or {}).get("plan")), lessons=lessons_now(phase), reasons=reasons, blind=bl, symbol=symbol)
            if screen is not None and not ps and not pend and ai_cfg.get("screen", True):
                # a fast model first: is there anything here worth the main model's time? (doubt = yes)
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                screens["calls"] += 1
                try:
                    look = parse_screen(screen(prompt, SCREEN_SYSTEM))
                except Exception as e:
                    log.warning("blind test screen failed: %s", e)
                    look = None
                if look is False:
                    decisions["screened"] += 1
                    holds.append({"i": i, "reason": "förgranskning: inget läge", "reasons": reasons})
                    if (i - start) % 20 == 0:
                        report(i, phase)
                    continue
            text = call(AI_DECIDE_SYSTEM, prompt, phase)
            if text is None:
                report(i, phase)
                continue
            d = parse_decision(text)
            if not d:
                decisions["unreadable"] += 1
                report(i, phase)
                continue
            decisions[d["action"]] += 1
            recent.append({"tid": _tlabel(now_ts, bl is not None), "beslut": d["action"], "motivering": d["reason"][:200]})
            del recent[:-RECENT_SHOWN]
            if d.get("plan") and ps and d["action"] in ("hold", "move_sl"):
                for pos in ps:  # it may revise the plan while in the trade (it has to say why in its reason)
                    pos["plan"] = d["plan"]
            unb = (lambda x: None if x is None else bl.un(x)) if bl else (lambda x: x)
            sl_d, tp_d = unb(d["sl"]), unb(d["tp"])
            last_msg = f"{d['action']}: {d['reason']}"
            note("ai", d["reason"], now_ts, d["action"], phase=phase, why=reasons)
            report(i, phase)
            if d["action"] == "hold":
                if not ps and not pend:
                    holds.append({"i": i, "reason": d["reason"], "reasons": reasons})
                    if len(hold_samples) < 60:  # reservoir sample: a spread over the whole test
                        hold_samples.append(d["reason"])
                    else:
                        j = rnd_holds.randrange(decisions["hold"])
                        if j < 60:
                            hold_samples[j] = d["reason"]
                continue
            if d["action"] == "close":
                close_all(nb, "AI stängde", i + 1)
                pend = None  # also drops a pending entry
                continue
            if d["action"] == "move_sl":
                for pos in ps if sl_d is not None else []:  # every position, only ever tighter
                    tighter = sl_d > pos["sl"] if pos["side"] == "buy" else sl_d < pos["sl"]
                    valid = sl_d < b["close"] if pos["side"] == "buy" else sl_d > b["close"] + bs
                    if tighter and valid:
                        pos["sl"] = round(sl_d, digits)
                continue
            side = d["action"]
            pend = None  # a new decision replaces an earlier pending entry
            e_d = unb(d.get("entry"))
            now_px = b["close"] + (bs if side == "buy" else 0)
            if e_d is not None and abs(e_d - now_px) > 0.05 * (m.atr[i] or a0):
                # "buy/sell when the price gets to X": above the price a buy is a stop, below it a limit (and vice versa)
                kind = "stop" if (e_d > now_px) == (side == "buy") else "limit"
                if kind == "limit" and no_limit:  # the strategy only takes entries the price has confirmed
                    skipped["limit"] += 1
                    note("info", "Hoppade över: limitentry (strategin tillåter bara direkt eller stopp)", now_ts, phase=phase)
                    continue
                if sl_d is not None and ((side == "buy" and sl_d >= e_d) or (side == "sell" and sl_d <= e_d)):
                    sl_d = None  # the opener falls back to the strategy's stop
                pend = {"side": side, "kind": kind, "entry": round(e_d, digits), "sl": sl_d, "tp": tp_d, "bar": i, "plan": d.get("plan"),
                        "until": i + d["valid_bars"], "reason": d["reason"], "analysis": d["analysis"], "reasons": reasons}
                decisions["pending"] += 1
                note("info", f"Väntande {'köp' if side == 'buy' else 'sälj'} ({kind}) i {d['valid_bars']} staplar", now_ts, phase=phase)
                continue
            open_pos(side, nb["open"] + (sp(nb) if side == "buy" else 0), sl_d, tp_d, i + 1, nb["time"], phase, d, reasons)
        if not consolidated:
            consolidate()
    except Cancelled:
        cancelled = True
    last = bars[min(i + 1, n - 1)]
    for pos in list(ps):
        close(pos, last["close"] + (spread if pos["side"] == "sell" else 0), "Slut på testet", min(i + 1, n - 1), last["time"])
    if not cancelled:  # trades that closed near the end of the learning part still teach something
        for t in pending[:5]:
            if used["train"] < budget["train"] + 20:
                review(t, "train")
    tr = [t for t in trades if t["phase"] == "train"]
    te = [t for t in trades if t["phase"] == "test"]
    warnings = []
    if len(te) < 30:
        warnings.append(f"Bara {len(te)} affärer i testdelen – under 30 säger resultatet nästan ingenting. "
                        "Kör en längre period.")
    for part, label in (("train", "inlärningsdelen"), ("test", "testdelen")):
        if reached[part]:
            warnings.append(f"Anropsbudgeten för {label} tog slut {datetime.fromtimestamp(reached[part], timezone.utc):%Y-%m-%d} "
                            "– resten av den delen hoppades över.")
    st_tr, st_te = _stats(tr, capital or 10_000.0), _stats(te, capital or 10_000.0)
    if capital is not None:
        for st in (st_tr, st_te):
            st["start_balance"], st["end_balance"] = capital, round(capital + st["net"], 2)
    if busted:
        warnings.append(f"Kassan tog slut {datetime.fromtimestamp(busted, timezone.utc):%Y-%m-%d} – resten av perioden "
                        "handlades inte.")
    if st_tr["count"] >= 10 and st_te["count"] >= 5 and (st_tr["expectancy_r"] or 0) > 0 >= (st_te["expectancy_r"] or 0):
        warnings.append("Plus i inlärningsdelen men inte i testdelen – det den lärde sig höll inte på ny data.")
    keep = ("entry_type", "plan", "balance", "bars_held", "side", "volume", "entry", "sl0", "sl", "tp", "time", "exit", "exit_time", "pnl", "r", "risk", "exit_reason",
            "phase", "reason", "analysis", "reasons", "mfe_r", "mae_r", "lesson")
    return {
        "status": "cancelled" if cancelled else "done",
        "period": {"from": bars[start]["time"], "to": bars[-1]["time"], "split": bars[split_i]["time"] if split_i < n else None},
        "train": st_tr, "test": st_te,
        "calls": used, "budget": shown_budget, "decisions": decisions, "skipped": skipped,
        "trades": [{k: t.get(k) for k in keep} for t in trades[::-1]][:400],
        "lessons": run_lessons, "principles": principles, "feed": feed, "hold_samples": hold_samples,
        "missed": missed, "kind": "blind", "screens": screens["calls"], "capital": capital, "busted": busted,
        "blind": blind, "warnings": warnings,
    }


# ---- summary and comparison (Labb) ------------------------------------------------------
def weeks(result: Dict, part: str) -> float:
    p = result.get("period") or {}
    a, b, split = p.get("from"), p.get("to"), p.get("split")
    if not a or not b:
        return 0.0
    if part == "test":
        a = split or a
    elif part == "train":
        b = split or b
    return max((b - a) / (7 * 86400), 1 / 7)


def summary_prompt(strategy: Dict, result: Dict) -> str:
    st = {k: strategy.get(k) for k in ("name", "template", "symbol", "timeframe", "params", "risk", "filters", "rules")}
    if strategy.get("ai_strategy"):
        st["instruktioner"] = strategy["ai_strategy"].get("instructions")
        st["kunskapsbank"] = [k.get("title") for k in strategy["ai_strategy"].get("knowledge") or []]
    holds = result.get("hold_samples") or [f["text"] for f in result.get("feed") or [] if f.get("action") == "hold"][:60]
    return json.dumps({
        "strategi": st, "typ": "blindtest med AI" if result.get("kind", "blind") == "blind" else "backtest av fasta regler",
        "obs": ("Blindtest: AI:n såg omskalade priser (dolt instrument), så prisnivåer i motiveringarna är inte de "
                "riktiga – kommentera inte dem." if result.get("blind") else None),
        "inlärningsdel": result.get("train"), "testdel": result.get("test"),
        "affärer_per_vecka": {k: round(result[k]["count"] / weeks(result, k), 2) for k in ("train", "test") if result.get(k)},
        "beslut": result.get("decisions"), "missade_lägen": result.get("missed"),
        "motiveringar_när_den_avstod": holds[:60],
        "affärer": [{k: t.get(k) for k in ("phase", "side", "r", "exit_reason", "reason")} for t in (result.get("trades") or [])[:40]],
        "principer": result.get("principles"), "varningar": result.get("warnings"),
    }, ensure_ascii=False, default=str)


def parse_summary(text: str) -> Optional[Dict]:
    d = parse_json(text)
    if d.get("verdict") not in ("fortsätt", "justera", "släng", "för lite data"):
        return None
    ch = d.get("changes") if isinstance(d.get("changes"), dict) else {}
    ch = {k: v for k, v in ch.items() if isinstance(k, str) and len(k.split(".")) == 2
          and k.split(".")[0] in ("risk", "filters", "params") and isinstance(v, (int, float)) and not isinstance(v, bool)}
    rev = d.get("revised_instructions")
    return {"verdict": d["verdict"], "headline": str(d.get("headline") or "")[:120], "summary": str(d.get("summary") or "")[:900],
            "few_trades_because": (str(d["few_trades_because"])[:300] if d.get("few_trades_because") else None),
            "suggestions": [str(x)[:300] for x in (d.get("suggestions") or [])][:3],
            "revised_instructions": str(rev)[:4000] if isinstance(rev, str) and len(rev.strip()) >= 20 else None,
            "changes": ch}


def backtest_as_run(bt: Dict, split_ts: int) -> Dict:
    """A rule strategy's backtest in the same shape as a blind test, so the Labb can list and compare both."""
    trades = []
    for t in bt["trades"][::-1]:
        trades.append({**t, "phase": "train" if t["time"] < split_ts else "test",
                       "r": round(t["pnl"] / t["risk"], 2) if t.get("risk") else None})
    tr = [t for t in trades if t["phase"] == "train"]
    te = [t for t in trades if t["phase"] == "test"]
    return {"kind": "backtest", "status": "done",
            "period": {"from": bt["from"], "to": bt["to"], "split": split_ts},
            "train": _stats(tr, 10_000.0), "test": _stats(te, 10_000.0),
            "calls": {"train": 0, "test": 0}, "budget": {"train": None, "test": None}, "decisions": {},
            "skipped": bt["stats"].get("skipped"), "trades": trades[::-1][:400], "lessons": [], "principles": [],
            "feed": [], "blind": False, "warnings": bt.get("warnings") or []}


# ---- faster blind test: the learning part in order, the frozen test part in parallel chunks ------------------
CHUNK_WARMUP = 400    # bars before a chunk so its indicators and structure are ready


def run_blind_test_fast(s: Dict, bars: List[Dict], *, start: int, split_ts: int, chunks: int = TEST_CHUNKS,
                        progress: Optional[Callable[[Dict], None]] = None, cancel: Optional[threading.Event] = None,
                        start_lessons: Optional[List[str]] = None, max_calls: Optional[int] = None, **kw) -> Dict:
    """Same test, shorter wait: the learning part must run bar by bar (each lesson feeds the next decisions), but the
    test part is frozen - its decisions don't depend on each other except through an open position - so it is split
    into `chunks` pieces that run at the same time, each starting flat with the learnt principles."""
    n = len(bars)
    split_i = next((i for i in range(start, n) if bars[i]["time"] >= split_ts), n - 1)
    if max_calls is not None or chunks <= 1 or n - 1 - split_i < chunks * 20:
        return run_blind_test(s, bars, start=start, split_ts=split_ts, progress=progress, cancel=cancel,
                              start_lessons=start_lessons or [], max_calls=max_calls, **kw)
    lock = threading.Lock()
    parts: Dict[str, Dict] = {}
    total = n - 1 - start

    def emit():
        if not progress:
            return
        with lock:
            ps = list(parts.items())
        if not ps:
            return
        tr = dict(ps[0][1]) if ps[0][0] == "train" else {}
        tests = [p for k, p in ps if k != "train"]
        sum2 = lambda key, part: sum((p.get(key) or {}).get(part, 0) for _, p in ps)  # noqa: E731
        feed = sorted([f for _, p in ps for f in p.get("feed") or []], key=lambda f: f["t"])[-FEED_KEEP:]
        progress({
            "done": min(total, sum(p.get("done", 0) for _, p in ps)), "total": total,
            "phase": "test" if tests else "train",
            "calls": {"train": sum2("calls", "train"), "test": sum2("calls", "test")}, "budget": {"train": None, "test": None},
            "trades": {"train": sum2("trades", "train"), "test": sum2("trades", "test")},
            "wins": {"train": sum2("wins", "train"), "test": sum2("wins", "test")},
            "r": {"train": round(sum2("r", "train"), 2), "test": round(sum2("r", "test"), 2)},
            "net": {"train": round(sum2("net", "train"), 2), "test": round(sum2("net", "test"), 2)},
            "lessons": tr.get("lessons", 0) if tr else sum(p.get("lessons", 0) for _, p in ps),
            "last": (feed[-1]["text"] if feed else ""), "bar_time": max((p.get("bar_time") or 0) for _, p in ps),
            "feed": feed, "paused": any(p.get("paused") for _, p in ps), "chunks": len(tests),
            "open": next((p.get("open") for _, p in ps if p.get("open")), None),
        })

    def track(key):
        def cb(p):
            with lock:
                parts[key] = p
            emit()
        return cb

    # 1. the learning part, in order
    train = run_blind_test(s, bars[:split_i + 1], start=start, split_ts=bars[split_i]["time"] + 1, progress=track("train"),
                           cancel=cancel, start_lessons=start_lessons or [], **kw)
    if train["status"] == "cancelled":
        return dict(train, period={"from": bars[start]["time"], "to": bars[-1]["time"], "split": bars[split_i]["time"]})
    frozen = list(train.get("principles") or []) + list(start_lessons or [])

    # 2. the frozen test part, in pieces at the same time
    edges = [split_i + (n - 1 - split_i) * k // chunks for k in range(chunks + 1)]
    from concurrent.futures import ThreadPoolExecutor
    test_kw = dict(kw, learn=False)

    def piece(k):
        a, b = edges[k], edges[k + 1]
        lo = max(0, a - CHUNK_WARMUP)
        return run_blind_test(s, bars[lo:b + 1], start=a - lo, split_ts=bars[a]["time"], progress=track(f"test{k}"),
                              cancel=cancel, start_lessons=frozen, **dict(test_kw, seed=kw.get("seed", 0) + k + 1))
    with ThreadPoolExecutor(max_workers=chunks) as ex:
        results = list(ex.map(piece, range(chunks)))

    # 3. one result, as if it had run in one go
    trades = [t for t in train["trades"] if t["phase"] == "train"] + [t for r in results for t in r["trades"] if t["phase"] == "test"]
    trades.sort(key=lambda t: t["time"], reverse=True)
    tr = [t for t in trades if t["phase"] == "train"]
    te = [t for t in trades if t["phase"] == "test"]
    add = lambda key: {k: sum((r.get(key) or {}).get(k, 0) for r in [train] + results) for k in (train.get(key) or {})}  # noqa: E731
    capital = kw.get("capital")
    st_tr, st_te = _stats(tr, capital or 10_000.0), _stats(te, capital or 10_000.0)
    if capital is not None:
        for st in (st_tr, st_te):
            st["start_balance"], st["end_balance"] = capital, round(capital + st["net"], 2)
    warnings = [w for r in [train] + results for w in r.get("warnings") or [] if w.startswith("Kassan")][:1]
    if len(te) < 30:
        warnings.append(f"Bara {len(te)} affärer i testdelen – under 30 säger resultatet nästan ingenting. Kör en längre period.")
    if st_tr["count"] >= 10 and st_te["count"] >= 5 and (st_tr["expectancy_r"] or 0) > 0 >= (st_te["expectancy_r"] or 0):
        warnings.append("Plus i inlärningsdelen men inte i testdelen – det den lärde sig höll inte på ny data.")
    cancelled = any(r["status"] == "cancelled" for r in results)
    return dict(
        train, status="cancelled" if cancelled else "done",
        period={"from": bars[start]["time"], "to": bars[-1]["time"], "split": bars[split_i]["time"]},
        train=st_tr, test=st_te, trades=trades[:400],
        calls={"train": train["calls"]["train"], "test": sum(r["calls"]["test"] for r in results)},
        decisions=add("decisions"), skipped=add("skipped"), screens=train.get("screens", 0) + sum(r.get("screens", 0) for r in results),
        feed=sorted([f for r in [train] + results for f in r.get("feed") or []], key=lambda f: f["t"])[-FEED_KEEP:],
        hold_samples=(train.get("hold_samples") or [])[:40] + [h for r in results for h in (r.get("hold_samples") or [])][:20],
        warnings=warnings, parallel=chunks,
    )
