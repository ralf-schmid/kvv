#!/usr/bin/env python3
"""Replay: baut die Datenbank aus den unveraenderten Rohdaten neu auf und rechnet nach.

Die Rohdaten (data/raw/*.jsonl.gz) sind die Quelle der Wahrheit; die SQLite-DB ist eine
daraus abgeleitete Sicht. verify() baut eine frische DB ueber denselben Code-Pfad wie der
Livebetrieb (collector.ingest / store_soll_page) und vergleicht die Klassifikation jeder
Fahrt sowie die Messluecken. Abweichung = DB passt nicht zu den Belegen.

Aufruf:
  python replay.py --from 2026-12-14 --to 2026-12-21   # [from, to) nachrechnen und vergleichen
  python replay.py --rebuild                           # neue DB aus ALLEN Rohdaten -> data/bahn.rebuilt.sqlite
  python replay.py --rebuild --install                 # ... und gegen data/bahn.sqlite tauschen
                                                       #     (nur bei gestopptem Collector, alte DB bleibt als .bak)
"""
import argparse
import datetime as dt
import gzip
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zlib

import collector as col
import common as c
import report as rep
import ticker

COMPARE = ("state", "final_delay", "cancel_lead_min", "avg")


RAW_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.jsonl\.gz")
HEARTBEAT_MAX_SEC = 120  # juengerer Heartbeat = Collector laeuft noch


def load_file(con, path, st):
    """Eine Tagesdatei Rohdaten ueber denselben Pfad wie der Livebetrieb in con einspielen."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for ln in f:
                try:
                    rec = json.loads(ln)
                    body = rec["body"].encode("utf-8")
                except (ValueError, KeyError, TypeError):
                    st["bad_lines"] += 1
                    continue
                if rec.get("kind") == "soll":
                    col.store_soll_page(con, body, dt.date.fromisoformat(rec["day"]), rec["ts"])
                    st["soll_pages"] += 1
                else:
                    col.ingest(con, rec["ts"], rec.get("http"), body)
                    st["polls"] += 1
    except (EOFError, OSError, zlib.error):  # abgebrochene letzte Zeile nach Absturz
        st["bad_lines"] += 1


def load_ticker(con, raw_dir, st, until=None):
    """Verkehrsmeldungen (raw/ticker) bis einschliesslich Tag until einspielen.

    Immer ab der ersten Datei: Meldungen gelten oft wochenlang, und der Vorlauf haengt am
    ersten Abruf, der sie enthielt. Unveraenderte Seiten parst ticker.py nur einmal.
    """
    d = os.path.join(raw_dir, "ticker")
    files = sorted(f for f in os.listdir(d) if RAW_NAME.fullmatch(f)) if os.path.isdir(d) else []
    for fn in files:
        if until and fn[:10] > until.isoformat():
            break
        try:
            with gzip.open(os.path.join(d, fn), "rt", encoding="utf-8") as f:
                for ln in f:
                    try:
                        rec = json.loads(ln)
                    except ValueError:
                        st["bad_lines"] += 1
                        continue
                    ticker.load_record(con, rec)
                    st["ticker"] = st.get("ticker", 0) + 1
        except (EOFError, OSError, zlib.error):
            st["bad_lines"] += 1


def rebuild(con, raw_dir, d0, d1):
    """Rohdaten der Tage d0-1 .. d1 (Rand fuer Luecken und Vortags-Soll) in con einspielen."""
    st = dict(polls=0, soll_pages=0, bad_lines=0, missing_raw=[])
    con.execute("PRAGMA synchronous=OFF")  # Wegwerf-DB: Tempo vor Absturzsicherheit
    d = d0 - dt.timedelta(days=1)
    while d <= d1:
        p = os.path.join(raw_dir, f"{d.isoformat()}.jsonl.gz")
        if os.path.exists(p):
            load_file(con, p, st)
        elif d0 <= d < d1:
            st["missing_raw"].append(d.isoformat())
        d += dt.timedelta(days=1)
    load_ticker(con, raw_dir, st, until=d1)
    con.commit()
    return st


def rebuild_all(raw_dir, out, force=False):
    """Neue DB-Datei out aus allen Tagesdateien in raw_dir. Ueberschreibt nichts ohne force."""
    if os.path.exists(out):
        if not force:
            raise SystemExit(f"{out} existiert schon. Loeschen oder --force angeben.")
        for sfx in ("", "-wal", "-shm"):
            if os.path.exists(out + sfx):
                os.remove(out + sfx)
    files = sorted(f for f in os.listdir(raw_dir) if RAW_NAME.fullmatch(f)) if os.path.isdir(raw_dir) else []
    if not files:
        raise SystemExit(f"Keine Rohdaten in {raw_dir}.")
    st = dict(polls=0, soll_pages=0, bad_lines=0, files=len(files), first=files[0][:10], last=files[-1][:10])
    con = c.connect(out)
    con.execute("PRAGMA synchronous=OFF")
    for fn in files:
        load_file(con, os.path.join(raw_dir, fn), st)
    load_ticker(con, raw_dir, st)
    con.commit()
    st["obs"] = con.execute("SELECT COUNT(*) FROM obs").fetchone()[0]
    st["soll"] = con.execute("SELECT COUNT(*) FROM soll").fetchone()[0]
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return st


def ensure_collector_stopped(heartbeat, now=None):
    """Bricht ab, solange der Collector-Heartbeat juenger als HEARTBEAT_MAX_SEC ist."""
    now = int(time.time()) if now is None else now
    if not os.path.exists(heartbeat):
        return
    with open(heartbeat) as f:
        age = now - int(f.read().strip() or 0)
    if age < HEARTBEAT_MAX_SEC:
        raise SystemExit(f"Collector lief vor {age} s noch. Erst 'docker compose stop' und "
                         f"{HEARTBEAT_MAX_SEC - age} s warten, dann erneut.")


def install(new, live, heartbeat, now=None):
    """new gegen live tauschen. Verweigert, solange der Collector schreibt; alte DB bleibt als .bak-*."""
    now = int(time.time()) if now is None else now
    ensure_collector_stopped(heartbeat, now)
    stamp = dt.datetime.fromtimestamp(now, c.TZ).strftime("%Y%m%d-%H%M%S")
    backup = None
    for sfx in ("", "-wal", "-shm"):
        if os.path.exists(live + sfx):
            backup = f"{live}.bak-{stamp}"
            os.replace(live + sfx, backup + sfx)
    os.replace(new, live)
    return backup


def copy_missing_soll(src, dst, d0, d1):
    """Tage ohne Soll-Rohdaten (Altbestand) aus der Original-DB uebernehmen und benennen."""
    out = []
    d = d0
    while d < d1:
        a, b = rep.day_start(d), rep.day_start(d + dt.timedelta(days=1))
        if not dst.execute("SELECT 1 FROM soll WHERE soll>=? AND soll<? LIMIT 1", (a, b)).fetchone():
            rows = src.execute("SELECT trip_key,soll,line,direction,dirc,train_num,mot,fetched FROM soll "
                               "WHERE soll>=? AND soll<?", (a, b)).fetchall()
            if rows:
                dst.executemany("INSERT OR REPLACE INTO soll VALUES (?,?,?,?,?,?,?,?)", rows)
                out.append(d.isoformat())
        d += dt.timedelta(days=1)
    dst.commit()
    return out


def compare(a, b):
    ka = {r["trip_key"]: r for r in a["res"]}
    kb = {r["trip_key"]: r for r in b["res"]}
    diffs = []
    for k in sorted(set(ka) | set(kb)):
        ra, rb = ka.get(k), kb.get(k)
        va = tuple(ra[f] for f in COMPARE) if ra else None
        vb = tuple(rb[f] for f in COMPARE) if rb else None
        if va != vb:
            soll = (ra or rb)["soll"]
            diffs.append(dict(trip_key=k, soll=dt.datetime.fromtimestamp(soll, c.TZ).strftime("%Y-%m-%d %H:%M"),
                              db=va, rohdaten=vb))
    return diffs


def verify(con, d0, d1, raw_dir=None, now=None):
    now = int(time.time()) if now is None else now
    raw_dir = raw_dir or os.path.join(c.DATA_DIR, "raw")
    tmp = tempfile.mkdtemp(prefix="kvv-replay-")
    try:
        rcon = c.connect(os.path.join(tmp, "replay.sqlite"))
        st = rebuild(rcon, raw_dir, d0, d1)
        st["soll_from_db"] = copy_missing_soll(con, rcon, d0, d1)
        a = rep.build(con, d0, d1, now=now)
        b = rep.build(rcon, d0, d1, now=now)
        rcon.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    diffs = compare(a, b)
    gaps_equal = a["gaps"] == b["gaps"]
    st.update(trips=len(a["res"]), n_diffs=len(diffs), diffs=diffs[:50], gaps_equal=gaps_equal,
              ok=not diffs and gaps_equal and not st["missing_raw"])
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0")
    ap.add_argument("--to", dest="d1")
    ap.add_argument("--rebuild", action="store_true", help="neue DB aus allen Rohdaten bauen")
    ap.add_argument("--install", action="store_true", help="mit --rebuild: neue DB in Betrieb nehmen")
    ap.add_argument("--force", action="store_true", help="vorhandene bahn.rebuilt.sqlite ueberschreiben")
    a = ap.parse_args()
    if a.rebuild:
        out = os.path.join(c.DATA_DIR, "bahn.rebuilt.sqlite")
        if a.install:  # vor der langen Rechnung pruefen, ob getauscht werden darf
            ensure_collector_stopped(os.path.join(c.DATA_DIR, "heartbeat"))
        t = time.time()
        st = rebuild_all(os.path.join(c.DATA_DIR, "raw"), out, force=a.force)
        print(f"Neu aufgebaut in {time.time() - t:.0f} s: {st['files']} Tagesdateien ({st['first']} bis {st['last']}), "
              f"{st['polls']} Abrufe, {st['obs']} Beobachtungen, {st['soll_pages']} Soll-Seiten ({st['soll']} Soll-Fahrten), "
              f"{st.get('ticker', 0)} Abrufe Verkehrsmeldungen, {st['bad_lines']} unlesbare Zeilen -> {out}")
        if a.install:
            bak = install(out, c.DB_PATH, os.path.join(c.DATA_DIR, "heartbeat"))
            print(f"In Betrieb: {c.DB_PATH}" + (f"; alte DB gesichert als {bak}" if bak else ""))
        else:
            print("Noch nicht in Betrieb. Zum Tauschen: Container stoppen und mit --install wiederholen.")
        return 0
    if not (a.d0 and a.d1):
        ap.error("--from und --to angeben (oder --rebuild)")
    d0, d1 = dt.date.fromisoformat(a.d0), dt.date.fromisoformat(a.d1)
    res = verify(c.connect(), d0, d1)
    out = os.path.join(c.DATA_DIR, "reports")
    os.makedirs(out, exist_ok=True)
    p = os.path.join(out, f"replay_{d0.isoformat()}_{d1.isoformat()}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1, ensure_ascii=False)
    print(("IDENTISCH" if res["ok"] else "ABWEICHUNG"), f"{res['trips']} Fahrten, {res['n_diffs']} Abweichungen,",
          f"Luecken gleich: {res['gaps_equal']}, fehlende Rohdaten: {res['missing_raw'] or 'keine'} -> {p}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
