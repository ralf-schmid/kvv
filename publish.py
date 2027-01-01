#!/usr/bin/env python3
"""Oeffentliche Fassung: Dashboard und Daten per FTPS hochladen (ralf-schmid.de/kvv).

Alle PUBLISH_SEC (Standard 5 Min) entstehen zwei Dateien:
  index.html  das Dashboard, laedt data.json nach (window.KVV_SRC)
  data.json   derselbe Datensatz wie /api/data, ab Messbeginn bis jetzt

Nur abgefahrene Fahrten: report.build wertet Soll-Zeiten bis 5 Min vor jetzt.
Jede Datei geht erst als *.tmp hoch und wird dann umbenannt, damit der Webserver
nie eine halbe Datei ausliefert. Ohne FTP_USER/FTP_PASS bleibt der Dienst untaetig.

  python publish.py            # Dauerbetrieb (Container bahn-publish)
  python publish.py --once     # einmal hochladen
  python publish.py --out DIR  # nur lokal schreiben, nichts hochladen
"""
import argparse
import datetime as dt
import ftplib
import io
import json
import os
import ssl
import sys
import time

import common as c
import web

HOST = os.environ.get("FTP_HOST", "ftpserver.capps.dtcloud.de")
PORT = int(os.environ.get("FTP_PORT", "2221"))
USER = os.environ.get("FTP_USER", "")
PASS = os.environ.get("FTP_PASS", "")
EVERY = int(os.environ.get("PUBLISH_SEC", "300"))
RETRY = 900  # nach Fehlschlag spaetestens nach 15 Min erneut versuchen
STALE_SEC = 1800  # so lange ohne erfolgreichen Abruf: Collector gilt als ausgefallen
SRC = "data.json"
FEEDBACK_URL = os.environ.get("FEEDBACK_URL", "")  # Formular-Dienst (feedback.py); leer = kein Formular


def build(con, now=None):
    """(index_html, data_json) als Bytes."""
    now = int(time.time()) if now is None else now
    today = dt.datetime.fromtimestamp(now, c.TZ).date()
    # payload kappt d0 selbst auf den Messbeginn
    data = web.payload(con, today - dt.timedelta(days=web.MAX_DAYS - 1), today + dt.timedelta(days=1), now=now)
    with open(web.PAGE, encoding="utf-8") as f:
        page = f.read()
    marker = "<!--DATA-->"
    if page.count(marker) != 1:
        raise RuntimeError("dashboard.html: Platzhalter <!--DATA--> fehlt oder ist doppelt")
    inject = f'window.KVV_SRC="{SRC}";'
    if FEEDBACK_URL:
        inject += f"window.KVV_FEEDBACK={json.dumps(FEEDBACK_URL)};"
    page = page.replace(marker, f"<script>{inject}</script>", 1)
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return page.encode("utf-8"), js.encode("utf-8")


def put(ftp, name, body):
    """Atomar ersetzen: als name.tmp hochladen, dann umbenennen."""
    tmp = name + ".tmp"
    ftp.storbinary(f"STOR {tmp}", io.BytesIO(body))
    try:
        ftp.rename(tmp, name)
    except ftplib.error_perm:
        # manche Server benennen nicht ueber eine vorhandene Datei um
        try:
            ftp.delete(name)
        except ftplib.error_perm:
            pass
        ftp.rename(tmp, name)


def upload(files, connect=None):
    """files: [(name, bytes)]. Reihenfolge zaehlt: Daten vor der Seite, die sie laedt."""
    if connect is None:
        def connect():
            ftp = ftplib.FTP_TLS(timeout=60, context=ssl.create_default_context())  # ohne context prueft Python das Zertifikat nicht
            ftp.connect(HOST, PORT)
            ftp.login(USER, PASS)  # FTP_TLS.login handelt AUTH TLS vorher aus
            ftp.prot_p()           # Datenkanal ebenfalls verschluesselt
            return ftp
    ftp = connect()
    try:
        for name, body in files:
            put(ftp, name, body)
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


def check_fresh(con, now=None):
    """Nicht veroeffentlichen, wenn der Collector steht. Die Seite altert dann sichtbar,
    und der Frische-Alarm (Last-Modified von data.json) deckt die ganze Kette ab."""
    now = int(time.time()) if now is None else now
    last = con.execute("SELECT MAX(ts) FROM polls WHERE ok=1").fetchone()[0]
    if last is None or now - last > STALE_SEC:
        seit = "nie" if last is None else dt.datetime.fromtimestamp(last, c.TZ).strftime("%d.%m.%Y %H:%M")
        raise RuntimeError(f"letzter erfolgreicher Abruf: {seit}, nicht veroeffentlicht")


def once(out=None):
    con = c.connect(web.DB)
    try:
        if not out:
            check_fresh(con)
        page, data = build(con)
    finally:
        con.close()
    files = [(SRC, data), ("index.html", page)]
    if out:
        os.makedirs(out, exist_ok=True)
        for name, body in files:
            with open(os.path.join(out, name), "wb") as f:
                f.write(body)
        print(f"geschrieben nach {out}: data.json {len(data) // 1024} KB, index.html {len(page) // 1024} KB")
        return
    upload(files)
    print(f"hochgeladen: data.json {len(data) // 1024} KB, index.html {len(page) // 1024} KB", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.out:
        once(a.out)
        return 0
    if not (USER and PASS):
        print("FTP_USER/FTP_PASS nicht gesetzt: Veroeffentlichung aus", flush=True)
        if a.once:
            return 1
        while True:  # untaetig bleiben statt Neustart-Schleife
            time.sleep(86400)
    if a.once:
        once()
        return 0
    while True:
        try:
            once()
            wait = EVERY
        except Exception as e:  # Netz, FTP, DB: naechster Versuch statt Absturz
            print(f"Veroeffentlichung fehlgeschlagen: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            wait = min(RETRY, EVERY)
        time.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
