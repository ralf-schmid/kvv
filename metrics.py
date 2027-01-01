#!/usr/bin/env python3
"""Kennzahlen fuer Grafana: schreibt Tageswerte nach InfluxDB (Container bahn-metrics auf der NAS).

Drei Quellen, ein Bucket (INFLUX_BUCKET, Standard "kvv"):
  1. Inhalt   aus der kvv-DB, gerechnet mit gold + report.agg_row/avg_row (dieselben Zahlen wie Bericht/Dashboard)
  2. Nutzung  aus dem anonymen nginx-Log der oeffentlichen Seite (per FTPS abgeholt, danach geloescht)
  3. Feedback aus den Tageszaehlern von feedback.py (GET /api/stats mit Token)

Measurements (Zeitstempel = Tagesbeginn bzw. Stunde, Europe/Berlin):
  kvv_tag       tag richtung=alle|H|R     Zaehler + Quoten je Tag (gewertet, ausfall, spaet, ab6, problem, ...)
  kvv_stunde    tag richtung              gewertet/problem je Abfahrtsstunde (fuer Wochentag x Stunde)
  kvv_ursache   tag ursache               gemessene Ausfaelle nach Ursache laut AVG-Meldung
  kvv_betrieb                             Abrufe, erfolgreiche Abrufe, Abdeckung, AVG-Abrufe
  kvv_web                                 Aufrufe, Besucher (geschaetzt), Datenabrufe, Bots, Geraete
  kvv_web_stunde                          Aufrufe je Stunde
  kvv_web_ref   tag quelle                Aufrufe je Herkunft (Hostname des Referrers)
  kvv_feedback                            gesendet (je Art), abgelehnt, Lockfeld

Datenschutz: Das nginx-Log enthaelt nur gekuerzte IPs (IPv4 /24, IPv6 /48), User-Agent und Referrer-Host.
Besucher werden ueber einen Hash mit taeglich neuem Zufallswert gezaehlt; der Zufallswert wird nach zwei
Tagen geloescht, danach lassen sich die Hashes niemandem mehr zuordnen. Die Logdateien werden auf dem
Server nach der Auswertung geloescht (hoechstens 2 Tage alt).

  python metrics.py              # Dauerbetrieb, alle METRICS_SEC
  python metrics.py --once       # einmal
  python metrics.py --dry-run    # Line Protocol ausgeben statt schreiben (alles neu rechnen)
"""
import argparse
import datetime as dt
import ftplib
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

import common as c
import gold
import report as rep
import ticker

ENV = os.environ.get
INFLUX_URL = ENV("INFLUX_URL", "").rstrip("/")         # z. B. http://influxdb:8086
INFLUX_ORG = ENV("INFLUX_ORG", "home")
INFLUX_BUCKET = ENV("INFLUX_BUCKET", "kvv")
INFLUX_TOKEN = ENV("INFLUX_TOKEN", "")
EVERY = int(ENV("METRICS_SEC", "900"))
RECENT_DAYS = 3                                          # je Lauf neu gerechnet; beim Start alles ab Messbeginn
LOG_FTP_HOST = ENV("LOG_FTP_HOST", "ftpserver.capps.dtcloud.de")
LOG_FTP_PORT = int(ENV("LOG_FTP_PORT", "2221"))
LOG_FTP_USER = ENV("LOG_FTP_USER", "")                   # eigener FTP-User, Startverzeichnis = Log-Volume
LOG_FTP_PASS = ENV("LOG_FTP_PASS", "")
LOG_KEEP_DAYS = 1                                        # Server: Dateien aelter als gestern (UTC) loeschen
FEEDBACK_STATS_URL = ENV("FEEDBACK_STATS_URL", "")       # z. B. https://kontakt.ralf-schmid.de/api/stats
FEEDBACK_STATS_TOKEN = ENV("FEEDBACK_STATS_TOKEN", "")
USAGE_DB = ENV("USAGE_DB", os.path.join(c.DATA_DIR, "nutzung.sqlite"))
LOG_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.log$")

USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits (
  file TEXT, line INTEGER, ts INTEGER, day TEXT, kind TEXT, bot INTEGER, device TEXT, ref TEXT, visitor TEXT,
  PRIMARY KEY (file, line));
CREATE INDEX IF NOT EXISTS ix_hits_day ON hits(day);
CREATE TABLE IF NOT EXISTS salts (day TEXT PRIMARY KEY, salt TEXT);
"""


# ---------------------------------------------------------------- Line Protocol
def _esc_tag(v):
    return str(v).replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


def _field(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return f"{v}i"
    if isinstance(v, float):
        return repr(v)
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def line(measurement, tags, fields, ts):
    """Eine Zeile Line Protocol; None-Felder fallen weg (Influx kennt kein null)."""
    fs = ",".join(f"{_esc_tag(k)}={_field(v)}" for k, v in fields.items() if v is not None)
    if not fs:
        return None
    ts_ = "".join(f",{_esc_tag(k)}={_esc_tag(v)}" for k, v in sorted(tags.items()) if v not in (None, ""))
    return f"{_esc_tag(measurement)}{ts_} {fs} {int(ts)}"


def write(lines, dry=False):
    lines = [x for x in lines if x]
    if dry:
        sys.stdout.write("\n".join(lines) + ("\n" if lines else ""))
        return len(lines)
    if not (INFLUX_URL and INFLUX_TOKEN):
        raise RuntimeError("INFLUX_URL/INFLUX_TOKEN fehlen")
    q = urllib.parse.urlencode({"org": INFLUX_ORG, "bucket": INFLUX_BUCKET, "precision": "s"})
    for i in range(0, len(lines), 5000):
        body = "\n".join(lines[i:i + 5000]).encode("utf-8")
        req = urllib.request.Request(f"{INFLUX_URL}/api/v2/write?{q}", data=body, method="POST", headers={
            "Authorization": f"Token {INFLUX_TOKEN}", "Content-Type": "text/plain; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status not in (200, 204):
                raise RuntimeError(f"InfluxDB: HTTP {r.status}")
    return len(lines)


def day_ts(day):
    return rep.day_start(dt.date.fromisoformat(day) if isinstance(day, str) else day)


# ---------------------------------------------------------------- 1. Inhalt
def _round(v, nd=3):
    return None if v is None else round(float(v), nd)


def tag_fields(rows):
    """Felder je Tag aus report.agg_row; Zaehler fuer Summen ueber Zeitraeume, Quoten fuer den Einzeltag."""
    a = rep.agg_row(rows)
    d = [x["final_delay"] for x in rows if x["state"] == "gefahren" and x["final_delay"] is not None]
    ci = lambda k: a[k] or (None, None)
    return dict(
        soll=a["n"], gewertet=a["gewertet"], unklar=a["unklar"], gefahren=a["gefahren"],
        ausfall=a["ausfall"], ausfall_gemeldet=a["ausfall_gemeldet"], spaet=a["spaet"], ab6=a["ab6"],
        problem=a["ausfall"] + a["spaet"], verspaetung_summe=_round(sum(d)), verspaetung_n=len(d),
        ausfall_pct=_round(a["ausfall_pct"]), spaet_pct=_round(a["spaet_pct"]), ab6_pct=_round(a["ab6_pct"]),
        problem_pct=_round(a["problem_pct"]),
        problem_ci_lo=_round(ci("problem_ci")[0]), problem_ci_hi=_round(ci("problem_ci")[1]),
        ausfall_ci_lo=_round(ci("ausfall_ci")[0]), ausfall_ci_hi=_round(ci("ausfall_ci")[1]),
        verspaetung_avg=_round(a["avg"]), verspaetung_p90=_round(a["p90"]), verspaetung_max=_round(a["max"]))


def content_lines(con, d0, d1, now=None):
    now = int(time.time()) if now is None else now
    first = con.execute("SELECT MIN(ts) FROM polls").fetchone()[0]
    if first is None:
        return []
    d0 = max(d0, dt.datetime.fromtimestamp(first, c.TZ).date())
    if c.MESSBEGINN:
        d0 = max(d0, dt.date.fromisoformat(c.MESSBEGINN))
    if d0 >= d1:
        return []
    gold.ensure(con, d0, d1, now=now)
    trips, days = gold.load(con, d0, d1)
    ferien = rep.load_ferien()
    by_day = defaultdict(list)
    for t in trips:
        by_day[t["day"]].append(t)
    out = []
    for dd in days:
        day = dd["day"]
        ts = day_ts(day)
        rows = by_day.get(day, [])
        school = rep.is_school_day(dt.date.fromisoformat(day), ferien)
        for richtung, sel in (("alle", rows), ("H", [x for x in rows if x["dirc"] == "H"]),
                              ("R", [x for x in rows if x["dirc"] == "R"])):
            f = tag_fields(sel)
            f.update(abdeckung=_round(dd["coverage"]), final=bool(dd["final"]), schultag=bool(school))
            out.append(line("kvv_tag", {"richtung": richtung}, f, ts))
            hours = defaultdict(list)
            for x in sel:
                hours[dt.datetime.fromtimestamp(x["soll"], c.TZ).hour].append(x)
            for h, hr in sorted(hours.items()):
                a = rep.agg_row(hr)
                out.append(line("kvv_stunde", {"richtung": richtung},
                                dict(gewertet=a["gewertet"], problem=a["ausfall"] + a["spaet"], ausfall=a["ausfall"],
                                     wochentag=dt.date.fromisoformat(day).weekday(), stunde=h, schultag=bool(school)),
                                ts + h * 3600))
        av = rep.avg_row(rows)
        # jede Ursache schreiben, auch 0: sonst bleibt nach spaeter Zuordnung der alte Punkt in InfluxDB stehen und zaehlt doppelt
        causes = {**dict.fromkeys([k for k, _ in ticker.CAUSES] + [ticker.UNKNOWN_CAUSE], 0), **av["ursachen"],
                  "ohne Meldung": av["ohne"], "Meldungslage unbekannt": av["unbekannt"], "DB-Züge (RB/RE 45)": av["db"]}
        for cause, n in causes.items():
            out.append(line("kvv_ursache", {"ursache": cause or "ohne Angabe"}, {"ausfall": n}, ts))
        t1 = ts + 86400
        p = con.execute("SELECT COUNT(*), COALESCE(SUM(ok),0) FROM polls WHERE ts>=? AND ts<?", (ts, t1)).fetchone()
        tp = con.execute("SELECT COUNT(*), COALESCE(SUM(ok),0) FROM ticker_polls WHERE kind='list' AND ts>=? AND ts<?",
                         (ts, t1)).fetchone()
        out.append(line("kvv_betrieb", {}, dict(abrufe=p[0], abrufe_ok=p[1], abdeckung=_round(dd["coverage"]),
                                                avg_abrufe=tp[0], avg_abrufe_ok=tp[1],
                                                mit_meldung=av["mit_meldung"], gefahren_trotz=av["gefahren_trotz"]), ts))
    return [x for x in out if x]


# ---------------------------------------------------------------- 2. Nutzung
BOT_RE = re.compile(r"bot|crawl|spider|slurp|curl|wget|python|httpclient|go-http|java/|headless|preview|"
                    r"facebookexternalhit|whatsapp|telegram|monitor|uptime|blackbox|prometheus|scan|okhttp|^-?$", re.I)
TABLET_RE = re.compile(r"ipad|tablet|android(?!.*mobile)", re.I)
MOBILE_RE = re.compile(r"mobi|iphone|ipod|android", re.I)
SELF_HOSTS = {"www.ralf-schmid.de", "ralf-schmid.de"}


def device_of(ua):
    if TABLET_RE.search(ua):
        return "tablet"
    if MOBILE_RE.search(ua):
        return "mobil"
    return "desktop"


def kind_of(uri, status):
    if status != 200:
        return "fehler"
    if uri in ("/kvv/", "/kvv/index.html"):
        return "seite"
    if uri == "/kvv/data.json":
        return "daten"
    return "sonst"


def usage_connect(path=USAGE_DB):
    con = sqlite3.connect(path)
    con.executescript(USAGE_SCHEMA)
    return con


def salt_for(ucon, day, today):
    """Zufallswert je Tag; nach zwei Tagen geloescht (Hashes danach nicht mehr zuordenbar)."""
    row = ucon.execute("SELECT salt FROM salts WHERE day=?", (day,)).fetchone()
    if row:
        return row[0]
    if day < (today - dt.timedelta(days=1)).isoformat():
        return None  # zu alt: Besucher nicht mehr zaehlen, statt neu zu wuerfeln
    s = secrets.token_hex(16)
    ucon.execute("INSERT INTO salts(day, salt) VALUES (?,?)", (day, s))
    return s


def ingest_log(ucon, name, text, now=None):
    """Neue Zeilen einer Logdatei uebernehmen (idempotent je Datei+Zeile). Gibt Anzahl neuer Zeilen zurueck."""
    now = int(time.time()) if now is None else now
    today = dt.datetime.fromtimestamp(now, c.TZ).date()
    done = ucon.execute("SELECT COALESCE(MAX(line), -1) FROM hits WHERE file=?", (name,)).fetchone()[0]
    new = 0
    for i, raw in enumerate(text.splitlines()):
        if i <= done or not raw.strip():
            continue
        try:
            r = json.loads(raw)
            ts = int(dt.datetime.fromisoformat(r["t"]).timestamp())
            status = int(r["s"])
        except (ValueError, KeyError, TypeError):
            print(f"metrics: Logzeile {name}:{i + 1} unlesbar, uebersprungen", file=sys.stderr, flush=True)
            ucon.execute("INSERT OR IGNORE INTO hits(file,line,kind) VALUES (?,?,?)", (name, i, "unlesbar"))
            continue
        ua = r.get("ua") or ""
        day = dt.datetime.fromtimestamp(ts, c.TZ).date().isoformat()
        bot = bool(BOT_RE.search(ua))
        ref = (r.get("ref") or "").lower()
        ref = "" if ref in SELF_HOSTS else ref
        salt = salt_for(ucon, day, today)
        visitor = hashlib.sha256(f"{salt}|{r.get('ip', '')}|{ua}".encode()).hexdigest()[:16] if salt and not bot else None
        ucon.execute("INSERT OR IGNORE INTO hits(file,line,ts,day,kind,bot,device,ref,visitor) VALUES (?,?,?,?,?,?,?,?,?)",
                     (name, i, ts, day, kind_of(r.get("u", ""), status), int(bot), device_of(ua), ref, visitor))
        new += 1
    ucon.execute("DELETE FROM salts WHERE day < ?", ((today - dt.timedelta(days=1)).isoformat(),))
    ucon.commit()
    return new


def fetch_logs(ucon, connect=None, now=None):
    """Logdateien per FTPS holen, uebernehmen, alte auf dem Server loeschen."""
    now = int(time.time()) if now is None else now
    if connect is None:
        if not (LOG_FTP_USER and LOG_FTP_PASS):
            return 0

        def connect():
            ftp = ftplib.FTP_TLS(timeout=60, context=ssl.create_default_context())  # ohne context prueft Python das Zertifikat nicht
            ftp.connect(LOG_FTP_HOST, LOG_FTP_PORT)
            ftp.login(LOG_FTP_USER, LOG_FTP_PASS)
            ftp.prot_p()
            return ftp
    ftp = connect()
    new = 0
    try:
        keep_from = (dt.datetime.fromtimestamp(now, dt.timezone.utc).date() - dt.timedelta(days=LOG_KEEP_DAYS)).isoformat()
        for name in sorted(n.rsplit("/", 1)[-1] for n in ftp.nlst()):
            if not LOG_NAME.match(name):
                continue
            buf = io.BytesIO()
            ftp.retrbinary(f"RETR {name}", buf.write)
            new += ingest_log(ucon, name, buf.getvalue().decode("utf-8", "replace"), now=now)
            if name[:10] < keep_from:  # UTC-Tag abgeschlossen und vollstaendig uebernommen
                ftp.delete(name)
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()
    return new


def usage_lines(ucon, d0=None):
    q = "SELECT day, kind, bot, device, ref, visitor, ts FROM hits WHERE day IS NOT NULL"
    args = ()
    if d0:
        q += " AND day >= ?"
        args = (d0.isoformat(),)
    days = defaultdict(lambda: dict(seite=0, daten=0, bots=0, fehler=0, visitors=set(), dev=Counter(),
                                    ref=Counter(), hours=Counter()))
    for day, kind, bot, device, ref, visitor, ts in ucon.execute(q, args):
        d = days[day]
        if bot:
            d["bots"] += 1
            continue
        if kind == "fehler":
            d["fehler"] += 1
        elif kind == "daten":
            d["daten"] += 1
        elif kind == "seite":
            d["seite"] += 1
            d["dev"][device] += 1
            d["ref"][ref or "direkt"] += 1
            d["hours"][dt.datetime.fromtimestamp(ts, c.TZ).hour] += 1
            if visitor:
                d["visitors"].add(visitor)
    out = []
    for day, d in sorted(days.items()):
        ts = day_ts(day)
        out.append(line("kvv_web", {}, dict(aufrufe=d["seite"], besucher=len(d["visitors"]), datenabrufe=d["daten"],
                                            bots=d["bots"], fehler=d["fehler"], mobil=d["dev"]["mobil"],
                                            desktop=d["dev"]["desktop"], tablet=d["dev"]["tablet"]), ts))
        for h, n in sorted(d["hours"].items()):
            out.append(line("kvv_web_stunde", {}, {"aufrufe": n, "stunde": h}, ts + h * 3600))
        for host, n in d["ref"].items():
            out.append(line("kvv_web_ref", {"quelle": host}, {"aufrufe": n}, ts))
    return [x for x in out if x]


# ---------------------------------------------------------------- 3. Feedback
def feedback_lines(stats):
    out = []
    for day, cnt in sorted((stats or {}).items()):
        try:
            ts = day_ts(day)
        except ValueError:
            continue
        f = {k: int(v) for k, v in cnt.items() if isinstance(v, int) and k != "challenges"}
        f["abgelehnt"] = sum(v for k, v in f.items() if k.startswith("rejected_"))
        f.setdefault("sent", 0)
        f["formular_geladen"] = int(cnt.get("challenges", 0))
        out.append(line("kvv_feedback", {}, f, ts))
    return [x for x in out if x]


def fetch_feedback_stats():
    if not (FEEDBACK_STATS_URL and FEEDBACK_STATS_TOKEN):
        return None
    req = urllib.request.Request(FEEDBACK_STATS_URL, headers={"Authorization": f"Bearer {FEEDBACK_STATS_TOKEN}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8")).get("days", {})


# ---------------------------------------------------------------- Ablauf
def run(full=False, dry=False, now=None):
    now = int(time.time()) if now is None else now
    today = dt.datetime.fromtimestamp(now, c.TZ).date()
    d0 = dt.date(2000, 1, 1) if full else today - dt.timedelta(days=RECENT_DAYS)
    lines, notes = [], []
    con = c.connect()
    try:
        lines += content_lines(con, d0, today + dt.timedelta(days=1), now=now)
    finally:
        con.close()
    ucon = usage_connect()
    try:
        try:
            n = fetch_logs(ucon, now=now) if not dry else 0
            notes.append(f"{n} neue Logzeilen")
        except Exception as e:  # Netz/FTP: Inhalt trotzdem schreiben
            notes.append(f"Log-Abruf fehlgeschlagen: {type(e).__name__}: {e}")
        lines += usage_lines(ucon, None if full else d0)
    finally:
        ucon.close()
    try:
        lines += feedback_lines(fetch_feedback_stats())
    except Exception as e:
        notes.append(f"Feedback-Zaehler fehlgeschlagen: {type(e).__name__}: {e}")
    n = write(lines, dry=dry)
    if not dry:
        print(f"metrics: {n} Punkte geschrieben ({'; '.join(notes)})", flush=True)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="alles neu rechnen und Line Protocol ausgeben")
    a = ap.parse_args()
    if a.dry_run:
        run(full=True, dry=True)
        return 0
    if not (INFLUX_URL and INFLUX_TOKEN):
        print("INFLUX_URL/INFLUX_TOKEN nicht gesetzt: Kennzahlen aus", flush=True)
        if a.once:
            return 1
        while True:
            time.sleep(86400)
    full = True
    while True:
        try:
            run(full=full)
            full = False
        except Exception as e:
            print(f"metrics: Lauf fehlgeschlagen: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(EVERY)


if __name__ == "__main__":
    sys.exit(main())
