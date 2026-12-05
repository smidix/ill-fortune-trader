"""Agent terminal: a bridge process without HTTP that runs the agents of ONE MT5 account on its own terminal.

MetaTrader5's Python package talks to one terminal per process, so each account that an agent trades gets
its own portable copy of the terminal and its own worker process. It shares the main bridge's .env (rules,
symbols, database) and database, so the same rules, daily state and order lock apply.

    python -m app.worker --login 12345678 --mt5-path "C:\\trader\\mt5-agents\\12345678\\terminal64.exe"

The account must be saved in the app (Konton) first; its DPAPI-encrypted password is read from the database.
"""
from __future__ import annotations

import argparse
import dataclasses
import logging
import signal
import threading
import time
from pathlib import Path

from .agents import AgentRunner
from .ai import AIService
from .oslock import try_lock
from .archive import TradeArchive
from .config import Settings
from .notify import Notifier, Push
from .tpplan import TPPlans
from .rules import RuleEngine, TradeGate
from .secret import unprotect
from .store import Store

log = logging.getLogger("worker")


def build(login: int, mt5_path: str, settings: Settings | None = None, broker=None):
    s = settings or Settings.from_env()
    store = Store(s.db_path)
    saved = store.account_secret(login)
    if not saved:
        raise SystemExit(f"Konto {login} är inte sparat i appen – lägg till det under Konton först.")
    pw = unprotect(saved["password_enc"]) if saved["password_enc"] else None
    s = dataclasses.replace(s, mt5_path=mt5_path, mt5_login=login, mt5_password=pw, mt5_server=saved["server"],
                            mt5_portable=True)
    if broker is None:
        if s.mode == "mt5":
            from .mt5_client import MT5Broker
            broker = MT5Broker(s)
        else:
            from .mock_client import MockBroker
            broker = MockBroker(s.symbols)
            broker.login(login, pw, saved["server"])
    engine = RuleEngine(s.rules, store, s.trading_tz, s.symbols)
    gate = TradeGate(broker, engine, lock_dir=Path(s.db_path).resolve().parent)
    runner = AgentRunner(gate, store, AIService(), s.trading_tz, role="agent")
    runner.notifier = Notifier(broker, store, Push(store, s.push_contact))  # pushes for this account too
    runner.tp = TPPlans(gate, store)  # partial take profits for this account too
    return s, broker, gate, runner


def ensure_algo_trading(broker, s, login: int, mt5_path: str, store) -> bool:
    """Algo Trading must be on in this terminal or MT5 refuses the agents' orders (the broker switches it on and
    restarts the terminal if needed). If it can't, the account's agents say what to do. Returns False always: the
    broker reconnects in place, nothing needs rebuilding."""
    fix = getattr(broker, "ensure_algo_trading", None)
    if not fix or not own_terminal(broker, mt5_path) or fix():
        return False
    msg = ("Algo Trading är avstängt i agentterminalen för konto "
           f"{login} och kunde inte slås på automatiskt – öppna den via fjärrskrivbord och tryck på Algo Trading.")
    for a in store.agents(login):
        store.agent_update(a["id"], last_error=msg)
    return False


def own_terminal(broker, mt5_path: str) -> bool:
    """Is the broker attached to this worker's own terminal copy (not the app's or another account's)?"""
    tp = getattr(broker, "terminal_path", None)
    if not tp:
        return True  # mock broker
    try:
        here = tp()
    except Exception:
        return False
    return bool(here) and Path(here).resolve() == Path(mt5_path).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", type=int, required=True)
    ap.add_argument("--mt5-path", required=True)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s %(levelname)s worker[{args.login}]: %(message)s")
    # one agent terminal per account: a second one (started another way) leaves at once
    from .agenthost import worker_lock_path
    from .config import Settings as _S
    held = try_lock(worker_lock_path(_S.from_env().db_path, args.login))
    if held is None:
        log.info("another agent terminal already runs account %s - exiting", args.login)
        return
    s, broker, gate, runner = build(args.login, args.mt5_path)
    if ensure_algo_trading(broker, s, args.login, args.mt5_path, runner.store):
        s, broker, gate, runner = build(args.login, args.mt5_path)  # the terminal was restarted: connect again
    archive = TradeArchive(broker, runner.store)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log.info("agent terminal for %s started (%s)", args.login, args.mt5_path)
    try:
        n = 0
        while not stop.is_set():
            try:
                runner.tp.tick()  # every second: partial take profits must react fast
                if n % 3 == 0:
                    acct = broker.account()
                    if int(acct["login"]) != args.login:  # someone switched the terminal: switch back
                        if not own_terminal(broker, args.mt5_path):
                            # attached to another terminal (e.g. the app's): never fight over it
                            log.error("attached to %s, not this account's terminal %s - stopping",
                                      getattr(broker, "terminal_path", lambda: "?")(), args.mt5_path)
                            return
                        broker.login(args.login, s.mt5_password, s.mt5_server or "")
                    status = gate.status()   # keeps the daily lock up to date for this account
                    runner.tick()
                    runner.notifier.tick(status)
                if n % 60 == 5:
                    archive.sync()  # this account's closed trades -> the journal's statistics across accounts
            except Exception as e:
                log.warning("%s", e)
            n += 1
            stop.wait(1)
    finally:
        runner.release_all()
        broker.shutdown()


if __name__ == "__main__":
    main()
