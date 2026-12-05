"""Bridge supervisor, started at logon by the "Trader Bridge" task with pythonw.exe.

pythonw has no console window, so Windows console events (Ctrl+C / close, which killed the
old PowerShell-based launcher) can't reach it. If uvicorn ever exits it is started again.
"""
import os
import sys
import time
import traceback

BRIDGE = r"C:\trader\bridge"
os.chdir(BRIDGE)
sys.path.insert(0, BRIDGE)
log = open(r"C:\trader\logs\bridge.log", "a", buffering=1, encoding="utf-8")
sys.stdout = sys.stderr = log

import uvicorn  # noqa: E402

while True:
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), "starting bridge (pythonw)", flush=True)
    try:
        uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
    except BaseException:  # keep the supervisor alive whatever happens
        traceback.print_exc()
    time.sleep(5)
