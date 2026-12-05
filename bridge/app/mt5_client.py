"""Real broker backed by the local MetaTrader 5 terminal (Windows only).

The MetaTrader5 package talks to the terminal over IPC and is not thread safe,
so every call goes through one lock. The MT5 password is read from the environment
and never leaves this process.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Optional

from .broker import TIMEFRAMES, Broker, BrokerError
from .config import Settings

MAGIC = 26_11_25  # identifies orders placed by this bridge


log = logging.getLogger("bridge.mt5")

IPC_LOST = (-10004, -10003, -10001)  # no IPC connection / not initialized / IPC send failed
LOGIN_TIMEOUT_MS = 45000  # connecting to a live server takes ~15-20 s from the server (seen in MT5's journal)


class MT5Broker(Broker):
    mode = "mt5"

    def __init__(self, s: Settings):
        import MetaTrader5 as mt5  # noqa: only installable on Windows

        self.mt5 = mt5
        self.s = s
        self._lock = threading.RLock()
        self._offset = 0  # broker server time - UTC, seconds
        self._offset_at = 0.0
        self._offset_ok = False          # confirmed by a live tick (see _update_offset)
        self._offset_ticks: Dict[str, int] = {}
        self._connect()
        for sym in s.symbols:
            if not mt5.symbol_select(sym, True):
                raise BrokerError(f"Symbol {sym} not available on this account")
        self._update_offset()
        if not self.algo_trading():  # never restart the terminal while the bridge starts: only say so
            log.warning("Algo Trading is off in the terminal - it is switched on at the next account switch or order")

    # ---- plumbing -------------------------------------------------------
    def _credentials(self) -> Optional[tuple]:
        """(login, password, server) the terminal should be on: the account switched to in the app, else the .env one."""
        cur = getattr(self, "_current", None)
        if cur:
            return cur
        if self.s.mt5_login:
            return (self.s.mt5_login, self.s.mt5_password or "", self.s.mt5_server or "")
        return None

    def _connect(self) -> None:
        kw = {}
        # reconnecting (IPC lost, frozen feed) must keep the account switched to in the app, not the .env one
        cred = self._credentials()
        if cred:
            kw.update(login=cred[0], server=cred[2])
            if cred[1]:
                kw["password"] = cred[1]
        if self.s.mt5_portable:
            kw["portable"] = True
        kw["timeout"] = 30000  # ms: give up instead of waiting the default minute on a terminal that doesn't answer
        ok = self.mt5.initialize(self.s.mt5_path, **kw) if self.s.mt5_path else self.mt5.initialize(**kw)
        if ok:
            return
        err = self.mt5.last_error()
        if err and err[0] == -10005 and self._restart_logged_in():  # stuck terminal (a Login dialog): restarted
            ok = self.mt5.initialize(self.s.mt5_path, **kw)
            if ok:
                return
            err = self.mt5.last_error()
        if err and err[0] == -10005:  # the terminal runs but doesn't answer: almost always a dialog open in it
            raise BrokerError(f"MT5 svarar inte ({err}) - står en ruta öppen i MT5, t.ex. Login? "
                              "Fyll i lösenordet, kryssa i 'Save password' och tryck OK.")
        raise BrokerError(f"MT5 initialize failed: {err}")

    def _restart_logged_in(self, exe=None) -> bool:
        """Close the terminal and start it again already logged in (and with Algo Trading on), via a startup config
        with the account's credentials. A terminal that starts on an account without a saved password shows a modal
        Login dialog and answers no Python call until someone types the password on the server - this avoids that.
        At most once every 5 minutes."""
        from pathlib import Path
        from .mt5_setup import close_terminal, start_terminal
        exe = Path(exe) if exe else (Path(self.s.mt5_path) if self.s.mt5_path else None)
        cred = self._credentials()
        if exe is None or not exe.exists() or not cred:
            return False
        login, password, server = cred
        if not password and self.s.mt5_login and self.s.mt5_password:  # no password known: start on the .env account
            login, password, server = self.s.mt5_login, self.s.mt5_password, self.s.mt5_server or ""
        if not password:
            return False
        if time.time() - getattr(self, "_restart_at", -1e18) < 300:
            return False
        self._restart_at = time.time()
        log.warning("MT5 terminal %s does not answer - restarting it logged in to %s", exe, login)
        try:
            self.mt5.shutdown()
        except Exception:
            pass
        close_terminal(exe)
        time.sleep(3)
        start_terminal(exe, int(login), password, server, portable=self.s.mt5_portable,
                       workdir=Path(self.s.db_path).resolve().parent)
        time.sleep(15)  # let it start and log in before Python attaches
        return True

    def _settled(self, login: int, timeout: float = 8.0) -> bool:
        """True once the terminal has stayed on `login` and is connected to the broker for a moment."""
        deadline = time.time() + timeout
        ok_since = None
        while time.time() < deadline:
            info, ti = self.mt5.account_info(), self.mt5.terminal_info()
            good = info is not None and int(info.login) == login and bool(ti and ti.connected)
            if good:
                ok_since = ok_since or time.time()
                if time.time() - ok_since >= 1.5:
                    return True
            else:
                ok_since = None
            time.sleep(0.25)
        return False

    def algo_trading(self) -> bool:
        with self._lock:
            ti = self.mt5.terminal_info()
        return bool(ti and getattr(ti, "trade_allowed", False))

    def ensure_algo_trading(self) -> bool:
        """Algo Trading must be on or MT5 refuses every order from Python (the app's and the agents'). There is no
        API call for the button: close this terminal, set it on in its config (and stop MT5 from switching it off
        when the account changes), start it again and log back in. Returns whether it is on."""
        if self.algo_trading():
            return True
        # at most one restart attempt every 10 minutes (never a restart loop)
        if time.time() - getattr(self, "_algo_tried", -1e18) < 600:
            return False
        self._algo_tried = time.time()
        from pathlib import Path
        from .mt5_setup import close_terminal, set_algo_trading
        with self._lock:
            ti = self.mt5.terminal_info()
            if ti is None:
                return False
            exe = Path(ti.path) / "terminal64.exe"
            data = Path(getattr(ti, "data_path", "") or ti.path)
            log.warning("Algo Trading is off in %s - switching it on and restarting the terminal", exe)
            try:
                set_algo_trading(data)
                self._restart_at = -1e18  # this restart is wanted now, whatever the throttle says
                if not self._restart_logged_in(exe):  # no credentials to start it logged in: plain restart
                    self.mt5.shutdown()
                    close_terminal(exe)
                    time.sleep(3)
                self._connect()
                for sym in self.s.symbols:
                    self.mt5.symbol_select(sym, True)
            except Exception as e:
                log.error("could not switch Algo Trading on: %s", e)
                try:
                    self._connect()
                except Exception:
                    pass
        on = self.algo_trading()
        log.log(logging.INFO if on else logging.ERROR, "Algo Trading %s in %s", "on" if on else "STILL OFF", exe)
        return on

    def _reattach(self) -> None:
        """Connect to the terminal again without logging in (it keeps whatever account it is on)."""
        try:
            self.mt5.shutdown()
        except Exception:
            pass
        kw = {"portable": True} if self.s.mt5_portable else {}
        ok = self.mt5.initialize(self.s.mt5_path, **kw) if self.s.mt5_path else self.mt5.initialize(**kw)
        if not ok:
            raise BrokerError(f"Får ingen kontakt med MT5-terminalen: {self.mt5.last_error()}")

    def _ensure_ipc(self) -> None:
        if self.mt5.terminal_info() is None:
            self._reattach()

    def _call(self, fn, *a, **kw):
        # Never pass an empty **kw: order_send/order_check then fail with (-2, "Unnamed arguments not allowed").
        invoke = (lambda: fn(*a, **kw)) if kw else (lambda: fn(*a))
        with self._lock:
            res = invoke()
            if res is None:
                code, _msg = self.mt5.last_error()
                if code in IPC_LOST:  # IPC lost / not initialized -> reconnect once
                    self.mt5.shutdown()
                    self._connect()
                    res = invoke()
            if res is None:
                raise BrokerError(f"MT5 error: {self.mt5.last_error()}")
            return res

    def _update_offset(self) -> None:
        """MT5 reports times in broker server time. The offset to UTC is derived from the freshest tick
        across all symbols (a closed market has a stale tick, so take the largest diff; BTC trades 24/7).

        A terminal that has just started has no live ticks yet, so the first measurement can be wrong (an agent
        terminal started together with its worker got offset 0 instead of +2 h, which put the last two hours of
        bars "in the future" and stalled the agent). The offset only counts as confirmed once a tick is live:
        its time advanced since the previous check and sits within 2 minutes of a whole half hour from UTC.
        Until then `_refresh_offset` measures again every 15 s."""
        best = None
        live = False
        seen: Dict[str, int] = getattr(self, "_offset_ticks", {})
        for sym in self.s.symbols:
            try:
                t = self._call(self.mt5.symbol_info_tick, sym)
            except BrokerError:
                continue
            diff = t.time - time.time()
            if abs(diff) < 15 * 3600 and (best is None or diff > best):
                best = diff
            near_half_hour = abs(diff - round(diff / 1800.0) * 1800) < 120
            if near_half_hour and sym in seen and t.time > seen[sym]:
                live = True
            seen[sym] = int(t.time)
        self._offset_ticks = seen
        if best is not None:
            self._offset = int(round(best / 1800.0) * 1800)
        self._offset_ok = live or getattr(self, "_offset_ok", False) and best is not None
        self._offset_at = time.time()

    def _refresh_offset(self) -> None:
        """Re-measure the server-time offset: every 15 s until confirmed by a live tick, then every 5 minutes.
        Called from every method that converts MT5 times, so it also happens in processes that never ask
        for a price (agent workers)."""
        if time.time() - self._offset_at > (300 if getattr(self, "_offset_ok", False) else 15):
            self._update_offset()

    def refresh_offset(self) -> None:
        """Force a new measurement (an agent saw bars from the future)."""
        self._offset_ok = False
        self._update_offset()

    def _utc(self, server_ts: int) -> int:
        return int(server_ts) - self._offset

    def _hist_utc(self, server_ts: int) -> int:
        """Server time -> UTC for *historical* bars. PU Prime (like most MT5 brokers) runs on New York time + 7 h, so
        the offset is 2 h in winter and 3 h in summer; one constant offset would shift every bar from the other half
        of the year by an hour (Asia range, session filters). Uses that rule when it matches the offset measured
        now, otherwise the measured constant."""
        from datetime import datetime, timedelta, timezone
        try:
            from zoneinfo import ZoneInfo
        except ImportError:  # pragma: no cover
            return self._utc(server_ts)
        ny = ZoneInfo("America/New_York")

        def rule_offset(utc_ts: float) -> int:
            return int(datetime.fromtimestamp(utc_ts, ny).utcoffset().total_seconds()) + 7 * 3600

        if rule_offset(time.time()) != self._offset:
            return self._utc(server_ts)
        naive = datetime.fromtimestamp(int(server_ts), tz=timezone.utc).replace(tzinfo=None) - timedelta(hours=7)
        return int(naive.replace(tzinfo=ny).timestamp())

    def candles_range(self, symbol: str, timeframe: str, since: int, until: int) -> List[Dict]:
        """All bars between two UTC times (copy_rates_range), with each bar's spread in price units."""
        from datetime import datetime, timezone

        self._refresh_offset()
        tf = getattr(self.mt5, f"TIMEFRAME_{timeframe}")
        f = datetime.fromtimestamp(since + self._offset, tz=timezone.utc)
        t = datetime.fromtimestamp(until + self._offset, tz=timezone.utc)
        try:
            rates = self._call(self.mt5.copy_rates_range, symbol, tf, f, t)
        except BrokerError:
            if self.mt5.last_error()[0] == -2:  # more bars than the terminal's "Max bars in chart"
                ti = self.mt5.terminal_info()
                n = getattr(ti, "maxbars", 0) or 0
                raise BrokerError(f"MT5 lämnar bara ut {n:,} staplar per tidsram".replace(",", " ")
                                  + f" – perioden är för lång för {symbol} {timeframe}. Välj en kortare period "
                                  "eller en högre tidsram.")
            return []
        info = self._call(self.mt5.symbol_info, symbol)
        point = float(getattr(info, "point", 0) or 0)
        names = getattr(getattr(rates, "dtype", None), "names", None) or ()
        return [{"time": self._hist_utc(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "close": float(r["close"]), "volume": int(r["tick_volume"]),
                 "spread": float(r["spread"]) * point if "spread" in names else None} for r in rates]

    def _side(self, order_type: int) -> str:
        return "buy" if order_type in (self.mt5.ORDER_TYPE_BUY, self.mt5.DEAL_TYPE_BUY) else "sell"

    def _filling(self, symbol: str) -> int:
        info = self._call(self.mt5.symbol_info, symbol)
        if info.filling_mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        if info.filling_mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def _send(self, req: Dict) -> Dict:
        res = self._call(self.mt5.order_send, req)
        if res.retcode == 10027:  # AutoTrading disabled by client: switch it on and try once more
            if self.ensure_algo_trading():
                res = self._call(self.mt5.order_send, req)
            else:
                raise BrokerError("Algo Trading är avstängt i MT5 och kunde inte slås på automatiskt. Öppna terminalen "
                                  "på servern och tryck på Algo Trading (och avmarkera 'Disable algorithmic trading when "
                                  "the account has been changed' under Verktyg → Alternativ → Expert Advisors).", 10027)
        if res.retcode == 10019:  # not enough free margin: say how much it needs and what fits
            raise BrokerError(self._margin_message(req), 10019)
        if res.retcode not in (self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_PLACED):
            raise BrokerError(f"Broker rejected: {res.comment} ({res.retcode})", res.retcode)
        return {"retcode": res.retcode, "order": res.order, "deal": res.deal, "price": res.price, "volume": res.volume}

    def _margin_message(self, req: Dict) -> str:
        try:
            side = "buy" if req.get("type") in (self.mt5.ORDER_TYPE_BUY, self.mt5.ORDER_TYPE_BUY_LIMIT, self.mt5.ORDER_TYPE_BUY_STOP) else "sell"
            from .rules import margin_check
            m = margin_check(self, req["symbol"], side, float(req["volume"]), float(req.get("price") or 0) or None)
            return (f"Marginalen räcker inte: {req['volume']} lot kräver {m['required']:.2f} USD, men bara "
                    f"{m['free']:.2f} USD är ledigt. " + (f"Max ungefär {m['max_volume']:.2f} lot." if m["max_volume"] else
                                                          "Stäng en position eller sätt in pengar."))
        except Exception:
            return "Marginalen räcker inte för ordern (No money). Minska lotten eller stäng en position."

    # ---- reads -----------------------------------------------------------
    def account(self) -> Dict:
        a = self._call(self.mt5.account_info)
        return {
            "login": a.login, "server": a.server, "currency": a.currency, "leverage": a.leverage,
            "balance": a.balance, "equity": a.equity, "margin": a.margin, "margin_free": a.margin_free,
            "margin_level": a.margin_level, "profit": a.profit, "credit": float(getattr(a, "credit", 0.0) or 0.0),
            "is_demo": a.trade_mode == self.mt5.ACCOUNT_TRADE_MODE_DEMO,
        }

    def positions(self) -> List[Dict]:
        self._refresh_offset()
        out = []
        for p in self._call(self.mt5.positions_get):
            out.append({
                "ticket": p.ticket, "symbol": p.symbol, "side": "buy" if p.type == self.mt5.POSITION_TYPE_BUY else "sell",
                "volume": p.volume, "price_open": p.price_open, "price_current": p.price_current,
                "sl": p.sl or None, "tp": p.tp or None, "profit": p.profit, "swap": p.swap,
                "time": self._utc(p.time), "comment": p.comment,
            })
        return out

    def deals(self, since: int, until: int) -> List[Dict]:
        from datetime import datetime, timezone

        self._refresh_offset()
        f = datetime.fromtimestamp(since + self._offset, tz=timezone.utc)
        t = datetime.fromtimestamp(until + self._offset, tz=timezone.utc)
        entries = {self.mt5.DEAL_ENTRY_IN: "in", self.mt5.DEAL_ENTRY_OUT: "out",
                   self.mt5.DEAL_ENTRY_INOUT: "inout", self.mt5.DEAL_ENTRY_OUT_BY: "out_by"}
        out = []
        for d in self._call(self.mt5.history_deals_get, f, t):
            if d.type not in (self.mt5.DEAL_TYPE_BUY, self.mt5.DEAL_TYPE_SELL):
                continue  # balance operations etc.
            out.append({
                "ticket": d.ticket, "order": d.order, "position_id": d.position_id, "symbol": d.symbol,
                "side": self._side(d.type), "entry": entries.get(d.entry, str(d.entry)), "volume": d.volume,
                "price": d.price, "profit": d.profit, "commission": d.commission, "swap": d.swap,
                "fee": getattr(d, "fee", 0.0), "time": self._utc(d.time), "comment": d.comment,
            })
        return out

    def cash_flows(self, since: int, until: int) -> float:
        """Deposits/withdrawals (DEAL_TYPE_BALANCE), credit and bonus: money moved in or out, not traded."""
        from datetime import datetime, timezone

        self._refresh_offset()
        f = datetime.fromtimestamp(since + self._offset, tz=timezone.utc)
        t = datetime.fromtimestamp(until + self._offset, tz=timezone.utc)
        kinds = {getattr(self.mt5, n) for n in ("DEAL_TYPE_BALANCE", "DEAL_TYPE_CREDIT", "DEAL_TYPE_BONUS") if hasattr(self.mt5, n)}
        return round(sum(float(d.profit) for d in self._call(self.mt5.history_deals_get, f, t) or () if d.type in kinds), 2)

    def candles(self, symbol: str, timeframe: str, count: int, before: Optional[int] = None) -> List[Dict]:
        """Latest `count` bars, or the `count` bars that end before UTC time `before` (for scrolling back)."""
        from datetime import datetime, timezone

        self._refresh_offset()
        tf = getattr(self.mt5, f"TIMEFRAME_{timeframe}")
        if before:
            start = datetime.fromtimestamp(before + self._offset - 1, tz=timezone.utc)
            try:
                rates = self._call(self.mt5.copy_rates_from, symbol, tf, start, count)
            except BrokerError:
                return []  # no older history available
        else:
            rates = self._call(self.mt5.copy_rates_from_pos, symbol, tf, 0, count)
        out = [{"time": self._utc(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
                "low": float(r["low"]), "close": float(r["close"]), "volume": int(r["tick_volume"])} for r in rates]
        return [c for c in out if not before or c["time"] < before]

    def tick(self, symbol: str) -> Dict:
        self._refresh_offset()  # also catches DST changes and market reopen
        t = self._call(self.mt5.symbol_info_tick, symbol)
        return {"symbol": symbol, "bid": t.bid, "ask": t.ask, "time_msc": int(t.time_msc) - self._offset * 1000}

    def orders(self) -> List[Dict]:
        """Pending (limit/stop) orders."""
        kinds = {self.mt5.ORDER_TYPE_BUY_LIMIT: ("buy", "limit"), self.mt5.ORDER_TYPE_SELL_LIMIT: ("sell", "limit"),
                 self.mt5.ORDER_TYPE_BUY_STOP: ("buy", "stop"), self.mt5.ORDER_TYPE_SELL_STOP: ("sell", "stop")}
        out = []
        for o in self._call(self.mt5.orders_get):
            if o.type not in kinds:
                continue
            side, kind = kinds[o.type]
            out.append({"ticket": o.ticket, "symbol": o.symbol, "side": side, "kind": kind,
                        "volume": o.volume_current, "price": o.price_open, "sl": o.sl or None, "tp": o.tp or None,
                        "time": self._utc(o.time_setup), "comment": o.comment})
        return out

    def symbol_spec(self, symbol: str) -> Dict:
        i = self._call(self.mt5.symbol_info, symbol)
        return {"symbol": symbol, "digits": i.digits, "point": i.point, "volume_min": i.volume_min,
                "volume_max": i.volume_max, "volume_step": i.volume_step, "stops_level": i.trade_stops_level,
                "contract_size": i.trade_contract_size}

    def calc_profit(self, symbol, side, volume, price_open, price_close) -> float:
        ot = self.mt5.ORDER_TYPE_BUY if side == "buy" else self.mt5.ORDER_TYPE_SELL
        return float(self._call(self.mt5.order_calc_profit, ot, symbol, volume, price_open, price_close))

    def calc_margin(self, symbol, side, volume, price) -> float:
        ot = self.mt5.ORDER_TYPE_BUY if side == "buy" else self.mt5.ORDER_TYPE_SELL
        return float(self._call(self.mt5.order_calc_margin, ot, symbol, volume, price))

    # ---- writes ----------------------------------------------------------
    def market_order(self, symbol, side, volume, sl, tp, comment) -> Dict:
        tick = self._call(self.mt5.symbol_info_tick, symbol)
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": float(volume),
            "type": self.mt5.ORDER_TYPE_BUY if side == "buy" else self.mt5.ORDER_TYPE_SELL,
            "price": tick.ask if side == "buy" else tick.bid, "sl": float(sl), "tp": float(tp or 0.0),
            "deviation": 20, "magic": MAGIC, "comment": comment[:31],
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(symbol),
        }
        return self._send(req)

    def pending_order(self, symbol, side, kind, volume, price, sl, tp, comment) -> Dict:
        types = {("buy", "limit"): self.mt5.ORDER_TYPE_BUY_LIMIT, ("sell", "limit"): self.mt5.ORDER_TYPE_SELL_LIMIT,
                 ("buy", "stop"): self.mt5.ORDER_TYPE_BUY_STOP, ("sell", "stop"): self.mt5.ORDER_TYPE_SELL_STOP}
        return self._send({
            "action": self.mt5.TRADE_ACTION_PENDING, "symbol": symbol, "volume": float(volume),
            "type": types[(side, kind)], "price": float(price), "sl": float(sl), "tp": float(tp or 0.0),
            "magic": MAGIC, "comment": comment[:31],
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self.mt5.ORDER_FILLING_RETURN,
        })

    def cancel_order(self, ticket) -> Dict:
        return self._send({"action": self.mt5.TRADE_ACTION_REMOVE, "order": int(ticket)})

    def login(self, login: int, password: Optional[str], server: str) -> None:
        """Switch the terminal to another account. Without a password MT5 uses the one it has saved."""
        kw = {"server": server, "timeout": LOGIN_TIMEOUT_MS}  # MT5's default is a full minute per attempt
        if password:
            kw["password"] = password
        with self._lock:
            self._ensure_ipc()
            ok = self.mt5.login(int(login), **kw)
            if not ok and self.mt5.last_error()[0] in IPC_LOST:
                # the connection to the terminal was lost (e.g. after a failed login): attach again and retry once
                self._reattach()
                ok = self.mt5.login(int(login), **kw)
            if not ok:
                code, msg = self.mt5.last_error()
                log.warning("login to %s on %s failed: %s %s", login, server, code, msg)
                # a failed login can leave the terminal logged out: go back to the account it was on
                try:
                    if getattr(self, "_current", None) or self.s.mt5_login:
                        self.mt5.shutdown()
                        self._connect()
                except Exception:
                    pass
                if code == -6 or "authoriz" in str(msg).lower():
                    raise BrokerError(
                        "Inloggningen nekades av PU Prime: kontonummer, lösenord eller server stämmer inte. Använd kontots "
                        "handelslösenord (Master password – inte investerarlösenordet eller lösenordet till PU Primes "
                        "kundportal) och servern som står i mailet du fick när kontot skapades.")
                if code == -10005 or "timeout" in str(msg).lower():
                    raise BrokerError(
                        f"PU Prime svarade inte på inloggningen inom {LOGIN_TIMEOUT_MS // 1000} s. Kontrollera att "
                        f"servern ({server}) är rätt - den står i mailet du fick när kontot skapades - och försök igen. "
                        f"(MT5: {code} {msg})")
                raise BrokerError(f"Inloggning misslyckades: {(code, msg)}")
            # MT5 answers "ok" as soon as the login is *started*; the broker can still refuse it a moment later and
            # the terminal then falls back to the previous account. Wait until it is really on the new account
            # and connected (or clearly isn't).
            if not self._settled(int(login)):
                info = self.mt5.account_info()
                try:
                    if getattr(self, "_current", None) or self.s.mt5_login:
                        self.mt5.shutdown()
                        self._connect()
                except Exception:
                    pass
                raise BrokerError(
                    f"Kunde inte logga in på konto {login}: MT5 stannade på {getattr(info, 'login', '?')}. Kontrollera "
                    "kontonumret, servern och att det är handelslösenordet (Master password).")
            self._current = (int(login), password, server)
        self.missing_symbols = [sym for sym in self.s.symbols if not self.mt5.symbol_select(sym, True)]
        self._update_offset()
        if not self.algo_trading():  # MT5 switches it off when the account changes (by default): switch it back
            # on in the background - it may restart the terminal, and the app shouldn't wait for that
            def _algo():
                try:
                    self.ensure_algo_trading()
                except Exception as e:  # the switch itself worked; an order will try again
                    log.warning("Algo Trading check failed: %s", e)
            threading.Thread(target=_algo, daemon=True, name="algo-trading").start()

    def _position(self, ticket: int):
        ps = self._call(self.mt5.positions_get, ticket=ticket)
        if not ps:
            raise BrokerError(f"Position {ticket} not found")
        return ps[0]

    def entry_sl(self, ticket: int) -> Optional[float]:
        """SL of the order that opened the position (history orders keep it; later SL changes don't create orders)."""
        try:
            pos = self._position(ticket)
            orders = self._call(self.mt5.history_orders_get, position=ticket) or ()
        except BrokerError:
            return None
        buy = pos.type == self.mt5.POSITION_TYPE_BUY
        opening = ({self.mt5.ORDER_TYPE_BUY, self.mt5.ORDER_TYPE_BUY_LIMIT, self.mt5.ORDER_TYPE_BUY_STOP} if buy
                   else {self.mt5.ORDER_TYPE_SELL, self.mt5.ORDER_TYPE_SELL_LIMIT, self.mt5.ORDER_TYPE_SELL_STOP})
        first = min((o for o in orders if o.type in opening), key=lambda o: (o.time_setup_msc, o.ticket), default=None)
        return float(first.sl) if first is not None and first.sl else None

    def modify(self, ticket, sl, tp) -> Dict:
        p = self._position(ticket)
        return self._send({"action": self.mt5.TRADE_ACTION_SLTP, "symbol": p.symbol, "position": ticket,
                           "sl": float(sl), "tp": float(tp or 0.0), "magic": MAGIC})

    def close(self, ticket, volume=None, comment="close") -> Dict:
        p = self._position(ticket)
        tick = self._call(self.mt5.symbol_info_tick, p.symbol)
        is_buy = p.type == self.mt5.POSITION_TYPE_BUY
        vol = p.volume if volume is None else min(float(volume), p.volume)
        return self._send({
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": vol, "position": ticket,
            "type": self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY,
            "price": tick.bid if is_buy else tick.ask, "deviation": 20, "magic": MAGIC, "comment": comment[:31],
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(p.symbol),
        })

    def terminal_path(self) -> Optional[str]:
        """Folder of the MT5 terminal this client is attached to."""
        with self._lock:
            ti = self.mt5.terminal_info()
        return str(getattr(ti, "path", "") or "") or None

    def feed_status(self) -> Dict:
        """Is the terminal connected to the broker, logged in, and how old is the newest tick (seconds)?"""
        with self._lock:
            ti = self.mt5.terminal_info()
            ai = self.mt5.account_info()
            ages = []
            for sym in self.s.symbols:
                t = self.mt5.symbol_info_tick(sym)
                if t is not None and t.time_msc:
                    ages.append(max(0.0, time.time() - (int(t.time_msc) / 1000 - self._offset)))
        return {"connected": bool(ti and ti.connected), "logged_in": ai is not None,
                "ping_ms": round(ti.ping_last / 1000) if ti and getattr(ti, "ping_last", None) else None,
                "newest_age_s": min(ages) if ages else None}

    def reconnect(self) -> None:
        """Re-initialise the connection to the terminal (and its login) - used when the price feed froze."""
        with self._lock:
            try:
                self.mt5.shutdown()
            except Exception:
                pass
            self._connect()
            for sym in self.s.symbols:
                self.mt5.symbol_select(sym, True)
        self._update_offset()

    def shutdown(self) -> None:
        with self._lock:
            self.mt5.shutdown()
