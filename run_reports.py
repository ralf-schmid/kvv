#!/usr/bin/env python3
"""Plant den Wochenbericht: Standard Montag 05:00 (Europe/Berlin) fuer die Vorwoche Mo-So."""
import datetime as dt
import os
import subprocess
import sys
import time

import common as c

DOW = int(os.environ.get("REPORT_DOW", "0"))      # 0 = Montag
HOUR = int(os.environ.get("REPORT_HOUR", "5"))
MAIL = os.environ.get("REPORT_MAIL", "0") == "1"  # Standard: nur erzeugen, nicht versenden


def next_run(now):
    t = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    t += dt.timedelta(days=(DOW - now.weekday()) % 7)
    if t <= now:
        t += dt.timedelta(days=7)
    return t


while True:
    now = dt.datetime.now(c.TZ)
    nxt = next_run(now)
    print("naechster Bericht:", nxt, flush=True)
    while dt.datetime.now(c.TZ) < nxt:
        time.sleep(30)
    today = dt.datetime.now(c.TZ).date()
    monday = today - dt.timedelta(days=today.weekday())
    d0, d1 = monday - dt.timedelta(days=7), monday
    cmd = [sys.executable, "report.py", "--from", d0.isoformat(), "--to", d1.isoformat()] + (["--mail"] if MAIL else [])
    print("starte", cmd, flush=True)
    subprocess.run(cmd, check=False)
