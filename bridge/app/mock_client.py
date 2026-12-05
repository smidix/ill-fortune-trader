"""In-memory fake broker for developing on a Mac without MT5.

Prices are a random walk; positions, SL/TP hits, deals and balance behave like a demo account.
"""
from __future__ import annotations

import math
import random
import threading
import time
from typing import Dict, List, Optional

from .broker import TIMEFRAMES, Broker, BrokerError

SPECS = {
    "XAUUSD": dict(digits=2, point=0.01, contract_size=100.0, start=4120.0, vol=0.08, spread=0.25),
    "BTCUSD": dict(digits=2, point=0.01, contract_size=1.0, start=91500.0, vol=2.6, spread=18.0),
}
STEP = 0.25        # seconds per simulated price step
HISTORY_MIN = 8000  # minutes of generated history


class _Feed:
    def __init__(self, spec: Dict, now: float, rng: random.Random):
        self.spec = spec
        self.rng = rng
        self.bars: List[Dict] = []
        mid = spec["start"]
        minute_sigma = spec["vol"] * math.sqrt(60 / STEP)
        first = int(now // 60) * 60 - HISTORY_MIN * 60
        for i in range(HISTORY_MIN):
            o = mid
            pts = [o]
            for _ in range(4):
                mid += rng.gauss(0, minute_sigma / 2)
                pts.append(mid)
            self.bars.append({"time": first + i * 60, "open": o, "high": max(pts), "low": min(pts),
                              "close": mid, "volume": rng.randint(20, 400)})
        self.mid = mid
        self.last = now

    def advance(self, now: float) -> None:
        steps = min(int((now - self.last) / STEP), 4000)
        for k in range(steps):
            t = self.last + (k + 1) * STEP
            self.mid += self.rng.gauss(0, self.spec["vol"])
            m = int(t // 60) * 60
            b = self.bars[-1]
            if m > b["time"]:
                self.bars.append({"time": m, "open": self.mid, "high": self.mid, "low": self.mid,
                                  "close": self.mid, "volume": 1})
                if len(self.bars) > HISTORY_MIN * 2:
                    del self.bars[:HISTORY_MIN]
            else:
                b["high"] = max(b["high"], self.mid)
                b["low"] = min(b["low"], self.mid)
                b["close"] = self.mid
                b["volume"] += 1
        self.last += steps * STEP

    def bid_ask(self):
        d = self.spec["digits"]
        half = self.spec["spread"] / 2
        return round(self.mid - half, d), round(self.mid + half, d)


class MockBroker(Broker):
    mode = "mock"

    def __init__(self, symbols: List[str], balance: float = 10_000.0, seed: Optional[int] = None):
        self._lock = threading.RLock()
        rng = random.Random(seed)
        now = time.time()
        self.feeds = {s: _Feed(SPECS[s], now, rng) for s in symbols if s in SPECS}
        self.balance = balance
        self._positions: Dict[int, Dict] = {}
        self._deals: List[Dict] = []
        self._orders: Dict[int, Dict] = {}
        self._login = 9999999
        self._server = "Mock-Demo"
        self._next = 1000

    # ---- helpers ---------------------------------------------------------
    def _id(self) -> int:
        self._next += 1
        return self._next

    def _feed(self, symbol: str) -> _Feed:
        if symbol not in self.feeds:
            raise BrokerError(f"Unknown symbol {symbol}")
        return self.feeds[symbol]

    def _tick_all(self) -> None:
        now = time.time()
        for f in self.feeds.values():
            f.advance(now)
        for o in list(self._orders.values()):
            bid, ask = self.feeds[o["symbol"]].bid_ask()
            px = ask if o["side"] == "buy" else bid
            hit = (o["kind"] == "limit" and ((o["side"] == "buy" and px <= o["price"]) or (o["side"] == "sell" and px >= o["price"]))) or \
                  (o["kind"] == "stop" and ((o["side"] == "buy" and px >= o["price"]) or (o["side"] == "sell" and px <= o["price"])))
            if hit:
                del self._orders[o["ticket"]]
                ticket = self._id()
                p = {"ticket": ticket, "symbol": o["symbol"], "side": o["side"], "volume": o["volume"],
                     "price_open": px, "price_current": px, "sl": o["sl"], "tp": o["tp"], "profit": 0.0,
                     "swap": 0.0, "time": int(now), "comment": o["comment"]}
                self._positions[ticket] = p
                self.__dict__.setdefault("_entry_sl", {})[ticket] = o["sl"]
                self._deal(p, "in", px, 0.0, o["comment"])
        for p in list(self._positions.values()):
            bid, ask = self.feeds[p["symbol"]].bid_ask()
            px = bid if p["side"] == "buy" else ask
            p["price_current"] = px
            p["profit"] = round(self.calc_profit(p["symbol"], p["side"], p["volume"], p["price_open"], px), 2)
            sl, tp = p["sl"], p["tp"]
            if p["side"] == "buy":
                hit = (sl and px <= sl and sl) or (tp and px >= tp and tp)
            else:
                hit = (sl and px >= sl and sl) or (tp and px <= tp and tp)
            if hit:
                self._close(p, hit, "sl" if hit == sl else "tp")

    def _close(self, p: Dict, price: float, comment: str, volume: Optional[float] = None) -> Dict:
        vol = p["volume"] if volume is None else min(round(volume, 2), p["volume"])
        profit = round(self.calc_profit(p["symbol"], p["side"], vol, p["price_open"], price), 2)
        self.balance += profit
        deal = self._deal(dict(p, volume=vol), "out", price, profit, comment)
        rest = round(p["volume"] - vol, 2)
        if rest > 0:
            p["volume"] = rest
        else:
            del self._positions[p["ticket"]]
        return deal

    def _deal(self, p: Dict, entry: str, price: float, profit: float, comment: str) -> Dict:
        side = p["side"] if entry == "in" else ("sell" if p["side"] == "buy" else "buy")
        d = {"ticket": self._id(), "order": self._id(), "position_id": p["ticket"], "symbol": p["symbol"],
             "side": side, "entry": entry, "volume": p["volume"], "price": price, "profit": profit,
             "commission": 0.0, "swap": 0.0, "fee": 0.0, "time": int(time.time()), "comment": comment}
        self._deals.append(d)
        return d

    # ---- reads -----------------------------------------------------------
    def account(self) -> Dict:
        with self._lock:
            self._tick_all()
            floating = sum(p["profit"] for p in self._positions.values())
            margin = sum(p["volume"] * SPECS[p["symbol"]]["contract_size"] * p["price_open"] / 100
                         for p in self._positions.values())
            equity = self.balance + floating
            return {"login": self._login, "server": self._server, "currency": "USD", "leverage": 100,
                    "balance": round(self.balance, 2), "equity": round(equity, 2), "margin": round(margin, 2),
                    "margin_free": round(equity - margin, 2),
                    "margin_level": round(equity / margin * 100, 1) if margin else 0.0,
                    "profit": round(floating, 2), "credit": 0.0, "is_demo": True}

    def positions(self) -> List[Dict]:
        with self._lock:
            self._tick_all()
            return [dict(p) for p in self._positions.values()]

    def deals(self, since: int, until: int) -> List[Dict]:
        with self._lock:
            self._tick_all()
            return [dict(d) for d in self._deals if since <= d["time"] <= until]

    def cash_flows(self, since: int, until: int) -> float:
        with self._lock:
            return round(sum(a for t, a in getattr(self, "_flows", []) if since <= t <= until), 2)

    def deposit(self, amount: float, at: Optional[float] = None) -> None:
        """Test helper: money paid in (negative = withdrawal), like a balance operation in MT5."""
        with self._lock:
            self.balance += amount
            self.__dict__.setdefault("_flows", []).append((int(at if at is not None else time.time()), amount))

    def candles_range(self, symbol: str, timeframe: str, since: int, until: int) -> List[Dict]:
        """Mock history: the generated bars that fall in the range (the mock only has recent data)."""
        tf = TIMEFRAMES[timeframe]
        n = max(10, min(int((until - since) // tf) + 1, 20000))
        return [dict(b, spread=None) for b in self.candles(symbol, timeframe, n) if since <= b["time"] <= until]

    def candles(self, symbol: str, timeframe: str, count: int, before: Optional[int] = None) -> List[Dict]:
        with self._lock:
            f = self._feed(symbol)
            f.advance(time.time())
            tf = TIMEFRAMES[timeframe]
            out: List[Dict] = []
            for b in f.bars:
                t = b["time"] // tf * tf
                if out and out[-1]["time"] == t:
                    c = out[-1]
                    c["high"] = max(c["high"], b["high"])
                    c["low"] = min(c["low"], b["low"])
                    c["close"] = b["close"]
                    c["volume"] += b["volume"]
                else:
                    out.append(dict(b, time=t))
            if before:
                out = [c for c in out if c["time"] < before]
            d = f.spec["digits"]
            return [{k: (round(v, d) if k in ("open", "high", "low", "close") else v) for k, v in c.items()}
                    for c in out[-count:]]

    def orders(self) -> List[Dict]:
        with self._lock:
            self._tick_all()
            return [dict(o) for o in self._orders.values()]

    def pending_order(self, symbol, side, kind, volume, price, sl, tp, comment) -> Dict:
        with self._lock:
            self._feed(symbol)
            ticket = self._id()
            self._orders[ticket] = {"ticket": ticket, "symbol": symbol, "side": side, "kind": kind, "volume": volume,
                                    "price": price, "sl": sl, "tp": tp, "time": int(time.time()), "comment": comment}
            return {"retcode": 10008, "order": ticket}

    def cancel_order(self, ticket) -> Dict:
        with self._lock:
            if ticket not in self._orders:
                raise BrokerError(f"Order {ticket} not found")
            del self._orders[ticket]
            return {"retcode": 10009}

    def login(self, login, password, server) -> None:
        with self._lock:
            self._login, self._server = int(login), server

    def tick(self, symbol: str) -> Dict:
        with self._lock:
            self._tick_all()
            bid, ask = self._feed(symbol).bid_ask()
            return {"symbol": symbol, "bid": bid, "ask": ask, "time_msc": int(time.time() * 1000)}

    def symbol_spec(self, symbol: str) -> Dict:
        s = self._feed(symbol).spec
        return {"symbol": symbol, "digits": s["digits"], "point": s["point"], "volume_min": 0.01,
                "volume_max": 50.0, "volume_step": 0.01, "stops_level": 0, "contract_size": s["contract_size"]}

    def calc_margin(self, symbol, side, volume, price) -> float:
        return volume * SPECS[symbol]["contract_size"] * price / 100  # leverage 1:100, like account()

    def calc_profit(self, symbol, side, volume, price_open, price_close) -> float:
        cs = SPECS[symbol]["contract_size"]
        sign = 1 if side == "buy" else -1
        return (price_close - price_open) * volume * cs * sign

    # ---- writes ----------------------------------------------------------
    def market_order(self, symbol, side, volume, sl, tp, comment) -> Dict:
        with self._lock:
            self._tick_all()
            bid, ask = self._feed(symbol).bid_ask()
            price = ask if side == "buy" else bid
            ticket = self._id()
            p = {"ticket": ticket, "symbol": symbol, "side": side, "volume": volume, "price_open": price,
                 "price_current": price, "sl": sl, "tp": tp, "profit": 0.0, "swap": 0.0,
                 "time": int(time.time()), "comment": comment}
            self._positions[ticket] = p
            self.__dict__.setdefault("_entry_sl", {})[ticket] = sl
            d = self._deal(p, "in", price, 0.0, comment)
            return {"retcode": 10009, "order": d["order"], "deal": d["ticket"], "price": price,
                    "volume": volume, "position": ticket}

    def entry_sl(self, ticket: int) -> Optional[float]:
        return getattr(self, "_entry_sl", {}).get(ticket)

    def modify(self, ticket, sl, tp) -> Dict:
        with self._lock:
            p = self._positions.get(ticket)
            if not p:
                raise BrokerError(f"Position {ticket} not found")
            p["sl"], p["tp"] = sl, tp
            return {"retcode": 10009}

    def close(self, ticket, volume=None, comment="close") -> Dict:
        with self._lock:
            self._tick_all()
            p = self._positions.get(ticket)
            if not p:
                raise BrokerError(f"Position {ticket} not found")
            bid, ask = self._feed(p["symbol"]).bid_ask()
            d = self._close(p, bid if p["side"] == "buy" else ask, comment, volume)
            return {"retcode": 10009, "deal": d["ticket"], "price": d["price"], "profit": d["profit"]}

    # test hook: move the market
    def _set_mid(self, symbol: str, mid: float) -> None:
        with self._lock:
            self._feed(symbol).mid = mid
            self._feed(symbol).last = time.time()
