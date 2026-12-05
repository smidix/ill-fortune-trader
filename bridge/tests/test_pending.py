import threading
import time

import pytest

from app.broker import BrokerError
from app.pending import PendingBroker


class Real:
    missing_symbols = ["XAUUSD"]

    def account(self):
        return {"login": 1}

    def shutdown(self):
        pass


def test_stuck_terminal_does_not_block_and_connects_later():
    go = threading.Event()

    def factory():
        go.wait(5)
        return Real()

    t0 = time.time()
    b = PendingBroker(factory, wait_s=0.2)
    assert time.time() - t0 < 1
    assert b.connect_state()["ok"] is False
    assert b.missing_symbols == []
    with pytest.raises(BrokerError):
        b.account()
    go.set()
    for _ in range(50):
        if b.connect_state()["ok"]:
            break
        time.sleep(0.05)
    assert b.account() == {"login": 1}
    assert b.missing_symbols == ["XAUUSD"]


def test_retries_after_a_failed_connect():
    calls = []

    def factory():
        calls.append(1)
        if len(calls) < 2:
            raise BrokerError("MT5 initialize failed")
        return Real()

    b = PendingBroker(factory, retry_s=0.05, wait_s=2)
    assert b.connect_state()["ok"] and len(calls) == 2
