"""Start the bridge even when MT5 doesn't answer.

`mt5.initialize` can block for a long time (the terminal shows a dialog, is starting, or is stuck), and the
bridge used to create its broker before uvicorn opened the port - so a stuck terminal meant no bridge at all
("Servern svarar inte"), no /health and nothing for the watchdog to act on. `PendingBroker` stands in for the
real broker: it connects in a background thread (retrying), and until it has, every broker call fails fast with
a clear BrokerError while the rest of the bridge (health, settings, AI, push) works.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from .broker import BrokerError

log = logging.getLogger("bridge.pending")

DATA_DEFAULTS = {"missing_symbols": []}   # plain attributes read with getattr(..., default)


class PendingBroker:
    def __init__(self, factory: Callable[[], object], retry_s: float = 20.0, wait_s: float = 15.0):
        self._factory, self._retry_s = factory, retry_s
        self._real: Optional[object] = None
        self._error = ""
        self._since = time.time()
        self._attempt_started = 0.0
        self._stop = threading.Event()
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="mt5-connect").start()
        # the normal case: MT5 answers within a few seconds and nothing changes for the rest of the bridge
        if not self._ready.wait(wait_s):
            log.warning("MT5 not connected after %.0f s - starting the bridge anyway, still connecting in the background", wait_s)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._attempt_started = time.time()
            try:
                self._real = self._factory()
                self._ready.set()
                log.info("MT5 connected after %.0f s", time.time() - self._since)
                return
            except Exception as e:  # keep trying: the terminal may still be starting
                self._error = str(e)
                log.warning("MT5 connect failed: %s (retrying in %.0f s)", e, self._retry_s)
            self._stop.wait(self._retry_s)

    # ---- status for /health ---------------------------------------------
    def connect_state(self) -> dict:
        if self._real is not None:
            return {"ok": True}
        return {"ok": False, "since": int(self._since), "attempt_s": int(time.time() - self._attempt_started),
                "error": self._error or "väntar på svar från MT5-terminalen"}

    def _fail(self, *_a, **_k):
        hint = f" ({self._error})" if self._error else f" (väntat {int(time.time() - self._since)} s)"
        raise BrokerError("MT5 är inte anslutet än" + hint)

    def shutdown(self) -> None:
        self._stop.set()
        if self._real is not None:
            self._real.shutdown()

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        real = self.__dict__.get("_real")
        if real is not None:
            return getattr(real, name)
        if name in DATA_DEFAULTS:
            return DATA_DEFAULTS[name]
        return self._fail
