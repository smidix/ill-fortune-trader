"""Partial take profits: TP1, TP2, ... that each close part of a position, run by the bridge.

MT5 has a single TP per position. The final target stays the position's own TP at the broker (so it works even
if the bridge is down); the partial levels before it are watched here and executed as partial closes through
TradeGate (closing only ever reduces risk, so it is always allowed). Optionally the SL is moved to the entry
price once TP1 has been taken (tightening the SL is allowed by the rules; widening never is).

A plan can be attached to an open position or to a pending order (MT5 gives the position the order's ticket
when it fills). Each level is claimed atomically in the database before it is closed, so the main bridge and an
agent terminal on the same account can never both take it.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Callable, Dict, List, Optional

from .broker import BrokerError
from .rules import RuleViolation, TradeGate
from .store import Store

log = logging.getLogger("tpplan")
MAX_LEVELS = 3


class PlanError(ValueError):
    pass


def _round_vol(v: float, step: float) -> float:
    return round(math.floor(v / step + 1e-9) * step, 2)


class TPPlans:
    def __init__(self, gate: TradeGate, store: Store, now: Callable[[], float] = time.time):
        self.gate, self.store, self.now = gate, store, now

    # ---- read ------------------------------------------------------------------
    def plans(self, login: Optional[int] = None) -> List[Dict]:
        login = login if login is not None else int(self.gate.broker.account()["login"])
        return self.store.tp_plans(login)

    # ---- write -----------------------------------------------------------------
    def set_plan(self, ticket: int, levels: List[Dict], breakeven: bool) -> Dict:
        """Replace the plan's pending levels (levels already taken are kept). Raises PlanError (Swedish)."""
        b = self.gate.broker
        login = int(b.account()["login"])
        pos = next((p for p in b.positions() if p["ticket"] == ticket), None)
        order = None if pos else next((o for o in b.orders() if o["ticket"] == ticket), None)
        target = pos or order
        if not target:
            raise PlanError(f"Position eller order {ticket} finns inte.")
        side, sym = target["side"], target["symbol"]
        entry = float(pos["price_open"] if pos else order["price"])
        tp = target.get("tp") or None
        spec = b.symbol_spec(sym)
        step, vmin = spec["volume_step"], spec["volume_min"]
        if len(levels) > MAX_LEVELS:
            raise PlanError(f"Max {MAX_LEVELS} delmål.")
        existing = self.store.tp_plan(ticket)
        taken = [lv for lv in (existing["levels"] if existing else []) if lv["done"]]
        remaining = float(target["volume"])
        buy = side == "buy"
        tick = b.tick(sym)
        clean = []
        for lv in sorted(levels, key=lambda x: float(x["price"]) * (1 if buy else -1)):
            price = round(float(lv["price"]), spec.get("digits", 2))
            vol = _round_vol(float(lv["volume"]), step)
            if (buy and price <= entry) or (not buy and price >= entry):
                raise PlanError(f"Delmål {price} måste ligga på vinstsidan av entry ({entry}).")
            if pos and ((buy and price <= tick["bid"]) or (not buy and price >= tick["ask"])):
                raise PlanError(f"Priset har redan passerat {price}.")
            if tp and ((buy and price >= tp) or (not buy and price <= tp)):
                raise PlanError(f"Delmål {price} måste nås före slut-TP ({tp}).")
            if vol < vmin - 1e-9:
                raise PlanError(f"Varje delmål måste vara minst {vmin} lot.")
            clean.append({"price": price, "volume": vol})
        if round(sum(x["volume"] for x in clean), 2) > round(remaining - vmin, 2) + 1e-9:
            raise PlanError(f"Delmålen får tillsammans vara högst {round(remaining - vmin, 2)} lot – "
                            f"något måste vara kvar till slut-TP:n.")
        self.store.tp_plan_save(ticket, login, sym, side, bool(breakeven), clean)
        self.gate.engine.log("modify", "TP_PLAN", f"#{ticket}: " + (", ".join(
            f"TP{i + len(taken) + 1} {x['volume']} lot @ {x['price']}" for i, x in enumerate(clean)) or "delmål borttagna"),
            {"ticket": ticket, "levels": clean, "breakeven": breakeven})
        return self.store.tp_plan(ticket)  # type: ignore[return-value]

    def delete(self, ticket: int) -> None:
        self.store.tp_plan_delete(ticket)

    # ---- execute -----------------------------------------------------------------
    def tick(self) -> int:
        """Take every level the market has reached. Returns how many partial closes were made."""
        b = self.gate.broker
        login = int(b.account()["login"])
        plans = self.store.tp_plans(login)
        if not plans:
            return 0
        positions = {p["ticket"]: p for p in b.positions()}
        orders = {o["ticket"] for o in b.orders()}
        done = 0
        for plan in plans:
            pos = positions.get(plan["ticket"])
            if not pos:
                if plan["ticket"] not in orders:
                    self.store.tp_plan_delete(plan["ticket"])  # closed or cancelled
                continue
            todo = [lv for lv in plan["levels"] if not lv["done"]]
            if not todo:
                continue
            tick = b.tick(pos["symbol"])
            buy = pos["side"] == "buy"
            for lv in todo:
                if not ((buy and tick["bid"] >= lv["price"]) or (not buy and tick["ask"] <= lv["price"])):
                    break  # levels are sorted; the next ones are further away
                if not self.store.tp_level_claim(lv["id"]):
                    continue  # another process took it
                spec = b.symbol_spec(pos["symbol"])
                vol = min(lv["volume"], pos["volume"])
                if pos["volume"] - vol < spec["volume_min"] - 1e-9:
                    vol = pos["volume"]  # nothing sensible would be left: close it all
                try:
                    self.gate.close(pos["ticket"], vol, comment=f"tp{lv['idx']} delstängning")
                    done += 1
                    pos = dict(pos, volume=round(pos["volume"] - vol, 2))
                except (BrokerError, RuleViolation) as e:
                    self.store.tp_level_unclaim(lv["id"])
                    log.warning("partial TP %s on #%s failed: %s", lv["idx"], pos["ticket"], e)
                    break
                if pos["volume"] <= 0:
                    break
                if plan["breakeven"] and lv["idx"] == 1:
                    self._breakeven(pos)
        return done

    def _breakeven(self, pos: Dict) -> None:
        entry, sl, buy = float(pos["price_open"]), pos.get("sl") or 0, pos["side"] == "buy"
        if (buy and sl >= entry) or (not buy and sl and sl <= entry):
            return  # already at or beyond break-even
        try:
            self.gate.modify(pos["ticket"], entry, pos.get("tp"))
        except (BrokerError, RuleViolation) as e:  # e.g. price came back to entry before we could move it
            log.warning("break-even on #%s failed: %s", pos["ticket"], e)
