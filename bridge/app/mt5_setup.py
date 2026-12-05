"""Turn on Algo Trading in an agent terminal (MT5 refuses orders from Python while it is off).

MT5 has no API call for the "Algo Trading" button. It is stored in the terminal's config/common.ini
([Experts] Enabled=1, plus AllowLiveTrading=1), read when the terminal starts. For an agent terminal (a portable copy
that only the bridge uses) the worker can therefore: close that terminal, set the keys, and start it again.
The app's own terminal is never touched.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path

log = logging.getLogger("bridge.mt5setup")

# Enabled = the Algo Trading button; Account/Profile = "disable algorithmic trading when the account / profile
# changes" (on by default - it switched Algo Trading off every time the app changed account)
KEYS = {"Enabled": "1", "AllowLiveTrading": "1", "Account": "0", "Profile": "0"}


def _read(ini: Path) -> str:
    raw = ini.read_bytes()
    for enc in ("utf-16", "utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


# Bars MT5 hands out per symbol/timeframe ("Max bars in chart"). The default 100 000 is under a year of M5 for a
# 24/7 symbol (BTC), and copy_rates_range refuses longer periods outright, so backtests from 2025 failed.
MAX_BARS = 1_000_000


def _set_keys(text: str, section: str, keys: dict, keep_higher: bool = False) -> tuple:
    """Return (new text, changed) with `keys` set in [section] (added when missing)."""
    lines = text.replace("\r\n", "\n").split("\n") if text else []
    out, inside, seen, changed, found = [], False, set(), False, False

    def missing():
        nonlocal changed
        for k, v in keys.items():
            if k not in seen:
                out.append(f"{k}={v}")
                changed = True
    for line in lines:
        m = re.match(r"\s*\[(.+)\]\s*$", line)
        if m:
            if inside:
                missing()
            inside = m.group(1).strip().lower() == section.lower()
            found = found or inside
        elif inside and "=" in line:
            k, cur = (x.strip() for x in line.split("=", 1))
            if k in keys:
                seen.add(k)
                higher = keep_higher and cur.isdigit() and int(cur) >= int(keys[k])
                if cur != keys[k] and not higher:
                    line, changed = f"{k}={keys[k]}", True
        out.append(line)
    if inside:
        missing()
    if not found:
        while out and not out[-1].strip():
            out.pop()
        out += [f"[{section}]", *(f"{k}={v}" for k, v in keys.items())]
        changed = True
    return "\r\n".join(out).strip("\r\n") + "\r\n", changed


def set_algo_trading(terminal_dir: Path) -> bool:
    """Write the KEYS into [Experts] (and MaxBars into [Charts]) of the terminal's common.ini. True if it changed.

    MT5 reads the file when it starts, so the terminal has to be (re)started afterwards."""
    ini = terminal_dir / "config" / "common.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    text = _read(ini) if ini.exists() else ""
    text, a = _set_keys(text, "Experts", KEYS)
    text, b = _set_keys(text, "Charts", {"MaxBars": str(MAX_BARS)}, keep_higher=True)
    if a or b:
        ini.write_text(text, encoding="utf-16")
    return a or b


def close_terminal(exe: Path) -> None:
    """Close the MT5 terminal running from exactly this file (other terminals - the app's - are left alone)."""
    if os.name != "nt":
        return
    path = str(exe.resolve()).replace("'", "''")
    cmd = (f"Get-CimInstance Win32_Process -Filter \"Name='terminal64.exe'\" | "
           f"Where-Object {{ $_.ExecutablePath -eq '{path}' }} | ForEach-Object {{ Stop-Process $_.ProcessId -Force }}")
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def start_terminal(exe: Path, login: int, password: str, server: str, portable: bool = False,
                   workdir: Path = Path(".")) -> None:
    """Start the terminal logged in to `login` (no Login dialog) with Algo Trading on, via a startup config file
    (/config:). The file holds the password, so it lives in the bridge's data folder and is deleted once the
    terminal has read it."""
    import threading
    workdir.mkdir(parents=True, exist_ok=True)
    ini = workdir / f"mt5-start-{login}.ini"
    lines = ["[Common]", f"Login={login}", f"Password={password}", f"Server={server}",
             "[Experts]", *(f"{k}={v}" for k, v in KEYS.items())]
    ini.write_text("\r\n".join(lines) + "\r\n", encoding="utf-16")
    args = [str(exe), f"/config:{ini}"] + (["/portable"] if portable else [])
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, cwd=str(exe.parent), creationflags=flags, close_fds=True)

    def _remove():
        try:
            ini.unlink()
        except OSError:
            pass
    threading.Timer(30, _remove).start()
