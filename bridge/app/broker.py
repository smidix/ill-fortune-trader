"""Broker interface shared by the real MT5 client and the local mock.

All times returned are UTC unix seconds. Sides are "buy" / "sell".
"""
from __future__ import annotations

from typing import Dict, List, Optional

TIMEFRAMES = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


class BrokerError(Exception):
    def __init__(self, message: str, retcode: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.retcode = retcode


class Broker:
    mode = "base"

    def account(self) -> Dict: ...
    def positions(self) -> List[Dict]: ...
    def deals(self, since: int, until: int) -> List[Dict]: ...
    def cash_flows(self, since: int, until: int) -> float:
        """Net deposits, withdrawals, credit and bonus booked in the period (not trading results)."""
        return 0.0
    def candles(self, symbol: str, timeframe: str, count: int, before: Optional[int] = None) -> List[Dict]: ...
    def candles_range(self, symbol: str, timeframe: str, since: int, until: int) -> List[Dict]: ...
    def orders(self) -> List[Dict]: ...
    def pending_order(self, symbol: str, side: str, kind: str, volume: float, price: float, sl: float,
                      tp: Optional[float], comment: str) -> Dict: ...
    def cancel_order(self, ticket: int) -> Dict: ...
    def login(self, login: int, password: Optional[str], server: str) -> None: ...
    def tick(self, symbol: str) -> Dict: ...
    def symbol_spec(self, symbol: str) -> Dict: ...
    def calc_profit(self, symbol: str, side: str, volume: float, price_open: float, price_close: float) -> float: ...
    def calc_margin(self, symbol: str, side: str, volume: float, price: float) -> float:
        """Margin (account currency) the broker needs to open this position."""
        ...
    def market_order(self, symbol: str, side: str, volume: float, sl: float, tp: Optional[float], comment: str) -> Dict: ...
    def modify(self, ticket: int, sl: float, tp: Optional[float]) -> Dict: ...
    def entry_sl(self, ticket: int) -> Optional[float]:
        """The SL a position was opened with (None if unknown)."""
        return None
    def close(self, ticket: int, volume: Optional[float] = None, comment: str = "close") -> Dict:
        """Close a position, or only `volume` lots of it (partial close)."""
        ...
    def shutdown(self) -> None: ...


def group_trades(deals: List[Dict]) -> List[Dict]:
    """Turn MT5 deals into closed round-trip trades (one per position id)."""
    by_pos: Dict[int, List[Dict]] = {}
    for d in deals:
        if d.get("position_id"):
            by_pos.setdefault(d["position_id"], []).append(d)
    trades = []
    for pid, ds in by_pos.items():
        ins = [d for d in ds if d["entry"] == "in"]
        outs = [d for d in ds if d["entry"] in ("out", "out_by")]
        if not ins or not outs:
            continue  # still open, or history window cut it
        vol_in = sum(d["volume"] for d in ins)
        vol_out = sum(d["volume"] for d in outs)
        net = sum(d["profit"] + d["commission"] + d["swap"] + d["fee"] for d in ds)
        trades.append({
            "position_id": pid,
            "symbol": ins[0]["symbol"],
            "side": ins[0]["side"],
            "volume": round(vol_in, 2),
            "open_time": min(d["time"] for d in ins),
            "close_time": max(d["time"] for d in outs),
            "open_price": sum(d["price"] * d["volume"] for d in ins) / vol_in,
            "close_price": sum(d["price"] * d["volume"] for d in outs) / vol_out,
            "gross_profit": round(sum(d["profit"] for d in ds), 2),
            "costs": round(sum(d["commission"] + d["swap"] + d["fee"] for d in ds), 2),
            "net_profit": round(net, 2),
            "closed": abs(vol_in - vol_out) < 1e-9,
        })
    trades.sort(key=lambda t: t["close_time"], reverse=True)
    return trades
