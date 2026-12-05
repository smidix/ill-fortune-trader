"""Minimal MCP server (stdio, JSON-RPC 2.0) that gives the AI assistant its trading tools.

Started by the Claude Code / Codex CLI as a child process. Every tool is a call to the bridge's own
REST API on localhost, so orders go through the same TradeGate and rules as the app's buttons - the AI
has no other way to reach the broker.

Standalone on purpose (no package imports): the CLIs start it by file path.
    python mcp_server.py            read-only tools
    python mcp_server.py --trading  also place / modify / close / cancel
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL = "2025-06-18"
HERE = Path(__file__).resolve().parent


def _load_env() -> Dict[str, str]:
    """Read the bridge's .env (KEY=VALUE lines) without extra dependencies. Real env wins."""
    out: Dict[str, str] = {}
    f = HERE.parent / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    out.update({k: v for k, v in os.environ.items() if k.startswith("BRIDGE_")})
    return out


ENV = _load_env()
BASE = (ENV.get("BRIDGE_SELF_URL") or "http://127.0.0.1:8000").rstrip("/")
# A short-lived token from the bridge (scoped read-only or trading); the master key only for manual testing.
KEY = os.environ.get("BRIDGE_MCP_TOKEN") or ENV.get("BRIDGE_API_KEY", "")


_local = threading.local()  # the bridge itself runs tools for the realtime voice with a per-call scoped token


def call(method: str, path: str, body: Optional[Dict] = None, query: Optional[Dict] = None, timeout: int = 30) -> Any:
    url = BASE + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {getattr(_local, 'key', None) or KEY}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())
        except Exception:
            detail = {"message": str(e)}
        raise ToolError(detail.get("message") or detail.get("detail") or str(detail), detail.get("error"))


class ToolError(Exception):
    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.code = code


# ---- tools ------------------------------------------------------------------
Tool = Tuple[str, str, Dict, Callable[[Dict], Any], bool]  # name, description, schema, fn, writes

SYMBOL = {"type": "string", "description": "Symbol, t.ex. XAUUSD eller BTCUSD."}
SIDE = {"type": "string", "enum": ["buy", "sell"]}
ORDER_PROPS = {
    "symbol": SYMBOL,
    "side": SIDE,
    "kind": {"type": "string", "enum": ["market", "limit", "stop"], "default": "market"},
    "price": {"type": "number", "description": "Pris för limit/stop. Utelämna för market."},
    "volume": {"type": "number", "description": "Lot, max enligt reglerna (normalt 0.10)."},
    "sl": {"type": "number", "description": "Stop loss (krävs)."},
    "tp": {"type": "number", "description": "Take profit (valfritt)."},
}


def _order_body(a: Dict) -> Dict:
    body = {k: a.get(k) for k in ("symbol", "side", "kind", "price", "volume", "sl", "tp")}
    body["kind"] = body["kind"] or "market"
    body["comment"] = "ai"
    return body


def _candles(a: Dict) -> Dict:
    count = max(10, min(int(a.get("count") or 120), 2000))
    rows = call("GET", "/candles", query={"symbol": a["symbol"], "timeframe": a.get("timeframe") or "M15", "count": count})
    # compact: [time, open, high, low, close]
    return {"symbol": a["symbol"], "timeframe": a.get("timeframe") or "M15", "columns": ["time_utc", "o", "h", "l", "c"],
            "rows": [[r["time"], r["open"], r["high"], r["low"], r["close"]] for r in rows]}


def _bt_body(a: Dict) -> Dict:
    b = {"strategy": a["config"], "bars": int(a.get("bars") or 3000)}
    for k in ("date_from", "date_to", "spread_mult", "max_lot", "daily_loss_limit", "oos_share"):
        if a.get(k) is not None:
            b[k] = a[k]
    return b


def _backtest(a: Dict) -> Dict:
    d = call("POST", "/strategies/backtest", _bt_body(a), timeout=600)
    d["trades"] = d["trades"][:15]  # keep the answer small; stats cover the rest
    d.pop("equity", None)
    return d


def _sweep(a: Dict) -> Dict:
    d = call("POST", "/strategies/sweep", dict(_bt_body(a), grid=a.get("grid") or {}), timeout=900)
    d["results"] = d["results"][:25]
    return d


BT_PROPS = {
    "config": {"type": "object"},
    "bars": {"type": "integer", "minimum": 200, "maximum": 5000, "description": "Senaste N staplarna (om inget datum)"},
    "date_from": {"type": "string", "description": "YYYY-MM-DD – hela historiken från MT5, t.ex. 2020-01-01"},
    "date_to": {"type": "string", "description": "YYYY-MM-DD (standard: idag)"},
    "spread_mult": {"type": "number", "minimum": 0.5, "maximum": 5, "description": "1.5 = stresstest med 50 % högre spread"},
    "max_lot": {"type": "number", "description": "Agentens max lot (standard: ingen, strategins egen storlek – reglerna för manuell handel gäller inte strategier)"},
    "daily_loss_limit": {"type": "number", "description": "Agentens dagliga förlustgräns i USD (standard: ingen)"},
    "oos_share": {"type": "number", "minimum": 0.1, "maximum": 0.5, "description": "Andel i slutet som hålls utanför (out-of-sample)"},
}


AI_TEST_PROPS = {
    "strategy_id": {"type": "integer", "description": "Sparad AI-strategi (dess lärdomar används och kan tas in efteråt)"},
    "config": {"type": "object", "description": "Eller en osparad strategi (mallen ai)"},
    "date_from": {"type": "string", "description": "YYYY-MM-DD"},
    "date_to": {"type": "string", "description": "YYYY-MM-DD (standard: idag)"},
    "train_share": {"type": "number", "minimum": 0.2, "maximum": 0.8, "description": "Andel i början där den lär sig (standard 0.5)"},
    "max_calls": {"type": "integer", "minimum": 10, "maximum": 20000, "description": "Valfritt tak för AI-anrop. Utelämna: hela perioden körs"},
    "blind": {"type": "boolean", "description": "Dölj instrument, datum och prisnivå (standard true)"},
    "learn": {"type": "boolean", "description": "Skriv lärdomar i inlärningsdelen (standard true)"},
    "model": {"type": "string", "description": "Modell (t.ex. haiku för snabbare/billigare, standard: inställningarna)"},
    "effort": {"type": "string", "enum": ["low", "medium", "high"]},
    "max_lot": {"type": "number"}, "daily_loss_limit": {"type": "number"},
}


def _ai_test_body(a: Dict) -> Dict:
    b = {k: a[k] for k in ("strategy_id", "date_from", "date_to", "train_share", "max_calls", "blind", "learn", "model",
                          "effort", "max_lot", "daily_loss_limit") if a.get(k) is not None}
    if a.get("config"):
        b["strategy"] = a["config"]
    return b


def _ai_test_get(rid: int) -> Dict:
    d = call("GET", f"/ai-tests/{rid}")
    res = d.get("result") or {}
    if res.get("trades"):
        res["trades"] = res["trades"][:20]
    (d.get("params") or {}).pop("strategy", None)
    return d


def _journal(a: Dict) -> Dict:
    d = call("GET", "/journal", query={"days": a.get("days") or 30})
    d["trades"] = d["trades"][:200]
    return d


TOOLS: List[Tool] = [
    ("get_overview", "Konto (saldo, equity, demo/riktigt), öppna positioner, väntande ordrar och dagens regelstatus "
     "(dagens P/L, kvarvarande förlustutrymme, om handeln är låst, regelgränser).",
     {"type": "object", "properties": {}}, lambda a: dict(call("GET", "/snapshot"), partial_take_profits=call("GET", "/tp-plans")),
     False),
    ("get_price", "Aktuellt bid/ask för en symbol.",
     {"type": "object", "properties": {"symbol": SYMBOL}, "required": ["symbol"]},
     lambda a: call("GET", "/tick", query={"symbol": a["symbol"]}), False),
    ("get_candles", "Historiska candles (OHLC). Tider i UTC-sekunder.",
     {"type": "object", "properties": {
         "symbol": SYMBOL,
         "timeframe": {"type": "string", "enum": ["M1", "M5", "M15", "M30", "H1", "H4", "D1"], "default": "M15"},
         "count": {"type": "integer", "minimum": 10, "maximum": 2000, "default": 120}},
      "required": ["symbol"]}, _candles, False),
    ("get_symbol_spec", "Kontraktsstorlek, punktstorlek, minsta lot och stoppnivå för en symbol.",
     {"type": "object", "properties": {"symbol": SYMBOL}, "required": ["symbol"]},
     lambda a: call("GET", f"/symbols/{a['symbol']}"), False),
    ("get_journal", "Stängda affärer de senaste N dagarna med ägarens journalanteckningar per affär "
     "(setup, känsla 1-5, regelbrott, fritext). Använd för att analysera tidigare trades, mönster och misstag.",
     {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30}}},
     lambda a: _journal(a), False),
    ("add_journal_note", "Lägg till en anteckning (och valfritt setup) på en stängd affär i journalen. Bara när ägaren "
     "ber om det. position_id kommer från get_journal.",
     {"type": "object", "properties": {"position_id": {"type": "integer"}, "note": {"type": "string"},
                                       "setup": {"type": "string"}}, "required": ["position_id", "note"]},
     lambda a: call("POST", f"/journal/{int(a['position_id'])}/note", {"note": a["note"], "setup": a.get("setup")}), False),
    ("get_rule_events", "Senaste händelser från regelmotorn (avvisade ordrar, lås, lagda ordrar).",
     {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30}}},
     lambda a: call("GET", "/rules/events", query={"limit": a.get("limit") or 30}), False),
    ("preview_order", "Provkör en order mot reglerna utan att skicka den. Visar risk vid SL eller vilken regel som stoppar.",
     {"type": "object", "properties": ORDER_PROPS, "required": ["symbol", "side", "volume", "sl"]},
     lambda a: call("POST", "/orders/preview", _order_body(a)), False),
    ("place_order", "Lägg en order hos mäklaren. Går genom regelmotorn: SL krävs, max lot, max en position/order, "
     "daglig förlustgräns. Avvisas ordern får du tillbaka regelns meddelande.",
     {"type": "object", "properties": ORDER_PROPS, "required": ["symbol", "side", "volume", "sl"]},
     lambda a: call("POST", "/orders", _order_body(a)), True),
    ("modify_position", "Ändra SL/TP på en öppen position. SL kan inte tas bort eller flyttas längre bort.",
     {"type": "object", "properties": {"ticket": {"type": "integer"}, "sl": {"type": "number"}, "tp": {"type": "number"}},
      "required": ["ticket", "sl"]},
     lambda a: call("PATCH", f"/positions/{int(a['ticket'])}", {"sl": a.get("sl"), "tp": a.get("tp")}), True),
    ("close_position", "Stäng en öppen position till marknadspris.",
     {"type": "object", "properties": {"ticket": {"type": "integer"}}, "required": ["ticket"]},
     lambda a: call("POST", f"/positions/{int(a['ticket'])}/close"), True),
    ("close_partial", "Stäng en del av en öppen position (volume = antal lot att stänga).",
     {"type": "object", "properties": {"ticket": {"type": "integer"}, "volume": {"type": "number"}},
      "required": ["ticket", "volume"]},
     lambda a: call("POST", f"/positions/{int(a['ticket'])}/close", {"volume": a["volume"]}), True),
    ("set_partial_take_profits", "Sätt delmål (TP1, TP2, ...) som var och en stänger en del av positionen när priset nås. "
     "Positionens vanliga TP är slutmålet för resten. breakeven=true flyttar SL till entry efter TP1. "
     "Tom lista tar bort delmålen.",
     {"type": "object", "properties": {
         "ticket": {"type": "integer"},
         "levels": {"type": "array", "maxItems": 3, "items": {"type": "object", "properties": {
             "price": {"type": "number"}, "volume": {"type": "number"}}, "required": ["price", "volume"]}},
         "breakeven": {"type": "boolean", "default": False}},
      "required": ["ticket", "levels"]},
     lambda a: call("PUT", f"/positions/{int(a['ticket'])}/tp-plan",
                    {"levels": a["levels"], "breakeven": bool(a.get("breakeven"))}), True),
    # ---- strategies & agents (automatic trading) ----
    ("get_strategy_options", "Strategimallar med parametrar, syntaxen för egna regler (mall 'custom'), mallen 'ai' "
     "(AI:n beslutar själv efter en strategibeskrivning), symboler, tidsramar och ägarens sparade konton (login).",
     {"type": "object", "properties": {}}, lambda a: call("GET", "/strategies/templates"), False),
    ("list_strategies", "Alla sparade strategier med inställningar.",
     {"type": "object", "properties": {}}, lambda a: call("GET", "/strategies"), False),
    ("backtest_strategy", "Backtesta en strategi (samma fält som save_strategy) mot historiken med samma regler som live: "
     "spread per stapel från MT5 (spread_mult för stresstest), nyhetsfilter, handelstider, väntetid, stängningstid, "
     "daglig förlustgräns. Med date_from/date_to hämtas hela perioden från MT5 (t.ex. 2020–2025, även M1). Svaret har "
     "statistik för hela perioden, in-sample mot out-of-sample (split), förväntan i R, varningar (för få affärer, "
     "datan börjar senare än begärt, saknad nyhetsdata, överanpassning) och de senaste affärerna. Inte för mallen 'ai'.",
     {"type": "object", "properties": BT_PROPS, "required": ["config"]}, lambda a: _backtest(a), False),
    ("optimize_strategy", "Parametersvep: backtesta alla kombinationer av grid (max 60) på samma data och rangordna efter "
     "out-of-sample-förväntan i R, så vinnaren inte bara är den som passar historiken bäst. grid: {\"params.fast\": [9, 12], "
     "\"risk.tp_r\": [1.5, 2, 3], \"filters.hours_from\": [8, 9]}. Samma övriga fält som backtest_strategy.",
     {"type": "object", "properties": dict(BT_PROPS, grid={"type": "object"}), "required": ["config", "grid"]},
     lambda a: _sweep(a), False),
    ("get_news_calendar", "Ekonomisk kalender (ForexFactory): kommande och nyss publicerade nyheter med valuta, påverkan "
     "(high/medium/low), prognos och föregående. Med symbol bara valutorna som rör den (guld och krypto = USD). "
     "Använd innan affärer och för strategiernas nyhetsfilter (filters.news).",
     {"type": "object", "properties": {"symbol": SYMBOL, "days": {"type": "integer", "minimum": 1, "maximum": 31, "default": 7},
                                       "impact": {"type": "string", "enum": ["low", "medium", "high"], "default": "medium"}}},
     lambda a: call("GET", "/news", query={"symbol": a.get("symbol"), "days": a.get("days") or 7,
                                          "impact": a.get("impact") or "medium"}), False),
    ("save_strategy", "Skapa eller uppdatera en strategi. config: {name, template (ema_cross|rsi_reversion|breakout|asia_sweep|custom|ai), "
     "symbol, timeframe, params, risk: {atr_period, sl_atr, tp_atr, sizing: fixed|risk, lot, risk_usd}, "
     "filters: {hours_from, hours_to, weekdays [0=mån], close_on_opposite, max_positions (agentens max samtidiga positioner, 1–10, standard 1), "
     "close_hour (stäng öppna positioner kl X svensk tid, 0 = av), cooldown_bars (minst så många staplar mellan affärer), "
     "news: {enabled, before, after (minuter), impact: high|medium}}, ai_filter: {enabled, provider, instructions}, "
     "risk kan även ha sl_mode: atr|swing (SL bortom lägsta/högsta av senaste swing_bars staplarna + sl_buffer_atr × ATR – "
     "oftast närmare än ATR-SL så liten risk räcker till minsta lot) och tp_r (TP i R, t.ex. 2 = dubbla SL-avståndet). "
     "Mallen asia_sweep: Asia-svep + CHOCH med H1-bias, SL vid svepets extrempunkt. "
     "rules: {long, short, exit_long, exit_short} (custom), ai_strategy: {provider, instructions, knowledge: [{title, text}] "
     "(kunskapsbank, max 20 avsnitt), trigger: every_bar|events, learn: true|false, lessons_in_prompt: 0–30} (ai)}. "
     "Utelämna strategy_id för en ny. Sparade strategier syns under fliken Agenter. Använd när ägaren vill skapa, "
     "sätta upp eller starta en strategi (en strategi som bara backtestats finns inte i appen).",
     {"type": "object", "properties": {"strategy_id": {"type": "integer"}, "config": {"type": "object"}}, "required": ["config"]},
     lambda a: call("PUT", f"/strategies/{int(a['strategy_id'])}", a["config"]) if a.get("strategy_id")
     else call("POST", "/strategies", a["config"]), True),
    ("list_agents", "Agenter (strategi kopplad till konto): status, öppna positioner, senaste affärer och händelser.",
     {"type": "object", "properties": {}}, lambda a: {"agents": call("GET", "/agents"),
                                                      "events": call("GET", "/agents/events", query={"limit": 30})}, False),
    ("create_agent", "Skapa en agent: koppla en strategi till ett sparat konto (login från get_strategy_options). Skapas "
     "avstängd. Valfritt: name, och config = {limits: {max_lot, max_positions, max_daily_loss, max_total_loss} (USD; "
     "agentens egna regler i stället för reglerna för manuell handel; agenten stoppar sig själv vid förlustgränserna), ai: {provider: "
     "claude|codex, model} (används av AI-filter och AI-styrda strategier)}.",
     {"type": "object", "properties": {"strategy_id": {"type": "integer"}, "login": {"type": "integer"},
                                       "name": {"type": "string"}, "config": {"type": "object"}},
      "required": ["strategy_id", "login"]},
     lambda a: call("POST", "/agents", {"strategy_id": int(a["strategy_id"]), "login": int(a["login"]),
                                        "name": a.get("name"), "config": a.get("config")}), True),
    ("update_agent", "Ändra en befintlig agent: name, strategy_id (byt strategi) och/eller config = {limits: {max_lot, "
     "max_positions, max_daily_loss, max_total_loss}, ai: {provider, model}} – samma fält som create_agent. Utelämnade "
     "fält lämnas orörda. Starta/stoppa görs med set_agent_enabled, och byte av konto kräver att agenten är stoppad.",
     {"type": "object", "properties": {"agent_id": {"type": "integer"}, "name": {"type": "string"},
                                       "strategy_id": {"type": "integer"}, "config": {"type": "object"}},
      "required": ["agent_id"]},
     lambda a: call("PATCH", f"/agents/{int(a['agent_id'])}",
                    {k: a[k] for k in ("name", "strategy_id", "config") if a.get(k) is not None}), True),
    ("set_agent_enabled", "Starta (true) eller stoppa (false) en agent. Bara när ägaren uttryckligen ber om det.",
     {"type": "object", "properties": {"agent_id": {"type": "integer"}, "enabled": {"type": "boolean"}},
      "required": ["agent_id", "enabled"]},
     lambda a: call("PATCH", f"/agents/{int(a['agent_id'])}", {"enabled": bool(a["enabled"])}), True),
    # ---- AI strategies: blind tests and lessons ----
    ("estimate_ai_test", "Uppskatta hur många AI-beslut ett blindtest av en AI-strategi behöver för perioden (utan "
     "granskningar och öppna positioner inräknade) och ungefär hur många minuter det tar. Samma fält som start_ai_test.",
     {"type": "object", "properties": AI_TEST_PROPS}, lambda a: call("POST", "/ai-tests/estimate", _ai_test_body(a), timeout=300), False),
    ("start_ai_test", "Starta ett BLINDTEST av en AI-strategi (mallen ai) i bakgrunden: AI:n handlar historiken stapel för "
     "stapel utan att se framtiden, med dolt instrument, dolda datum och omskalade priser. Första delen (train_share) "
     "handlar och lär den (lärdomar efter varje affär), sedan kondenseras lärdomarna till principer och fryses; testdelen "
     "visar om det håller. En regelstrategi backtestas i stället (på sekunder) och kan jämföras med AI-strategierna. "
     "Ange strategy_id (sparad) eller config. Upp till 3 tester samtidigt. Returnerar testets id – följ med get_ai_test.",
     {"type": "object", "properties": AI_TEST_PROPS, "required": ["date_from"]},
     lambda a: call("POST", "/ai-tests", _ai_test_body(a), timeout=300), False),
    ("get_ai_test", "Status och resultat för ett blindtest: progress under körning; när klart statistik för inlärningsdelen "
     "(train) och testdelen (test), principer, lärdomar, varningar och de senaste affärerna med AI:ns motivering.",
     {"type": "object", "properties": {"test_id": {"type": "integer"}}, "required": ["test_id"]},
     lambda a: _ai_test_get(int(a["test_id"])), False),
    ("list_ai_tests", "Alla tester i Labb (blindtest av AI-strategier och backtest av regelstrategier), pågående och "
     "klara, med nyckeltal i progress.card (testdelens affärer, förväntan i R, affärer per vecka, omdöme) – för att "
     "jämföra strategier. Valfritt per strategy_id.",
     {"type": "object", "properties": {"strategy_id": {"type": "integer"}}},
     lambda a: call("GET", "/ai-tests", query={"strategy_id": a.get("strategy_id")} if a.get("strategy_id") else None), False),
    ("pause_ai_test", "Pausa (resume=false) eller fortsätt (resume=true) ett pågående blindtest.",
     {"type": "object", "properties": {"test_id": {"type": "integer"}, "resume": {"type": "boolean", "default": False}},
      "required": ["test_id"]},
     lambda a: call("POST", f"/ai-tests/{int(a['test_id'])}/pause", query={"resume": "true" if a.get("resume") else None}), False),
    ("summarize_ai_test", "Skriv om AI-sammanfattningen (omdöme fortsätt/justera/släng, varför, förslag) för ett färdigt "
     "test. Körs i bakgrunden – läs den sedan med get_ai_test (result.summary).",
     {"type": "object", "properties": {"test_id": {"type": "integer"}}, "required": ["test_id"]},
     lambda a: call("POST", f"/ai-tests/{int(a['test_id'])}/summarize"), False),
    ("test_ai_suggestion", "Spara sammanfattningens förslag som en ny strategi ('<namn> v2') och testa den direkt på samma "
     "period. Bara när ägaren vill det.",
     {"type": "object", "properties": {"test_id": {"type": "integer"}}, "required": ["test_id"]},
     lambda a: call("POST", f"/ai-tests/{int(a['test_id'])}/variant", timeout=300), True),
    ("set_lab_status", "Markera en strategi i Labb: winner (spara som vinnare), archived (lägg undan) eller idea. "
     "Bara när ägaren vill det. Läs läget med get_lab.",
     {"type": "object", "properties": {"strategy_id": {"type": "integer"},
                                       "status": {"type": "string", "enum": ["idea", "winner", "archived"]}},
      "required": ["strategy_id", "status"]},
     lambda a: call("PUT", f"/lab/{int(a['strategy_id'])}", {"status": a["status"]}), True),
    ("get_lab", "Labbets läge per strategi: status (idea/winner/archived) och parent (vilken strategi ett förslag kom från).",
     {"type": "object", "properties": {}}, lambda a: call("GET", "/lab"), False),
    ("cancel_ai_test", "Avbryt ett pågående blindtest.",
     {"type": "object", "properties": {"test_id": {"type": "integer"}}, "required": ["test_id"]},
     lambda a: call("POST", f"/ai-tests/{int(a['test_id'])}/cancel"), False),
    ("adopt_ai_test", "Använd vad ett färdigt blindtest lärde sig: principles=true lägger principerna som ett avsnitt i "
     "strategins kunskapsbank; lessons=true slår på testets enskilda lärdomar för strategin. Bara när ägaren vill det.",
     {"type": "object", "properties": {"test_id": {"type": "integer"}, "principles": {"type": "boolean", "default": True},
                                       "lessons": {"type": "boolean", "default": False}}, "required": ["test_id"]},
     lambda a: call("POST", f"/ai-tests/{int(a['test_id'])}/adopt",
                    {"principles": a.get("principles", True), "lessons": bool(a.get("lessons"))}), True),
    ("list_ai_lessons", "Lärdomar en AI-strategi har skrivit efter sina affärer (live och från blindtest), med resultat i R, "
     "bedömning och etiketter. active = används i besluten.",
     {"type": "object", "properties": {"strategy_id": {"type": "integer"}, "active": {"type": "boolean"}},
      "required": ["strategy_id"]},
     lambda a: call("GET", f"/strategies/{int(a['strategy_id'])}/lessons",
                    query={"active": str(a["active"]).lower()} if a.get("active") is not None else None), False),
    ("set_ai_lesson", "Slå på/av (active) eller skriv om (lesson) en lärdom, eller ta bort den (delete=true).",
     {"type": "object", "properties": {"lesson_id": {"type": "integer"}, "active": {"type": "boolean"},
                                       "lesson": {"type": "string"}, "delete": {"type": "boolean"}}, "required": ["lesson_id"]},
     lambda a: call("DELETE", f"/lessons/{int(a['lesson_id'])}") if a.get("delete") else
     call("PATCH", f"/lessons/{int(a['lesson_id'])}", {k: a[k] for k in ("active", "lesson") if a.get(k) is not None}), True),
    ("cancel_order", "Ta bort en väntande order.",
     {"type": "object", "properties": {"ticket": {"type": "integer"}}, "required": ["ticket"]},
     lambda a: call("DELETE", f"/orders/{int(a['ticket'])}"), True),
]


INSTRUCTIONS = ("Ill Fortune Trader – ägarens MT5-konto: kontoöversikt, saldo, equity, dagens resultat, positioner, "
                "ordrar, priser, candles/staplar, symbolinfo, journal och anteckningar, regelhändelser, order "
                "(förhandsgranska, lägga, ändra, stänga, delstänga, take profit-nivåer), strategier, backtest och agenter. "
                "Alla frågor om kontot, marknaden eller affärer besvaras med de här verktygen.")


def tools_for(trading: bool) -> List[Tool]:
    return [t for t in TOOLS if trading or not t[4]]


# ---- JSON-RPC ---------------------------------------------------------------
def handle(msg: Dict, tools: List[Tool]) -> Optional[Dict]:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None  # notification
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "trader", "title": "Ill Fortune Trader", "version": "1.0"},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": s} for n, d, s, _, _ in tools]}}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        tool = next((t for t in tools if t[0] == name), None)
        if not tool:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Okänt verktyg: {name}"}}
        try:
            out = tool[3](args)
            text, err = json.dumps(out, ensure_ascii=False), False
        except ToolError as e:
            text, err = json.dumps({"error": e.code or "ERROR", "message": str(e)}, ensure_ascii=False), True
        except Exception as e:  # bad arguments, bridge down, ...
            text, err = json.dumps({"error": "ERROR", "message": str(e)}, ensure_ascii=False), True
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": err}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> None:
    # MCP stdio is UTF-8 JSON lines. On Windows a piped stdout defaults to the ANSI code page (cp1252): å/ä/ö then
    # go out as invalid UTF-8, Codex silently drops the whole server and the AI "has no tools". Claude tolerated it.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    tools = tools_for("--trading" in sys.argv[1:])
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            res = handle(m, tools)
            if res is not None:
                sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    main()
