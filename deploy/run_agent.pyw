"""Agent-terminal supervisor: pythonw run_agent.pyw <login> <path to terminal64.exe>.

Started at logon by the "Trader Agent <login>" task (see setup_agent_terminal.ps1). Runs app.worker,
which trades that account's agents on its own MT5 terminal, and starts it again if it ever exits.
"""
import os
import sys
import time
import traceback

BRIDGE = r"C:\trader\bridge"
login, mt5_path = sys.argv[1], sys.argv[2]
os.chdir(BRIDGE)
sys.path.insert(0, BRIDGE)
log = open(rf"C:\trader\logs\agent-{login}.log", "a", buffering=1, encoding="utf-8")
sys.stdout = sys.stderr = log

from app import worker  # noqa: E402

while True:
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), f"starting agent terminal {login}", flush=True)
    try:
        sys.argv = ["worker", "--login", login, "--mt5-path", mt5_path]
        worker.main()
    except BaseException:  # keep the supervisor alive whatever happens (SystemExit included)
        traceback.print_exc()
    time.sleep(10)
