"""Rule engine. Runs inside the bridge before every order and cannot be bypassed from the UI.

All order paths (REST, future AI agent, anything else) must go through `TradeGate`.
"""
from __future__ import annotations

import threading
import re
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

from .broker import Broker
from .config import RuleConfig
from .oslock import file_lock
from .store import Store


AGENT_DEFAULT_MAX_LOT = 0.10  # an agent without its own max lot


def tag_agent(aid: int) -> str:
    return f"agent:{aid}"


def agent_of(comment) -> Optional[int]:
    """The agent that owns a position/order/deal, from its comment ("agent:<id>"), else None (manual)."""
    m = re.match(r"\s*agent:(\d+)", str(comment or ""))
    return int(m.group(1)) if m else None


def day_start(now: float, tz: str) -> int:
    """Unix time of today's midnight in the trading time zone."""
    d = datetime.fromtimestamp(now, ZoneInfo(tz))
    return int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


class RuleViolation(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RuleEngine:
    def __init__(self, cfg: RuleConfig, store: Store, tz: str, symbols: List[str],
                 now: Callable[[], float] = time.time):
        self.cfg = cfg
        self.store = store
        self.tz = ZoneInfo(tz)
        self.symbols = symbols
        self.now = now
        self.login = 0  # MT5 account the daily state belongs to; set on every evaluate()

    # ---- daily state -------------------------------------------------------
    def today(self) -> str:
        return datetime.fromtimestamp(self.now(), self.tz).strftime("%Y-%m-%d")

    def log(self, kind: str, code: str, message: str, payload: Optional[Dict] = None) -> None:
        self.store.log(self.login, self.today(), kind, code, message, payload)

    ALL = 0  # day_state login for what is shared by every account: the manual day lock
    SELF_LOCK = "Du låste din egen handel för resten av dagen"

    def evaluate(self, account: Dict, risk: Optional[float] = None) -> Dict:
        """Roll the trading day, record start equity, and set lock / target flags. Idempotent.
        Each MT5 login has its own start equity, but the manual daily loss limit counts every account together
        (owner, Dec 2026): today's manual P/L of the other accounts (as last seen - the bridge sees one account at
        a time, agent terminals keep theirs fresh) is added, so is the risk they had at stake, and reaching the
        limit locks manual trading on every account. `risk` = this account's manual risk at stake now.
        Demo accounts are left out of that (owner, Dec 2026): they are not in the real accounts' sum, a demo
        account counts only its own P/L against the limit and locks only itself; the owner's own lock for the
        day still covers them."""
        self.login = int(account["login"])
        demo = bool(account.get("is_demo"))  # unknown = counted like a real account
        equity = float(account["equity"])
        day = self.today()
        st = self.store.get_day(self.login, day) or self.store.create_day(self.login, day, equity)
        if st["start_equity"] <= 0 < equity:
            # the day started while MT5 still reported 0 (a just added account before its data loaded): that
            # would make the whole balance look like today's profit (dagsmål "nått" without a trade). Start over.
            self.store.update_day(self.login, day, start_equity=equity, min_pnl=0, max_pnl=0, locked=0,
                                  lock_reason=None, locked_at=None, target_reached_at=None)
            st = self.store.get_day(self.login, day)
        pnl = round(equity - st["start_equity"], 2)
        upd: Dict = {"last_pnl": pnl, "last_at": int(self.now()), "demo": int(demo)}
        if risk is not None:
            upd["last_risk"] = round(float(risk), 2)
        if pnl < st["min_pnl"]:
            upd["min_pnl"] = pnl
        if pnl > st["max_pnl"]:
            upd["max_pnl"] = pnl
        rows = self.store.day_rows(day)
        others = [] if demo else [r for r in rows if r["login"] not in (self.login, self.ALL)
                                  and r.get("last_pnl") is not None and not r.get("demo")]
        shared = next((r for r in rows if r["login"] == self.ALL), None)
        if demo and shared and shared["lock_reason"] != self.SELF_LOCK:
            shared = None  # the real accounts' loss limit doesn't lock a demo account
        total = round(pnl + sum(r["last_pnl"] for r in others), 2)
        others_risk = round(sum(r.get("last_risk") or 0.0 for r in others), 2)
        if shared and shared["locked"] and not st["locked"]:
            upd.update(locked=1, lock_reason=shared["lock_reason"], locked_at=shared["locked_at"])
        if not st["locked"] and "locked" not in upd and total <= -self.cfg.daily_loss_limit:
            reason = (f"Daglig förlustgräns nådd ({total:+.2f} USD på demokontot)" if demo
                      else f"Daglig förlustgräns nådd ({total:+.2f} USD)" if not others
                      else f"Daglig förlustgräns nådd ({total:+.2f} USD för alla konton)")
            upd.update(locked=1, lock_reason=reason, locked_at=int(self.now()))
            if not demo:
                self._lock_all(day, reason)
            self.log("lock", "DAILY_LOSS_LIMIT", reason, {"equity": equity, "pnl": pnl, "pnl_all": total})
        if not st["target_reached_at"] and pnl >= self.cfg.profit_target_min:
            upd["target_reached_at"] = int(self.now())
            self.log("target", "PROFIT_TARGET", f"Dagsmål nått ({pnl:+.2f} USD). Klar för idag.",
                           {"equity": equity, "pnl": pnl})
            if self.cfg.lock_on_profit_target and not st["locked"] and "locked" not in upd:
                upd.update(locked=1, lock_reason="Dagsmål nått – handeln låst", locked_at=int(self.now()))
        if upd:
            self.store.update_day(self.login, day, **upd)
            st.update(upd)
        remaining = round(self.cfg.daily_loss_limit + total - others_risk, 2)
        return {
            "day": day,
            "login": self.login,
            "start_equity": st["start_equity"],
            "equity": equity,
            "pnl_today": pnl,
            "pnl_today_all": total,  # manual P/L today of every real account (a demo: its own): what the limit counts
            "other_accounts": [{"login": r["login"], "pnl_today": r["last_pnl"], "risk": r.get("last_risk") or 0.0,
                                "seen_at": r.get("last_at")} for r in others],
            "locked": bool(st["locked"]),
            "lock_reason": st["lock_reason"],
            "target_reached": bool(st["target_reached_at"]),
            "done_for_today": bool(st["target_reached_at"]) or bool(st["locked"]),
            "remaining_loss_allowance": max(remaining, 0.0),
            "rules": {
                "max_lot": self.cfg.max_lot,
                "max_lot_by_symbol": {sym: self.cfg.lot_cap(sym) for sym in self.symbols},
                "max_open_positions": self.cfg.max_open_positions,
                "daily_loss_limit": self.cfg.daily_loss_limit,
                "profit_target_min": self.cfg.profit_target_min,
                "profit_target_max": self.cfg.profit_target_max,
                "lock_on_profit_target": self.cfg.lock_on_profit_target,
                "allow_sl_widening": self.cfg.allow_sl_widening,
                "sl_required": True,
            },
        }

    def lock_self(self, account: Dict) -> None:
        """The owner stops their own manual trading for the rest of the day (lifted when the day rolls over at
        midnight, like every day lock; there is no way to unlock it before then). Agents are not affected."""
        self.evaluate(account)  # the day's row exists
        day = self.today()
        st = self.store.get_day(self.login, day)
        if st and st["locked"]:
            return
        reason = self.SELF_LOCK
        self.store.update_day(self.login, day, locked=1, lock_reason=reason, locked_at=int(self.now()))
        self._lock_all(day, reason)  # on every account
        self.log("lock", "SELF_LOCK", reason + ".")

    def _lock_all(self, day: str, reason: str) -> None:
        """Manual trading locked on every account for the rest of the day (lifted at midnight like the rest)."""
        row = self.store.get_day(self.ALL, day) or self.store.create_day(self.ALL, day, 0.0)
        if not row["locked"]:
            self.store.update_day(self.ALL, day, locked=1, lock_reason=reason, locked_at=int(self.now()))

    # ---- checks ------------------------------------------------------------
    def _reject(self, code: str, message: str, payload: Dict, log: bool = True) -> None:
        if log:
            self.log("reject", code, message, payload)
        raise RuleViolation(code, message)

    def check_new_order(self, req: Dict, account: Dict, positions: List[Dict], tick: Dict, spec: Dict,
                        loss_at_sl: Optional[float], status: Dict, log: bool = True, limits: Optional[Dict] = None) -> Dict:
        """Raise RuleViolation (logged unless log=False) if the order breaks any rule. Returns a risk summary.
        `limits` (an agent's order): its own max lot / max positions instead of the manual rules from .env;
        `status` then carries the agent's own day lock and loss allowance."""
        sym, side, vol = req["symbol"], req["side"], float(req["volume"])
        max_lot = float(limits["max_lot"]) if limits else self.cfg.lot_cap(sym)
        max_pos = int(limits["max_positions"]) if limits else self.cfg.max_open_positions
        who = "Agentens " if limits else ""
        sl, tp = req.get("sl"), req.get("tp")
        p = {"request": req}

        def reject(code: str, message: str, payload: Dict = p) -> None:
            self._reject(code, message, payload, log)

        if status["locked"]:
            reject("DAY_LOCKED", f"Handeln är låst resten av dagen: {status['lock_reason']}")
        if not account.get("is_demo") and not self.cfg.allow_real_account:
            reject("REAL_ACCOUNT_DISABLED", "Riktigt konto är inte aktiverat (ALLOW_REAL_ACCOUNT=false).")
        if sym not in self.symbols:
            reject("SYMBOL_NOT_ALLOWED", f"{sym} är inte en tillåten symbol.")
        if side not in ("buy", "sell"):
            reject("INVALID_SIDE", "Riktning måste vara buy eller sell.")
        if sl is None or sl <= 0:
            reject("SL_REQUIRED", "Stop loss krävs på varje order.")
        if vol > max_lot + 1e-9:
            reject("MAX_LOT", f"{who}max lotstorlek är {max_lot:.2f}.".capitalize() if who else f"Max lotstorlek är {max_lot:.2f}.")
        step = spec["volume_step"]
        if vol < spec["volume_min"] - 1e-9 or abs(round(vol / step) * step - vol) > 1e-9:
            reject("INVALID_VOLUME", f"Ogiltig lotstorlek (min {spec['volume_min']}, steg {step}).")

        bid, ask = tick["bid"], tick["ask"]
        min_dist = spec["stops_level"] * spec["point"]
        kind = req.get("kind") or "market"
        if kind not in ("market", "limit", "stop"):
            reject("INVALID_KIND", "Ordertyp måste vara market, limit eller stop.")
        if kind == "market":
            if side == "buy":
                if sl >= bid - min_dist:
                    reject("SL_WRONG_SIDE", f"SL för köp måste ligga under priset ({bid}).")
                if tp and tp <= ask + min_dist:
                    reject("TP_WRONG_SIDE", f"TP för köp måste ligga över priset ({ask}).")
            else:
                if sl <= ask + min_dist:
                    reject("SL_WRONG_SIDE", f"SL för sälj måste ligga över priset ({ask}).")
                if tp and tp >= bid - min_dist:
                    reject("TP_WRONG_SIDE", f"TP för sälj måste ligga under priset ({bid}).")
        else:
            price = req.get("price")
            if not price or price <= 0:
                reject("PRICE_REQUIRED", "Ange ett pris för limit- och stopordrar.")
            label = f"{'Köp' if side == 'buy' else 'Sälj'} {kind}"
            valid = {("buy", "limit"): price < ask - min_dist, ("buy", "stop"): price > ask + min_dist,
                     ("sell", "limit"): price > bid + min_dist, ("sell", "stop"): price < bid - min_dist}[(side, kind)]
            if not valid:
                where = "under" if (side, kind) in (("buy", "limit"), ("sell", "stop")) else "över"
                reject("PRICE_WRONG_SIDE", f"{label}-pris måste ligga {where} aktuellt pris.")
            if side == "buy":
                if sl >= price - min_dist:
                    reject("SL_WRONG_SIDE", f"SL för köp måste ligga under orderpriset ({price}).")
                if tp and tp <= price + min_dist:
                    reject("TP_WRONG_SIDE", f"TP för köp måste ligga över orderpriset ({price}).")
            else:
                if sl <= price + min_dist:
                    reject("SL_WRONG_SIDE", f"SL för sälj måste ligga över orderpriset ({price}).")
                if tp and tp >= price - min_dist:
                    reject("TP_WRONG_SIDE", f"TP för sälj måste ligga under orderpriset ({price}).")

        # pending orders count too: each one can become a position
        if len(positions) >= max_pos:
            reject("MAX_POSITIONS", f"{who}max {max_pos} öppna positioner eller väntande ordrar åt gången.".capitalize()
                   if who else f"Max {max_pos} öppen position eller väntande order åt gången.")

        risk = abs(loss_at_sl) if loss_at_sl is not None else None
        allowance = status["remaining_loss_allowance"]
        if self.cfg.risk_within_daily_limit and risk is not None and risk > allowance + 1e-9:
            reject("RISK_EXCEEDS_DAILY_LIMIT",
                         f"Förlust vid SL ({risk:.2f} USD) är större än {who.lower()}dagens kvarvarande utrymme ({allowance:.2f} USD).",
                         dict(p, risk=risk, allowance=allowance))
        return {"risk_at_sl": round(risk, 2) if risk is not None else None, "remaining_loss_allowance": allowance}

    def check_modify(self, pos: Dict, sl: Optional[float], tp: Optional[float], tick: Dict,
                     entry_sl: Optional[float] = None) -> None:
        """`entry_sl` (manual positions): the SL the position was opened with. A tightened SL may go back out to it,
        never further (the owner's rule, Nov 2026). Without it: never further away than the SL is now."""
        p = {"ticket": pos["ticket"], "sl": sl, "tp": tp, "old_sl": pos.get("sl"), "entry_sl": entry_sl}
        if sl is None or sl <= 0:
            self._reject("SL_REQUIRED", "Stop loss kan inte tas bort.", p)
        buy = pos["side"] == "buy"
        if buy and sl >= tick["bid"]:
            self._reject("SL_WRONG_SIDE", "SL för köp måste ligga under aktuellt pris.", p)
        if not buy and sl <= tick["ask"]:
            self._reject("SL_WRONG_SIDE", "SL för sälj måste ligga över aktuellt pris.", p)
        old = pos.get("sl")
        if old and entry_sl:  # the furthest of the two: a tightened SL may return to where it started
            old = min(old, entry_sl) if buy else max(old, entry_sl)
        if old and not self.cfg.allow_sl_widening and ((buy and sl < old - 1e-9) or (not buy and sl > old + 1e-9)):
            if entry_sl:
                self._reject("SL_WIDENING", f"SL får inte flyttas längre bort än där den låg när du gick in ({entry_sl:g}).", p)
            self._reject("SL_WIDENING", "Du får inte flytta SL längre bort (ökad risk).", p)


class TradeGate:
    """The only path to the broker's write methods. Serialises orders so two requests
    can't both slip past the max-positions check."""

    def __init__(self, broker: Broker, engine: RuleEngine, lock_dir: Optional[Path] = None):
        self.broker = broker
        self.engine = engine
        self._lock = threading.Lock()
        self.lock_dir = lock_dir  # set when other processes (agent terminals) may trade the same account
        self._specs: Dict[str, tuple] = {}  # symbol -> (fetched_at, spec): contract size, steps etc. rarely change

    def _account_lock(self, login: int):
        if not self.lock_dir:
            return nullcontext()
        return file_lock(self.lock_dir / f"orders-{login}.lock")

    def spec(self, sym: str) -> Dict:
        hit = self._specs.get(sym)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
        spec = self.broker.symbol_spec(sym)
        self._specs[sym] = (time.time(), spec)
        return spec

    # ---- manual trading vs agents ------------------------------------------------------------
    # The rules in .env are for the owner's manual trading (the app's buttons and the AI chat). Agents trade by
    # their own limits (set per agent in the app, checked here all the same). So each side counts only its own
    # positions, risk and P/L: an agent's losses don't lock manual trading and manual losses don't stop agents.
    # Always, for every order: SL required on the right side, SL never moved further away, ALLOW_REAL_ACCOUNT.

    def _agent_pnl(self, login: int) -> Dict[int, float]:
        """Today's result per agent (closed deals today + open positions), cached for a few seconds."""
        # closed deals change rarely: cached a few seconds; open positions are always read fresh (a stale
        # number here could lock manual trading for the day)
        hit = getattr(self, "_pnl_cache", None)
        n_pos = len(self.broker.positions())
        if hit and hit[0] == login and hit[3] == n_pos and time.time() - hit[1] < 5:
            closed = hit[2]
        else:
            now = self.engine.now()
            day0 = day_start(now, self.engine.tz.key)
            closed = {}
            try:
                deals = self.broker.deals(int(day0) - 14 * 86400, int(now) + 86400)
            except Exception:
                deals = []
            owner: Dict[int, int] = {}
            for d in deals:
                aid = agent_of(d.get("comment"))
                if aid is not None and d.get("entry") == "in" and d.get("position_id"):
                    owner[int(d["position_id"])] = aid
            for d in deals:
                aid = owner.get(int(d.get("position_id") or 0))
                if aid is not None and d.get("time", 0) >= day0 and d.get("entry") in ("out", "out_by"):
                    closed[aid] = closed.get(aid, 0.0) + d["profit"] + d.get("commission", 0) + d.get("swap", 0) + d.get("fee", 0)
            self._pnl_cache = (login, time.time(), closed, n_pos)
        out: Dict[int, float] = dict(closed)
        for p in self.broker.positions():
            aid = agent_of(p.get("comment"))
            if aid is not None:
                out[aid] = out.get(aid, 0.0) + float(p.get("profit") or 0) + float(p.get("swap") or 0)
        return out

    def _cash_flows(self, login: int, balance: float) -> float:
        """Deposits, withdrawals, credit and bonus booked today: they move equity but are not a trading result
        (a deposit must not count as reaching the day's goal, a withdrawal must not lock manual trading)."""
        # re-read whenever the balance changes (a deposit moves it at once) or the day turns (yesterday's deposit
        # must not be taken off the new day's start equity - it then showed as today's profit), else every 30 s
        now = self.engine.now()
        start = int(day_start(now, self.engine.tz.key))
        hit = getattr(self, "_flow_cache", None)
        same = hit and hit[0] == login and hit[4] == start
        if same and hit[3] == balance and time.time() - hit[1] < 30:
            return hit[2]
        try:
            flows = float(self.broker.cash_flows(start, int(now) + 86400) or 0.0)
        except Exception:
            flows = hit[2] if same else 0.0
        self._flow_cache = (login, time.time(), flows, balance, start)
        return flows

    def status(self, account: Optional[Dict] = None) -> Dict:
        """The manual trading day (.env rules): agents' results today and money paid in or out today are left
        out of its P/L."""
        account = account or self.broker.account()
        login = int(account["login"])
        agents = sum(self._agent_pnl(login).values())
        flows = self._cash_flows(login, float(account.get("balance") or 0.0))
        off = agents + flows
        manual = dict(account, equity=round(float(account["equity"]) - off, 2)) if off else account
        try:  # this account's manual risk at stake: counted on the other accounts' allowance too
            mine = [p for p in self.broker.positions() + self.broker.orders() if agent_of(p.get("comment")) is None]
            risk = self.committed_risk(mine)
        except Exception:
            risk = None
        st = self.engine.evaluate(manual, risk)
        st["agents_pnl_today"] = round(agents, 2)
        st["cash_flows_today"] = round(flows, 2)
        return st

    def lock_self(self) -> Dict:
        """Lock manual trading for the rest of today (the owner's own choice)."""
        with self._lock:
            account = self.broker.account()
            agents = sum(self._agent_pnl(int(account["login"])).values())
            flows = self._cash_flows(int(account["login"]), float(account.get("balance") or 0.0))
            off = agents + flows
            self.engine.lock_self(dict(account, equity=round(float(account["equity"]) - off, 2)) if off else account)
            return self.status(account)

    def agent_status(self, agent: Dict, account: Optional[Dict] = None) -> Dict:
        """An agent's own day: its P/L today, whether its daily loss limit is reached and what is left of it."""
        account = account or self.broker.account()
        lim = agent.get("limits") or {}
        pnl = round(self._agent_pnl(int(account["login"])).get(int(agent["id"]), 0.0), 2)
        cap = lim.get("max_daily_loss")
        own = [p for p in self.broker.positions() + self.broker.orders() if agent_of(p.get("comment")) == int(agent["id"])]
        locked = bool(cap) and pnl <= -float(cap)
        allowance = max(0.0, float(cap) + pnl - self.committed_risk(own)) if cap else 1e12
        return {"pnl_today": pnl, "locked": locked, "remaining_loss_allowance": round(allowance, 2),
                "lock_reason": f"agentens förlustgräns för dagen ({-float(cap):.2f} USD) är nådd" if locked else None}

    def preview(self, req: Dict, agent: Optional[Dict] = None) -> Dict:
        """Dry run: same checks as place(), nothing is sent. Rejections are not logged."""
        try:
            return {"ok": True, **self._check(req, log=False, agent=agent)}
        except RuleViolation as e:
            return {"ok": False, "code": e.code, "message": e.message}

    def _check(self, req: Dict, log: bool = True, account: Optional[Dict] = None, agent: Optional[Dict] = None) -> Dict:
        account = account or self.broker.account()
        everything = self.broker.positions() + self.broker.orders()
        if agent:
            lim = agent.get("limits") or {}
            self.engine.login = int(account["login"])  # the rule log belongs to this account
            status = self.agent_status(agent, account)
            positions = [p for p in everything if agent_of(p.get("comment")) == int(agent["id"])]
            limits = {"max_lot": lim.get("max_lot") or AGENT_DEFAULT_MAX_LOT, "max_positions": lim.get("max_positions") or 1}
            req = dict(req, comment=tag_agent(int(agent["id"])))  # the agent's positions are recognised by this
        else:
            status = self.status(account)
            positions = [p for p in everything if agent_of(p.get("comment")) is None]  # manual only
            limits = None
        sym = req["symbol"]
        if sym not in self.engine.symbols:
            self.engine._reject("SYMBOL_NOT_ALLOWED", f"{sym} är inte en tillåten symbol.", {"request": req}, log)
        tick = self.broker.tick(sym)
        spec = self.spec(sym)
        loss = None
        if req.get("sl"):
            if (req.get("kind") or "market") != "market" and req.get("price"):
                entry = float(req["price"])
            else:
                entry = tick["ask"] if req["side"] == "buy" else tick["bid"]
            loss = self.broker.calc_profit(sym, req["side"], float(req["volume"]), entry, float(req["sl"]))
        # With more than one position allowed, the risk already at stake (open positions down to their SL, pending
        # orders from their price to their SL) is taken off the day's allowance first - otherwise every order could
        # risk the whole allowance on its own and together they could lose a multiple of the daily limit.
        if not agent:  # (an agent's allowance already has its own committed risk taken off)
            committed = self.committed_risk(positions)
            if committed > 0:
                status = dict(status, remaining_loss_allowance=max(0.0, round(status["remaining_loss_allowance"] - committed, 2)))
        if agent and status["locked"]:
            self.engine._reject("AGENT_DAY_LIMIT", f"Agenten handlar inte mer idag: {status['lock_reason']}.", {"request": req}, log)
        return self.engine.check_new_order(req, account, positions, tick, spec, loss, status, log, limits=limits)

    def committed_risk(self, positions: List[Dict]) -> float:
        """How much more could be lost if every open position and pending order ran to its SL (USD)."""
        total = 0.0
        for p in positions:
            sl = p.get("sl")
            if not sl:
                continue
            try:
                if "price_open" in p:  # an open position: from where it is now to its SL
                    at_sl = self.broker.calc_profit(p["symbol"], p["side"], float(p["volume"]), float(p["price_open"]), float(sl))
                    total += max(0.0, float(p.get("profit") or 0.0) - at_sl)
                elif p.get("price"):  # a pending order: from its price to its SL
                    total += max(0.0, -self.broker.calc_profit(p["symbol"], p["side"], float(p["volume"]), float(p["price"]), float(sl)))
            except Exception:
                continue
        return round(total, 2)

    def place(self, req: Dict, agent: Optional[Dict] = None) -> Dict:
        """`agent` ({id, limits}): an agent's order, checked against that agent's own limits."""
        with self._lock:
            account = self.broker.account()
            with self._account_lock(int(account["login"])):
                if agent:
                    req = dict(req, comment=tag_agent(int(agent["id"])))
                elif agent_of(req.get("comment")) is not None:
                    req = dict(req, comment="app")  # a manual order can't pose as an agent's
                return self._place(req, account, agent)

    def _place(self, req: Dict, account: Dict, agent: Optional[Dict] = None) -> Dict:
        risk = self._check(req, account=account, agent=agent)
        kind = req.get("kind") or "market"
        if kind == "market":
            res = self.broker.market_order(req["symbol"], req["side"], float(req["volume"]), float(req["sl"]),
                                           req.get("tp"), req.get("comment") or "app")
        else:
            res = self.broker.pending_order(req["symbol"], req["side"], kind, float(req["volume"]),
                                            float(req["price"]), float(req["sl"]), req.get("tp"),
                                            req.get("comment") or "app")
        at = f" @ {req['price']}" if kind != "market" else ""
        self.engine.log("order", "ORDER_PLACED",
                        f"{req['side']} {kind} {req['volume']} {req['symbol']}{at} SL {req['sl']} TP {req.get('tp')}",
                        {"request": req, "result": res, **risk})
        return {"result": res, **risk}

    def modify(self, ticket: int, sl: Optional[float], tp: Optional[float]) -> Dict:
        with self._lock:
            pos = next((p for p in self.broker.positions() if p["ticket"] == ticket), None)
            if not pos:
                raise RuleViolation("NOT_FOUND", f"Position {ticket} finns inte.")
            manual = agent_of(pos.get("comment")) is None
            try:
                entry_sl = self.broker.entry_sl(ticket) if manual else None  # agents only ever tighten
            except Exception:
                entry_sl = None
            self.engine.check_modify(pos, sl, tp, self.broker.tick(pos["symbol"]), entry_sl)
            buy = pos["side"] == "buy"
            if manual and sl is not None and pos.get("sl") and ((buy and sl < pos["sl"] - 1e-9) or (not buy and sl > pos["sl"] + 1e-9)):
                # moved back out: the extra risk must fit what is left of today's manual loss allowance
                account = self.broker.account()
                status = self.status(account)
                book = [q for q in self.broker.positions() + self.broker.orders() if agent_of(q.get("comment")) is None]
                after = self.committed_risk([dict(q, sl=sl) if q.get("ticket") == ticket and "price_open" in q else q for q in book])
                allowance = status["remaining_loss_allowance"]
                if status["locked"] or (self.engine.cfg.risk_within_daily_limit and after > allowance + 1e-9):
                    self.engine._reject("RISK_EXCEEDS_DAILY_LIMIT",
                                        f"SL så långt bort ger {after:.2f} USD i risk – dagens kvarvarande utrymme är {allowance:.2f} USD.",
                                        {"ticket": ticket, "sl": sl, "risk": after, "allowance": allowance})
            res = self.broker.modify(ticket, float(sl), tp)  # type: ignore[arg-type]
            self.engine.log("modify", "POSITION_MODIFIED",
                                  f"#{ticket} SL {sl} TP {tp}", {"ticket": ticket, "sl": sl, "tp": tp})
            return res

    def cancel(self, ticket: int) -> Dict:
        # Cancelling a pending order only reduces risk, so it is always allowed.
        with self._lock:
            res = self.broker.cancel_order(ticket)
            self.engine.log("cancel", "ORDER_CANCELLED", f"Order #{ticket} borttagen", {"ticket": ticket})
            return res

    def switch_account(self, login: int, password: Optional[str], server: str) -> Dict:
        with self._lock:
            self.broker.login(login, password, server)
            account = self.broker.account()
            self.engine.log("account", "ACCOUNT_SWITCHED", f"Bytte till konto {account['login']} ({account['server']})",
                            {"login": account["login"], "server": account["server"]})
            return account

    def close(self, ticket: int, volume: Optional[float] = None, comment: str = "close") -> Dict:
        # Closing (all or part) only reduces risk, so it is always allowed, also when the day is locked.
        with self._lock:
            res = self.broker.close(ticket, volume, comment) if volume else self.broker.close(ticket)
            what = f"{volume} lot av #{ticket} stängd ({comment})" if volume else f"#{ticket} stängd"
            self.engine.log("close", "POSITION_PARTIAL" if volume else "POSITION_CLOSED", what,
                            {"ticket": ticket, "volume": volume, "result": res})
            return res


def margin_check(broker, symbol: str, side: str, volume: float, price: Optional[float] = None) -> Dict:
    """Is there free margin for this order? required/free in the account currency and the largest volume that fits
    (rounded down to the symbol's lot step; 0 if not even the minimum lot fits). Informational: the broker decides."""
    tick = broker.tick(symbol)
    px = price or (tick["ask"] if side == "buy" else tick["bid"])
    spec = broker.symbol_spec(symbol)
    per_lot = broker.calc_margin(symbol, side, 1.0, px)
    required = per_lot * volume
    free = float(broker.account().get("margin_free") or 0.0)
    step, vmin = float(spec.get("volume_step") or 0.01), float(spec.get("volume_min") or 0.01)
    fits = int(max(free, 0) / per_lot / step + 1e-9) * step if per_lot > 0 else 0.0
    return {"required": round(required, 2), "free": round(free, 2), "per_lot": round(per_lot, 2),
            "ok": required <= free + 1e-9, "max_volume": round(fits, 2) if fits >= vmin - 1e-9 else 0.0}
