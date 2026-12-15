#!/usr/bin/env python3
"""Replay: baut die Datenbank aus den unveraenderten Rohdaten neu auf und rechnet nach.

Die Rohdaten (data/raw/*.jsonl.gz) sind die Quelle der Wahrheit; die SQLite-DB ist eine
daraus abgeleitete Sicht. verify() baut eine frische DB ueber denselben Code-Pfad wie der
Livebetrieb (collector.ingest / store_soll_page) und vergleicht die Klassifikation jeder
Fahrt sowie die Messluecken. Abweichung = DB passt nicht zu den Belegen.

Aufruf: python replay.py --from 2026-12-14 --to 2026-12-21   # [from, to)
"""
import argparse
import datetime as dt
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
import zlib

import collector as col
import common as c
import report as rep

COMPARE = ("state", "final_delay", "cancel_lead_min")


def rebuild(con, raw_dir, d0, d1):
    """Rohdaten der Tage d0-1 .. d1 (Rand fuer Luecken und Vortags-Soll) in con einspielen."""
    st = dict(polls=0, soll_pages=0, bad_lines=0, missing_raw=[])
    d = d0 - dt.timedelta(days=1)
    while d <= d1:
        p = os.path.join(raw_dir, f"{d.isoformat()}.jsonl.gz")
        if not os.path.exists(p):
            if d0 <= d < d1:
                st["missing_raw"].append(d.isoformat())
            d += dt.timedelta(days=1)
            continue
        try:
            with gzip.open(p, "rt", encoding="utf-8") as f:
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
        d += dt.timedelta(days=1)
    con.commit()
    return st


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
    ap.add_argument("--from", dest="d0", required=True)
    ap.add_argument("--to", dest="d1", required=True)
    a = ap.parse_args()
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
