from app.feed import FeedMonitor, market_open


class Broker:
    def __init__(self):
        self.st = {"connected": True, "logged_in": True, "newest_age_s": 2}
        self.reconnects = 0

    def feed_status(self):
        return dict(self.st)

    def reconnect(self):
        self.reconnects += 1


WED_EVENING = 1795637400  # Wednesday 2026-11-25 20:10 UTC (gold trades)


def test_market_hours():
    assert market_open(["XAUUSD"], WED_EVENING)
    assert not market_open(["XAUUSD"], WED_EVENING + 3 * 86400)  # Saturday
    assert market_open(["XAUUSD", "BTCUSD"], WED_EVENING + 3 * 86400)  # crypto trades all week


def test_frozen_prices_reconnect_and_notify_once():
    b, sent, clock = Broker(), [], [WED_EVENING]
    m = FeedMonitor(b, ["XAUUSD"], lambda t, body: sent.append(t), now=lambda: clock[0])
    assert m.check()["ok"]
    b.st["newest_age_s"] = 3600  # an hour without a new tick on a Wednesday evening
    st = m.check()
    assert not st["ok"] and "inga nya priser" in st["reason"] and b.reconnects == 1 and sent == []
    clock[0] += 90
    m.check()
    assert sent == ["Priserna står still"] and b.reconnects == 1  # retry throttled, one notification
    clock[0] += 150
    m.check()
    assert b.reconnects == 2 and sent == ["Priserna står still"]
    b.st["newest_age_s"] = 1
    clock[0] += 30
    assert m.check()["ok"] and sent == ["Priserna står still", "Priserna är tillbaka"]


def test_disconnected_terminal_is_stale_even_on_weekends():
    b = Broker()
    b.st["connected"] = False
    m = FeedMonitor(b, ["XAUUSD"], lambda *a: None, now=lambda: WED_EVENING + 3 * 86400)
    assert not m.check()["ok"]
    b.st = {"connected": True, "logged_in": True, "newest_age_s": 50000}
    assert m.check()["ok"]  # weekend: old prices are normal
