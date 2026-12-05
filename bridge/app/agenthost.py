"""Keeps every agent running whatever account the app is looking at.

One MT5 terminal can only be logged in to one account. The app's terminal follows the account chosen in the
sidebar (that's where manual trades go), so agents get terminals of their own: for every account with an
enabled agent the bridge keeps an agent terminal running - a portable copy of MT5 in C:\\trader\\mt5-agents\\<login>
plus an app.worker process that trades that account's agents (through TradeGate, like everything else). Started,
watched and restarted from here; stopped when the account has no enabled agent left. A worker started another
way (the old "Trader Agent <login>" task) holds the same per-account lock, so there is never more than one.
Only on the Windows server (mt5 mode); with the mock broker the app's own runner trades.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from .oslock import try_lock

log = logging.getLogger("bridge.agenthost")

RESTART_AFTER = 30.0


def worker_lock_path(db_path: str, login: int) -> Path:
    return Path(db_path).resolve().parent / f"worker-{login}.lock"


class AgentHost:
    def __init__(self, settings, store):
        self.s, self.store = settings, store
        self.procs: Dict[int, subprocess.Popen] = {}
        self.state: Dict[int, Dict] = {}   # login -> {status, message, since}
        self._last_start: Dict[int, float] = {}
        self._copying: set = set()
        self.enabled = settings.mode == "mt5" and os.name == "nt" and bool(settings.mt5_path)
        root = Path(os.getenv("AGENT_TERMINALS_DIR") or r"C:\trader\mt5-agents")
        self.root = root
        logs = Path(os.getenv("TRADER_LOGS_DIR") or r"C:\trader\logs")
        self.logs = logs if logs.exists() else Path(settings.db_path).resolve().parent

    def _set(self, login: int, status: str, message: str = "") -> None:
        cur = self.state.get(login)
        if not cur or cur["status"] != status or cur["message"] != message:
            self.state[login] = {"status": status, "message": message, "since": int(time.time())}

    def terminal(self, login: int) -> Path:
        return self.root / str(login) / "terminal64.exe"

    def _ensure_terminal(self, login: int) -> bool:
        exe = self.terminal(login)
        if exe.exists():
            return True
        if login in self._copying:
            return False
        src = Path(self.s.mt5_path).parent
        self._copying.add(login)
        self._set(login, "starting", "Kopierar MT5-terminalen åt kontot (första gången)…")

        def copy():
            try:
                shutil.copytree(src, exe.parent, dirs_exist_ok=True, ignore=shutil.ignore_patterns("logs", "*.log"))
                # Algo Trading on in the new terminal, or MT5 refuses orders from Python (the worker checks it
                # again at every start and fixes it if the terminal switched it off)
                from .mt5_setup import set_algo_trading
                set_algo_trading(exe.parent)
                log.info("agent terminal for %s copied to %s", login, exe.parent)
            except Exception as e:
                log.warning("copying MT5 for %s failed: %s", login, e)
                self._set(login, "error", f"Kunde inte kopiera MT5-terminalen: {e}")
            finally:
                self._copying.discard(login)
        threading.Thread(target=copy, daemon=True, name=f"copy-mt5-{login}").start()
        return False

    def _start(self, login: int) -> None:
        if time.time() - self._last_start.get(login, 0) < RESTART_AFTER:
            return
        lock = try_lock(worker_lock_path(self.s.db_path, login))
        if lock is None:  # a worker started some other way already runs this account
            self._set(login, "running", "Agentterminal igång")
            return
        lock.release()
        if not self._ensure_terminal(login):
            return
        self._last_start[login] = time.time()
        py = Path(sys.executable)
        if py.name.lower() == "pythonw.exe" and (py.parent / "python.exe").exists():
            py = py.parent / "python.exe"
        out = open(self.logs / f"agent-{login}.log", "a", encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.procs[login] = subprocess.Popen(
            [str(py), "-m", "app.worker", "--login", str(login), "--mt5-path", str(self.terminal(login))],
            cwd=str(Path(__file__).resolve().parent.parent), stdout=out, stderr=subprocess.STDOUT, creationflags=flags)
        log.info("agent terminal for %s started (pid %s)", login, self.procs[login].pid)
        self._set(login, "starting", "Startar agentterminalen…")

    def _stop(self, login: int) -> None:
        p = self.procs.pop(login, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except Exception:
                p.kill()
            log.info("agent terminal for %s stopped (no enabled agent)", login)
        self.state.pop(login, None)

    def tick(self) -> None:
        if not self.enabled:
            return
        wanted = {int(a["login"]) for a in self.store.agents() if a["enabled"]}
        for login in list(self.procs):
            if login not in wanted:
                self._stop(login)
        for login in wanted:
            p = self.procs.get(login)
            if p and p.poll() is None:
                self._set(login, "running", "Agentterminal igång")
                continue
            if p is not None:
                self.procs.pop(login, None)
                self._set(login, "error", f"Agentterminalen avslutades (kod {p.returncode}) – startas om. Logg: agent-{login}.log")
            self._start(login)

    def stop_all(self) -> None:
        for login in list(self.procs):
            self._stop(login)

    def status(self, login: int) -> Optional[Dict]:
        return self.state.get(login) if self.enabled else None
