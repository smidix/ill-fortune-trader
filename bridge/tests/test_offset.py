"""Server-time offset: a terminal that just started has no live ticks, so the first measurement can be wrong.
It must be measured again (from any time-converting call, not only tick()) until a live tick confirms it."""
import threading
import types

import app.mt5_client as mc
from app.mt5_client import MT5Broker

NOW = 1_795_700_000.0
OFFSET = 7200  # PU Prime in winter: UTC+2


class FakeMT5:
    TIMEFRAME_M1 = 1

    def __init__(self):
        self.tick_time = None  # no live price yet (terminal still starting)

    def symbol_info_tick(self, sym):
        return None if self.tick_time is None else types.SimpleNamespace(time=self.tick_time, time_msc=self.tick_time * 1000, bid=1, ask=2)

    def copy_rates_from_pos(self, sym, tf, start, count):
        last = int((mc.time.time() + OFFSET) // 60 * 60) - 60  # server-time open of the last closed M1 bar
        times = [last - 60 * i for i in range(count)][::-1]
        return [{"time": t, "open": 1, "high": 1, "low": 1, "close": 1, "tick_volume": 1} for t in times]

    def last_error(self):
        return (1, "ok")


def make(monkeypatch, t):
    clock = {"t": t}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    b = MT5Broker.__new__(MT5Broker)
    b.mt5, b._lock = FakeMT5(), threading.RLock()
    b.s = types.SimpleNamespace(symbols=["XAUUSD.s", "BTCUSD"])
    b._offset, b._offset_at, b._offset_ok, b._offset_ticks = 0, 0.0, False, {}
    return b, clock


def test_offset_measured_again_until_a_live_tick_confirms_it(monkeypatch):
    b, clock = make(monkeypatch, NOW)
    b._update_offset()  # started without prices: nothing to measure
    assert b._offset == 0 and not b._offset_ok
    bars = b.candles("XAUUSD.s", "M1", 5)
    assert bars[-1]["time"] > NOW  # wrong offset: the newest bars look like they are in the future

    b.mt5.tick_time = int(clock["t"] + OFFSET)  # prices arrive
    clock["t"] += 16
    bars = b.candles("XAUUSD.s", "M1", 5)  # no tick() call: candles() alone re-measures
    assert b._offset == OFFSET and bars[-1]["time"] <= clock["t"]
    assert not b._offset_ok  # one sample isn't proof the tick is live

    clock["t"] += 16
    b.mt5.tick_time += 16  # the tick moved: live
    b.positions = lambda: []
    b.candles("XAUUSD.s", "M1", 5)
    assert b._offset_ok
    at = b._offset_at
    clock["t"] += 60
    b.candles("XAUUSD.s", "M1", 5)
    assert b._offset_at == at  # confirmed: back to checking every 5 minutes


def test_refresh_offset_forces_a_new_measurement(monkeypatch):
    b, clock = make(monkeypatch, NOW)
    b.mt5.tick_time = int(NOW + OFFSET)
    b._offset_at = NOW  # just measured (wrongly, as 0)
    b.refresh_offset()
    assert b._offset == OFFSET
