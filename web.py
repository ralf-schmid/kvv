#!/usr/bin/env python3
"""Weboberflaeche: Fahrten, Verspaetungen und Ausfaelle interaktiv (nur lesend).

  python web.py                                   # Server auf WEB_PORT (8080), Daten live aus der DB
  python web.py --export x.html --from .. --to .. # eigenstaendige HTML-Datei mit eingebetteten Daten

Die Klassifikation kommt aus dem Gold-Layer (gold.py), also aus derselben Logik wie der Bericht.
Aggregation, Filter und Konfidenzintervalle rechnet die Seite im Browser.
"""
import argparse
import calendar
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import common as c
import gold
import report as rep
import ticker

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "web", "dashboard.html")
MAX_DAYS = 800
DB = None  # Pfad zur DB; None = Standard (DATA_DIR/bahn.sqlite)


CLAIM_MIN = 30  # KVV-Mobilitaets- und Puenktlichkeitsgarantie: mindestens 30 Min (Befoerderungsbedingungen Par. 19)


def two_months_later(day):
    y, m = divmod(day.year * 12 + day.month - 1 + 2, 12)
    return dt.date(y, m + 1, min(day.day, calendar.monthrange(y, m + 1)[1]))


def claims(trips):
    """Moegliche Erstattungsfaelle: Verspaetung ab 30 Min oder Ausfall mit mindestens 30 Min Wartezeit.

    wait = Minuten von der Soll-Abfahrt bis zur naechsten tatsaechlich gefahrenen Bahn gleicher Richtung.
    unsure = dazwischen liegt eine unklare Fahrt, die Wartezeit kann also kuerzer gewesen sein.
    Aendert die Einstufung der Fahrten nicht. Die Verspaetung am Ziel kennt die Messung nicht.
    """
    dep = lambda t: t["soll"] + (t["final_delay"] or 0) * 60
    out = []
    for t in trips:
        late = t["state"] == "gefahren" and (t["final_delay"] or 0) >= CLAIM_MIN
        if not (late or t["state"] in rep.CANC):
            continue
        same = [u for u in trips if u["dirc"] == t["dirc"]]
        nxt = min((u for u in same if u["state"] == "gefahren" and dep(u) >= t["soll"]), key=dep, default=None)
        if nxt is None:
            continue
        wait = (dep(nxt) - t["soll"]) // 60
        if not late and wait < CLAIM_MIN:
            continue
        unsure = any((u["state"].startswith("unklar") or u["state"] == "ohne Echtzeit")
                     and t["soll"] <= u["soll"] < dep(nxt) for u in same)
        s = dt.datetime.fromtimestamp(t["soll"], c.TZ)
        out.append(dict(
            day=t["day"], t=s.strftime("%H:%M"), wd=s.weekday(), line=(t["line"] or "").replace(" ", ""),
            dirc=t["dirc"] or "", ziel=t["direction"] or "", zug=t["train_num"] or "", state=t["state"],
            delay=t["final_delay"], avg=t["avg"], wait=wait, unsure=unsure,
            next=dict(t=dt.datetime.fromtimestamp(dep(nxt), c.TZ).strftime("%H:%M"),
                      line=(nxt["line"] or "").replace(" ", ""), ziel=nxt["direction"] or ""),
            frist=two_months_later(s.date()).isoformat()))
    return out


def payload(con, d0, d1, now=None):
    now = int(time.time()) if now is None else now
    # Tage vor Messbeginn nicht zeigen: sie haetten 0 % Abdeckung und verfaelschten Durchschnitte
    first = con.execute("SELECT MIN(ts) FROM polls").fetchone()[0]
    if first is not None:
        d0 = min(max(d0, dt.datetime.fromtimestamp(first, c.TZ).date()), d1)
    if c.MESSBEGINN:  # angebrochener Starttag: Fahrten vor dem ersten Abruf waeren nur "unklar"
        d0 = min(max(d0, dt.date.fromisoformat(c.MESSBEGINN)), d1)
    gold.ensure(con, d0, d1, now=now)
    trips, days = gold.load(con, d0, d1)
    ferien = rep.load_ferien()
    school = {}
    for d in days:
        day = dt.date.fromisoformat(d["day"])
        d["school"] = school[d["day"]] = rep.is_school_day(day, ferien)
        d["wd"] = day.weekday()
    out = []
    for t in trips:
        s = dt.datetime.fromtimestamp(t["soll"], c.TZ)
        out.append(dict(
            day=t["day"], t=s.strftime("%H:%M"), wd=s.weekday(), h=s.hour, win=rep.window_of(t["soll"]),
            line=(t["line"] or "").replace(" ", ""), dirc=t["dirc"] or "", ziel=t["direction"] or "",
            zug=t["train_num"] or "", state=t["state"], delay=t["final_delay"], lead=t["cancel_lead_min"],
            esc=[t["esc"].get(o) for o in rep.OFFSETS], school=school.get(t["day"], False), note=t["note"] or "",
            avg=t["avg"]))
    notices = [dict(subj=s or "", sub=u or "", first=rep.ts_str(f), last=rep.ts_str(l)) for s, u, f, l in con.execute(
        "SELECT subject,subtitle,first_seen,last_seen FROM notices WHERE last_seen>=? AND first_seen<? ORDER BY first_seen",
        (rep.day_start(d0), rep.day_start(d1)))]
    t0, t1 = rep.day_start(d0), rep.day_start(d1)
    lines = sorted({x["line"] for x in out if x["line"]})
    avg_notices = [dict(vf=rep.ts_str(n["vf"]), vt=rep.ts_str(n["vt"]), day0=dt.datetime.fromtimestamp(n["vf"], c.TZ).date().isoformat(),
                        day1=dt.datetime.fromtimestamp(n["vt"], c.TZ).date().isoformat(), subj=n["subject"] or "",
                        cause=n["cause"], first=rep.ts_str(n["first"]), lines=sorted(n["lines"]))
                   for n in ticker.notices_for(con, t0, t1, lines)]
    tp = con.execute("SELECT COUNT(*), SUM(ok) FROM ticker_polls WHERE kind='list' AND ts>=? AND ts<?", (t0, t1)).fetchone()
    return dict(meta=dict(stop_id=c.STOP_ID, von=d0.isoformat(), bis=d1.isoformat(), offsets=rep.OFFSETS,
                          stand=dt.datetime.fromtimestamp(now, c.TZ).strftime("%d.%m.%Y %H:%M"),
                          version=rep.CLASSIFY_VERSION),
                days=days, trips=out, notices=notices, avg_notices=avg_notices, claims=claims([t for t in trips if t["soll"] >= now - 63 * 86400]),
                ticker=dict(n=tp[0] or 0, ok=tp[1] or 0))


def parse_range(q, today):
    d1 = dt.date.fromisoformat(q["to"]) if q.get("to") else today + dt.timedelta(days=1)
    d0 = dt.date.fromisoformat(q["from"]) if q.get("from") else d1 - dt.timedelta(days=28)
    if not (d0 < d1 and (d1 - d0).days <= MAX_DAYS):
        raise ValueError("Zeitraum ungueltig")
    return d0, d1


def embed(page, data):
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return page.replace("<!--DATA-->", f"<script>window.KVV_DATA={js};</script>", 1)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/":
            with open(PAGE, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/data":
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            try:
                d0, d1 = parse_range(q, dt.datetime.now(c.TZ).date())
            except ValueError as e:
                return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            con = c.connect(DB)
            try:
                data = payload(con, d0, d1)
            finally:
                con.close()
            return self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        self._send(404, b"nicht gefunden", "text/plain; charset=utf-8")

    def log_message(self, fmt, *args):
        sys.stderr.write("web: " + (fmt % args) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export")
    ap.add_argument("--from", dest="d0")
    ap.add_argument("--to", dest="d1")
    a = ap.parse_args()
    if a.export:
        d0, d1 = parse_range({"from": a.d0, "to": a.d1}, dt.datetime.now(c.TZ).date())
        with open(PAGE, encoding="utf-8") as f:
            page = embed(f.read(), payload(c.connect(), d0, d1))
        with open(a.export, "w", encoding="utf-8") as f:
            f.write(page)
        print("geschrieben:", a.export)
        return 0
    host, port = os.environ.get("WEB_HOST", "0.0.0.0"), int(os.environ.get("WEB_PORT", "8080"))
    print(f"Weboberflaeche auf http://{host}:{port}/", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
