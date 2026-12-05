"""Watches the price feed from MT5 and repairs it when it stops.

MT5's terminal can lose its connection to the broker (network, server restart, an expired demo login) while the
bridge keeps reading the last, frozen tick without any error - charts and agents then silently stand still.
Every 30 s `FeedMonitor.check` looks at the terminal's broker connection and how old the newest tick is:
  - stale: not connected / not logged in, or no new tick for STALE_S while the market is open
  - then it re-initialises the MT5 connection (at most every RETRY_S) and sends one push notification; another
    when prices are back. /health reports it, so the server's watchdog can restart the MT5 terminal if
    re-initialising doesn't help (deploy/watchdog.ps1).
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Dict, List, Optional

log = logging.getLogger("bridge.feed")

STALE_S = 180       # no new tick for this long while the market is open = stale
RETRY_S = 120       # re-initialise MT5 at most this often
CRYPTO = ("BTC", "ETH", "XRP", "LTC", "SOL")


def market_open(symbols: List[str], now: Optional[float] = None) -> bool:
    """FX/metals trade from Sunday ~22:00 to Friday ~21:00 UTC (with a short daily break); crypto all week."""
    if any(s.upper().startswith(CRYPTO) for s in symbols):
        return True
    t = time.gmtime(now if now is not None else time.time())
    wd, h = t.tm_wday, t.tm_hour + t.tm_min / 60  # Monday = 0
    if wd == 5 or (wd == 6 and h < 22) or (wd == 4 and h >= 21):
        return False
    return not (21 <= h < 22.1)  # daily break (rollover) around 21:00-22:00 UTC


class FeedMonitor:
    def __init__(self, broker, symbols: List[str], notify: Callable[[str, str], None], now: Callable[[], float] = time.time):
        self.broker, self.symbols, self.notify, self.now = broker, symbols, notify, now
        self.state: Dict = {"ok": True, "stale_since": None, "age_s": 0, "connected": True, "reason": "", "checked": 0}
        self._last_retry = 0.0
        self._notified = False

    def _status(self) -> Dict:
        fs = getattr(self.broker, "feed_status", None)
        if fs:
            return fs()
        ages = []
        for s in self.symbols:
            try:
                ages.append(max(0.0, self.now() - self.broker.tick(s)["time_msc"] / 1000))
            except Exception:
                pass
        return {"connected": True, "logged_in": True, "newest_age_s": min(ages) if ages else None}

    def check(self) -> Dict:
        now = self.now()
        try:
            st = self._status()
        except Exception as e:  # the terminal itself is gone
            st = {"connected": False, "logged_in": False, "newest_age_s": None, "error": str(e)}
        age = st.get("newest_age_s")
        reason = ""
        if not st.get("connected", True):
            reason = "MT5 har ingen anslutning till mäklaren"
        elif not st.get("logged_in", True):
            reason = "MT5 är inte inloggat på kontot"
        elif age is not None and age > STALE_S and market_open(self.symbols, now):
            reason = f"inga nya priser på {int(age // 60)} min"
        ok = not reason
        was_ok = self.state["ok"]
        since = None if ok else (self.state["stale_since"] or now)
        self.state = {"ok": ok, "stale_since": since, "age_s": int(age) if age is not None else None,
                      "connected": bool(st.get("connected", True)), "reason": reason, "checked": int(now),
                      "ping_ms": st.get("ping_ms")}
        if not ok:
            if was_ok:
                log.warning("price feed stale: %s", reason)
            if now - self._last_retry >= RETRY_S and hasattr(self.broker, "reconnect"):
                self._last_retry = now
                try:
                    self.broker.reconnect()
                    log.info("MT5 re-initialised after a stale feed")
                except Exception as e:
                    log.warning("MT5 reconnect failed: %s", e)
            if not self._notified and now - since >= 60:  # one notification per incident, not for a blip
                self._notified = True
                self.notify("Priserna står still", f"{reason[0].upper() + reason[1:]}. Försöker återansluta till MT5.")
        elif not was_ok:
            log.info("price feed back")
            if self._notified:
                self.notify("Priserna är tillbaka", "MT5 tar emot priser från mäklaren igen.")
            self._notified = False
        return self.state
