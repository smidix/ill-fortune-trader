"""Push notifications (Web Push) to the owner's phone and computer.

The bridge always runs and sees everything that happens on the MT5 account, so it detects the events
and sends the pushes itself, whatever the app is doing (or if it is closed):

- position opened / closed (with P/L and whether SL, TP or stop-out closed it) - from the deal history,
  so it covers the app, the AI, agents, pending orders being filled and SL/TP hits alike
- trading locked by the daily loss limit / daily target reached / risk warning at half the limit
- agents: orders and errors (and, opt-in, signals the AI filter rejected); rejected orders (opt-in)
- price alerts the owner set on the chart (the bell): the bid reached the level

Every notification has a dedupe key in the shared database, so the main bridge and an agent terminal on the
same account never send the same thing twice. VAPID keys are created on first use and kept in the database.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Callable, Dict, List, Optional

from .broker import Broker
from .store import Store

log = logging.getLogger("notify")

# category -> (label, default on)
CATEGORIES: Dict[str, tuple] = {
    "quiet_active": ("Tyst medan jag använder appen på någon enhet (prislarm kommer ändå)", True),
    "position_open": ("Position öppnad", True),
    "position_close": ("Position stängd (med resultat, SL/TP)", True),
    "day": ("Handel låst / dagsmål nått", True),
    "risk": ("Riskvarning vid halva dagens förlustgräns", True),
    "agent": ("Agenter: order och fel", True),
    "agent_signal": ("Agenter: signaler som AI-filtret avslog", False),
    "reject": ("Avvisade ordrar (regelbrott)", False),
    "research": ("Nattforskning: klar och AI:ns beslut om blindtester", True),
    "price_alert": ("Prislarm – priset nådde en nivå du satt på grafen", True),
}
CLOSE_REASON = re.compile(r"^\s*\[?\s*(sl|tp|so)\b", re.I)
MAX_PER_PASS = 20
# the app pings /presence every PRESENCE_S s while it is in front and used (ScreenTimeTracker); pushes wait out
# ACTIVE_S after the last ping, so a device that stops pinging (closed, locked, left alone) gets them again
ACTIVE_S = 45
LOUD_WHEN_ACTIVE = {"price_alert"}  # set on purpose to be told: these come even while the app is in use


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Push:
    """VAPID keys, subscriptions and sending."""

    def __init__(self, store: Store, contact: str = "mailto:admin@example.com"):
        self.store = store
        self.contact = contact
        self._sender: Optional[Callable] = None  # tests inject a fake

    # keys ------------------------------------------------------------------
    def keys(self) -> Dict[str, str]:
        k = self.store.get_setting("vapid")
        if not k:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            priv = ec.generate_private_key(ec.SECP256R1())
            pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
            raw = priv.private_numbers().private_value.to_bytes(32, "big")
            k = {"public": _b64(pub), "private": _b64(raw)}
            self.store.set_setting("vapid", k)
        return k

    def public_key(self) -> str:
        return self.keys()["public"]

    # settings --------------------------------------------------------------
    def settings(self) -> Dict[str, bool]:
        saved = self.store.get_setting("notify", {}) or {}
        return {c: bool(saved.get(c, d)) for c, (_, d) in CATEGORIES.items()}

    def set_settings(self, upd: Dict[str, bool]) -> Dict[str, bool]:
        cur = self.settings()
        cur.update({k: bool(v) for k, v in upd.items() if k in CATEGORIES})
        self.store.set_setting("notify", cur)
        return cur

    def active(self, now: Optional[float] = None) -> bool:
        """The owner is using the app right now on some device (see /presence)."""
        last = float(self.store.get_setting("app_active", 0) or 0)
        return (now or time.time()) - last < ACTIVE_S

    def mark_active(self, now: Optional[float] = None) -> None:
        self.store.set_setting("app_active", now or time.time())

    # sending ---------------------------------------------------------------
    def _send_one(self, sub: Dict, data: str) -> None:
        if self._sender:
            return self._sender(sub, data)
        from pywebpush import webpush
        webpush(subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                data=data, vapid_private_key=self.keys()["private"], vapid_claims={"sub": self.contact},
                ttl=3600, timeout=10, headers={"Urgency": "high"})

    def send(self, title: str, body: str, url: str = "/", tag: Optional[str] = None,
             category: Optional[str] = None) -> int:
        """Send to every subscribed device (if the category is on). Returns the number delivered."""
        if category and not self.settings().get(category, False):
            return 0
        if category and category not in LOUD_WHEN_ACTIVE and self.settings().get("quiet_active") and self.active():
            return 0  # the owner is in the app and sees it there (Notifier has already marked the event as handled)
        data = json.dumps({"title": title, "body": body, "url": url, "tag": tag}, ensure_ascii=False)
        sent = 0
        for sub in self.store.push_subs():
            try:
                self._send_one(sub, data)
                sent += 1
            except Exception as e:  # pywebpush.WebPushException carries the HTTP response
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status in (404, 410):  # the browser dropped the subscription
                    self.store.push_unsubscribe(sub["endpoint"])
                    log.info("removed expired push subscription %s", sub["endpoint"][:60])
                else:
                    log.warning("push to %s failed: %s", sub.get("label") or sub["endpoint"][:40], e)
        return sent


def _usd(v: float) -> str:
    return f"{'+' if v > 0 else ('−' if v < 0 else '')}{abs(v):,.2f} USD".replace(",", " ")


def _side(s: str) -> str:
    return "Köp" if s == "buy" else "Sälj"


class Notifier:
    """Watches one process's account and turns what happens into notifications."""

    def __init__(self, broker: Broker, store: Store, push: Push, now: Callable[[], float] = time.time):
        self.broker, self.store, self.push, self.now = broker, store, push, now

    def _once(self, key: str) -> bool:
        return self.store.notify_once(key)

    def tick(self, status: Optional[Dict] = None) -> int:
        """One pass. `status` is the rule engine's evaluate() result for the current account, if at hand."""
        acct = self.broker.account()
        login = int(acct["login"])
        sent = 0
        sent += self._deals(login)
        sent += self._rule_events(login)
        if status and int(status.get("login", login)) == login:
            sent += self._risk(login, status)
        sent += self._agent_events(login)
        sent += self._alerts()
        return sent

    # price alerts -----------------------------------------------------------------
    def _alerts(self) -> int:
        """Alerts whose level the bid (what the chart's candles show) has reached: claimed once, then pushed."""
        sent, prices = 0, {}
        for a in self.store.alerts():
            sym = a["symbol"]
            if sym not in prices:
                try:
                    prices[sym] = float(self.broker.tick(sym)["bid"])
                except Exception:
                    prices[sym] = None
            bid = prices[sym]
            if not bid:
                continue
            hit = bid >= a["price"] if a["direction"] == "above" else bid <= a["price"]
            if not hit or not self.store.alert_claim(a["id"]):
                continue
            arrow = "↑" if a["direction"] == "above" else "↓"
            body = f"{a['note']} · " if a["note"] else ""
            sent += self.push.send(f"🔔 {sym} {arrow} {a['price']:g}", f"{body}Priset är nu {bid:g}.", url="/",
                                   tag=f"alert-{a['id']}", category="price_alert")
        return sent

    # deals: opened / closed ----------------------------------------------------
    def _deals(self, login: int) -> int:
        key = f"notify_cursor:{login}"
        now = self.now()
        cursor = self.store.get_setting(key)
        if cursor is None:  # first time we see this account: start from now, no backlog
            self.store.set_setting(key, now)
            return 0
        deals = [d for d in self.broker.deals(int(cursor) - 300, int(now) + 86400) if d["time"] >= cursor - 300]
        deals.sort(key=lambda d: d["time"])
        sent = 0
        newest = cursor
        agents = {a["id"]: a for a in self.store.agents(login)}
        for d in deals[-MAX_PER_PASS * 2:]:
            newest = max(newest, d["time"])
            if not self._once(f"deal:{login}:{d['ticket']}"):
                continue
            comment = str(d.get("comment") or "")
            who = ""
            m = re.match(r"agent:(\d+)", comment)
            if m:
                a = agents.get(int(m.group(1)))
                st = self.store.strategy(a["strategy_id"]) if a else None
                who = f" · agent {st['name'] if st else m.group(1)}"
            elif comment == "ai":
                who = " · AI"
            if d["entry"] == "in":
                sent += self.push.send(
                    f"Öppnad: {_side(d['side'])} {d['volume']:g} {d['symbol']}",
                    f"@ {d['price']}{who}", url="/", tag=f"pos-{d['position_id']}", category="position_open")
            elif d["entry"] in ("out", "out_by"):
                net = d["profit"] + d.get("commission", 0) + d.get("swap", 0) + d.get("fee", 0)
                r = CLOSE_REASON.match(comment)
                part = re.match(r"tp(\d)", comment, re.I)
                if part:
                    why = f"TP{part.group(1)} (delvis)"
                elif comment.startswith("delstängning"):
                    why = "Delvis stängd"
                else:
                    why = {"sl": "Stop loss", "tp": "Take profit", "so": "Stop out"}.get(r.group(1).lower(), "") if r else "Stängd"
                orig = "Sälj" if d["side"] == "buy" else "Köp"  # a closing deal goes the other way
                sent += self.push.send(
                    f"{why}: {_usd(net)}",
                    f"{orig} {d['volume']:g} {d['symbol']} stängd @ {d['price']}{who}",
                    url="/journal", tag=f"pos-{d['position_id']}", category="position_close")
        if newest != cursor:
            self.store.set_setting(key, newest)
        return sent

    # rule engine: lock, target, rejects ------------------------------------------
    def _rule_events(self, login: int) -> int:
        key = f"notify_rule_id:{login}"
        last = self.store.get_setting(key)
        evs = self.store.events(login, 50, int(last or 0))
        if last is None:
            self.store.set_setting(key, max([e["id"] for e in evs], default=0))
            return 0
        sent = 0
        for e in sorted(evs, key=lambda x: x["id"]):
            if not self._once(f"rule:{e['id']}"):
                continue
            if e["kind"] == "lock":
                sent += self.push.send("Handeln är låst för idag", e["message"], url="/", tag="day", category="day")
            elif e["kind"] == "target":
                sent += self.push.send("Dagsmål nått 🎯", e["message"], url="/", tag="day", category="day")
            elif e["kind"] == "reject":
                src = ((e.get("payload") or {}).get("request") or {}).get("comment") or ""
                by = " (agent)" if src.startswith("agent:") else " (AI)" if src == "ai" else ""
                sent += self.push.send(f"Order avvisad{by}", e["message"], url="/", tag="reject", category="reject")
        if evs:
            self.store.set_setting(key, max(e["id"] for e in evs))
        return sent

    # risk warning ----------------------------------------------------------------
    def _risk(self, login: int, status: Dict) -> int:
        limit = status["rules"]["daily_loss_limit"]
        if status["locked"] or status["pnl_today"] > -limit / 2:
            return 0
        if not self._once(f"risk:{login}:{status['day']}"):
            return 0
        return self.push.send("Riskvarning", f"Dagens resultat {_usd(status['pnl_today'])} – {_usd(status['remaining_loss_allowance']).lstrip('+')} "
                              f"kvar till förlustgränsen.", url="/", tag="risk", category="risk")

    # agents ------------------------------------------------------------------------
    def _agent_events(self, login: int) -> int:
        agents = {a["id"]: a for a in self.store.agents(login)}
        if not agents:
            return 0
        key = f"notify_agent_id:{login}"
        last = self.store.get_setting(key)
        evs = [e for e in self.store.agent_events(None, 100) if e["agent_id"] in agents and e["id"] > int(last or 0)]
        if last is None:
            self.store.set_setting(key, max([e["id"] for e in evs], default=0))
            return 0
        sent = 0
        for e in sorted(evs, key=lambda x: x["id"]):
            if not self._once(f"agentev:{e['id']}"):
                continue
            a = agents[e["agent_id"]]
            st = self.store.strategy(a["strategy_id"])
            name = st["name"] if st else f"Agent {a['id']}"
            if e["kind"] == "error":
                sent += self.push.send(f"Agentfel: {name}", e["message"], url="/agents", tag=f"agent-{a['id']}", category="agent")
            elif e["kind"] == "order" and not self.push.settings()["position_open"]:
                # normally the "Öppnad" notification already says which agent traded
                ai = ((e.get("payload") or {}).get("ai") or {}).get("reason")
                sent += self.push.send(f"Agent {name}", e["message"] + (f" · AI: {ai}" if ai else ""), url="/agents",
                                       tag=f"agent-{a['id']}", category="agent")
            elif e["kind"] == "ai" and not (e.get("payload") or {}).get("approve", True) \
                    and "decision" not in (e.get("payload") or {}):  # AI-driven strategies "hold" every bar: not news
                sent += self.push.send(f"{name}: AI avslog signal", e["message"], url="/agents",
                                       tag=f"agent-{a['id']}", category="agent_signal")
        if evs:
            self.store.set_setting(key, max(e["id"] for e in evs))
        return sent
