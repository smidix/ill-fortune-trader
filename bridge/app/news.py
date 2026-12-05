"""Economic calendar: don't open trades around high-impact news (like TradingView's / ForexFactory's calendar).

Live: the ForexFactory weekly calendar feed (the same data TradingView-style calendars show) is fetched every
hour and kept in the `news` table, so the history grows by itself from the day this runs. Older history can be
imported as CSV (datetime_utc,currency,impact[,title]) - ForexFactory has no history API.

A strategy with filters.news = {"enabled": true, "before": 30, "after": 30, "impact": "high"} opens no new
trade from `before` minutes ahead of an event in one of the symbol's currencies until `after` minutes after it -
in live trading (agents) and in backtests alike. Gold and crypto count as USD (they move on US data).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional

log = logging.getLogger("bridge.news")

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
REFRESH_S = 3600
CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "CNY"}
IMPACT_RANK = {"low": 1, "medium": 2, "high": 3}
DEFAULT_FILTER = {"enabled": False, "before": 30, "after": 30, "impact": "high"}


def symbol_currencies(symbol: str) -> List[str]:
    """XAUUSD.s -> [USD]; EURUSD -> [EUR, USD]; BTCUSD -> [USD]; US30 -> [USD]."""
    s = re.sub(r"[^A-Z]", "", symbol.upper())
    found = [c for c in CURRENCIES if c in s]
    if not found or s.startswith(("XAU", "XAG", "BTC", "ETH", "US", "NAS", "SPX")):
        found = sorted(set(found) | {"USD"})
    return sorted(set(found))


def normalize_filter(f: Optional[Dict]) -> Dict:
    f = {**DEFAULT_FILTER, **(f or {})}
    out = {"enabled": bool(f["enabled"]), "before": int(f["before"]), "after": int(f["after"]),
           "impact": f["impact"] if f["impact"] in ("high", "medium") else "high"}
    if not (0 <= out["before"] <= 240 and 0 <= out["after"] <= 240):
        raise ValueError("Nyhetsfiltret: minuter före/efter måste vara 0–240.")
    return out


def _impact(v: str) -> str:
    v = (v or "").strip().lower()
    return {"high": "high", "medium": "medium", "low": "low", "holiday": "holiday", "non-economic": "low"}.get(v, "low")


def parse_feed(data: List[Dict]) -> List[Dict]:
    out = []
    for e in data:
        cur = str(e.get("country") or "").upper()
        try:
            ts = int(datetime.fromisoformat(str(e["date"])).timestamp())
        except (KeyError, ValueError):
            continue
        if cur not in CURRENCIES:
            continue
        out.append({"ts": ts, "currency": cur, "impact": _impact(e.get("impact")), "title": str(e.get("title") or ""),
                    "forecast": e.get("forecast") or None, "previous": e.get("previous") or None, "source": "ff"})
    return out


def parse_csv(text: str) -> List[Dict]:
    """datetime_utc,currency,impact[,title]  (datetime as '2024-03-08 13:30' or ISO; impact high/medium/low)."""
    rows = []
    for r in csv.DictReader(io.StringIO(text.strip())):
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        try:
            d = datetime.fromisoformat(r["datetime_utc"].replace("Z", "+00:00").replace(" ", "T"))
        except (KeyError, ValueError):
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        cur = r.get("currency", "").upper()
        if cur not in CURRENCIES:
            continue
        rows.append({"ts": int(d.timestamp()), "currency": cur, "impact": _impact(r.get("impact")),
                     "title": r.get("title") or r.get("event") or "Nyhet", "source": "csv"})
    return rows


class NewsCalendar:
    def __init__(self, store, fetch=None, now=time.time):
        self.store, self.now = store, now
        self._fetch = fetch or self._http
        self.last_fetch = 0.0
        self.last_error: Optional[str] = None

    @staticmethod
    def _http() -> List[Dict]:
        req = urllib.request.Request(FEED, headers={"User-Agent": "Mozilla/5.0 (trading calendar)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def refresh(self, force: bool = False) -> int:
        if not force and self.now() - self.last_fetch < REFRESH_S:
            return 0
        self.last_fetch = self.now()
        try:
            rows = parse_feed(self._fetch())
        except Exception as e:  # the feed is rate limited/flaky: keep what we have
            self.last_error = str(e)
            log.warning("news feed: %s", e)
            return 0
        self.last_error = None
        return self.store.news_upsert(rows)

    def events(self, since: int, until: int, symbol: Optional[str] = None, impact: str = "low") -> List[Dict]:
        cur = symbol_currencies(symbol) if symbol else None
        lo = IMPACT_RANK.get(impact, 1)
        return [e for e in self.store.news_between(since, until, cur) if IMPACT_RANK.get(e["impact"], 0) >= lo]

    def blocking(self, symbol: str, ts: float, f: Dict) -> Optional[Dict]:
        """The event that blocks a new trade at `ts` under filter f, else None."""
        if not f or not f.get("enabled"):
            return None
        evs = self.events(int(ts - f["after"] * 60), int(ts + f["before"] * 60), symbol, f["impact"])
        return evs[0] if evs else None


def blocker(events: List[Dict], f: Dict):
    """For backtests: a fast `blocked(ts) -> event|None` over a preloaded, sorted event list."""
    import bisect
    if not f or not f.get("enabled") or not events:
        return lambda ts: None
    times = [e["ts"] for e in events]
    before, after = f["before"] * 60, f["after"] * 60

    def blocked(ts: float):
        i = bisect.bisect_left(times, ts - after)
        return events[i] if i < len(times) and times[i] <= ts + before else None
    return blocked


def describe(e: Dict) -> str:
    t = datetime.fromtimestamp(e["ts"], timezone.utc).strftime("%H:%M UTC")
    return f"{e['currency']} {e['title']} ({e['impact']}, {t})"
