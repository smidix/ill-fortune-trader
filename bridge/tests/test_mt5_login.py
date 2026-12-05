"""MT5Broker.login against a fake MetaTrader5 module (the real one only exists on Windows)."""
import threading
import types

import pytest

from app.broker import BrokerError
from app.mt5_client import MT5Broker


class FakeMT5:
    def __init__(self):
        self.ipc = False          # the connection was lost (after a failed login)
        self.logged = 111
        self.err = (1, "ok")
        self.inits = 0
        self.algo = True

    def terminal_info(self):
        return types.SimpleNamespace(connected=True, trade_allowed=self.algo, path="T", data_path="T") if self.ipc else None

    def initialize(self, *a, **kw):
        self.inits += 1
        self.ipc = True
        return True

    def shutdown(self):
        self.ipc = False

    def login(self, login, **kw):
        if kw.get("password") == "refused-later":
            return True  # "ok" now, refused by the broker a moment later: stays on the old account
        if not self.ipc:
            self.err = (-10004, "No IPC connection")
            return False
        if kw.get("password") == "wrong":
            self.err = (-6, "Terminal: Authorization failed")
            return False
        self.logged = login
        return True

    def last_error(self):
        return self.err

    def account_info(self):
        return types.SimpleNamespace(login=self.logged) if self.ipc else None

    def symbol_select(self, sym, on):
        return True

    def symbol_info_tick(self, sym):
        return None


def broker():
    b = MT5Broker.__new__(MT5Broker)
    b.mt5 = FakeMT5()
    b.s = types.SimpleNamespace(mt5_path=None, mt5_portable=False, mt5_login=111, mt5_password="x", mt5_server="S", symbols=["XAUUSD"])
    b._lock = threading.RLock()
    b._offset, b._offset_at = 0, 0.0
    return b


def test_switching_account_after_the_ipc_was_lost_reattaches():
    b = broker()  # IPC lost: terminal_info() is None
    b.login(222, None, "PUPrime-Demo")
    assert b.mt5.logged == 222 and b.mt5.inits >= 1


def test_wrong_password_explains_and_goes_back():
    b = broker()
    b.mt5.ipc = True
    with pytest.raises(BrokerError) as e:
        b.login(333, "wrong", "PUPrime-Demo")
    assert "Master password" in e.value.message and b.mt5.ipc  # still connected to the terminal afterwards


def test_a_login_the_broker_refuses_afterwards_is_an_error(monkeypatch):
    import app.mt5_client as m
    b = broker()
    b.mt5.ipc = True
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    t = [0.0]
    monkeypatch.setattr(m.time, "time", lambda: t.__setitem__(0, t[0] + 0.3) or t[0])
    with pytest.raises(BrokerError) as e:
        b.login(444, "refused-later", "PUPrime-Demo")
    assert "stannade på 111" in e.value.message and b.mt5.logged == 111


def test_algo_trading_switched_off_by_an_account_change_is_switched_back_on(monkeypatch, tmp_path):
    import app.mt5_client as m
    import app.mt5_setup as setup
    b = broker()
    b.mt5.ipc = True
    written = []
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    monkeypatch.setattr(setup, "close_terminal", lambda exe: None)
    monkeypatch.setattr(setup, "set_algo_trading", lambda d: written.append(d) or True)
    real_connect = FakeMT5.initialize

    def initialize(self, *a, **kw):  # the restarted terminal reads the fixed config: Algo Trading on
        self.algo = True
        return real_connect(self, *a, **kw)
    monkeypatch.setattr(FakeMT5, "initialize", initialize)
    b.mt5.algo = False  # MT5 switched it off when the account changed
    t = [0.0]
    monkeypatch.setattr(m.time, "time", lambda: t.__setitem__(0, t[0] + 0.5) or t[0])
    b.login(222, None, "PUPrime-Demo")
    for th in threading.enumerate():  # the Algo Trading fix runs in a background thread since login stays fast
        if th.name == "algo-trading":
            th.join(5)
    assert b.mt5.logged == 222 and b.mt5.algo and written


def test_stuck_terminal_is_restarted_logged_in(monkeypatch, tmp_path):
    """IPC timeout (a Login dialog open in MT5): close the terminal and start it logged in, then attach."""
    import app.mt5_setup as setup
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    b = broker()
    b.s.mt5_path, b.s.db_path = str(exe), str(tmp_path / "bridge.db")
    calls = []
    monkeypatch.setattr(setup, "close_terminal", lambda e: calls.append(("close", e)))
    monkeypatch.setattr(setup, "start_terminal", lambda e, login, pw, server, **kw: calls.append(("start", login, pw, server)))
    monkeypatch.setattr("app.mt5_client.time.sleep", lambda s: None)
    first = {"n": 0}

    def initialize(*a, **kw):
        first["n"] += 1
        if first["n"] == 1:
            b.mt5.err = (-10005, "IPC timeout")
            return False
        b.mt5.ipc = True
        return True
    b.mt5.initialize = initialize
    b._connect()
    assert calls == [("close", exe), ("start", 111, "x", "S")]
    assert b.mt5.ipc


def test_start_terminal_writes_config_with_login(monkeypatch, tmp_path):
    import app.mt5_setup as setup
    seen = {}
    monkeypatch.setattr(setup.subprocess, "Popen", lambda args, **kw: seen.setdefault("args", args))
    setup.start_terminal(tmp_path / "terminal64.exe", 700, "pw", "PUPrime-Demo", workdir=tmp_path)
    ini = tmp_path / "mt5-start-700.ini"
    text = ini.read_text(encoding="utf-16")
    assert "Login=700" in text and "Password=pw" in text and "Server=PUPrime-Demo" in text and "Enabled=1" in text
    assert seen["args"][1] == f"/config:{ini}"
