"""FastAPI app: REST + WebSocket in front of MT5.

Run locally:   uvicorn app.main:app --reload            (BRIDGE_MODE=mock)
On Windows:    uvicorn app.main:app --host 127.0.0.1 --port 8000   behind Caddy for HTTPS
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Literal, Optional, Set

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .agents import MAX_AGENT_LOT, AgentConfigError, AgentRunner, describe, normalize_agent_config

# Strategies are tested as the strategy itself: the .env rules (max lot, daily loss limit) are for manual trading and
# don't apply; an agent's own limits are set on the agent. A test can still pass max_lot / daily_loss_limit.
NO_LIMIT = 1e12
from .ai import PROVIDERS, AIService
from .broker import TIMEFRAMES, Broker, BrokerError, group_trades
from .config import Settings
from .notify import CATEGORIES, Notifier, Push
from .tpplan import PlanError, TPPlans
from . import mcp_server, realtime, tts
from .feed import FeedMonitor
from .archive import TradeArchive, parse_scope
from .agenthost import AgentHost
from .ai import system_prompt
from .rules import RuleEngine, RuleViolation, TradeGate
from .secret import protect, unprotect
from .store import Store
from .news import NewsCalendar, symbol_currencies
from .news import blocker as news_blocker
from .news import parse_csv as parse_news_csv
from .strategy import TEMPLATES, StrategyError, backtest, lookback, normalize

log = logging.getLogger("bridge")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def make_broker(s: Settings) -> Broker:
    if s.mode == "mt5":
        from .mt5_client import MT5Broker
        from .pending import PendingBroker
        return PendingBroker(lambda: MT5Broker(s))  # a stuck terminal must not keep the bridge from starting
    from .mock_client import MockBroker
    return MockBroker(s.symbols)


class State:
    settings: Settings
    broker: Broker
    gate: TradeGate
    store: Store
    used_tickets: Dict[str, float]
    ai: AIService
    turns: Dict[str, "Turn"]
    agents: AgentRunner
    push: Push
    notifier: Notifier
    tp: TPPlans


S = State()


def init(settings: Optional[Settings] = None, broker: Optional[Broker] = None, now=time.time) -> None:
    S.settings = settings or Settings.from_env()
    S.broker = broker or make_broker(S.settings)
    S.store = Store(S.settings.db_path)
    engine = RuleEngine(S.settings.rules, S.store, S.settings.trading_tz, S.settings.symbols, now=now)
    S.gate = TradeGate(S.broker, engine, lock_dir=Path(S.settings.db_path).resolve().parent)
    S.used_tickets = {}
    S.ai = AIService()
    S.ai.usage_sink = _record_usage
    S.turns = {}
    S.agents = AgentRunner(S.gate, S.store, S.ai, S.settings.trading_tz, role="main")
    S.push = Push(S.store, S.settings.push_contact)
    S.notifier = Notifier(S.broker, S.store, S.push)
    S.tp = TPPlans(S.gate, S.store)
    S.archive = TradeArchive(S.broker, S.store)
    S.host = AgentHost(S.settings, S.store)
    S.news = NewsCalendar(S.store)
    S.store.runs_abandon()  # a blind test that was running died with the previous process
    S.store.research_abandon()  # and so did a night's search
    _backfill_cards()
    S.feed = FeedMonitor(S.broker, S.settings.symbols, lambda title, body: S.push.send(title, body, tag="feed"))
    log.info("Bridge started in %s mode, symbols=%s", S.settings.mode, S.settings.symbols)


async def _monitor() -> None:
    """Keeps the daily lock up to date even when nobody is looking at the app."""
    while True:
        try:
            await asyncio.to_thread(S.gate.status)
        except Exception as e:  # keep running whatever happens
            log.warning("monitor: %s", e)
        await asyncio.sleep(2)


def _agent_loop(stop: threading.Event) -> None:
    """Runs this terminal's agents (see agents.py). Its own thread: an AI filter call may take a while."""
    while not stop.is_set():
        try:
            S.agents.tick()
        except Exception as e:  # keep running whatever happens
            log.warning("agents: %s", e)
        stop.wait(5)
    S.agents.release_all()


def _tp_loop(stop: threading.Event) -> None:
    """Partial take profits must react fast: check every second."""
    while not stop.is_set():
        try:
            S.tp.tick()
        except Exception as e:  # keep running whatever happens
            log.warning("tp plans: %s", e)
        stop.wait(1)


def _host_loop(stop: threading.Event) -> None:
    """Agent terminals per account (agenthost.py): agents keep trading whatever account the app shows."""
    while not stop.wait(15):
        try:
            S.host.tick()
        except Exception as e:
            log.warning("agent host: %s", e)
    S.host.stop_all()


def _news_loop(stop: threading.Event) -> None:
    """Economic calendar (news.py): fetch the week's events every hour - also builds up history for backtests."""
    while not stop.wait(5):
        try:
            S.news.refresh()
        except Exception as e:
            log.warning("news: %s", e)
        stop.wait(600)


def _archive_loop(stop: threading.Event) -> None:
    """Copy the current account's closed trades into the archive (journal statistics across accounts)."""
    first = True
    while not stop.wait(5 if first else 60):
        first = False
        try:
            S.archive.sync()
        except Exception as e:
            log.warning("trade archive: %s", e)


def _feed_loop(stop: threading.Event) -> None:
    """Price feed watchdog (see feed.py): re-initialises MT5 when prices freeze, notifies, reported in /health."""
    while not stop.wait(30):
        try:
            S.feed.check()
        except Exception as e:  # never let the watchdog die
            log.warning("feed check failed: %s", e)


def _notify_loop(stop: threading.Event) -> None:
    """Watches the account and sends push notifications (see notify.py)."""
    while not stop.is_set():
        try:
            S.notifier.tick(S.gate.status())
        except Exception as e:  # keep running whatever happens
            log.warning("notify: %s", e)
        stop.wait(3)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # if startup ever hangs again, write where it stands into the log (stderr = bridge.log under pythonw)
    import faulthandler
    import sys
    try:
        faulthandler.dump_traceback_later(60, exit=False, file=sys.stderr)
    except Exception:
        pass
    if not hasattr(S, "gate"):
        init()
    task = asyncio.create_task(_monitor())
    stop = threading.Event()
    threading.Thread(target=_agent_loop, args=(stop,), daemon=True, name="agents").start()
    threading.Thread(target=_notify_loop, args=(stop,), daemon=True, name="notify").start()
    threading.Thread(target=_tp_loop, args=(stop,), daemon=True, name="tp").start()
    threading.Thread(target=_feed_loop, args=(stop,), daemon=True, name="feed").start()
    threading.Thread(target=_archive_loop, args=(stop,), daemon=True, name="archive").start()
    threading.Thread(target=_news_loop, args=(stop,), daemon=True, name="news").start()
    threading.Thread(target=_host_loop, args=(stop,), daemon=True, name="agenthost").start()
    faulthandler.cancel_dump_traceback_later()
    log.info("Bridge ready")
    yield
    stop.set()
    task.cancel()
    S.broker.shutdown()


app = FastAPI(title="MT5 Bridge", version="1.0", lifespan=lifespan, docs_url=None, redoc_url=None)


# No CORS: browsers never call the REST API directly. The Next.js server proxies REST
# (holding the API key) and browsers only open the WebSocket with a short-lived ticket.


# ---- auth -------------------------------------------------------------------
# Two kinds of callers: the Next.js server with the master API key, and the AI assistant's MCP server
# with a short-lived token from AIService (read-only, or trading when the owner allows it). AI tokens
# only reach the market-data/account routes and the order routes - never accounts, settings or AI routes -
# and their orders go through TradeGate like every other order.
def _actor(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if token and hmac.compare_digest(token, S.settings.api_key):
        return "key"
    scope = S.ai.token_scope(token) if token.startswith("ai_") else None
    if scope:
        return scope
    raise HTTPException(status_code=401, detail="unauthorized")


def require_key(request: Request) -> None:
    if _actor(request) != "key":
        raise HTTPException(status_code=403, detail="forbidden")


def require_read(request: Request) -> None:
    _actor(request)


def require_trade(request: Request) -> None:
    if _actor(request) not in ("key", "ai_trade"):
        raise HTTPException(status_code=403, detail="AI har inte behörighet att handla (avstängt i inställningarna).")


def _sign(payload: str) -> str:
    return hmac.new(S.settings.api_key.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_ws_ticket(ttl: int = 60) -> str:
    payload = f"{int(time.time()) + ttl}.{secrets.token_hex(8)}"
    return f"{payload}.{_sign(payload)}"


def check_ws_ticket(ticket: str) -> bool:
    try:
        exp, nonce, sig = ticket.split(".")
    except ValueError:
        return False
    if not hmac.compare_digest(sig, _sign(f"{exp}.{nonce}")) or int(exp) < time.time():
        return False
    now = time.time()
    for k, v in list(S.used_tickets.items()):
        if v < now:
            del S.used_tickets[k]
    if nonce in S.used_tickets:
        return False  # single use
    S.used_tickets[nonce] = float(exp)
    return True


# ---- errors -----------------------------------------------------------------
@app.exception_handler(RuleViolation)
async def _rule(_: Request, e: RuleViolation):
    return JSONResponse(status_code=422, content={"error": e.code, "message": e.message})


@app.exception_handler(BrokerError)
async def _broker(_: Request, e: BrokerError):
    return JSONResponse(status_code=502, content={"error": "BROKER", "message": e.message, "retcode": e.retcode})


# ---- models -----------------------------------------------------------------
class OrderIn(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    kind: Literal["market", "limit", "stop"] = "market"
    price: Optional[float] = None   # required for limit/stop
    volume: float = Field(gt=0)
    sl: Optional[float] = None   # optional in the schema so the rule engine can log the violation
    tp: Optional[float] = None
    comment: Optional[str] = None


class AccountIn(BaseModel):
    login: int = Field(gt=0)
    server: str = Field(min_length=2, max_length=64)
    password: Optional[str] = Field(default=None, max_length=128)
    label: Optional[str] = Field(default=None, max_length=40)


class ModifyIn(BaseModel):
    sl: Optional[float] = None
    tp: Optional[float] = None


class CloseIn(BaseModel):
    volume: Optional[float] = Field(default=None, gt=0)  # None = the whole position


class TPLevelIn(BaseModel):
    price: float = Field(gt=0)
    volume: float = Field(gt=0)


class TPPlanIn(BaseModel):
    levels: List[TPLevelIn] = Field(default_factory=list, max_length=3)
    breakeven: bool = False


def _sym(symbol: str) -> str:
    if symbol not in S.settings.symbols:
        raise HTTPException(400, f"symbol must be one of {S.settings.symbols}")
    return symbol


# ---- routes -----------------------------------------------------------------
auth = [Depends(require_key)]
read = [Depends(require_read)]
trade = [Depends(require_trade)]


def _feed_public() -> Dict:
    st = dict(S.feed.state)
    st["stale_min"] = int((time.time() - st["stale_since"]) // 60) if st.get("stale_since") else 0
    return st


@app.get("/health")
def health():
    # `feed` is read by deploy/watchdog.ps1: a feed stale for long restarts the MT5 terminal
    term = None
    try:
        term = S.broker.terminal_path() if hasattr(S.broker, "terminal_path") else None
    except Exception:
        pass
    cs = S.broker.connect_state() if "connect_state" in type(S.broker).__dict__ else {"ok": True}
    return {"ok": True, "mode": S.settings.mode, "time": int(time.time()), "feed": _feed_public(), "mt5": cs,
            "terminal": term, "agent_terminals": {str(k): v for k, v in S.host.state.items()}}


@app.get("/account", dependencies=read)
def account():
    a = S.broker.account()
    return {"account": a, "status": S.gate.status(a)}


@app.get("/positions", dependencies=read)
def positions():
    return S.broker.positions()


_equity_saved = {"at": 0.0}


def _remember_equity(a: Dict) -> None:
    """Last known equity per account, for the account menu (also accounts the app isn't on right now)."""
    now = time.time()
    if now - _equity_saved["at"] < 30:
        return
    _equity_saved["at"] = now
    eq = S.store.get_setting("account-equity", {}) or {}
    eq[str(a["login"])] = {"equity": a["equity"], "currency": a.get("currency"), "demo": bool(a.get("is_demo")), "at": int(now)}
    S.store.set_setting("account-equity", eq)


@app.get("/snapshot", dependencies=read)
def snapshot():
    a = S.broker.account()
    try:
        _remember_equity(a)
    except Exception:
        pass
    return {"account": a, "positions": S.broker.positions(), "orders": S.broker.orders(),
            "status": S.gate.status(a), "tp_plans": S.store.tp_plans(int(a["login"])),
            "symbols": S.settings.symbols, "mode": S.settings.mode, "feed": _feed_public()}


@app.get("/deals", dependencies=read)
def deals(days: int = Query(30, ge=1, le=365)):
    now = int(time.time())
    return S.broker.deals(now - days * 86400, now + 86400)


@app.get("/trades/archive", dependencies=read)
def trades_archive(days: int = Query(90, ge=1, le=3650), scope: str = Query("all", max_length=32)):
    """Closed trades of all accounts (from the archive) filtered by scope: all | demo | real | login:<n> |
    agent:<id>. The current account is synced first so its latest trades are included."""
    try:
        S.archive.sync()
    except Exception as e:
        log.warning("trade archive: %s", e)
    f = parse_scope(scope)
    if "agent_id" in f:  # an agent only trades its own account: ignore anything filed elsewhere under its id
        ag = next((a for a in S.store.agents() if a["id"] == f["agent_id"]), None)
        if ag:
            f["login"] = int(ag["login"])
    return S.store.trades_query(int(time.time()) - days * 86400, **f)


@app.get("/trades/scopes", dependencies=read)
def trades_scopes():
    """What the journal can filter by: accounts with archived trades (and saved ones), and agents."""
    saved = {int(a["login"]): a for a in S.store.accounts()}
    cur = S.broker.account()
    accts = {int(r["login"]): {"login": int(r["login"]), "demo": bool(r["demo"]), "trades": r["n"]} for r in S.store.trade_accounts()}
    accts.setdefault(int(cur["login"]), {"login": int(cur["login"]), "demo": bool(cur.get("is_demo", True)), "trades": 0})
    for login, a in accts.items():
        a["label"] = (saved.get(login) or {}).get("label") or ""
    names = {st["id"]: st.get("name") or st["config"].get("name") for st in S.store.strategies()}
    agents = [{"id": a["id"], "name": a.get("name") or names.get(a["strategy_id"]) or f"Agent {a['id']}", "login": a["login"]}
              for a in S.store.agents()]
    return {"current": int(cur["login"]), "accounts": sorted(accts.values(), key=lambda x: x["login"]), "agents": agents}


@app.get("/trades", dependencies=read)
def trades(days: int = Query(90, ge=1, le=3650)):
    now = int(time.time())
    return group_trades(S.broker.deals(now - days * 86400, now + 86400))


def _web(method: str, path: str, body: Optional[Dict] = None):
    """Call the Next.js server's internal API (journal notes live there)."""
    import urllib.request
    req = urllib.request.Request(S.settings.web_url + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {S.settings.api_key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)
    setup: Optional[str] = Field(default=None, max_length=200)


@app.get("/journal", dependencies=read)
def journal(days: int = Query(30, ge=1, le=365)):
    """Closed trades merged with the owner's journal notes (setup, mood 1-5, rule breaks, notes)."""
    now = int(time.time())
    trades = group_trades(S.broker.deals(now - days * 86400, now + 86400))
    login = S.broker.account()["login"]
    warning = None
    try:
        notes = {int(e["position_id"]): e for e in _web("GET", f"/api/internal/journal?login={login}")}
    except Exception as e:  # web server down: trades without notes
        notes, warning = {}, f"Kunde inte läsa journalanteckningar: {e}"
    out = []
    for t in trades:
        n = notes.get(int(t["position_id"]))
        out.append({**t, "journal": {k: n.get(k) for k in ("setup", "emotion", "rule_breaks", "notes")} if n else None})
    return {"trades": out, "warning": warning}


@app.post("/journal/{position_id}/note", dependencies=read)
def journal_note(position_id: int, body: NoteIn):
    """Append a note to a trade (used by the AI assistant when the owner asks it to)."""
    try:
        return _web("POST", "/api/internal/journal", {"position_id": position_id, "note": body.note, "setup": body.setup})
    except Exception as e:
        raise HTTPException(502, f"Kunde inte spara anteckningen: {e}")


@app.get("/candles", dependencies=read)
def candles(symbol: str, timeframe: str = "M5", count: int = Query(500, ge=10, le=5000),
            before: Optional[int] = Query(None, ge=0)):
    if timeframe not in TIMEFRAMES:
        raise HTTPException(400, f"timeframe must be one of {list(TIMEFRAMES)}")
    return S.broker.candles(_sym(symbol), timeframe, count, before)


@app.get("/tick", dependencies=read)
def tick(symbol: str):
    return S.broker.tick(_sym(symbol))


@app.get("/symbols/{symbol}", dependencies=read)
def symbol_spec(symbol: str):
    return S.broker.symbol_spec(_sym(symbol))


@app.get("/rules/status", dependencies=read)
def rules_status():
    return S.gate.status()


@app.post("/rules/lock-today", dependencies=auth)
def rules_lock_today():
    """The owner locks their own manual trading until midnight. Owner key only: the AI can't lock (or unlock) it."""
    return S.gate.lock_self()


@app.get("/rules/events", dependencies=read)
def rules_events(limit: int = Query(100, ge=1, le=1000), since_id: int = 0):
    return S.store.events(S.gate.status()["login"], limit, since_id)


@app.get("/rules/days", dependencies=read)
def rules_days(limit: int = Query(60, ge=1, le=365)):
    return S.store.days(S.gate.status()["login"], limit)


@app.post("/orders/preview", dependencies=read)
def order_preview(o: OrderIn):
    return S.gate.preview(o.model_dump())


@app.get("/orders/margin", dependencies=read)
def order_margin(symbol: str, side: Literal["buy", "sell"], volume: float = Query(gt=0, le=100),
                 price: Optional[float] = Query(default=None, gt=0)):
    """Margin the order needs vs. what's free, and the largest lot that fits - shown in the order ticket."""
    from .rules import margin_check
    try:
        return margin_check(S.broker, _sym(symbol), side, volume, price)
    except BrokerError as e:
        raise HTTPException(503, e.message)


@app.post("/orders", dependencies=trade)
def order_place(o: OrderIn):
    return S.gate.place(o.model_dump())


@app.get("/orders", dependencies=read)
def orders_list():
    return S.broker.orders()


@app.delete("/orders/{ticket}", dependencies=trade)
def order_cancel(ticket: int):
    return S.gate.cancel(ticket)


@app.get("/accounts", dependencies=auth)
def accounts_list():
    current = S.broker.account()
    if not S.store.account_secret(current["login"]):
        S.store.save_account(current["login"], current["server"], None, None)
    eq = S.store.get_setting("account-equity", {}) or {}
    eq[str(current["login"])] = {"equity": current["equity"], "currency": current.get("currency"),
                                 "demo": bool(current.get("is_demo")), "at": int(time.time())}
    # agent terminals report their account's equity in the agent snapshot
    for ag in S.store.agents():
        snap = ag.get("snapshot") or {}
        k = str(ag["login"])
        if snap.get("equity") is not None and (k not in eq or (ag.get("heartbeat") or 0) > eq[k].get("at", 0)):
            eq[k] = {"equity": snap["equity"], "currency": None, "demo": snap.get("is_demo"), "at": int(ag.get("heartbeat") or 0)}
    return {"current": current["login"],
            "accounts": [dict(a, has_password=bool(a["has_password"]), equity=(eq.get(str(a["login"])) or {}).get("equity"),
                              equity_at=(eq.get(str(a["login"])) or {}).get("at"), demo=(eq.get(str(a["login"])) or {}).get("demo"))
                         for a in S.store.accounts()]}


@app.post("/accounts", dependencies=auth)
def accounts_add(a: AccountIn):
    """Log in to a new account (verifies the credentials) and remember it. The password is stored
    DPAPI-encrypted on the server and never returned by any endpoint."""
    acct = S.gate.switch_account(a.login, a.password, a.server)
    if int(acct["login"]) != int(a.login):  # never put the new account's name/password on another account
        raise HTTPException(400, f"MT5 loggade inte in på {a.login} (står på {acct['login']}). Kontrollera lösenord och server.")
    S.store.save_account(int(a.login), a.server, a.label, protect(a.password) if a.password else None)
    missing = getattr(S.broker, "missing_symbols", []) or []
    return {"account": acct, "accounts": S.store.accounts(), "missing_symbols": missing}


@app.post("/accounts/{login}/switch", dependencies=auth)
def accounts_switch(login: int):
    saved = S.store.account_secret(login)
    if not saved:
        raise HTTPException(404, "Kontot finns inte sparat.")
    pw = unprotect(saved["password_enc"]) if saved["password_enc"] else None
    return {"account": S.gate.switch_account(login, pw, saved["server"])}


class AccountPatch(BaseModel):
    label: Optional[str] = Field(default=None, max_length=40)
    server: Optional[str] = Field(default=None, max_length=64)
    password: Optional[str] = Field(default=None, max_length=128)


@app.patch("/accounts/{login}", dependencies=auth)
def accounts_edit(login: int, body: AccountPatch):
    """Rename a saved account, or change its server/password (used the next time the app switches to it)."""
    saved = S.store.account_secret(login)
    if not saved:
        raise HTTPException(404, "Kontot finns inte sparat.")
    S.store.save_account(login, (body.server or saved["server"]).strip(), (body.label or "").strip() or None,
                         protect(body.password) if body.password else None)
    if body.label is not None and not body.label.strip():
        S.store.set_account_label(login, None)
    return {"accounts": S.store.accounts()}


@app.delete("/accounts/{login}", dependencies=auth)
def accounts_delete(login: int):
    if login == S.broker.account()["login"]:
        raise HTTPException(400, "Byt till ett annat konto innan du tar bort det här.")
    S.store.delete_account(login)
    return {"ok": True}


@app.patch("/positions/{ticket}", dependencies=trade)
def position_modify(ticket: int, m: ModifyIn):
    return S.gate.modify(ticket, m.sl, m.tp)


@app.post("/positions/{ticket}/close", dependencies=trade)
def position_close(ticket: int, body: Optional[CloseIn] = None):
    if body and body.volume:
        return S.gate.close(ticket, body.volume, comment="delstängning")
    return S.gate.close(ticket)


@app.get("/tp-plans", dependencies=read)
def tp_plans():
    return S.tp.plans()


@app.put("/positions/{ticket}/tp-plan", dependencies=trade)
def tp_plan_set(ticket: int, body: TPPlanIn):
    try:
        return S.tp.set_plan(ticket, [lv.model_dump() for lv in body.levels], body.breakeven)
    except PlanError as e:
        raise HTTPException(400, str(e))


@app.delete("/positions/{ticket}/tp-plan", dependencies=trade)
def tp_plan_delete(ticket: int):
    S.tp.delete(ticket)
    return {"ok": True}


@app.post("/ws-ticket", dependencies=auth)
def ws_ticket():
    return {"ticket": make_ws_ticket(), "expires_in": 60}


# ---- AI assistant -----------------------------------------------------------
AI_DEFAULTS = {"default_provider": "claude", "models": {"claude": "", "codex": ""}, "allow_trading": True,
               # voice answers fast: a quick model and low effort (text chat keeps the conversation's model)
               "voice_models": {"claude": "haiku", "codex": ""},
               # voice calls: Claude by default - its process is kept warm, Codex starts a new one for every answer
               "voice_provider": "claude"}


def ai_settings() -> Dict:
    saved = S.store.get_setting("ai", {}) or {}
    out = {**AI_DEFAULTS, **saved}
    out["models"] = {**AI_DEFAULTS["models"], **(saved.get("models") or {})}
    out["voice_models"] = {**AI_DEFAULTS["voice_models"], **(saved.get("voice_models") or {})}
    return out


class AISettingsIn(BaseModel):
    default_provider: Optional[Literal["claude", "codex"]] = None
    models: Optional[Dict[Literal["claude", "codex"], str]] = None
    voice_models: Optional[Dict[Literal["claude", "codex"], str]] = None
    voice_provider: Optional[Literal["claude", "codex"]] = None
    allow_trading: Optional[bool] = None


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    conversation_id: Optional[str] = Field(default=None, max_length=64)
    provider: Optional[Literal["claude", "codex"]] = None
    model: Optional[str] = Field(default=None, max_length=64)  # a new conversation: the model picked in the chat
    voice: bool = False  # spoken conversation: short answers, confirm before any order


VOICE_PREFIX = """[Röstsamtal: ägaren pratar med dig och hör ditt svar uppläst medan du skriver. Svara kort och naturligt i
talspråk, som i ett telefonsamtal: börja med en kort mening (några få ord) så att uppläsningen kommer igång direkt,
högst 3–4 meningar totalt, utan markdown, tabeller, listor eller emojis. Kontoläget står nedan – använd inga verktyg
när det räcker för att svara. Skriv priser och belopp så att de låter bra uppläst.
Om ägaren vill lägga, ändra eller stänga en order: kör preview_order (eller kontrollera positionen), läs upp exakt vad
du tänker göra – riktning, symbol, lot, SL, TP och risk i dollar – och fråga "Ska jag köra?". Utför den först när
ägaren tydligt bekräftar i nästa meddelande. Taligenkänningen kan höra fel; fråga hellre en gång till vid oklara
siffror.]

"""


class Turn:
    """One running chat turn. Runs in its own thread so the answer is saved even if the browser leaves;
    any number of readers can follow it."""

    def __init__(self):
        self.events: List[Dict] = []
        self.parts: List[Dict] = []
        self.finished = False
        self.cond = threading.Condition()

    def push(self, ev: Dict) -> None:
        if ev["type"] in ("text", "thinking"):
            if self.parts and self.parts[-1]["type"] == ev["type"]:
                self.parts[-1]["text"] += ev["delta"]
            else:
                self.parts.append({"type": ev["type"], "text": ev["delta"]})
        elif ev["type"] == "tool":
            self.parts.append({"type": "tool", "id": ev.get("id"), "name": ev["name"], "input": ev.get("input"),
                               "ok": None, "output": None})
        elif ev["type"] == "tool_result":
            for p in reversed(self.parts):
                if p["type"] == "tool" and p.get("id") == ev.get("id"):
                    p.update(ok=ev["ok"], output=ev["output"])
                    break
        with self.cond:
            self.events.append(ev)
            self.cond.notify_all()

    def finish(self) -> None:
        with self.cond:
            self.finished = True
            self.cond.notify_all()

    def follow(self) -> "Iterator[Dict]":
        i = 0
        while True:
            with self.cond:
                if i >= len(self.events) and not self.finished:
                    self.cond.wait(timeout=15)
                batch, done = self.events[i:], self.finished  # nothing is pushed after finish()
            i += len(batch)
            if batch:
                yield from batch
            elif not done:
                yield {"type": "ping"}  # keep-alive through proxies
            if done and i >= len(self.events):
                return


def _live_context() -> str:
    """A compact picture of the account for voice turns, so the AI rarely needs a (slow) tool call first."""
    try:
        a = S.broker.account()
        st = S.gate.status(a)
        pos = "; ".join(f"#{p['ticket']} {p['side']} {p['volume']} {p['symbol']} @ {p['price_open']} SL {p.get('sl')} "
                        f"TP {p.get('tp')} P/L {p['profit']:+.2f}" for p in S.broker.positions()) or "inga"
        ords = "; ".join(f"#{o['ticket']} {o['side']} {o['kind']} {o['volume']} {o['symbol']} @ {o['price']}"
                         for o in S.broker.orders()) or "inga"
        px = "; ".join(f"{s} bid {t['bid']} ask {t['ask']}" for s in S.settings.symbols for t in [S.broker.tick(s)])
        return (f"[Läget just nu (hämta bara igen om du behöver färskare data): konto {a['login']} "
                f"{'demo' if a.get('is_demo') else 'RIKTIGT'}, equity {a['equity']:.2f} USD, dagens P/L "
                f"{st['pnl_today']:+.2f}, kvar till förlustgränsen {st['remaining_loss_allowance']:.2f}"
                f"{', HANDELN LÅST' if st['locked'] else ''}. Positioner: {pos}. Väntande ordrar: {ords}. Priser: {px}.]\n\n")
    except Exception:
        return ""


def _run_turn(cid: str, turn: Turn, provider: str, prompt: str, resume: Optional[str], model: Optional[str],
              trading: bool, effort: Optional[str] = None) -> None:
    error = None
    try:
        for ev in S.ai.run(provider, prompt, resume, model, trading, key=cid, effort=effort, live=True):
            if ev["type"] == "session":
                S.store.ai_update(cid, session_id=ev["id"])
                continue
            if ev["type"] == "error":
                error = ev["message"]
            turn.push(ev)
    except Exception as e:  # never leave a turn hanging
        error = str(e)
        turn.push({"type": "error", "message": error})
    finally:
        S.store.ai_add_message(cid, "assistant", turn.parts, error)
        S.store.ai_update(cid)
        S.turns.pop(cid, None)
        turn.finish()


@app.get("/ai/status", dependencies=auth)
def ai_status(refresh: bool = False):
    return {"providers": S.ai.status(refresh), "settings": ai_settings()}


@app.put("/ai/settings", dependencies=auth)
def ai_settings_put(body: AISettingsIn):
    cur = ai_settings()
    upd = body.model_dump(exclude_none=True)
    if "models" in upd:
        upd["models"] = {**cur["models"], **{k: v.strip()[:64] for k, v in upd["models"].items()}}
    if "voice_models" in upd:
        upd["voice_models"] = {**cur["voice_models"], **{k: v.strip()[:64] for k, v in upd["voice_models"].items()}}
    S.store.set_setting("ai", {**cur, **upd})
    return ai_settings()


@app.get("/ai/conversations", dependencies=auth)
def ai_conversations():
    return [dict(c, running=c["id"] in S.turns) for c in S.store.ai_list()]


@app.get("/ai/conversations/{cid}", dependencies=auth)
def ai_conversation(cid: str):
    c = S.store.ai_get(cid)
    if not c:
        raise HTTPException(404, "Samtalet finns inte.")
    turn = S.turns.get(cid)
    c.pop("session_id", None)
    return {**c, "messages": S.store.ai_messages(cid), "running": bool(turn),
            "pending": json.loads(json.dumps(turn.parts)) if turn else None}


class ConversationPatch(BaseModel):
    model: Optional[str] = Field(default=None, max_length=64)  # "" = the provider's default
    title: Optional[str] = Field(default=None, min_length=1, max_length=80)


@app.patch("/ai/conversations/{cid}", dependencies=auth)
def ai_conversation_patch(cid: str, body: ConversationPatch):
    """Rename a conversation, or switch its model (the next message continues the same conversation with it)."""
    c = S.store.ai_get(cid)
    if not c:
        raise HTTPException(404, "Samtalet finns inte.")
    if body.model is not None and cid in S.turns:
        raise HTTPException(409, "Vänta tills svaret är klart.")
    upd = {}
    if body.model is not None:
        upd["model"] = body.model.strip() or None
    if body.title is not None and body.title.strip():
        upd["title"] = " ".join(body.title.split())[:80]
    if upd:
        S.store.ai_update(cid, **upd)
    c = S.store.ai_get(cid)
    return {"id": cid, "model": c.get("model"), "title": c["title"]}


@app.delete("/ai/conversations/{cid}", dependencies=auth)
def ai_conversation_delete(cid: str):
    if cid in S.turns:
        raise HTTPException(409, "Vänta tills svaret är klart.")
    S.store.ai_delete(cid)
    return {"ok": True}


class WarmIn(BaseModel):
    conversation_id: Optional[str] = Field(default=None, max_length=64)
    provider: Optional[Literal["claude", "codex"]] = None


@app.post("/ai/warm", dependencies=auth)
def ai_warm(body: WarmIn):
    """A voice call is opening: make sure there is a conversation and start its Claude process now."""
    cfg = ai_settings()
    conv = S.store.ai_get(body.conversation_id) if body.conversation_id else None
    if conv and not body.provider and conv["provider"] != cfg.get("voice_provider"):
        conv = None  # the voice provider was changed in Inställningar: the floating widget starts a fresh call
    if not conv:
        provider = body.provider or cfg.get("voice_provider") or cfg["default_provider"]
        conv = S.store.ai_create(f"Röstsamtal {time.strftime('%d/%m %H:%M')}", provider, cfg["models"].get(provider) or None)
    if conv["provider"] == "claude" and conv["id"] not in S.turns:
        threading.Thread(target=S.ai.warm, daemon=True, args=(
            conv["id"], conv.get("session_id"), cfg["voice_models"].get("claude") or conv.get("model"),
            bool(cfg["allow_trading"]), "low")).start()
    return {"conversation_id": conv["id"], "provider": conv["provider"]}


@app.post("/ai/chat", dependencies=auth)
def ai_chat(body: ChatIn):
    """Start a turn and stream its events as NDJSON. The turn keeps running if the stream is dropped."""
    cfg = ai_settings()
    if body.conversation_id:
        conv = S.store.ai_get(body.conversation_id)
        if not conv:
            raise HTTPException(404, "Samtalet finns inte.")
    else:
        provider = body.provider or cfg["default_provider"]
        title = " ".join(body.message.split())[:60]
        model = (body.model or "").strip() or cfg["models"].get(provider) or None
        conv = S.store.ai_create(title, provider, model)
    cid = conv["id"]
    if cid in S.turns:
        raise HTTPException(409, "Samtalet svarar redan – vänta tills det är klart.")
    provider = conv["provider"]
    if provider not in PROVIDERS:
        raise HTTPException(400, "Okänd AI-leverantör.")
    S.store.ai_add_message(cid, "user", [{"type": "text", "text": body.message}])
    turn = Turn()
    S.turns[cid] = turn
    model = conv.get("model") or cfg["models"].get(provider) or None
    effort = None
    if body.voice:
        prompt = VOICE_PREFIX + _live_context() + body.message
        model = cfg["voice_models"].get(provider) or model
        effort = "low"
    else:
        prompt = body.message
    threading.Thread(target=_run_turn, daemon=True, args=(
        cid, turn, provider, prompt, conv.get("session_id"), model, bool(cfg["allow_trading"]), effort)).start()

    def stream():
        yield json.dumps({"type": "conversation", "id": cid, "provider": provider, "title": conv["title"]}) + "\n"
        for ev in turn.follow():
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---- usage (Inställningar → Förbrukning) ----------------------------------------------------------------------
def _record_usage(kind: str, provider: str, model: Optional[str], ev: Dict) -> None:
    """From AIService: tokens per answer, and the plan's limits when the CLI reports them."""
    if ev.get("type") == "limits":
        S.store.set_setting(f"usage-limits-{provider}", {"ts": int(time.time()), "info": ev.get("info")})
        return
    S.store.usage_add(kind, provider, model, ev.get("input") or 0, ev.get("output") or 0, ev.get("cached") or 0,
                      ev.get("cost_usd") or 0.0)


@app.get("/usage", dependencies=auth)
def usage():
    now = int(time.time())
    day0 = int(time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1)))
    month0 = int(time.mktime(time.localtime(now)[:2] + (1, 0, 0, 0, 0, 0, -1)))
    periods = {"today": day0, "d7": now - 7 * 86400, "month": month0, "d30": now - 30 * 86400}
    out = {k: S.store.usage_sum(v) for k, v in periods.items()}
    limits = {p: S.store.get_setting(f"usage-limits-{p}") for p in ("claude", "codex")}
    return {"periods": out, "limits": limits, "realtime_model": realtime.model()}


SCREEN_SECTIONS = ("trading", "journal", "ai", "agents", "settings")
_screen_last = {"ts": 0.0}  # last counted heartbeat (any device/window): two open windows don't count double


class ScreenIn(BaseModel):
    section: Literal["trading", "journal", "ai", "agents", "settings"]
    seconds: int = Field(ge=1, le=120)


@app.post("/screen-time", dependencies=auth)
def screen_time_add(body: ScreenIn):
    """Heartbeat from the app: this many seconds were spent in this tab since the last one (owner only)."""
    now = time.time()
    last = _screen_last["ts"]
    secs = body.seconds if now - last > 150 else min(body.seconds, max(0, int(round(now - last))))
    _screen_last["ts"] = now
    if secs > 0:
        S.store.screen_add(S.gate.engine.today(), body.section, secs)
    return {"ok": True, "counted": secs}


@app.post("/presence", dependencies=auth)
def presence():
    """Heartbeat while the app is in front and in use on some device: pushes stay quiet meanwhile (owner only)."""
    S.push.mark_active()
    return {"ok": True}


@app.get("/screen-time", dependencies=auth)
def screen_time(days: int = Query(30, ge=1, le=366)):
    """Seconds per day and tab for the last `days` days (trading time zone), today first in `today`."""
    from datetime import datetime, timedelta
    today = S.gate.engine.today()
    since = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    by_day: Dict[str, Dict[str, int]] = {}
    for r in S.store.screen_days(since):
        by_day.setdefault(r["day"], {})[r["section"]] = r["seconds"]
    return {"today": today, "sections": list(SCREEN_SECTIONS),
            "days": [{"day": d, **v} for d, v in sorted(by_day.items())]}


class RealtimeUsageIn(BaseModel):
    kind: Literal["response", "transcription"] = "response"
    model: Optional[str] = Field(default=None, max_length=64)
    usage: Dict


@app.post("/usage/realtime", dependencies=auth)
def usage_realtime(body: RealtimeUsageIn):
    """The browser reports each realtime response's token usage; the bridge prices it."""
    m = body.model or realtime.model()
    c = realtime.cost(m, body.usage) if body.kind == "response" else realtime.transcribe_cost(body.usage)
    kind = "realtime" if body.kind == "response" else "transcribe"
    S.store.usage_add(kind, "openai", m if kind == "realtime" else "gpt-4o-mini-transcribe", c["input"], c["output"],
                      c["cached"], c["cost_usd"])
    return c


# ---- ChatGPT realtime voice (OpenAI Realtime API over WebRTC, see realtime.py) ----------------------------------
def _rt_settings() -> Dict:
    return realtime.normalize(S.store.get_setting("realtime", {}) or {})


@app.get("/ai/realtime", dependencies=auth)
def ai_realtime():
    return {"available": realtime.available(), "model": realtime.model(), "voices": realtime.VOICES,
            "settings": _rt_settings()}


class RealtimeSettingsIn(BaseModel):
    enabled: Optional[bool] = None
    voice: Optional[str] = Field(default=None, max_length=20)


@app.put("/ai/realtime", dependencies=auth)
def ai_realtime_put(body: RealtimeSettingsIn):
    s = realtime.normalize({**_rt_settings(), **body.model_dump(exclude_none=True)})
    S.store.set_setting("realtime", s)
    return s


@app.post("/ai/realtime/session", dependencies=auth)
def ai_realtime_session():
    """A short-lived client secret for one realtime voice call (the API key stays on the server)."""
    cfg = ai_settings()
    trading = bool(cfg["allow_trading"])
    try:
        out = realtime.create_session(system_prompt(trading) + "\n\n" + _live_context(), trading, _rt_settings()["voice"])
    except realtime.RealtimeError as e:
        raise HTTPException(503, str(e))
    log.info("realtime voice session started (%s)", out["model"])
    return out


class RealtimeLogIn(BaseModel):
    conversation_id: Optional[str] = Field(default=None, max_length=64)
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=20_000)


@app.post("/ai/realtime/log", dependencies=auth)
def ai_realtime_log(body: RealtimeLogIn):
    """Keep what was said in a realtime voice call as a normal conversation (visible under AI)."""
    conv = S.store.ai_get(body.conversation_id) if body.conversation_id else None
    if not conv:
        conv = S.store.ai_create(f"Röstsamtal {time.strftime('%d/%m %H:%M')}", "codex", None)
    S.store.ai_add_message(conv["id"], body.role, [{"type": "text", "text": body.text.strip()}])
    S.store.ai_update(conv["id"])
    return {"conversation_id": conv["id"]}


class RealtimeToolIn(BaseModel):
    name: str = Field(max_length=64)
    arguments: object = None


@app.post("/ai/realtime/tool", dependencies=auth)
def ai_realtime_tool(body: RealtimeToolIn):
    """A tool the realtime model called: run it like the chat assistant's MCP server does - with a short-lived
    scoped AI token through the bridge's own API, so the same scopes, TradeGate and rules apply."""
    trading = bool(ai_settings()["allow_trading"])
    token = S.ai.issue_token(trading, ttl=120)
    out = realtime.run_tool(body.name, body.arguments, trading, token)
    log.info("realtime tool %s -> %s", body.name, "error" if "error" in out else "ok")
    return out


# ---- external AI assistants (Grok etc.) over remote MCP -------------------------
# The owner creates a connector in Inställningar → AI and gets a secret URL (…/api/mcp/<token>) to paste into e.g.
# Grok → Connectors → Custom. Each tool call runs with a short-lived scoped AI token through the bridge's own API,
# exactly like the built-in chat: same tools, same scopes (no account/settings/AI routes), TradeGate and rules.
# Trading needs both the connector's own switch and the global "AI får handla". Only a hash of the token is stored.
class ConnectorIn(BaseModel):
    label: str = Field(default="Grok", min_length=1, max_length=40)
    trading: bool = False


class ConnectorPatch(BaseModel):
    trading: Optional[bool] = None
    label: Optional[str] = Field(default=None, min_length=1, max_length=40)


def _connectors() -> List[Dict]:
    return S.store.get_setting("external_ai", []) or []


def _connector_public(c: Dict) -> Dict:
    return {k: c.get(k) for k in ("id", "label", "trading", "created", "last_used", "calls")}


@app.get("/ai/external", dependencies=auth)
def connectors_list():
    return {"connectors": [_connector_public(c) for c in _connectors()], "allow_trading": bool(ai_settings()["allow_trading"])}


@app.post("/ai/external", dependencies=auth)
def connectors_create(body: ConnectorIn):
    cs = _connectors()
    if len(cs) >= 10:
        raise HTTPException(400, "Max 10 kopplingar.")
    token = "ext_" + secrets.token_urlsafe(32)
    c = {"id": secrets.token_hex(4), "label": body.label.strip(), "trading": body.trading, "created": int(time.time()),
         "hash": hashlib.sha256(token.encode()).hexdigest(), "last_used": None, "calls": 0}
    S.store.set_setting("external_ai", cs + [c])
    return {"connector": _connector_public(c), "token": token}  # shown once


@app.patch("/ai/external/{cid}", dependencies=auth)
def connectors_patch(cid: str, body: ConnectorPatch):
    cs = _connectors()
    c = next((x for x in cs if x["id"] == cid), None)
    if not c:
        raise HTTPException(404, "Kopplingen finns inte.")
    if body.trading is not None:
        c["trading"] = body.trading
    if body.label:
        c["label"] = body.label.strip()
    S.store.set_setting("external_ai", cs)
    return _connector_public(c)


@app.delete("/ai/external/{cid}", dependencies=auth)
def connectors_delete(cid: str):
    S.store.set_setting("external_ai", [x for x in _connectors() if x["id"] != cid])
    return {"ok": True}


@app.post("/mcp/remote", dependencies=auth)
async def mcp_remote(request: Request):
    """JSON-RPC (MCP Streamable HTTP, JSON responses) for an external assistant. The web app forwards
    /api/mcp/<token> here with the token in X-Connector-Token."""
    tok = request.headers.get("x-connector-token") or ""
    h = hashlib.sha256(tok.encode()).hexdigest()
    cs = _connectors()
    c = next((x for x in cs if hmac.compare_digest(x["hash"], h)), None)
    if not c:
        raise HTTPException(401, "Okänd eller borttagen koppling.")
    try:
        msg = await request.json()
    except Exception:
        raise HTTPException(400, "Ogiltig JSON.")
    trading = bool(c["trading"] and ai_settings()["allow_trading"])
    tools = mcp_server.tools_for(trading)

    def run(m: Dict) -> Optional[Dict]:
        if not isinstance(m, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        if m.get("method") != "tools/call":
            return mcp_server.handle(m, tools)
        token = S.ai.issue_token(trading, ttl=900)
        mcp_server._local.key = token
        try:
            return mcp_server.handle(m, tools)
        finally:
            mcp_server._local.key = None
            S.ai.revoke(token)

    batch = isinstance(msg, list)
    out = [r for r in await asyncio.gather(*[asyncio.to_thread(run, m) for m in (msg if batch else [msg])]) if r]
    calls = sum(1 for m in (msg if batch else [msg]) if isinstance(m, dict) and m.get("method") == "tools/call")
    if calls:
        c["last_used"], c["calls"] = int(time.time()), int(c.get("calls") or 0) + calls
        S.store.set_setting("external_ai", cs)
        log.info("external AI %s: %d tool call(s)", c["label"], calls)
    if not out:
        return Response(status_code=202)
    return out if batch else out[0]


# ---- strategies & agents ------------------------------------------------------
class StrategyIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    template: str
    symbol: str
    timeframe: str
    params: Dict[str, float] = {}
    risk: Dict = {}
    filters: Dict = {}
    ai_filter: Dict = {}
    rules: Optional[Dict[str, Optional[str]]] = None       # template "custom"
    ai_strategy: Optional[Dict] = None                     # template "ai"


class BacktestIn(BaseModel):
    strategy: StrategyIn
    bars: int = Field(default=3000, ge=200, le=5000)
    # a date range instead of the latest `bars`: full history from MT5 (copy_rates_range), e.g. 2020-01-01..2025-12-31
    date_from: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    spread_mult: float = Field(default=1.0, ge=0.5, le=5.0)   # 1.5 = stress test with 50 % wider spread
    max_lot: Optional[float] = Field(default=None, gt=0, le=100)          # default: the manual rules (.env)
    daily_loss_limit: Optional[float] = Field(default=None, gt=0, le=1e6)  # e.g. the agent's own limits
    oos_share: float = Field(default=0.3, ge=0.1, le=0.5)      # last part of the period kept out-of-sample


class SweepIn(BacktestIn):
    # "params.fast": [9, 12], "risk.tp_r": [1.5, 2] ... every combination is backtested (max 60)
    grid: Dict[str, List[float]] = Field(default_factory=dict)


class AgentIn(BaseModel):
    strategy_id: int
    login: int
    name: Optional[str] = Field(default=None, max_length=60)
    config: Optional[Dict] = None  # {limits: {max_lot, max_positions, max_daily_loss, max_total_loss}, ai: {provider, model}}


class AgentPatch(BaseModel):
    enabled: Optional[bool] = None
    strategy_id: Optional[int] = None
    name: Optional[str] = Field(default=None, max_length=60)
    login: Optional[int] = None
    config: Optional[Dict] = None


def _agent_config(cfg: Optional[Dict]) -> Dict:
    try:
        return normalize_agent_config(cfg)
    except (AgentConfigError, ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


def _strategy(body: StrategyIn) -> Dict:
    try:
        return normalize(body.model_dump(exclude_none=True), S.settings.symbols)
    except (StrategyError, KeyError, TypeError, ValueError) as e:
        raise HTTPException(400, str(e) if isinstance(e, StrategyError) else f"Ogiltig strategi: {e}")


@app.get("/strategies/templates", dependencies=read)
def strategy_templates():
    current = S.broker.account()["login"]
    return {"templates": TEMPLATES, "symbols": S.settings.symbols, "timeframes": list(TIMEFRAMES),
            "max_lot": S.settings.rules.max_lot,
            "accounts": [{"login": a["login"], "label": a["label"], "server": a["server"], "current": a["login"] == current}
                         for a in S.store.accounts()]}


@app.get("/strategies", dependencies=read)
def strategies_list():
    return S.store.strategies()


@app.post("/strategies", dependencies=trade)
def strategy_create(body: StrategyIn):
    return S.store.strategy_save(None, _strategy(body))


CHANGE_LABELS = {
    "name": "namn", "symbol": "symbol", "timeframe": "tidsram", "template": "mall",
    "risk.lot": "lot", "risk.risk_usd": "risk per affär", "risk.sizing": "lotstorlek", "risk.sl_atr": "SL × ATR",
    "risk.tp_atr": "TP × ATR", "risk.tp_r": "TP i R", "risk.sl_mode": "SL-läge", "risk.swing_bars": "swing-staplar",
    "risk.sl_buffer_atr": "SL-marginal", "filters.hours_from": "handlar från kl", "filters.hours_to": "handlar till kl",
    "filters.weekdays": "dagar", "filters.max_positions": "max positioner", "filters.close_hour": "stänger kl",
    "filters.cooldown_bars": "väntetid", "filters.close_on_opposite": "stäng på motsignal", "filters.news": "nyhetsfilter",
    "ai_strategy.instructions": "instruktioner", "ai_strategy.knowledge": "kunskapsbank", "ai_strategy.trigger": "när AI:n tittar",
    "ai_strategy.learn": "lär sig", "ai_filter.enabled": "AI-filter", "limits.max_lot": "max lot",
    "limits.max_positions": "max positioner", "limits.max_daily_loss": "max förlust per dag",
    "limits.max_total_loss": "max förlust totalt", "ai.provider": "AI", "ai.model": "AI-modell",
}
LONG_FIELDS = {"ai_strategy.instructions", "ai_strategy.knowledge", "ai_filter.instructions", "rules.long", "rules.short",
               "rules.exit_long", "rules.exit_short", "filters.news"}


def _changes(old: Dict, new: Dict, prefix: str = "") -> List[str]:
    """What changed between two configs, in words: "SL × ATR 1.5 → 2", "instruktioner ändrade"."""
    out: List[str] = []
    for k in sorted(set(old) | set(new)):
        key = f"{prefix}{k}"
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict) and key not in LONG_FIELDS:
            out += _changes(a, b, key + ".")
            continue
        label = CHANGE_LABELS.get(key) or (f"regel {k}" if prefix == "rules." else f"{prefix}{k}".replace("params.", "parameter "))
        if key in LONG_FIELDS or key.startswith("rules."):
            out.append(f"{label} ändrade")
        elif key in ("filters.hours_from", "filters.hours_to"):
            hm = lambda h: "–" if h is None else f"{int(h):02d}:{round((float(h) - int(h)) * 60):02d}"  # noqa: E731
            out.append(f"{label} {hm(a)} → {hm(b)}")
        else:
            show = lambda v: "–" if v in (None, "", []) else ("på" if v is True else "av" if v is False else  # noqa: E731
                                                              ",".join(map(str, v)) if isinstance(v, list) else str(v))
            out.append(f"{label} {show(a)} → {show(b)}")
    return out


def _log_strategy_change(sid: int, old: Dict, new: Dict) -> None:
    ch = _changes(old, new)
    if ch:
        for a in S.store.agents():
            if a["strategy_id"] == sid:
                S.store.agent_log(a["id"], "info", f"Strategin ändrades: {'; '.join(ch)[:450]}", {"changes": ch})


@app.put("/strategies/{sid}", dependencies=trade)
def strategy_update(sid: int, body: StrategyIn):
    old = S.store.strategy(sid)
    if not old:
        raise HTTPException(404, "Strategin finns inte.")
    saved = S.store.strategy_save(sid, _strategy(body))
    _log_strategy_change(sid, old["config"], saved["config"])
    return saved


@app.delete("/strategies/{sid}", dependencies=auth)
def strategy_delete(sid: int):
    if any(a["strategy_id"] == sid for a in S.store.agents()):
        raise HTTPException(409, "Strategin används av en agent – ta bort agenten först.")
    S.store.strategy_delete(sid)
    return {"ok": True}


@app.post("/strategies/backtest", dependencies=read)
def strategy_backtest(body: BacktestIn):
    s = _strategy(body.strategy)
    if s["template"] == "ai":
        raise HTTPException(400, "AI-styrda strategier backtestas inte så här – kör ett blindtest (/ai-tests).")
    bars, info = _backtest_bars(s, body)
    res = _run_backtest(s, bars, body)
    res["data"] = info
    if info.get("warning"):
        res["warnings"].insert(0, info["warning"])
    res["trades"] = res["trades"][:300]
    if len(res["equity"]) > 2000:  # keep the answer small for long periods
        k = len(res["equity"]) // 2000 + 1
        res["equity"] = res["equity"][::k] + [res["equity"][-1]]
    return res


def _day_ts(d: str, end: bool = False) -> int:
    from datetime import datetime as _dt, timezone as _tz
    t = int(_dt.strptime(d, "%Y-%m-%d").replace(tzinfo=_tz.utc).timestamp())
    return t + 86400 - 1 if end else t


def _backtest_bars(s: Dict, body: BacktestIn):
    secs = TIMEFRAMES[s["timeframe"]]
    now = time.time()
    if body.date_from:
        since = _day_ts(body.date_from)
        until = min(_day_ts(body.date_to, end=True) if body.date_to else int(now), int(now))
        if until <= since:
            raise HTTPException(400, "Slutdatum måste vara efter startdatum.")
        if (until - since) / secs > 3_000_000:
            raise HTTPException(400, "För många staplar – välj en längre tidsram eller kortare period.")
        warm = lookback(s) * secs * 2  # warm-up bars before the start so indicators are ready on day one
        bars = S.broker.candles_range(s["symbol"], s["timeframe"], since - warm, until)
        info = {"requested_from": since, "requested_to": until}
    else:
        bars = S.broker.candles(s["symbol"], s["timeframe"], body.bars)
        info = {}
    bars = [b for b in bars if b["time"] + secs <= now]
    if not bars:
        raise HTTPException(400, "MT5 har ingen historik för perioden.")
    info.update(first=bars[0]["time"], last=bars[-1]["time"], count=len(bars))
    if body.date_from and bars[0]["time"] > info["requested_from"] + 7 * 86400:
        from datetime import datetime as _dt, timezone as _tz
        info["warning"] = (f"MT5 har bara data från {_dt.fromtimestamp(bars[0]['time'], _tz.utc):%Y-%m-%d} för "
                           f"{s['symbol']} {s['timeframe']} – början av perioden saknas. Längre historik: öppna "
                           "symbolen i MT5 och scrolla bakåt, eller höj 'Max bars in chart' under Tools → Options → Charts.")
    return bars, info


def _run_backtest(s: Dict, bars: List[Dict], body: BacktestIn) -> Dict:
    spec, tick = S.broker.symbol_spec(s["symbol"]), S.broker.tick(s["symbol"])
    sym = s["symbol"]
    nf = s["filters"].get("news") or {}
    blocked, covered = None, None
    if nf.get("enabled"):
        evs = S.news.events(bars[0]["time"] - 86400, bars[-1]["time"] + 86400, sym, nf["impact"])
        blocked = news_blocker(evs, nf)
        months = {time.strftime("%Y-%m", time.gmtime(e["ts"])) for e in evs}
        span = max(1, int((bars[-1]["time"] - bars[0]["time"]) / (30 * 86400)))
        covered = len(months) >= span * 0.8  # roughly every month has events

    def profit(side, vol, o, c):
        # calc_profit per lot is linear in volume and nearly linear in price: cache per (side, rounded move)
        return S.broker.calc_profit(sym, side, vol, o, c)

    return backtest(s, bars, spec, spread=max(tick["ask"] - tick["bid"], 0.0), profit=profit,
                    tz=S.settings.trading_tz, max_lot=body.max_lot or MAX_AGENT_LOT,
                    daily_loss_limit=body.daily_loss_limit or NO_LIMIT,
                    spread_mult=body.spread_mult, news_blocked=blocked, news_covered=covered, oos_share=body.oos_share)


@app.post("/strategies/sweep", dependencies=read)
def strategy_sweep(body: SweepIn):
    """Backtest every combination of the grid on the same data; ranked by out-of-sample expectancy (R) so the
    winner isn't just the one that fits the past best."""
    import itertools
    base = _strategy(body.strategy)
    if base["template"] == "ai":
        raise HTTPException(400, "AI-styrda strategier backtestas inte så här – kör ett blindtest (/ai-tests).")
    keys = list(body.grid)[:4]
    for k in keys:
        if k.split(".")[0] not in ("params", "risk", "filters") or len(k.split(".")) != 2:
            raise HTTPException(400, f"Ogiltig nyckel '{k}' – använd params.x, risk.x eller filters.x.")
    combos = list(itertools.product(*[body.grid[k][:10] for k in keys])) or [()]
    if len(combos) > 60:
        raise HTTPException(400, f"{len(combos)} kombinationer – max 60.")
    bars, info = _backtest_bars(base, body)
    rows = []
    for combo in combos:
        cfg = json.loads(json.dumps(body.strategy.model_dump()))
        for k, v in zip(keys, combo):
            sec, field = k.split(".")
            cfg.setdefault(sec, {})[field] = v
        try:
            s = normalize(cfg, S.settings.symbols)
            r = _run_backtest(s, bars, body)
        except StrategyError as e:
            rows.append({"values": dict(zip(keys, combo)), "error": str(e)})
            continue
        rows.append({"values": dict(zip(keys, combo)), "stats": {k: r["stats"][k] for k in (
            "count", "win_rate", "net", "profit_factor", "expectancy_r", "max_drawdown")},
            "in_sample": r["split"]["in_sample"]["expectancy_r"], "out_of_sample": r["split"]["out_of_sample"]["expectancy_r"],
            "oos_count": r["split"]["out_of_sample"]["count"], "warnings": r["warnings"]})
    rows.sort(key=lambda x: (x.get("out_of_sample") is not None, x.get("out_of_sample") or -99), reverse=True)
    return {"data": info, "keys": keys, "results": rows}


# ---- AI trader: blind tests and lessons (aitrader.py) ------------------------------
class AITestIn(BaseModel):
    strategy_id: Optional[int] = None          # a saved AI strategy (its lessons can be used and adopted)
    strategy: Optional[StrategyIn] = None      # or an unsaved config
    date_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    train_share: float = Field(default=0.5, ge=0.2, le=0.8)   # first part: trades and learns; rest: frozen test
    max_calls: Optional[int] = Field(default=None, ge=10, le=20000)  # optional cap; None = the whole period
    blind: bool = True                                          # hide instrument, dates and price level
    learn: bool = True                                          # write lessons in the first part
    use_lessons: bool = True                                    # start from the strategy's active lessons
    provider: Optional[str] = Field(default=None, pattern=r"^(claude|codex)$")
    model: Optional[str] = Field(default=None, max_length=60)
    effort: Optional[str] = Field(default=None, pattern=r"^(low|medium|high)$")
    max_lot: Optional[float] = Field(default=None, gt=0, le=100)
    daily_loss_limit: Optional[float] = Field(default=None, gt=0, le=1e6)
    capital: Optional[float] = Field(default=None, gt=0, le=1e7)  # starting cash: balance, margin and stop out like a real account


_AI_TESTS: Dict[int, threading.Event] = {}
AI_WARMUP_BARS = 400  # EMA 200, H4 structure and the bars shown before the first decision


def _ai_test_setup(body: AITestIn):
    if body.strategy is not None:
        s = _strategy(body.strategy)
    elif body.strategy_id is not None:
        row = S.store.strategy(body.strategy_id)
        if not row:
            raise HTTPException(404, "Strategin finns inte.")
        s = normalize(row["config"], S.settings.symbols)
    else:
        raise HTTPException(400, "Ange strategy_id eller strategy.")
    secs = TIMEFRAMES[s["timeframe"]]
    now = time.time()
    since = _day_ts(body.date_from)
    until = min(_day_ts(body.date_to, end=True) if body.date_to else int(now), int(now))
    if until - since < 7 * 86400:
        raise HTTPException(400, "Välj minst en vecka.")
    bars = S.broker.candles_range(s["symbol"], s["timeframe"], since - AI_WARMUP_BARS * secs * 2, until)
    bars = [b for b in bars if b["time"] + secs <= now]
    start = next((i for i, b in enumerate(bars) if b["time"] >= since), None)
    if start is None or len(bars) - start < 50:
        raise HTTPException(400, "MT5 har ingen historik för perioden.")
    start = max(start, min(AI_WARMUP_BARS, len(bars) // 3))
    return s, bars, start, secs


@app.post("/ai-tests/estimate", dependencies=read)
def ai_test_estimate(body: AITestIn):
    """How many AI calls (and minutes) a test of the period takes - shown before it starts."""
    from .aitrader import estimate_calls
    s, bars, start, secs = _ai_test_setup(body)
    if s["template"] != "ai":  # rule strategies are backtested: no AI calls, a few seconds
        return {"decisions": 0, "calls": 0, "minutes": 1, "bars": len(bars) - start, "trigger": None,
                "kind": "backtest", "from": bars[start]["time"], "to": bars[-1]["time"]}
    provider = body.provider or s["ai_strategy"].get("provider") or ai_settings()["default_provider"]
    try:
        listed = next((p.get("models") for p in S.ai.status() if p.get("id") == provider), None)
    except Exception:
        listed = None
    from .aitrader import screen_model
    est = estimate_calls(s, bars, start, secs, train_share=body.train_share,
                         screen=bool(s["ai_strategy"].get("screen", True) and screen_model(provider, listed)))
    return dict(est, trigger=s["ai_strategy"]["trigger"], **{"from": bars[start]["time"], "to": bars[-1]["time"]})


@app.post("/ai-tests", dependencies=read)
def ai_test_start(body: AITestIn):
    from .aitrader import format_lessons, run_blind_test_fast, screen_model
    if sum(not ev.is_set() for ev in _AI_TESTS.values()) >= MAX_PARALLEL_TESTS:
        raise HTTPException(409, f"{MAX_PARALLEL_TESTS} tester körs redan – vänta tills ett är klart eller stoppa ett.")
    s, bars, start, secs = _ai_test_setup(body)
    sid = body.strategy_id if body.strategy is None or body.strategy_id else None
    if sid and (_lab().get(str(sid)) or {}).get("status") not in ("winner",):
        _lab_set(sid, status="review")  # when the test is done the strategy waits in "Att bedöma"
    if s["template"] != "ai":
        return _rule_test(s, sid, bars, start, body)
    prov_set = ai_settings()
    provider = body.provider or s["ai_strategy"].get("provider") or prov_set["default_provider"]
    model = body.model or prov_set["models"].get(provider) or None
    ai = s["ai_strategy"]
    start_lessons = format_lessons(S.store.lessons(sid, active=True), ai["lessons_in_prompt"]) \
        if sid and body.use_lessons else []
    split_ts = int(bars[start]["time"] + (bars[-1]["time"] - bars[start]["time"]) * body.train_share)
    params = {"strategy": s, "date_from": body.date_from, "date_to": body.date_to, "train_share": body.train_share,
              "max_calls": body.max_calls, "blind": body.blind, "learn": body.learn and ai.get("learn", True),
              "use_lessons": bool(start_lessons), "provider": provider, "model": model, "effort": body.effort,
              "capital": body.capital}
    rid = S.store.run_create(sid, params)
    stop, paused = threading.Event(), threading.Event()
    _AI_TESTS[rid] = threading.Event()  # set = finished
    sym = s["symbol"]
    spec, tick = S.broker.symbol_spec(sym), S.broker.tick(sym)
    margin = None
    if body.capital:
        try:  # margin per lot and unit of price now (linear in volume and price for CFDs/crypto)
            ref = tick["ask"] or bars[-1]["close"]
            per = S.broker.calc_margin(sym, "buy", 1.0, ref) / ref
            margin = lambda side, vol, px: per * vol * px  # noqa: E731
        except Exception as e:
            log.warning("blind test: no margin rate for %s: %s", sym, e)
    evs = S.news.events(bars[0]["time"] - 86400, bars[-1]["time"] + 86400, sym, "medium")
    nf = s["filters"].get("news") or {}
    blocked = news_blocker([e for e in evs if nf.get("impact") != "high" or e["impact"] == "high"], nf) \
        if nf.get("enabled") else None

    # the other timeframes the AI looks at, for the whole period (it only ever sees the bars closed by "now")
    from .aitrader import TF_SECONDS, view_timeframes
    views: Dict[str, List[Dict]] = {}
    for vtf in view_timeframes(s["timeframe"]):
        try:
            views[vtf] = S.broker.candles_range(sym, vtf, bars[0]["time"] - 300 * TF_SECONDS[vtf], bars[-1]["time"] + TF_SECONDS[s["timeframe"]])
        except Exception as e:
            log.warning("blind test %s: no %s bars: %s", rid, vtf, e)

    def save_lesson(row: Dict) -> None:
        S.store.lesson_add(sid or 0, "test", row["lesson"], run_id=rid, active=False, result_r=row.get("result_r"),
                           verdict=row.get("verdict"), tags=row.get("tags"))

    def chat_key(suffix: str) -> str:
        # the test part runs in pieces at the same time (run_blind_test_fast): each piece is its own thread and
        # needs its own conversation, or the AI service refuses every call that overlaps another ("svarar redan")
        return f"aitest-{rid}-{threading.current_thread().name}{suffix}"

    def work():
        try:
            try:
                listed = next((p.get("models") for p in S.ai.status() if p.get("id") == provider), None)
            except Exception:
                listed = None
            fast = screen_model(provider, listed)
            res = run_blind_test_fast(
                s, bars, start=start, bar_seconds=secs, spec=spec, spread=max(tick["ask"] - tick["bid"], 0.0),
                profit=lambda side, vol, o, c: S.broker.calc_profit(sym, side, vol, o, c),
                ask=lambda prompt, system: S.ai.ask(provider, prompt, system, model=model, key=chat_key(""),
                                                    effort=body.effort),
                tz=S.settings.trading_tz, max_lot=body.max_lot or MAX_AGENT_LOT,
                daily_loss_limit=body.daily_loss_limit or NO_LIMIT, split_ts=split_ts,
                max_calls=body.max_calls, start_lessons=start_lessons, news=evs, news_blocked=blocked,
                blind=body.blind, learn=params["learn"], seed=rid * 7919, symbol=sym, save_lesson=save_lesson,
                progress=lambda p: S.store.run_update(rid, progress=p), cancel=stop, paused=paused, views=views,
                screen=(lambda prompt, system: S.ai.ask(provider, prompt, system, model=fast, key=chat_key("-screen"),
                                                        effort="low")) if fast else None,
                capital=body.capital, margin=margin)
            S.store.run_update(rid, status=res["status"], result=res)
            _finish(rid, s, res, provider, model)
        except Exception as e:  # report it on the run instead of dying silently
            log.exception("blind test %s failed", rid)
            S.store.run_update(rid, status="error", result={"error": str(e)})
        finally:
            _AI_TESTS[rid].set()
    _AI_TESTS[rid].stop = stop  # type: ignore[attr-defined]
    _AI_TESTS[rid].paused = paused  # type: ignore[attr-defined]
    threading.Thread(target=work, daemon=True, name=f"aitest-{rid}").start()
    return S.store.run(rid)


MAX_PARALLEL_TESTS = 3


def _card(s: Dict, res: Dict) -> Dict:
    """The few numbers the Labb lists and compares tests by."""
    from .aitrader import weeks
    pick = lambda st: {k: st.get(k) for k in ("count", "wins", "win_rate", "net", "profit_factor", "expectancy_r",  # noqa: E731
                                                "max_drawdown")} if st else None
    return {"kind": res.get("kind", "blind"), "template": s.get("template"), "symbol": s.get("symbol"),
            "timeframe": s.get("timeframe"), "train": pick(res.get("train")), "test": pick(res.get("test")),
            "per_week": round((res.get("test") or {}).get("count", 0) / weeks(res, "test"), 2) if res.get("test") else None,
            "period": res.get("period")}


def _backfill_cards() -> None:
    """Tests from before the Labb listed and compared them: give finished ones their numbers (card)."""
    for r in S.store.runs(limit=500):
        if r["status"] in ("done", "cancelled") and not (r.get("progress") or {}).get("card"):
            full = S.store.run(r["id"]) or {}
            res = full.get("result") or {}
            if res.get("train"):
                summ = res.get("summary") or {}
                S.store.run_update(r["id"], progress=dict(full.get("progress") or {}, card=dict(
                    _card((full.get("params") or {}).get("strategy") or {}, res), verdict=summ.get("verdict"),
                    headline=summ.get("headline"))))


def _summarize(rid: int, s: Dict, res: Dict, provider: Optional[str] = None, model: Optional[str] = None) -> None:
    """The AI's verdict on a finished test (fortsätt / justera / släng), stored on the run."""
    from .aitrader import SUMMARY_SYSTEM, parse_summary, summary_prompt
    prov = ai_settings()
    provider = provider or prov["default_provider"]
    model = model or prov["models"].get(provider) or None
    try:
        summ = parse_summary(S.ai.ask(provider, summary_prompt(s, res), SUMMARY_SYSTEM, model=model, key=f"aitest-{rid}-sum"))
    except Exception as e:
        log.warning("test %s summary failed: %s", rid, e)
        summ = None
    r = S.store.run(rid) or {}
    result = dict(r.get("result") or res, summary=summ or {"error": "Sammanfattningen misslyckades – försök igen."})
    progress = dict(r.get("progress") or {}, card=dict(_card(s, result), verdict=(summ or {}).get("verdict"),
                                                         headline=(summ or {}).get("headline")))
    S.store.run_update(rid, result=result, progress=progress)


def _finish(rid: int, s: Dict, res: Dict, provider: Optional[str] = None, model: Optional[str] = None) -> None:
    r = S.store.run(rid) or {}
    S.store.run_update(rid, progress=dict(r.get("progress") or {}, card=_card(s, res)))
    if res.get("status") == "done":
        _summarize(rid, s, res, provider, model)


def _rule_test(s: Dict, sid: Optional[int], bars: List[Dict], start: int, body: "AITestIn") -> Dict:
    """A rule strategy in the Labb: a normal backtest of the same period, shown and compared like a blind test."""
    import types
    from .aitrader import backtest_as_run
    split_ts = int(bars[start]["time"] + (bars[-1]["time"] - bars[start]["time"]) * body.train_share)
    params = {"strategy": s, "date_from": body.date_from, "date_to": body.date_to, "train_share": body.train_share,
              "max_calls": None, "blind": False, "learn": False, "use_lessons": False, "provider": None, "model": None,
              "effort": None, "kind": "backtest"}
    rid = S.store.run_create(sid, params)
    _AI_TESTS[rid] = threading.Event()
    _AI_TESTS[rid].stop = threading.Event()  # type: ignore[attr-defined]
    _AI_TESTS[rid].paused = threading.Event()  # type: ignore[attr-defined]
    opts = types.SimpleNamespace(max_lot=body.max_lot, daily_loss_limit=body.daily_loss_limit, spread_mult=1.0,
                                 oos_share=1 - body.train_share)
    lb = lookback(s)

    def work():
        try:
            res = backtest_as_run(_run_backtest(s, bars[max(0, start - lb):], opts), split_ts)
            S.store.run_update(rid, status="done", result=res)
            _finish(rid, s, res)
        except Exception as e:
            log.exception("rule test %s failed", rid)
            S.store.run_update(rid, status="error", result={"error": str(e)})
        finally:
            _AI_TESTS[rid].set()
    threading.Thread(target=work, daemon=True, name=f"ruletest-{rid}").start()
    return S.store.run(rid)


# ---- Nattforskning (research.py): an unattended search for strategies --------------------------------
class ResearchIn(BaseModel):
    hours: float = Field(default=8.0, ge=0.25, le=96)
    until_hour: Optional[int] = Field(default=None, ge=0, le=23)  # stop at the next HH:00 on the server instead of `hours`
    symbols: List[str] = Field(default_factory=list)                       # empty = every symbol
    timeframes: List[str] = Field(default_factory=lambda: ["M5", "M15", "M30", "H1", "H4"])
    templates: List[str] = Field(default_factory=lambda: ["ema_cross", "rsi_reversion", "breakout", "asia_sweep", "custom"])
    date_from: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")  # default: a year back
    date_to: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    holdout_days: int = Field(default=60, ge=14, le=365)
    min_trades: int = Field(default=60, ge=20, le=1000)
    goal_usd: float = Field(default=1000.0, ge=0, le=1e7)   # monthly goal: each candidate shows the risk it would need
    focus: str = Field(default="", max_length=2000)
    provider: Optional[str] = Field(default=None, pattern=r"^(claude|codex)$")
    model: Optional[str] = Field(default=None, max_length=60)
    rule_track: bool = True
    ai_strategy_ids: List[int] = Field(default_factory=list, max_length=3)
    ai_auto: bool = True   # the AI also writes its own AI strategy (from what the rule search found) and blind-tests it
    ai_date_from: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")  # default: 60 days back
    ai_date_to: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ai_capital: Optional[float] = Field(default=1000.0, gt=0, le=1e7)
    check_hours: float = Field(default=3.0, ge=0.5, le=48)
    max_variants: int = Field(default=3, ge=0, le=10)
    fresh: bool = False    # ignore earlier nights (by default what they tested on the same period is skipped)


_RESEARCH: Dict[int, threading.Event] = {}
RESEARCH_WARMUP = 1000  # bars before each part so every template's indicators are ready


def _research_cfg(body: ResearchIn) -> Dict:
    from datetime import date as _date, timedelta as _td
    from .research import RULE_TEMPLATES
    from .research import RISK_USD
    cfg = body.model_dump()
    cfg["risk_usd"] = RISK_USD
    cfg["symbols"] = [x for x in cfg["symbols"] if x in S.settings.symbols] or list(S.settings.symbols)
    cfg["timeframes"] = [x for x in cfg["timeframes"] if x in TIMEFRAMES and x != "M1"]
    cfg["templates"] = [x for x in cfg["templates"] if x in RULE_TEMPLATES]
    if cfg["rule_track"] and (not cfg["timeframes"] or not cfg["templates"]):
        raise HTTPException(400, "Välj minst en tidsram (M5 eller längre) och en mall.")
    today = _date.today()
    cfg["date_from"] = cfg["date_from"] or (today - _td(days=365)).isoformat()
    cfg["date_to"] = cfg["date_to"] or today.isoformat()
    since, until = _day_ts(cfg["date_from"]), min(_day_ts(cfg["date_to"], end=True), int(time.time()))
    if until - since < (cfg["holdout_days"] + 30) * 86400:
        raise HTTPException(400, f"Perioden måste vara minst {cfg['holdout_days'] + 30} dagar: sökperiod plus låst slutperiod.")
    if cfg.get("until_hour") is not None:  # "Till 07:00": counted when the search starts, not when the page loaded
        # in the owner's time zone (Swedish time) - the Windows server's own clock is on another zone
        from datetime import datetime as _dtm, timedelta as _tdl
        from zoneinfo import ZoneInfo as _Z
        n = _dtm.now(_Z(S.settings.trading_tz))
        stop = n.replace(hour=cfg["until_hour"], minute=0, second=0, microsecond=0)
        if stop <= n + _tdl(minutes=15):
            stop += _tdl(days=1)
        cfg["hours"] = round((stop - n).total_seconds() / 3600, 3)
    cfg["since"], cfg["until"] = since, until
    cfg["holdout_from"] = until - cfg["holdout_days"] * 86400
    ids = []
    for sid in cfg["ai_strategy_ids"]:
        st = S.store.strategy(sid)
        if not st or st["config"].get("template") != "ai":
            raise HTTPException(400, f"Strategi {sid} är ingen AI-strategi.")
        ids.append(sid)
    cfg["ai_strategy_ids"] = ids
    if not cfg["rule_track"] and not ids and not cfg["ai_auto"]:
        raise HTTPException(400, "Välj regelsökning, AI-strategier eller båda.")
    cfg["ai_date_from"] = cfg["ai_date_from"] or (today - _td(days=60)).isoformat()
    prov = ai_settings()
    cfg["provider"] = cfg["provider"] or prov["default_provider"]
    cfg["model"] = cfg["model"] or prov["models"].get(cfg["provider"]) or None
    return cfg


def _research_memory(cfg: Dict, rid: int) -> Dict:
    """What earlier nights tested on (mostly) the same period: their config keys are skipped, their best (one per
    family) re-run as the new night's starting point, their lessons kept. `fresh` starts from nothing."""
    from .research import SEED_MAX, key_of, remembers
    if cfg.get("fresh"):
        return {}
    keys: set = set()
    best: Dict[tuple, tuple] = {}
    notes: List[str] = []
    runs = []
    for r in S.store.research_runs(100):
        if r["id"] == rid or r["status"] == "running" or not r.get("config") or not remembers(r["config"], cfg):
            continue
        runs.append(r["id"])
        tried = S.store.research_tried(r["id"])
        items = S.store.research_item_data(r["id"], None if not tried else 0.0)
        keys.update(tried)
        for it in items:
            c = it.get("config") or {}
            if it.get("error") or not c.get("risk"):
                continue
            keys.add(key_of(c))
            if (c.get("symbol") in cfg["symbols"] and c.get("timeframe") in cfg["timeframes"]
                    and c.get("template") in cfg["templates"] and it["score"] > 0):
                fam = (c["template"], c["symbol"], c["timeframe"])
                if fam not in best or it["score"] > best[fam][0]:
                    best[fam] = (it["score"], c)
        for n in ((r.get("progress") or {}).get("notes") or []):
            if n not in notes:
                notes.append(n)
    if not keys:
        return {}
    seed = [c for _, c in sorted(best.values(), key=lambda x: -x[0])][:SEED_MAX]
    return {"keys": keys, "seed": seed, "notes": notes, "runs": runs}


@app.post("/research", dependencies=auth)
def research_start(body: ResearchIn):
    """Start a night's search in the background (one at a time). Nothing is traded and no agent is made."""
    import types
    from .research import AITrack, Research
    if any(not ev.is_set() for ev in _RESEARCH.values()):
        raise HTTPException(409, "En nattforskning körs redan – stoppa den först.")
    cfg = _research_cfg(body)
    rid = S.store.research_create(cfg)
    stop = threading.Event()
    done = threading.Event()
    done.stop = stop  # type: ignore[attr-defined]
    _RESEARCH[rid] = done
    bars_cache: Dict[tuple, List[Dict]] = {}
    lock = threading.Lock()
    opts = {m: types.SimpleNamespace(max_lot=10.0, daily_loss_limit=None, spread_mult=m, oos_share=0.3) for m in (1.0, 1.5)}

    def bars_for(sym: str, tf: str) -> List[Dict]:
        with lock:
            if (sym, tf) not in bars_cache:
                secs = TIMEFRAMES[tf]
                got = S.broker.candles_range(sym, tf, cfg["since"] - RESEARCH_WARMUP * secs * 2, cfg["until"])
                bars_cache[(sym, tf)] = [b for b in got if b["time"] + secs <= time.time()]
            return bars_cache[(sym, tf)]

    def run_bt(s: Dict, part: str, mult: float) -> Dict:
        bars = bars_for(s["symbol"], s["timeframe"])
        lb = lookback(s)
        a = cfg["since"] if part == "search" else cfg["holdout_from"]
        b = cfg["holdout_from"] if part == "search" else cfg["until"] + 1
        i = next((k for k, x in enumerate(bars) if x["time"] >= a), None)
        if i is None:
            raise StrategyError("MT5 har ingen historik för perioden.")
        part_bars = [x for x in bars[max(0, i - lb):] if x["time"] < b]
        if len(part_bars) - min(i, lb) < 50:
            raise StrategyError("För lite historik i perioden.")
        o = opts.get(mult) or types.SimpleNamespace(max_lot=10.0, daily_loss_limit=None, spread_mult=mult, oos_share=0.3)
        return _run_backtest(s, part_bars, o)

    def ask(prompt: str, system: str) -> str:
        return S.ai.ask(cfg["provider"], prompt, system, model=cfg["model"], key=f"research-{rid}")

    def progress(p: Dict) -> None:
        S.store.research_update(rid, progress=p)

    track = None
    if cfg["ai_strategy_ids"] or cfg["ai_auto"]:
        def start_test(sid: int) -> int:
            try:
                run = ai_test_start(AITestIn(strategy_id=sid, date_from=cfg["ai_date_from"], date_to=cfg["ai_date_to"],
                                             capital=cfg["ai_capital"], provider=cfg["provider"], model=cfg["model"]))
            except HTTPException as e:
                raise RuntimeError(str(e.detail))
            return run["id"]

        def make_variant(sid: int, d: Dict) -> int:
            st = S.store.strategy(sid)
            run = S.store.run(d["rid"]) if d.get("rid") else None
            return _save_variant(st["config"], sid, d.get("ändringar") or {}, d.get("ny_instruktion") or None, run=run)["id"]

        def strategy(sid: int) -> Optional[Dict]:
            st = S.store.strategy(sid)
            return st["config"] if st else None

        def decide(d: Dict) -> None:
            what = {"fortsätt": "fortsätter", "stoppa": "stoppas", "justera": "justeras"}[d["beslut"]]
            S.push.send("Nattforskning", f"Blindtest #{d['rid']} {what}: {d['motivering'][:140]}", url="/agents",
                        tag=f"research-{rid}-ai", category="research")

        def create(d: Dict) -> int:
            sym = d.get("symbol") if d.get("symbol") in cfg["symbols"] else cfg["symbols"][0]
            tf = d.get("timeframe") if d.get("timeframe") in ("M15", "M30", "H1") else "M15"
            new = {"name": f"AI: {str(d.get('namn') or 'Nattens idé')}"[:60], "template": "ai", "symbol": sym, "timeframe": tf,
                   "ai_strategy": {"provider": cfg["provider"], "instructions": str(d.get("instruktioner") or "")},
                   "risk": {"sizing": "risk", "risk_usd": cfg["risk_usd"], "lot": 0.01,
                            "min_rr": min(5.0, max(0.0, float(d.get("min_rr") or 1.5))), "no_limit": bool(d.get("no_limit", True))},
                   "filters": {"hours_from": 0, "hours_to": 24, "weekdays": [0, 1, 2, 3, 4], "max_positions": 1}}
            st = S.store.strategy_save(None, normalize(new, S.settings.symbols))
            _lab_set(st["id"], status="idea")
            return st["id"]

        track = AITrack(cfg, create=create, context=lambda: engine.findings(), start_test=start_test, test=S.store.run, cancel_test=lambda x: ai_test_cancel(x),
                        make_variant=make_variant, strategy=strategy, ask=ask,
                        note=lambda t: engine.note(t), decide=decide)

    engine = Research(cfg, backtest=run_bt, normalize=lambda c: normalize(c, S.settings.symbols), ask=ask,
                      add_item=lambda it: S.store.research_item_add(rid, it),
                      update_item=S.store.research_item_update, progress=progress, cancel=stop, ai_track=track,
                      seed=rid, known=_research_memory(cfg, rid), remember=lambda k: S.store.research_tried_add(rid, k))

    def work():
        try:
            rep = engine.run()
            status = "cancelled" if rep.get("cancelled") else "done"
            S.store.research_update(rid, status=status, report=rep)
            if status == "done":
                summ = rep.get("summary") or {}
                body_txt = summ.get("rubrik") or (f"{rep['promising']} lovande av {rep['tried']} provade strategier."
                                                   if rep["finals"] else f"{rep['tried']} strategier provade.")
                S.push.send("Nattforskningen är klar", body_txt, url="/agents", tag=f"research-{rid}", category="research")
        except Exception as e:
            log.exception("research %s failed", rid)
            S.store.research_update(rid, status="error", report={"error": str(e)})
        finally:
            done.set()
    threading.Thread(target=work, daemon=True, name=f"research-{rid}").start()
    return S.store.research_run(rid)


@app.get("/research", dependencies=read)
def research_list(limit: int = Query(20, ge=1, le=100)):
    return [dict(r, progress={k: v for k, v in (r.get("progress") or {}).items() if k not in ("log", "notes")})
            for r in S.store.research_runs(limit)]


@app.get("/research/{rid}", dependencies=read)
def research_get(rid: int, items: int = Query(60, ge=0, le=500)):
    r = S.store.research_run(rid)
    if not r:
        raise HTTPException(404, "Körningen finns inte.")
    finals = (r.get("report") or {}).get("finals") or []
    r["items"] = S.store.research_items(rid, "score", items)
    r["recent"] = S.store.research_items(rid, "recent", 15)
    r["finals"] = [x for x in (S.store.research_item(i) for i in finals) if x]
    return r


@app.post("/research/{rid}/stop", dependencies=read)
def research_stop(rid: int):
    ev = _RESEARCH.get(rid)
    if ev is None or ev.is_set():
        r = S.store.research_run(rid)
        if r and r["status"] == "running":
            S.store.research_update(rid, status="cancelled")
        return {"ok": True}
    ev.stop.set()  # type: ignore[attr-defined]
    return {"ok": True}


@app.post("/research/items/{iid}/save", dependencies=trade)
def research_save(iid: int):
    """Save a candidate as a strategy in the Labb (Idé) - from there it is tested and made an agent as usual."""
    it = S.store.research_item(iid)
    if not it or it.get("error"):
        raise HTTPException(404, "Kandidaten finns inte.")
    cfg = json.loads(json.dumps(it["config"]))
    taken = {x["name"] for x in S.store.strategies()}
    base = (cfg.get("name") or "Forskning")[:52]
    name, n = base, 2
    while name in taken:
        name, n = f"{base} ({n})", n + 1
    cfg["name"] = name
    try:
        st = S.store.strategy_save(None, normalize(cfg, S.settings.symbols))
    except StrategyError as e:
        raise HTTPException(400, str(e))
    _lab_set(st["id"], status="idea")
    S.store.research_item_update(iid, {"saved_as": st["id"]})
    return st


# ---- Labb: where each strategy is on the way (idea -> tested -> winner, or archived) ------------
LAB_STATUSES = ("idea", "review", "winner", "archived")


def _lab() -> Dict[str, Dict]:
    return S.store.get_setting("lab", {}) or {}


def _lab_set(sid: int, **fields) -> Dict:
    lab = _lab()
    cur = dict(lab.get(str(sid)) or {}, **{k: v for k, v in fields.items() if v is not None})
    lab[str(sid)] = cur
    S.store.set_setting("lab", lab)
    return cur


@app.get("/lab", dependencies=read)
def lab_state():
    """Per strategy: status (idea/winner/archived, set by the owner) and parent (the strategy a suggestion came from)."""
    ids = {str(s["id"]) for s in S.store.strategies()}
    return {k: v for k, v in _lab().items() if k in ids}


class LabIn(BaseModel):
    status: Literal["idea", "review", "winner", "archived"]


@app.put("/lab/{sid}", dependencies=trade)
def lab_put(sid: int, body: LabIn):
    if not S.store.strategy(sid):
        raise HTTPException(404, "Strategin finns inte.")
    out = _lab_set(sid, status=body.status)
    if body.status == "winner":  # a winner keeps what its latest test learned, so the agent made from it starts there
        done = [x for x in S.store.runs(sid, 50) if x["status"] == "done"]
        if done:
            try:
                out = dict(out, adopted=_adopt(S.store.run(done[0]["id"]) or {}, sid))
            except StrategyError as e:
                log.warning("adopt on winner failed: %s", e)
    return out


@app.post("/ai-tests/{rid}/summarize", dependencies=read)
def ai_test_summarize(rid: int):
    """(Re)write the AI's summary of a finished test - in the background; the run shows it when ready."""
    r = S.store.run(rid)
    if not r or r["status"] not in ("done", "cancelled") or not r.get("result") or r["result"].get("error"):
        raise HTTPException(400, "Bara ett färdigt test kan sammanfattas.")
    s = (r["params"] or {}).get("strategy") or {}
    S.store.run_update(rid, result=dict(r["result"], summary={"pending": True}))
    threading.Thread(target=_summarize, args=(rid, s, r["result"], (r["params"] or {}).get("provider"),
                                              (r["params"] or {}).get("model")), daemon=True).start()
    return {"ok": True}


@app.post("/ai-tests/{rid}/variant", dependencies=trade)
def ai_test_variant(rid: int):
    """Save the summary's suggestion as a new strategy ("<name> v2") and test it on the same period."""
    r = S.store.run(rid)
    summ = ((r or {}).get("result") or {}).get("summary") or {}
    if not r or not (summ.get("revised_instructions") or summ.get("changes")):
        raise HTTPException(400, "Testet har inget förslag att prova.")
    try:
        st = _save_variant((r["params"] or {}).get("strategy") or {}, r.get("strategy_id"),
                           summ.get("changes") or {}, summ.get("revised_instructions"), run=r)
    except StrategyError as e:
        raise HTTPException(400, str(e))
    p = r["params"] or {}
    return ai_test_start(AITestIn(strategy_id=st["id"], date_from=p["date_from"], date_to=p.get("date_to"),
                                  train_share=p.get("train_share", 0.5), blind=p.get("blind", True),
                                  model=p.get("model")))


def _save_variant(cfg: Dict, parent: Optional[int], changes: Dict, instructions: Optional[str],
                  run: Optional[Dict] = None) -> Dict:
    """Save a changed copy of a strategy as "<name> vN" (Labb: idea, parent = the original), starting from what the
    original knew: its active lessons, and what `run` (a finished test) taught. Raises StrategyError."""
    cfg = json.loads(json.dumps(cfg))
    if instructions and cfg.get("ai_strategy"):
        cfg["ai_strategy"]["instructions"] = instructions
    for k, v in (changes or {}).items():
        sec, field = k.split(".")
        cfg.setdefault(sec, {})[field] = v
    base = re.sub(r" v\d+$", "", cfg.get("name") or "Strategi")
    taken = {x["name"] for x in S.store.strategies()}
    n = 2
    while f"{base} v{n}" in taken:
        n += 1
    cfg["name"] = f"{base} v{n}"[:60]
    cfg = normalize(cfg, S.settings.symbols)
    st = S.store.strategy_save(None, cfg)
    if parent:
        _lab_set(st["id"], parent=parent, status="idea")
        for les in S.store.lessons(parent, active=True, limit=200):
            S.store.lesson_add(st["id"], les["source"], les["lesson"], run_id=les.get("run_id"), active=True,
                               result_r=les.get("result_r"), verdict=les.get("verdict"), tags=les.get("tags"))
        if run and run.get("status") == "done":
            try:
                _adopt(run, st["id"])
            except StrategyError as e:
                log.warning("variant adopt failed: %s", e)
    return st


@app.get("/ai-tests", dependencies=read)
def ai_tests(strategy_id: Optional[int] = None, limit: int = Query(30, ge=1, le=100)):
    return [dict(r, params={k: v for k, v in (r["params"] or {}).items() if k != "strategy"},
                 strategy_name=((r["params"] or {}).get("strategy") or {}).get("name"))
            for r in S.store.runs(strategy_id, limit)]


@app.get("/ai-tests/{rid}", dependencies=read)
def ai_test(rid: int):
    r = S.store.run(rid)
    if not r:
        raise HTTPException(404, "Testet finns inte.")
    return r


@app.post("/ai-tests/{rid}/cancel", dependencies=read)
def ai_test_cancel(rid: int):
    ev = _AI_TESTS.get(rid)
    if ev is None or ev.is_set():
        r = S.store.run(rid)
        if r and r["status"] == "running":
            S.store.run_update(rid, status="cancelled")
        return {"ok": True}
    ev.paused.clear()  # type: ignore[attr-defined]
    ev.stop.set()  # type: ignore[attr-defined]
    return {"ok": True}


@app.post("/ai-tests/{rid}/pause", dependencies=read)
def ai_test_pause(rid: int, resume: bool = False):
    """Pause (no more AI calls until resumed) or resume (?resume=true) a running test."""
    ev = _AI_TESTS.get(rid)
    if ev is None or ev.is_set():
        raise HTTPException(400, "Testet körs inte.")
    if resume:
        ev.paused.clear()  # type: ignore[attr-defined]
    else:
        ev.paused.set()  # type: ignore[attr-defined]
    r = S.store.run(rid)
    if r and r.get("progress"):
        S.store.run_update(rid, progress=dict(r["progress"], paused=not resume))
    return {"ok": True, "paused": not resume}


class AdoptIn(BaseModel):
    principles: bool = True   # add the test's principles to the strategy's knowledge bank
    lessons: bool = False     # and/or switch its single lessons on for the strategy


@app.post("/ai-tests/{rid}/adopt", dependencies=trade)
def ai_test_adopt(rid: int, body: AdoptIn):
    """Use what a blind test learned: its principles as a knowledge section, and/or its lessons."""
    r = S.store.run(rid)
    if not r or r["status"] != "done":
        raise HTTPException(400, "Bara ett färdigt test kan användas.")
    sid = r["strategy_id"]
    if not sid or not S.store.strategy(sid):
        raise HTTPException(400, "Testet gjordes på en osparad strategi – spara strategin och kör testet på den.")
    if body.principles and not (r["result"] or {}).get("principles"):
        raise HTTPException(400, "Testet gav inga principer (för få affärer i inlärningsdelen).")
    try:
        _adopt(r, sid, body.principles, body.lessons)
    except StrategyError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "strategy": S.store.strategy(sid)}


def _adopt(r: Dict, sid: int, principles: bool = True, lessons: bool = True) -> Dict[str, int]:
    """Carry what a test learned over to strategy `sid` (its own, or a variant made from it): the principles as a
    knowledge section the AI reads in every decision, the single lessons switched on. Idempotent."""
    out = {"principles": 0, "lessons": 0}
    pr = ((r.get("result") or {}).get("principles") or []) if principles else []
    row = S.store.strategy(sid)
    if pr and row and row["config"].get("template") == "ai":
        cfg = row["config"]
        title = f"Lärdomar från blindtest #{r['id']}"
        kb = [k for k in cfg["ai_strategy"].get("knowledge") or [] if k.get("title") != title]
        kb.append({"title": title, "text": "\n".join(f"- {p}" for p in pr)})
        S.store.strategy_save(sid, normalize(dict(cfg, ai_strategy=dict(cfg["ai_strategy"], knowledge=kb[-20:])), S.settings.symbols))
        out["principles"] = len(pr)
    if lessons:
        for les in S.store.lessons(run_id=r["id"], limit=1000):
            if les["strategy_id"] == sid or r.get("strategy_id") == sid:
                S.store.lesson_update(les["id"], active=1, strategy_id=sid)
            else:  # a variant: its own copy, the original keeps its lessons
                S.store.lesson_add(sid, "test", les["lesson"], run_id=r["id"], active=True, result_r=les.get("result_r"),
                                   verdict=les.get("verdict"), tags=les.get("tags"))
            out["lessons"] += 1
    return out


@app.get("/strategies/{sid}/lessons", dependencies=read)
def strategy_lessons(sid: int, active: Optional[bool] = None, limit: int = Query(100, ge=1, le=500)):
    return S.store.lessons(sid, active=active, limit=limit)


class LessonPatch(BaseModel):
    active: Optional[bool] = None
    lesson: Optional[str] = Field(default=None, min_length=3, max_length=600)


@app.patch("/lessons/{lid}", dependencies=trade)
def lesson_patch(lid: int, body: LessonPatch):
    upd = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump(exclude_none=True).items()}
    S.store.lesson_update(lid, **upd)
    return {"ok": True}


@app.delete("/lessons/{lid}", dependencies=trade)
def lesson_delete(lid: int):
    S.store.lesson_delete(lid)
    return {"ok": True}


# ---- economic calendar -----------------------------------------------------------
@app.get("/news", dependencies=read)
def news(days: int = Query(7, ge=1, le=31), symbol: Optional[str] = None, impact: str = "medium", past_hours: int = 12,
         mine: bool = False):
    """The calendar. symbol = only what moves that symbol; mine = what moves any of the app's symbols (gold and
    bitcoin are both priced in dollars, so USD news)."""
    now = int(time.time())
    S.news.refresh()
    imp = impact if impact in ("low", "medium", "high") else "medium"
    evs = S.news.events(now - past_hours * 3600, now + days * 86400, _sym(symbol) if symbol else None, imp)
    cur = symbol_currencies(_sym(symbol)) if symbol else None
    if mine and not symbol:
        cur = sorted({c for sym in S.settings.symbols for c in symbol_currencies(sym)})
        evs = [e for e in evs if e["currency"] in cur]
    return {"events": evs, "fetched": int(S.news.last_fetch), "error": S.news.last_error, "currencies": cur}


class NewsImport(BaseModel):
    csv: str = Field(max_length=5_000_000)


@app.post("/news/import", dependencies=auth)
def news_import(body: NewsImport):
    """History for backtests: CSV with datetime_utc,currency,impact[,title] (e.g. exported from ForexFactory)."""
    rows = parse_news_csv(body.csv)
    if not rows:
        raise HTTPException(400, "Hittade inga rader. Kolumner: datetime_utc,currency,impact[,title].")
    S.store.news_upsert(rows)
    return {"imported": len(rows), "from": min(r["ts"] for r in rows), "to": max(r["ts"] for r in rows)}


@app.get("/agents", dependencies=read)
def agents_list():
    now = time.time()
    ticks: Dict[str, Optional[float]] = {}

    def last_tick(st: Optional[Dict]) -> Optional[float]:
        """Time of the symbol's last price, so the app can tell a closed market (holiday) from a stalled agent."""
        sym = (st or {}).get("symbol")
        if not sym:
            return None
        if sym not in ticks:
            try:
                ticks[sym] = S.broker.tick(sym).get("time_msc", 0) / 1000 or None
            except Exception:
                ticks[sym] = None
        return ticks[sym]
    out = []
    for a in S.store.agents():
        d = describe(a, S.store, now)
        out.append(dict(d, host=S.host.status(int(a["login"])), last_tick=last_tick(d.get("strategy")),
                        session=_session(d.get("strategy"), now)))
    return out


def _session(st: Optional[Dict], now: float) -> Optional[Dict]:
    """Is the agent inside its trading hours now, and when does it next open (the card says "Vilar · handlar 14–22")."""
    from .strategy import in_session
    if not st:
        return None
    f = st["filters"]
    open_now = in_session(st, now, S.settings.trading_tz)
    nxt = None
    if not open_now:
        t = int(now // 300 * 300)
        for _ in range(8 * 24 * 12):  # up to 8 days ahead, 5-minute steps
            t += 300
            if in_session(st, t, S.settings.trading_tz):
                nxt = t
                break
    full = f["hours_from"] == f["hours_to"] or (f["hours_from"] == 0 and f["hours_to"] == 24)
    hm = lambda h: f"{int(h):02d}:{round((h - int(h)) * 60):02d}"  # noqa: E731
    return {"open": open_now, "next_open": nxt, "hours": None if full else f"{hm(f['hours_from'])}–{hm(f['hours_to'])}",
            "weekdays": f["weekdays"]}


@app.post("/agents", dependencies=trade)
def agent_create(body: AgentIn):
    if not S.store.strategy(body.strategy_id):
        raise HTTPException(404, "Strategin finns inte.")
    if not S.store.account_secret(body.login):
        raise HTTPException(400, "Kontot finns inte bland sparade konton.")
    name = (body.name or "").strip() or None
    return describe(S.store.agent_create(body.strategy_id, body.login, name, _agent_config(body.config)), S.store, time.time())


@app.patch("/agents/{aid}", dependencies=trade)
def agent_update(aid: int, body: AgentPatch):
    a = S.store.agent(aid)
    if not a:
        raise HTTPException(404, "Agenten finns inte.")
    upd: Dict = {}
    if body.strategy_id is not None:
        if not S.store.strategy(body.strategy_id):
            raise HTTPException(404, "Strategin finns inte.")
        upd.update(strategy_id=body.strategy_id, last_bar=None)
    if body.name is not None:
        upd["name"] = body.name.strip() or None
    if body.config is not None:
        upd["config"] = _agent_config(body.config)
    if body.login is not None and body.login != a["login"]:
        if a["enabled"]:
            raise HTTPException(409, "Stoppa agenten innan du byter konto.")
        if not S.store.account_secret(body.login):
            raise HTTPException(400, "Kontot finns inte bland sparade konton.")
        upd.update(login=body.login, last_bar=None)
    if body.enabled is not None:
        upd.update(enabled=int(body.enabled), last_bar=None, last_error=None)
        if not body.enabled:
            upd.update(runner=None, runner_role=None, lease_until=None)
    if upd:
        S.store.agent_update(aid, **upd)
        if body.enabled is not None:
            S.store.agent_log(aid, "info", "Agenten startades" if body.enabled else "Agenten stoppades")
        ch = []
        if "name" in upd and (upd["name"] or "") != (a.get("name") or ""):
            ch.append(f"namn {a.get('name') or '–'} → {upd['name'] or '–'}")
        if "strategy_id" in upd and upd["strategy_id"] != a["strategy_id"]:
            names = {x["id"]: x["name"] for x in S.store.strategies()}
            ch.append(f"strategi {names.get(a['strategy_id'], a['strategy_id'])} → {names.get(upd['strategy_id'], upd['strategy_id'])}")
        if "login" in upd and upd["login"] != a["login"]:
            ch.append(f"konto #{a['login']} → #{upd['login']}")
        if "config" in upd:
            ch += _changes({k: v for k, v in (a.get("config") or {}).items() if k != "look"},
                           {k: v for k, v in upd["config"].items() if k != "look"})
        if ch:
            S.store.agent_log(aid, "info", f"Inställningar ändrade: {'; '.join(ch)[:450]}", {"changes": ch})
    return describe(S.store.agent(aid), S.store, time.time())  # type: ignore[arg-type]


@app.delete("/agents/{aid}", dependencies=auth)
def agent_delete(aid: int):
    a = S.store.agent(aid)
    if a and a["enabled"]:
        raise HTTPException(409, "Stoppa agenten innan du tar bort den.")
    S.store.agent_delete(aid)
    return {"ok": True}


@app.get("/agents/events", dependencies=read)
def agent_events(agent_id: Optional[int] = None, limit: int = Query(100, ge=1, le=500)):
    return S.store.agent_events(agent_id, limit)


# ---- push notifications --------------------------------------------------------
class PushSubIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=1000)
    keys: Dict[str, str]
    label: Optional[str] = Field(default=None, max_length=60)


class EndpointIn(BaseModel):
    endpoint: str = Field(max_length=1000)


@app.get("/notify/config", dependencies=auth)
def notify_config():
    return {"public_key": S.push.public_key(), "settings": S.push.settings(),
            "categories": [{"key": k, "label": v[0]} for k, v in CATEGORIES.items()],
            "devices": [{"endpoint": d["endpoint"], "label": d["label"], "created_at": d["created_at"]}
                        for d in S.store.push_subs()]}


# ---- price alerts (the chart's bell): a push when the bid reaches a level (checked in notify.py) ----------
class AlertIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    price: float = Field(gt=0)
    note: str = Field(default="", max_length=200)


class AlertPatch(BaseModel):
    price: float = Field(gt=0)
    note: Optional[str] = Field(default=None, max_length=200)


def _alert_direction(symbol: str, price: float) -> str:
    """Above or below the bid right now - the alert fires when the bid gets there."""
    try:
        bid = float(S.broker.tick(symbol)["bid"])
    except Exception as e:
        raise HTTPException(400, f"Inget pris för {symbol}: {e}")
    return "above" if price >= bid else "below"


@app.get("/alerts", dependencies=auth)
def alerts_list(symbol: Optional[str] = Query(default=None, max_length=32)):
    return S.store.alerts(symbol)


@app.post("/alerts", dependencies=auth)
def alerts_add(body: AlertIn):
    return S.store.alert_add(body.symbol, body.price, _alert_direction(body.symbol, body.price), body.note.strip())


@app.patch("/alerts/{aid}", dependencies=auth)
def alerts_move(aid: int, body: AlertPatch):
    a = S.store.alert(aid)
    if not a or a["triggered_at"]:
        raise HTTPException(404, "Larmet finns inte (eller har redan gått).")
    return S.store.alert_update(aid, body.price, _alert_direction(a["symbol"], body.price),
                                None if body.note is None else body.note.strip())


@app.delete("/alerts/{aid}", dependencies=auth)
def alerts_delete(aid: int):
    S.store.alert_delete(aid)
    return {"ok": True}


@app.post("/notify/subscribe", dependencies=auth)
def notify_subscribe(body: PushSubIn):
    if not body.endpoint.startswith("https://") or not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(400, "Ogiltig prenumeration.")
    S.store.push_subscribe(body.endpoint, body.keys["p256dh"], body.keys["auth"], body.label)
    return {"ok": True}


@app.post("/notify/unsubscribe", dependencies=auth)
def notify_unsubscribe(body: EndpointIn):
    S.store.push_unsubscribe(body.endpoint)
    return {"ok": True}


@app.put("/notify/settings", dependencies=auth)
def notify_settings(body: Dict[str, bool]):
    return S.push.set_settings(body)


@app.post("/notify/test", dependencies=auth)
def notify_test():
    n = S.push.send("Ill Fortune Trader", "Testnotis – notiserna fungerar på den här enheten.", url="/settings", tag="test")
    if not n:
        raise HTTPException(400, "Ingen enhet tog emot notisen. Aktivera notiser på enheten först.")
    return {"sent": n}


# ---- text-to-speech (voice assistant) -----------------------------------------------
class TTSIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    engine: Optional[str] = None
    voice: Optional[str] = None
    test: bool = False  # the settings page's test: try even if the engine failed a moment ago


@app.get("/tts/options", dependencies=auth)
def tts_options():
    return {"engines": tts.options(), "settings": tts.normalize(S.store.get_setting("voice", {}) or {})}


@app.put("/tts/settings", dependencies=auth)
def tts_settings(body: Dict):
    cur = tts.normalize(S.store.get_setting("voice", {}) or {})
    s = tts.normalize({**cur, **body})
    S.store.set_setting("voice", s)
    return s


@app.get("/tts/diagnose", dependencies=auth)
async def tts_diagnose():
    cfg = tts.normalize(S.store.get_setting("voice", {}) or {})
    steps = await tts.diagnose(cfg["voice"] if cfg["engine"] == "edge" else "sv-SE-SofieNeural")
    log.info("tts diagnose: %s", steps)
    if all(s["ok"] for s in steps) and len(steps) == 4:
        tts._down.pop("edge", None)
    return {"steps": steps}


@app.post("/tts", dependencies=auth)
async def tts_speak(body: TTSIn):
    cfg = tts.normalize(S.store.get_setting("voice", {}) or {})
    engine = body.engine or cfg["engine"]
    voice = body.voice or (cfg["voice"] if engine == cfg["engine"] else tts.VOICES.get(engine, [{"id": ""}])[0]["id"])
    t0 = time.perf_counter()
    try:
        audio = await tts.synthesize(body.text, engine, voice, cfg["rate"], force=body.test)
    except tts.TTSError as e:
        log.warning("tts %s failed after %.0f ms: %s", engine, (time.perf_counter() - t0) * 1000, e)
        raise HTTPException(503, str(e))
    ms = (time.perf_counter() - t0) * 1000
    log.info("tts %s %d chars in %.0f ms", engine, len(body.text), ms)
    return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store", "X-TTS-Ms": f"{ms:.0f}"})


# ---- websocket --------------------------------------------------------------
@app.websocket("/ws")
async def ws(socket: WebSocket, ticket: str = ""):
    origin = socket.headers.get("origin")
    if origin and origin not in S.settings.allowed_origins:
        await socket.close(code=4403)
        return
    if not check_ws_ticket(ticket):
        await socket.close(code=4401)
        return
    await socket.accept()
    subs: Set[str] = set()
    last: Dict[str, tuple] = {}
    next_snapshot = 0.0

    async def reader():
        while True:
            msg = await socket.receive_json()
            if msg.get("type") == "subscribe":
                subs.clear()
                subs.update(s for s in msg.get("symbols", []) if s in S.settings.symbols)
                last.clear()

    rtask = asyncio.create_task(reader())
    try:
        while not rtask.done():
            try:
                for sym in list(subs):
                    t = await asyncio.to_thread(S.broker.tick, sym)
                    key = (t["bid"], t["ask"])
                    if last.get(sym) != key:
                        last[sym] = key
                        await socket.send_json({"type": "tick", **t})
                if time.time() >= next_snapshot:
                    snap = await asyncio.to_thread(snapshot)
                    await socket.send_json({"type": "snapshot", **snap})
                    next_snapshot = time.time() + 1.0
            except BrokerError as e:  # MT5 not connected (yet): say so and keep the socket open
                await socket.send_json({"type": "error", "message": str(e)})
                await asyncio.sleep(3)
                continue
            await asyncio.sleep(0.1)  # up to 10 price updates a second; only changed prices are sent
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        rtask.cancel()
