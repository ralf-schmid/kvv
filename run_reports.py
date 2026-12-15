#!/usr/bin/env python3
"""Plant den Wochenbericht: Standard Montag 05:00 (Europe/Berlin) fuer die Vorwoche Mo-So.

Holt beim Start einen verpassten Bericht der Vorwoche nach (z. B. NAS war Montag frueh aus).
"""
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


def last_week(now):
    """[Montag, Montag) der zuletzt abgeschlossenen Woche."""
    monday = now.date() - dt.timedelta(days=now.weekday())
    return monday - dt.timedelta(days=7), monday


def missed(now, outdir):
    """Letzter planmaessiger Termin vor now, falls dessen Bericht fehlt, sonst None."""
    prev = next_run(now) - dt.timedelta(days=7)
    d0, d1 = last_week(prev)
    if os.path.exists(os.path.join(outdir, f"bericht_{d0.isoformat()}_{d1.isoformat()}.html")):
        return None
    return prev


def has_polls(d0, d1):
    t = lambda d: int(dt.datetime(d.year, d.month, d.day, tzinfo=c.TZ).timestamp())
    con = c.connect()
    try:
        return con.execute("SELECT 1 FROM polls WHERE ts>=? AND ts<? LIMIT 1", (t(d0), t(d1))).fetchone() is not None
    finally:
        con.close()


def run(now):
    d0, d1 = last_week(now)
    cmd = [sys.executable, "report.py", "--from", d0.isoformat(), "--to", d1.isoformat(), "--verify"] + (["--mail"] if MAIL else [])
    print("starte", cmd, flush=True)
    subprocess.run(cmd, check=False)


def main():
    outdir = os.path.join(c.DATA_DIR, "reports")
    prev = missed(dt.datetime.now(c.TZ), outdir)
    if prev and has_polls(*last_week(prev)):
        print("verpassten Bericht nachholen fuer Termin", prev, flush=True)
        run(prev)
    while True:
        nxt = next_run(dt.datetime.now(c.TZ))
        print("naechster Bericht:", nxt, flush=True)
        while dt.datetime.now(c.TZ) < nxt:
            time.sleep(30)
        run(dt.datetime.now(c.TZ))


if __name__ == "__main__":
    main()
