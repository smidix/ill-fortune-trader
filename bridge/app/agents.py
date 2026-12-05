"""Agent runner: trades a strategy on an MT5 account, through TradeGate like every other order.

Every bridge process (the main bridge and each agent terminal, see worker.py) runs one AgentRunner. A runner
only touches enabled agents whose account is the one ITS terminal is logged in to, and takes a lease on each
agent in the shared database so two processes never run the same agent. An agent terminal (role "agent")
takes precedence over the main bridge (role "main"), which only fills in while no agent terminal runs it.

Per agent and new closed bar: evaluate the strategy -> session/lock/position checks -> size the order ->
dry-run it against the rules -> optional AI filter -> place it. Everything is logged to agent_events.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

from .ai import AIService
from .aitrader import (NO_LIMIT_TEXT, PENDING_BARS, min_rr_text, sl_floor_text, RECENT_SHOWN, _tlabel, HEARTBEAT_S, REVIEW_AFTER, REVIEW_SYSTEM, SCREEN_SYSTEM, VIEW_HISTORY, Market, decision_prompt,
                       excursion, format_lessons, news_window, parse_decision, parse_review, parse_screen, review_prompt,
                       screen_model, view_timeframes)
from .broker import TIMEFRAMES, BrokerError, group_trades
from .news import NewsCalendar
from .news import describe as news_describe
from .rules import AGENT_DEFAULT_MAX_LOT, RuleViolation, TradeGate, agent_of
from .store import Store
from .strategy import Signals, atr, ema, in_session, levels, lookback, rsi, volume

log = logging.getLogger("agents")
LEASE = 45.0  # seconds; renewed on every pass
MAX_BAR_AGE = 0.5  # only act on a bar that closed within half a bar (stale signals are skipped)

AI_SYSTEM = """Du är ett riskfilter för en automatisk tradingstrategi. Du får en signal som strategins regler redan
har gett, med marknadsdata. Bedöm om affären ska tas. Var försiktig: avslå hellre än godkänn vid tveksamhet.
Tänk igenom trend, momentum, var priset ligger i förhållande till senaste swingar, risk/reward och dagens läge.
Svara ENDAST med ett JSON-objekt: {"approve": true|false, "reason": "en mening på svenska",
"analysis": "din tankegång i 3–6 meningar på svenska: vad du såg i datan och varför du landade där"}"""
AI_DECIDE_SYSTEM = """Du är en automatisk trader som följer ägarens strategi (nedan i datan). Du får marknadsdata för en
nyss stängd stapel och bestämmer vad som ska göras NU. Regelmotorn i servern stoppar allt som bryter mot reglerna
(SL krävs, max lot, max antal positioner, daglig förlustgräns) – planera inom dem. Följ strategin och dess mål: när
dess villkor är uppfyllda går du in. Kräv inte mer bekräftelse än strategin själv kräver – den som alltid väntar på en
stängning till missar rörelsen, och att stå utanför ett bra läge kostar lika mycket som en förlust. Vill du ha en
bekräftelse (t.ex. ett brott över en topp) så lägg en väntande entry vid den nivån i stället för att avvakta: då går
du in automatiskt om det händer. Använd kunskapsbanken (ägarens och dina inlärda principer) och lärdomarna från dina
tidigare affärer – de visar vad som har fungerat och inte. "varför_du_tillfrågas" säger vad som hände på stapeln.
Du får flera tidsramar ("andra_tidsramar"): de högre för riktning och viktiga nivåer (gå inte in rakt mot en stor
nivå på en högre tidsram), den lägre för att tajma entryn exakt. Läs dem som en trader som växlar mellan charter.
"trend" är läst från EMA 50/200 (riktning och lutning) – det är så en trader avgör trenden. "struktur" (högre/lägre
toppar OCH bottnar) är striktare och ofta "blandad" även i en tydlig trend; använd den som extra information, inte
som krav. "i rekyl" betyder att trenden gäller men priset just nu går emot den – ofta ett bra läge att gå in med trenden.
Stop loss: sätt SL där affären faktiskt är fel – bakom den swing-topp/botten eller nivå som ska hålla, med lite
marginal (t.ex. en del av ATR) så att en normal rekyl/swing inte slår ut dig. Inte så tight att vanligt brus tar den,
inte godtyckligt långt bort. SL kan aldrig flyttas längre bort senare, så välj den rätt från början och anpassa
storleken efter avståndet (risken). Tillåter "regler" fler positioner samtidigt ("max_positioner_samtidigt") kan du
lägga till i samma riktning ("buy"/"sell" igen) när ett nytt bra läge kommer; varje köp får egen SL och TP.
Ett beslut åt motsatt håll stänger alla positioner, "close" stänger alla och "move_sl" gäller alla.
Ditt minne mellan staplarna: "mina_senaste_beslut" är dina senaste beslut med motivering, och "min_plan" är planen
du skrev när du gick in. Följ planen så länge den gäller – stäng inte på en vanlig rekyl som planen räknade med – och
överge den bara när något i "ogiltig_om" har hänt eller läget tydligt har ändrats (säg då vad i "reason"). Du kan
skriva en ny "plan" när du avvaktar i en affär. Har du en budget ("dagens_status": saldo, eget kapital, fri marginal)
handlar du bara med den; en order som inte ryms i den fria marginalen stoppas.
Alla priser i datan är i samma enhet (ibland omskalade, och instrument/datum dolda) – svara SL och TP i samma enhet.
Svara ENDAST med ett JSON-objekt:
{"action": "buy" | "sell" | "close" | "move_sl" | "hold",
 "entry": pris eller null (null = köp/sälj direkt; ett pris = väntande entry som utförs automatiskt om priset når dit:
          bortom priset = stop, t.ex. köp vid brott över en topp; mot priset = limit, t.ex. köp på rekyl till ett stöd),
 "giltig_staplar": hur många staplar en väntande entry gäller (1–24, standard 6),
 "sl": pris eller null (krävs för buy/sell och move_sl; move_sl får bara flytta SL närmare priset),
 "tp": pris eller null,
 "plan": {"ogiltig_om": "vad som gör affären fel", "mål": "vart den ska", "hantering": "hur du sköter den"}
         (krävs vid buy/sell, annars null),
 "reason": "en mening på svenska",
 "analysis": "din tankegång i 3–6 meningar på svenska"}
"hold" = gör inget (också när det inte finns någon position och inget läge); en väntande entry ligger kvar.
Ett nytt buy/sell ersätter en väntande entry, "close" tar bort den. "min_väntande_entry" visar den som ligger."""
TRADES_EVERY = 60.0  # seconds between refreshes of an agent's trade history
TRADES_SHOWN = 50    # latest closed trades kept in the agent's snapshot (the app reads the rest from the archive)


def tag(aid: int) -> str:
    return f"agent:{aid}"


# An agent's own limits, set per agent in the app. The .env rules are for manual trading only; agents are checked
# against these instead (in TradeGate, on every order). SL is always required and ALLOW_REAL_ACCOUNT always applies.
AGENT_DEFAULTS = {"limits": {"max_lot": None, "max_positions": None, "max_daily_loss": None, "max_total_loss": None,
                             "capital": None},
                  "ai": {"provider": "claude", "model": ""}}
MAX_AGENT_LOT = 100.0
AGENT_COLORS = ("blue", "green", "orange", "red", "purple", "pink", "teal", "gray")  # the agent's avatar in the app
MAX_AGENT_POSITIONS = 20


def day_start(now: float, tz: str) -> int:
    from .rules import day_start as _ds
    return _ds(now, tz)


class AgentConfigError(ValueError):
    pass


def normalize_agent_config(cfg: Optional[Dict], rules=None) -> Dict:
    cfg = cfg or {}
    lim = {**AGENT_DEFAULTS["limits"], **(cfg.get("limits") or {})}
    out_l: Dict = {}
    if lim.get("max_lot") not in (None, "", 0):
        v = round(float(lim["max_lot"]), 2)
        if not 0 < v <= MAX_AGENT_LOT:
            raise AgentConfigError(f"Max lot måste vara mellan 0,01 och {MAX_AGENT_LOT:g}.")
        out_l["max_lot"] = v
    else:
        out_l["max_lot"] = None  # = AGENT_DEFAULT_MAX_LOT
    mp = lim.get("max_positions")
    if mp in (None, "", 0):
        out_l["max_positions"] = None  # the strategy's setting (default 1)
    else:
        mp = int(mp)
        if not 1 <= mp <= MAX_AGENT_POSITIONS:
            raise AgentConfigError(f"Max positioner måste vara 1–{MAX_AGENT_POSITIONS}.")
        out_l["max_positions"] = mp
    for k, label in (("max_daily_loss", "Max förlust per dag"), ("max_total_loss", "Max förlust totalt"), ("capital", "Budget")):
        v = lim.get(k)
        if v in (None, "", 0):
            out_l[k] = None
            continue
        v = abs(float(v))
        if v <= 0:
            raise AgentConfigError(f"{label} måste vara större än 0.")
        out_l[k] = round(v, 2)
    ai = {**AGENT_DEFAULTS["ai"], **(cfg.get("ai") or {})}
    if ai["provider"] not in ("claude", "codex"):
        raise AgentConfigError("AI måste vara Claude eller ChatGPT.")
    look = cfg.get("look") or {}
    emoji = str(look.get("emoji") or "").strip()[:8] or None
    color = look.get("color") if look.get("color") in AGENT_COLORS else None
    return {"limits": out_l, "ai": {"provider": ai["provider"], "model": str(ai.get("model") or "").strip()[:64]},
            "look": {"emoji": emoji, "color": color}}


class AgentRunner:
    def __init__(self, gate: TradeGate, store: Store, ai: Optional[AIService], tz: str, role: str = "main",
                 now: Callable[[], float] = time.time, news: Optional[NewsCalendar] = None):
        self.gate, self.store, self.ai, self.tz, self.role, self.now = gate, store, ai, tz, role, now
        self.news = news if news is not None else NewsCalendar(store, now=now)  # reads the shared news table
        self.id = f"{socket.gethostname()}:{os.getpid()}:{role}"
        self._held: set = set()
        self._trades: Dict[int, Dict] = {}  # agent id -> {"at": ts, "trades": [...]}
        self._warned: Dict[tuple, float] = {}       # (agent id, kind) -> last time logged
        self._reconnected: Dict[str, float] = {}    # symbol -> last stale-bar reconnect
        self._pend_until: Dict[int, float] = {}     # pending entry (order ticket) -> when it is cancelled
        self._last_ask: Dict[int, float] = {}       # AI strategies with trigger "events": agent id -> last AI call

    # ---- loop ----------------------------------------------------------------
    def tick(self) -> None:
        """One pass over this terminal's agents. Safe to call every few seconds."""
        account = self.gate.broker.account()
        login = int(account["login"])
        now = self.now()
        mine = set()
        for a in self.store.agents(login):
            if not a["enabled"]:
                continue
            if not self.store.agent_claim(a["id"], self.id, self.role, now + LEASE, now):
                continue
            mine.add(a["id"])
            if a["id"] not in self._held:
                self.store.agent_log(a["id"], "info", f"Startad på {'agentterminal' if self.role == 'agent' else 'huvudterminalen'}"
                                     f" ({self.id})")
            try:
                self.step(a, account)
                if a["last_error"]:
                    self.store.agent_update(a["id"], last_error=None)
            except Exception as e:  # one agent's failure must not stop the others
                log.exception("agent %s", a["id"])
                msg = e.message if isinstance(e, (BrokerError, RuleViolation)) else str(e)
                self.store.agent_update(a["id"], last_error=msg[:500])
                self.store.agent_log(a["id"], "error", msg[:500])
        for aid in self._held - mine:  # account switched or agent disabled: let go
            self.store.agent_release(aid, self.id)
        self._held = mine

    def release_all(self) -> None:
        for aid in self._held:
            self.store.agent_release(aid, self.id)
        self._held = set()

    # ---- one agent ------------------------------------------------------------
    def step(self, a: Dict, account: Dict) -> Optional[str]:
        """Returns what happened (for tests): None, 'skip', 'order', ..."""
        st = self.store.strategy(a["strategy_id"])
        if not st:
            self.store.agent_update(a["id"], enabled=0, last_error="Strategin finns inte längre.")
            return None
        s = st["config"]
        broker = self.gate.broker
        sym, tf = s["symbol"], s["timeframe"]
        secs = TIMEFRAMES[tf]
        own = [p for p in broker.positions() if str(p.get("comment") or "").startswith(tag(a["id"]))]
        own_orders = [o for o in broker.orders() if str(o.get("comment") or "").startswith(tag(a["id"]))]
        self.store.agent_update(a["id"], heartbeat=self.now(), snapshot={
            "equity": account["equity"], "balance": account["balance"], "is_demo": account.get("is_demo"),
            "positions": self._positions(a["id"], own),
            "trades": self._trade_history(a["id"])[:TRADES_SHOWN], "stats": self._trade_stats(a["id"])})

        if self._loss_limit_hit(a, own):
            return "stopped"
        own = self._close_at_hour(a, s, own)

        need = lookback(s)
        bars = broker.candles(sym, tf, need + 2)
        now = self.now()
        if bars and bars[-1]["time"] > now + 60:
            # bars "from the future": the MT5 server-time offset is wrong (measured before the terminal had live
            # prices). Without this the newest bars never count as closed and the agent waits silently forever.
            self._warn(a, "clock", f"Tiderna från MT5 ligger {int((bars[-1]['time'] - now) // 60)} min fram i tiden "
                                   f"för {sym} – mäter om tidsskillnaden mot brokerns server.")
            if hasattr(broker, "refresh_offset"):
                broker.refresh_offset()
                bars = broker.candles(sym, tf, need + 2)
            if not bars or bars[-1]["time"] > now + 60:
                return None
        closed = [b for b in bars if b["time"] + secs <= now]  # the forming bar is never used
        if len(closed) < need:
            self._warn(a, "history", f"Väntar på historik: MT5 gav {len(closed)} av {need} staplar som strategin "
                                     f"behöver för {sym} {tf}. Hämtas efter hand – annars höj 'Max bars in chart' i MT5.")
            return None
        last = closed[-1]["time"]
        # Measured from the newest bar, the forming one included: right after a market break (gold's daily pause
        # 23:00-00:00) the last closed bar is an hour old but the new bar is already forming - that is fine.
        if now - (bars[-1]["time"] + secs) > max(2 * secs, 180) and self._market_live(sym):
            # the price moves but MT5 hands out no new bars (the terminal's history stopped syncing): re-attach
            self._warn(a, "stale", f"MT5 levererar inga nya {tf}-staplar för {sym} (senaste stängde "
                                   f"{int((now - last - secs) // 60)} min sedan) – återansluter terminalen.")
            if now - self._reconnected.get(sym, 0) > 300 and hasattr(broker, "reconnect"):
                self._reconnected[sym] = now
                try:
                    broker.reconnect()
                    broker.symbol_spec(sym)  # selects the symbol again
                except Exception as e:
                    log.warning("reconnect after stale bars: %s", e)
            return None
        if a["last_bar"] and last <= a["last_bar"]:
            return None  # already handled this bar
        self.store.agent_update(a["id"], last_bar=last)
        if not a["last_bar"] or now - (last + secs) > secs * MAX_BAR_AGE:
            return None  # first pass after start, or a stale bar: just remember where we are

        if s["template"] == "ai":
            return self._ai_step(a, s, closed, own, account, own_orders)

        signals = Signals(s, closed, self.tz)
        for p in own:  # custom exit rules
            if signals.exit_at(len(closed) - 1, p["side"]):
                self.gate.close(p["ticket"])
                self.store.agent_log(a["id"], "close", f"Stängde #{p['ticket']}: exit-regeln uppfylld",
                                     {"ticket": p["ticket"], "rule": s["rules"]["exit_long" if p["side"] == "buy" else "exit_short"]})
                own = [x for x in own if x["ticket"] != p["ticket"]]
        sig = signals.at(len(closed) - 1)
        if not sig:
            return None
        side = sig["side"]
        self.store.agent_log(a["id"], "signal", f"{'Köp' if side == 'buy' else 'Sälj'}signal {sym} {tf}: {sig['reason']}",
                             {"indicators": sig["indicators"], "bar": last})

        if s["filters"]["close_on_opposite"]:
            for p in own:
                if p["side"] != side:
                    self.gate.close(p["ticket"])
                    self.store.agent_log(a["id"], "close", f"Stängde #{p['ticket']} på motsignal", {"ticket": p["ticket"]})
            own = [p for p in own if p["side"] == side]
        if self._at_max(a, s, own, own_orders):
            return "skip"
        return self._enter(a, s, sig)

    def _warn(self, a: Dict, kind: str, msg: str, every: float = 600) -> None:
        """A problem that would otherwise make the agent silently do nothing: logged at most every 10 minutes."""
        k = (a["id"], kind)
        if self.now() - self._warned.get(k, 0) >= every:
            self._warned[k] = self.now()
            self.store.agent_log(a["id"], "error", msg)

    def _market_live(self, sym: str) -> bool:
        """The symbol has a fresh tick (the market is open), so missing bars are a terminal problem."""
        try:
            t = self.gate.broker.tick(sym)
            return self.now() - t["time_msc"] / 1000 < 120
        except Exception:
            return False

    def _close_at_hour(self, a: Dict, s: Dict, own: List[Dict]) -> List[Dict]:
        """filters.close_hour: positions still open at that hour (Swedish time) are closed - e.g. 22 = flat before
        the daily rollover. Only positions opened before that hour today."""
        ch = int(s["filters"].get("close_hour") or 0)
        if not ch or not own:
            return own
        z = ZoneInfo(self.tz)
        now = datetime.fromtimestamp(self.now(), z)
        cutoff = now.replace(hour=ch % 24, minute=0, second=0, microsecond=0)
        if ch == 24 or now < cutoff:
            return own
        keep = []
        for p in own:
            if p.get("time") and p["time"] < cutoff.timestamp():
                self.gate.close(p["ticket"])
                self.store.agent_log(a["id"], "close", f"Stängde #{p['ticket']}: strategins stängningstid kl {ch}",
                                     {"ticket": p["ticket"]})
            else:
                keep.append(p)
        return keep

    def _at_max(self, a: Dict, s: Dict, own: List[Dict], own_orders: List[Dict]) -> bool:
        """The strategy's own cap on simultaneous positions (the server's rules cap the whole account on top)."""
        cap = int(self._cfg(a)["limits"]["max_positions"] or s["filters"].get("max_positions") or 1)
        if len(own) + len(own_orders) < cap:
            return False
        self._skip(a, f"Strategin har redan {len(own) + len(own_orders)} av max {cap} position{'er' if cap > 1 else ''} öppna.")
        return True

    def _positions(self, aid: int, own: List[Dict]) -> List[Dict]:
        why = self._order_payloads(aid) if own else {}
        out = []
        for p in own:
            w = why.get(int(p["ticket"])) or {}
            out.append({**{k: p.get(k) for k in ("ticket", "symbol", "side", "volume", "price_open", "sl", "tp", "profit",
                                                  "time")}, "signal": w.get("signal"), "ai": w.get("ai")})
        return out

    def _order_payloads(self, aid: int) -> Dict[int, Dict]:
        """position id -> the agent's order event payload (signal, AI verdict) for that position."""
        orders: Dict[int, Dict] = {}
        for e in self.store.agent_events(aid, 500):
            if e["kind"] == "order" and e["payload"]:
                r = e["payload"].get("result") or {}
                for k in ("position", "order"):
                    if r.get(k):
                        orders[int(r[k])] = e["payload"]
        return orders

    def _cfg(self, a: Dict) -> Dict:
        try:
            return normalize_agent_config(a.get("config"))
        except AgentConfigError:
            return normalize_agent_config(None)

    def _gate_agent(self, a: Dict, s: Dict) -> Dict:
        """What TradeGate checks this agent's orders against (its own limits, not the manual .env rules)."""
        lim = dict(self._cfg(a)["limits"])
        lim["max_positions"] = lim["max_positions"] or int(s["filters"].get("max_positions") or 1)
        return {"id": a["id"], "limits": lim}

    def _budget(self, a: Dict, own: List[Dict]) -> Optional[Dict]:
        """The agent's own cash when it has a budget: budget + its closed results since start, open P/L and the margin
        its positions use (like an account of its own inside the real one)."""
        cap = self._cfg(a)["limits"].get("capital")
        if not cap:
            return None
        trades = self._trade_history(a["id"])
        closed = sum(t["net_profit"] for t in trades if t["close_time"] >= (a.get("created_at") or 0))
        floating = sum(float(p.get("profit") or 0) for p in own if "price_open" in p)
        used = 0.0
        for p in own:
            if "price_open" in p:
                try:
                    used += float(self.gate.broker.calc_margin(p["symbol"], p["side"], float(p["volume"]), float(p["price_open"])))
                except Exception:
                    pass
        bal = float(cap) + closed
        return {"budget": float(cap), "saldo": round(bal, 2), "eget_kapital": round(bal + floating, 2),
                "marginal": round(used, 2), "fri_marginal": round(bal + floating - used, 2)}

    def _loss_limit_hit(self, a: Dict, own: List[Dict]) -> bool:
        """The agent's own loss limits: today's and total result (closed trades + open positions). When one is
        reached the agent stops itself; its open positions keep their SL/TP."""
        lim = self._cfg(a)["limits"]
        if not lim["max_daily_loss"] and not lim["max_total_loss"] and not lim.get("capital"):
            return False
        floating = sum(float(p.get("profit") or 0) for p in own)
        trades = self._trade_history(a["id"])
        day0 = day_start(self.now(), self.tz)
        today = sum(t["net_profit"] for t in trades if t["close_time"] >= day0) + floating
        total = sum(t["net_profit"] for t in trades if t["close_time"] >= (a.get("created_at") or 0)) + floating
        why = None
        if lim["max_daily_loss"] and today <= -lim["max_daily_loss"]:
            why = f"max förlust per dag ({-lim['max_daily_loss']:.2f} USD) nådd: {today:+.2f} USD idag"
        elif lim["max_total_loss"] and total <= -lim["max_total_loss"]:
            why = f"max förlust totalt ({-lim['max_total_loss']:.2f} USD) nådd: {total:+.2f} USD sedan start"
        elif lim.get("capital") and total <= -lim["capital"]:
            why = f"budgeten ({lim['capital']:.2f} USD) är slut: {total:+.2f} USD sedan start"
        if not why:
            return False
        self.store.agent_update(a["id"], enabled=0, runner=None, runner_role=None, lease_until=None,
                                last_error=f"Stoppad: {why}.")
        self.store.agent_log(a["id"], "error", f"Agenten stoppade sig själv: {why}. Öppna positioner ligger kvar med sin SL/TP.")
        return True

    def _trade_stats(self, aid: int) -> Dict:
        """Today's and the last 30 days' closed result (the snapshot's trade list is only the latest ones)."""
        trades = self._trade_history(aid)
        day0, d30 = day_start(self.now(), self.tz), self.now() - 30 * 86400
        last = [t for t in trades if t["close_time"] >= d30]
        return {"today": round(sum(t["net_profit"] for t in trades if t["close_time"] >= day0), 2),
                "net_30d": round(sum(t["net_profit"] for t in last), 2), "count_30d": len(last),
                "wins_30d": sum(1 for t in last if t["net_profit"] > 0)}

    def _trade_history(self, aid: int) -> List[Dict]:
        """The agent's closed trades since it was made (at least 30 days, at most a year back), newest first, refreshed
        at most every TRADES_EVERY seconds. All of them count for its loss limits and budget; the snapshot keeps the
        latest TRADES_SHOWN plus a summary (`_trade_stats`) so the app can show them even when this terminal is logged
        in to another account than the app."""
        cached = self._trades.get(aid)
        if cached and time.time() - cached["at"] < TRADES_EVERY:
            return cached["trades"]
        now = int(time.time())
        made = int((self.store.agent(aid) or {}).get("created_at") or now)
        deals = self.gate.broker.deals(max(now - 365 * 86400, min(now - 30 * 86400, made)), now + 86400)
        ids = {d["position_id"] for d in deals if d["entry"] == "in" and str(d.get("comment") or "").startswith(tag(aid))}
        orders = self._order_payloads(aid)
        ids |= {d["position_id"] for d in deals if d["position_id"] in orders}
        out = []
        for t in group_trades([d for d in deals if d["position_id"] in ids]):
            p = orders.get(t["position_id"]) or {}
            out.append({**t, "signal": p.get("signal"), "ai": p.get("ai"), "sl0": (p.get("request") or {}).get("sl")})
        self._trades[aid] = {"at": time.time(), "trades": out}
        return out

    # ---- AI-driven strategy ------------------------------------------------------
    def _ai_step(self, a: Dict, s: Dict, closed: List[Dict], own: List[Dict], account: Dict,
                 own_orders: Optional[List[Dict]] = None) -> Optional[str]:
        if not self.ai:
            return self._skip(a, "AI är inte tillgänglig i den här processen.")
        if not own and not in_session(s, self.now(), self.tz):
            return None
        broker = self.gate.broker
        sym = s["symbol"]
        status = self.gate.agent_status(self._gate_agent(a, s))
        ai_cfg = s["ai_strategy"]
        m = Market(closed)
        i = len(closed) - 1
        secs = TIMEFRAMES[s["timeframe"]]
        own_orders = list(own_orders or [])
        for o in list(own_orders):  # a pending entry the AI set up lives a few bars, then it is cancelled
            until = self._pend_until.get(o["ticket"]) or (float(o.get("time") or self.now()) + PENDING_BARS * secs)
            if self.now() >= until:
                self._cancel_pending(a, o, "gick ut utan att fyllas")
                own_orders.remove(o)
        if ai_cfg.get("learn", True):
            self._review_closed(a, s, closed)
        reasons = (["öppen position"] if len(own) == 1 else [f"{len(own)} öppna positioner"]) if own else []
        if ai_cfg.get("trigger") == "events":
            reasons += m.triggers(i)
            if not reasons and self.now() - self._last_ask.get(a["id"], 0) < HEARTBEAT_S:
                return None  # nothing happened: no AI call (same rule as the blind test)
            reasons = reasons or ["rutinkoll (inget särskilt har hänt på ett tag)"]
        self._last_ask[a["id"]] = self.now()
        ind = {"ema20": m.ema20[i], "ema50": m.ema50[i], "rsi14": m.rsi[i], "atr14": m.atr[i]}
        tick, spec = broker.tick(sym), broker.symbol_spec(sym)
        others = [p for p in broker.positions() + broker.orders() if p.get("ticket") not in {o["ticket"] for o in own}]
        a14 = m.atr[i] or 0
        position = []  # every open position of this agent (several when it may add), each with its own SL
        for p0 in own:
            sl0 = p0["sl"] if p0.get("sl") and abs(p0["price_open"] - p0["sl"]) > 0.1 * a14 else \
                (p0["price_open"] - a14 if p0["side"] == "buy" else p0["price_open"] + a14)
            position.append({"side": p0["side"], "entry": p0["price_open"], "sl": p0.get("sl"), "sl0": sl0, "tp": p0.get("tp"),
                             "volume": p0.get("volume"),
                             "bars_held": int((self.now() - p0.get("time", self.now())) // TIMEFRAMES[s["timeframe"]])})
        cap = int(self._cfg(a)["limits"]["max_positions"] or s["filters"].get("max_positions") or 1)
        now = self.now()
        news = news_window(self.news.events(int(now) - 1800, int(now) + 4 * 3600, sym, "medium") if self.news else [],
                           now, False)
        lessons = format_lessons(self.store.lessons(a["strategy_id"], active=True, limit=100),
                                 ai_cfg.get("lessons_in_prompt", 12)) if ai_cfg.get("learn", True) else []
        views = {}
        for vtf in view_timeframes(s["timeframe"]):  # zoom out for direction and levels, in for the entry
            try:
                views[vtf] = broker.candles(sym, vtf, VIEW_HISTORY + 2)
            except Exception as e:
                log.warning("agent %s: no %s bars: %s", a["id"], vtf, e)
        o0 = own_orders[0] if own_orders else None
        pending = {"side": o0["side"], "kind": o0.get("kind") or "stop", "entry": o0.get("price"), "sl": o0.get("sl"),
                   "tp": o0.get("tp"), "bars_left": max(0, int(((self._pend_until.get(o0["ticket"]) or (float(o0.get("time") or 0) + PENDING_BARS * secs))
                                                               - self.now()) // secs))} if o0 else None
        recent, plan = self._memory(a, own, own_orders)
        budget = self._budget(a, own)
        min_rr = float(s["risk"].get("min_rr") or 0)
        min_sl_atr = float(s["risk"].get("min_sl_atr") or 0)
        prompt = decision_prompt(
            s, m, i, bar_seconds=TIMEFRAMES[s["timeframe"]], quote=tick, position=position, news=news, pending=pending,
            plan=plan, recent=recent,
            status={"pnl": status["pnl_today"], "kvar_av_forlustgrans": status["remaining_loss_allowance"],
                    "låst": status["locked"], **(budget or {})},
            rules={"max_lot": self._gate_agent(a, s)["limits"]["max_lot"] or AGENT_DEFAULT_MAX_LOT,
                   "lotstorlek": s["risk"]["lot"] if s["risk"]["sizing"] == "fixed" else f"risk {s['risk']['risk_usd']} USD per affär",
                   **({"max_positioner_samtidigt": cap} if cap > 1 else {}),
                   **({"minsta_vinst_risk": min_rr_text(min_rr)} if min_rr > 0 else {}),
                   **({"minsta_sl_avstånd": sl_floor_text(min_sl_atr, ind["atr14"])} if min_sl_atr > 0 and ind.get("atr14") else {}),
                   **({"ingångar": NO_LIMIT_TEXT} if s["risk"].get("no_limit") else {})},
            lessons=lessons, reasons=reasons, blind=None, symbol=sym, other_exposure=bool(others), views=views)
        ai = self._cfg(a)["ai"]
        if not own and not own_orders and ai_cfg.get("screen", True):  # same pre-screen as the blind test: a fast model looks first
            try:
                listed = next((p.get("models") for p in self.ai.status() if p.get("id") == ai["provider"]), None)
            except Exception:
                listed = None
            fast = screen_model(ai["provider"], listed)
            if fast:
                try:
                    if parse_screen(self.ai.ask(ai["provider"], prompt, SCREEN_SYSTEM, model=fast, key=f"agent-{a['id']}-screen")) is False:
                        return None
                except Exception as e:
                    log.warning("agent %s screen failed: %s", a["id"], e)
        try:
            text = self.ai.ask(ai["provider"], prompt, AI_DECIDE_SYSTEM, model=ai["model"] or None, key=f"agent-{a['id']}")
        except Exception as e:
            return self._skip(a, f"AI-anropet misslyckades: {e}")
        d = parse_decision(text) or {}
        action = d.get("action")
        reason, analysis = d.get("reason") or "", d.get("analysis") or ""
        verdict = {"approve": action in ("buy", "sell"), "decision": action, "reason": reason, "analysis": analysis,
                   "reasons": reasons, "plan": d.get("plan")}
        if action not in ("buy", "sell", "close", "move_sl", "hold"):
            self.store.agent_log(a["id"], "ai", "Oläsbart AI-svar – inget gjort.", {"decision": "error", "analysis": text[:1000]})
            return "skip"
        label = {"buy": "köp", "sell": "sälj", "close": "stäng", "move_sl": "flytta SL", "hold": "avvakta"}[action]
        self.store.agent_log(a["id"], "ai", f"AI: {label} – {reason}", verdict)
        if action == "hold":
            return None
        if action == "close":
            for o in own_orders:
                self._cancel_pending(a, o, "AI:n stängde")
            for p in own:
                self.gate.close(p["ticket"])
                self.store.agent_log(a["id"], "close", f"Stängde #{p['ticket']} på AI:ns beslut", {"ticket": p["ticket"]})
            return "close"
        if action == "move_sl":
            for p in own:
                if d.get("sl"):
                    try:
                        self.gate.modify(p["ticket"], float(d["sl"]), p.get("tp"))  # the rules refuse a wider SL
                    except Exception as e:  # e.g. wider than this position's SL: the others still move
                        self.store.agent_log(a["id"], "info", f"SL på #{p['ticket']} flyttades inte: {e}")
                        continue
                    self.store.agent_log(a["id"], "info", f"Flyttade SL på #{p['ticket']} till {d['sl']}")
            return "modify"
        side = action
        for o in own_orders:  # a new decision replaces an earlier pending entry
            self._cancel_pending(a, o, "ersatt av nytt beslut")
        own_orders = []
        for p in own:
            if p["side"] == side:
                continue
            self.gate.close(p["ticket"])
            self.store.agent_log(a["id"], "close", f"Stängde #{p['ticket']} inför vändning", {"ticket": p["ticket"]})
        own = [p for p in own if p["side"] == side]
        if own and cap <= 1:
            return None  # already in
        if self._at_max(a, s, own, own_orders):
            return "skip"
        entry = tick["ask"] if side == "buy" else tick["bid"]
        kind, want = "market", d.get("entry")
        if isinstance(want, (int, float)) and abs(want - entry) > 0.05 * (ind["atr14"] or 0):
            # "buy/sell when the price gets to X": a stop order beyond the price, a limit order against it
            kind, entry = ("stop" if (want > entry) == (side == "buy") else "limit"), float(want)
        if kind == "limit" and s["risk"].get("no_limit"):
            return self._skip(a, "Limitentry – strategin tillåter bara direkt eller stopp.")
        sl = d.get("sl")
        if not isinstance(sl, (int, float)) or (side == "buy" and sl >= entry) or (side == "sell" and sl <= entry):
            atr_v = ind["atr14"] or 0
            if not atr_v:
                return self._skip(a, "AI:n gav ingen giltig SL.")
            sl = levels(s, side, entry, atr_v, spec["digits"])["sl"]  # fall back to the strategy's ATR stop
        tp = d.get("tp") if isinstance(d.get("tp"), (int, float)) else None
        if tp is not None and not ((side == "buy" and tp > entry) or (side == "sell" and tp < entry)):
            tp = None
        atr_v = ind["atr14"] or 0
        if min_sl_atr > 0 and atr_v and abs(entry - float(sl)) + 1e-12 < min_sl_atr * atr_v:  # a stop inside the normal noise
            return self._skip(a, f"SL ligger bara {abs(entry - float(sl)) / atr_v:.1f} ATR bort – strategin kräver minst {min_sl_atr:g} ATR.")
        if min_rr > 0:  # the strategy's floor for reward vs. risk
            rr = abs(tp - entry) / (abs(entry - float(sl)) or 1e-9) if tp is not None else 0.0
            if rr + 1e-9 < min_rr:
                return self._skip(a, f"TP {'saknas' if tp is None else f'ligger bara {rr:.1f} R bort'} – strategin kräver minst {min_rr:g} R.")
        sig = {"side": side, "reason": f"AI-beslut: {reason}", "atr": abs(entry - float(sl)) / max(s["risk"]["sl_atr"], 1e-9),
               "indicators": ind, "time": closed[-1]["time"]}
        if kind != "market":
            sig["entry"], sig["kind"] = round(entry, spec["digits"]), kind
            sig["valid_bars"] = int(d.get("valid_bars") or PENDING_BARS)
        return self._enter(a, s, sig, sl=round(float(sl), spec["digits"]), tp=round(float(tp), spec["digits"]) if tp else None,
                           verdict=verdict)

    def _memory(self, a: Dict, own: List[Dict], own_orders: List[Dict]):
        """What the AI remembers between bars (same as the blind test): its latest decisions with their reasons, and the
        plan it wrote for the trade (or pending entry) it is in now."""
        evs = [e for e in self.store.agent_events(a["id"], 60) if e["kind"] in ("ai", "order") and e.get("payload")]
        recent = [{"tid": _tlabel(int(e["ts"]), False), "beslut": e["payload"].get("decision"),
                   "motivering": str(e["payload"].get("reason") or "")[:200]}
                  for e in evs if e["kind"] == "ai" and e["payload"].get("decision")][:RECENT_SHOWN][::-1]
        plan = None
        live = own + own_orders
        if live:
            since = min(float(p.get("time") or 0) for p in live) - 3600  # the decision came shortly before the fill
            for e in evs:
                pl = (e["payload"].get("ai") or {}).get("plan") if e["kind"] == "order" else e["payload"].get("plan")
                if e["ts"] >= since and pl:
                    plan = pl
                    break
        return recent or None, plan

    def _cancel_pending(self, a: Dict, o: Dict, why: str) -> None:
        try:
            self.gate.cancel(o["ticket"])
            self.store.agent_log(a["id"], "info", f"Väntande order #{o['ticket']} togs bort: {why}", {"ticket": o["ticket"]})
        except Exception as e:  # already filled or gone
            log.info("agent %s: cancel #%s: %s", a["id"], o["ticket"], e)
        self._pend_until.pop(o["ticket"], None)

    def _review_closed(self, a: Dict, s: Dict, closed: List[Dict]) -> None:
        """Self-review: one closed trade per step, REVIEW_AFTER bars after it closed (so the AI also sees what the
        price did next). The lesson goes into the strategy's lessons, used in its next decisions."""
        secs = TIMEFRAMES[s["timeframe"]]
        login = int(self.gate.broker.account()["login"])
        now = self.now()
        for t in self._trade_history(a["id"]):
            ref = f"{login}:{t['position_id']}"
            if not t.get("closed", True) or not t.get("sl0") or not t.get("close_time"):
                continue
            if now - t["close_time"] < REVIEW_AFTER * secs or now - t["close_time"] > 3 * 86400:
                continue
            if self.store.lesson_has_ref(ref):
                continue
            ent = {"side": t["side"], "entry": t["open_price"], "sl0": t["sl0"], "tp": None, "time": t["open_time"],
                   "exit_time": t["close_time"], "exit_reason": "stängd",
                   "reason": (t.get("ai") or {}).get("reason"), "analysis": (t.get("ai") or {}).get("analysis"),
                   "reasons": (t.get("ai") or {}).get("reasons")}
            risk = abs(ent["entry"] - ent["sl0"]) or 1e-9
            px = t["close_price"]
            ent["r"] = round(((px - ent["entry"]) if ent["side"] == "buy" else (ent["entry"] - px)) / risk, 2)
            during = [b for b in closed if t["open_time"] - secs < b["time"] <= t["close_time"]]
            ent.update(excursion(ent, during))
            window = [b for b in closed if t["open_time"] - 30 * secs <= b["time"] <= t["close_time"] + REVIEW_AFTER * secs][-140:]
            try:
                ai = self._cfg(a)["ai"]
                rv = parse_review(self.ai.ask(ai["provider"], review_prompt(ent, window, None), REVIEW_SYSTEM,
                                              model=ai["model"] or None, key=f"agent-{a['id']}-review"))
            except Exception as e:
                log.warning("agent %s review failed: %s", a["id"], e)
                rv = None
            if not rv:  # don't retry forever
                self.store.lesson_add(a["strategy_id"], "live", "(granskningen misslyckades)", ref=ref, active=False,
                                      result_r=ent["r"])
                return
            self.store.lesson_add(a["strategy_id"], "live", rv["lesson"], ref=ref, active=True, result_r=ent["r"],
                                  verdict=rv["verdict"], tags=rv["tags"])
            self.store.agent_log(a["id"], "ai", f"Lärdom efter #{t['position_id']} ({ent['r']:+.1f}R): {rv['lesson']}",
                                 {"decision": "review", "verdict": rv["verdict"], "tags": rv["tags"]})
            return

    def _skip(self, a: Dict, why: str, payload: Optional[Dict] = None) -> str:
        self.store.agent_log(a["id"], "skip", why, payload)
        return "skip"

    def _enter(self, a: Dict, s: Dict, sig: Dict, sl: Optional[float] = None, tp: Optional[float] = None,
               verdict: Optional[Dict] = None) -> str:
        broker, engine = self.gate.broker, self.gate.engine
        sym, side = s["symbol"], sig["side"]
        if not in_session(s, self.now(), self.tz):
            return self._skip(a, "Utanför strategins handelstider.")
        cd = int(s["filters"].get("cooldown_bars") or 0)
        if cd:
            last = next((e for e in self.store.agent_events(a["id"], 200) if e["kind"] == "order"), None)
            if last and self.now() - last["ts"] < cd * TIMEFRAMES[s["timeframe"]]:
                return self._skip(a, f"Väntetid: minst {cd} staplar mellan affärer.")
        ev = self.news.blocking(sym, self.now(), s["filters"].get("news")) if self.news else None
        if ev:
            return self._skip(a, f"Nyhetsfilter: {news_describe(ev)}.", {"news": ev})
        ga = self._gate_agent(a, s)
        status = self.gate.agent_status(ga)
        if status["locked"]:
            return self._skip(a, f"Handlar inte mer idag: {status['lock_reason']}.")

        tick, spec = broker.tick(sym), broker.symbol_spec(sym)
        kind = sig.get("kind") or "market"
        entry = sig["entry"] if kind != "market" else (tick["ask"] if side == "buy" else tick["bid"])
        lv = levels(s, side, entry, sig["atr"], spec["digits"], sig)
        if sl is not None:  # the AI chose its own levels
            lv = {"sl": sl, "tp": tp}
        loss_per_lot = abs(broker.calc_profit(sym, side, 1.0, entry, lv["sl"]))
        vol = volume(s, loss_per_lot, spec, float(ga["limits"]["max_lot"] or AGENT_DEFAULT_MAX_LOT))
        if vol <= 0:
            return self._skip(a, "Risken räcker inte till minsta lotstorlek.")
        own = [p for p in broker.positions() if agent_of(p.get("comment")) == int(a["id"])]
        budget = self._budget(a, own)
        if budget:  # the agent trades its own budget: the new position's margin has to fit in what is free of it
            need = float(broker.calc_margin(sym, side, vol, entry))
            if need > budget["fri_marginal"]:
                return self._skip(a, f"Budgeten räcker inte: {need:.2f} USD marginal behövs, {budget['fri_marginal']:.2f} USD fritt.")
        req = {"symbol": sym, "side": side, "kind": kind, "volume": vol, "sl": lv["sl"], "tp": lv["tp"],
               "comment": tag(a["id"]), **({"price": entry} if kind != "market" else {})}
        pre = self.gate.preview(req, agent=ga)
        if not pre["ok"]:
            return self._skip(a, f"Regel: {pre['message']}", {"code": pre["code"], "request": req})

        if s["ai_filter"]["enabled"] and verdict is None:
            ok, reason, analysis = self._ai_filter(a, s, sig, req, pre, status)
            verdict = {"approve": ok, "reason": reason, "analysis": analysis}
            self.store.agent_log(a["id"], "ai", f"AI {'godkände' if ok else 'avslog'}: {reason}", verdict)
            if not ok:
                return "skip"

        res = self.gate.place(req, agent=ga)
        if kind != "market":
            ticket = (res.get("result") or {}).get("order")
            if ticket:
                self._pend_until[int(ticket)] = self.now() + int(sig.get("valid_bars") or PENDING_BARS) * TIMEFRAMES[s["timeframe"]]
            verb = f"Väntande {'köp' if side == 'buy' else 'sälj'} ({kind}) vid {entry}:"
        else:
            verb = "Köpte" if side == "buy" else "Sålde"
        tp = f" · TP {lv['tp']}" if lv["tp"] else ""
        self.store.agent_log(a["id"], "order", f"{verb} {vol} {sym} · SL {lv['sl']}{tp} · risk {res.get('risk_at_sl')} USD",
                             {"request": req, "result": res.get("result"), "risk_at_sl": res.get("risk_at_sl"),
                              "signal": {"reason": sig["reason"], "indicators": sig["indicators"], "bar": sig["time"]},
                              "ai": verdict})
        self._trades.pop(a["id"], None)
        return "order"

    def _ai_filter(self, a: Dict, s: Dict, sig: Dict, req: Dict, pre: Dict, status: Dict):
        if not self.ai:
            return False, "AI är inte tillgänglig i den här processen.", ""
        bars = self.gate.broker.candles(s["symbol"], s["timeframe"], 60)
        prompt = json.dumps({
            "strategi": {"namn": s["name"], "mall": s["template"], "parametrar": s["params"], "symbol": s["symbol"],
                         "tidsram": s["timeframe"]},
            "signal": {"riktning": req["side"], "orsak": sig["reason"], "indikatorer": sig["indicators"]},
            "order": {"lot": req["volume"], "sl": req["sl"], "tp": req["tp"], "risk_usd": pre.get("risk_at_sl")},
            "dagens_status": {"pnl": status["pnl_today"], "kvar_av_forlustgrans": status["remaining_loss_allowance"]},
            "senaste_staplar_ohlc": [[b["time"], b["open"], b["high"], b["low"], b["close"]] for b in bars],
            "agarens_instruktioner": s["ai_filter"]["instructions"] or None,
        }, ensure_ascii=False)
        try:
            ai = self._cfg(a)["ai"]
            text = self.ai.ask(ai["provider"], prompt, AI_SYSTEM, model=ai["model"] or None, key=f"agent-{a['id']}")
        except Exception as e:
            return False, f"AI-anropet misslyckades ({e}) – ingen affär.", ""
        m = re.search(r"\{.*\}", text, re.S)
        try:
            d = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            d = {}
        if not isinstance(d.get("approve"), bool):
            return False, "Oläsbart AI-svar – ingen affär.", text[:1000]
        return d["approve"], str(d.get("reason") or "")[:300], str(d.get("analysis") or "")[:2000]


def _structure_summary(bars: List[Dict]) -> Dict:
    """Market structure for the AI: last swings, trend structure on this timeframe and on H1."""
    from .expr import _htf_structure, _structure, _swings
    h, l = [b["high"] for b in bars], [b["low"] for b in bars]
    sh, sl = _swings(h, l, 2)
    st = _structure(h, l, 2)
    h1 = _htf_structure(bars, 3600, 2)
    lab = {1.0: "upp (högre toppar och bottnar)", -1.0: "ner (lägre toppar och bottnar)", 0.0: "blandad", None: "okänd"}
    return {"senaste_swing_high": sh[-1], "senaste_swing_low": sl[-1], "struktur": lab.get(st[-1] if st else None),
            "h1_struktur": lab.get(h1[-1] if h1 else None)}


def describe(a: Dict, store: Store, now: float) -> Dict:
    """Agent as shown in the app: running state from the lease and heartbeat."""
    st = store.strategy(a["strategy_id"])
    running = bool(a["enabled"] and a["lease_until"] and a["lease_until"] >= now)
    return {**{k: a[k] for k in ("id", "strategy_id", "login", "last_error", "snapshot", "heartbeat", "last_bar")},
            "name": a.get("name") or (st["name"] if st else f"Agent {a['id']}"),
            "config": a.get("config") or {},
            "enabled": bool(a["enabled"]), "strategy": st["config"] if st else None,
            "strategy_name": st["name"] if st else "(borttagen)",
            "running": running, "runner_role": a["runner_role"] if running else None,
            "last_event": next(iter(store.agent_events(a["id"], 1)), None),
            "timeframe_s": TIMEFRAMES.get(st["config"]["timeframe"]) if st else None}
