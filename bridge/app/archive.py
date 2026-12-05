"""Archive of closed trades for every account, so the journal can show statistics across accounts and per agent.

MT5 only gives the history of the account a terminal is logged in to. So every process that holds an account -
the bridge (its current account) and each agent terminal (app/worker.py) - copies its closed trades into the
shared database here, tagged with the login, demo/live and the agent that opened the position (from the order
comment "agent:<id>"). The journal then reads from the archive with a filter: all accounts, all demo, all live,
one account or one agent.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Dict, Optional

from .broker import group_trades

log = logging.getLogger("bridge.archive")

AGENT_TAG = re.compile(r"agent:(\d+)")
BACKFILL_DAYS = 365   # the first sync of an account copies this much history
RECENT_DAYS = 3       # later syncs only look at recent days (cheap)


VERSION = 2  # 2: rows filed under the wrong account during an account switch are rebuilt


class TradeArchive:
    def __init__(self, broker, store):
        self.broker, self.store = broker, store
        if (store.get_setting("archive-version") or 1) < VERSION:
            store.trades_reset()  # rebuilt from MT5: each account backfills a year the next time its terminal syncs
            store.set_setting("archive-version", VERSION)
            log.info("trade archive reset to version %d - rebuilding from MT5", VERSION)

    def sync(self, force_backfill: bool = False) -> int:
        """Copy this account's closed trades into the archive. Returns how many were written."""
        a = self.broker.account()
        login = int(a["login"])
        demo = bool(a.get("is_demo", True))
        key = f"archive-backfilled-{login}"
        backfilled = bool(self.store.get_setting(key))
        days = BACKFILL_DAYS if force_backfill or not backfilled else RECENT_DAYS
        now = int(time.time())
        deals = self.broker.deals(now - days * 86400, now + 86400)
        # the app can switch the terminal to another account at any moment: if it did while we read, these deals
        # may belong to the other account - never file them under this login (or under this account's agents)
        if int(self.broker.account()["login"]) != login:
            log.info("archive sync skipped: the terminal switched account during the sync")
            return 0
        # the agent that opened a position is in the comment of its opening deal
        agent_of: Dict[int, int] = {}
        for d in deals:
            if d.get("entry") == "in" and d.get("position_id"):
                m = AGENT_TAG.search(str(d.get("comment") or ""))
                if m:
                    agent_of[int(d["position_id"])] = int(m.group(1))
        n = 0
        for t in group_trades(deals):
            if not t.get("closed"):
                continue
            self.store.trade_upsert(login, demo, agent_of.get(int(t["position_id"])), t)
            n += 1
        if not backfilled:
            self.store.set_setting(key, now)
            log.info("archived %d trades of account %s (backfill %d days)", n, login, days)
        return n


def parse_scope(scope: Optional[str]) -> Dict:
    """'all' | 'demo' | 'real' | 'login:<n>' | 'agent:<id>' -> store filter."""
    scope = (scope or "all").strip()
    if scope in ("demo", "real"):
        return {"demo": scope == "demo"}
    if scope.startswith("login:") and scope[6:].isdigit():
        return {"login": int(scope[6:])}
    if scope.startswith("agent:") and scope[6:].isdigit():
        return {"agent_id": int(scope[6:])}
    return {}
