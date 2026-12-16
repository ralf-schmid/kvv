"""Gold-Layer: klassifizierte Fahrten je Tag materialisieren (fuer web.py).

Schichten: Rohdaten (raw, unveraenderlich) -> polls/obs/soll (bereinigt, je Abruf)
-> trips (je Fahrt klassifiziert). Jede Tagespartition wird ueber report.build neu berechnet,
also mit genau derselben Logik wie der Bericht. Eine Partition gilt als endgueltig, wenn sie
nach Tagesende + FINAL_AFTER_SEC und mit der aktuellen CLASSIFY_VERSION berechnet wurde.
"""
import datetime as dt
import json
import time

import report as rep

FINAL_AFTER_SEC = 6 * 3600   # alle Fahrten abgefahren, Rand fuer Lueckenpruefung vorbei
REFRESH_SEC = 60             # offene Partitionen (heute) hoechstens einmal pro Minute neu


def materialize(con, day, now):
    data = rep.build(con, day, day + dt.timedelta(days=1), now=now)
    con.execute("DELETE FROM trips WHERE day=?", (day.isoformat(),))
    con.executemany(
        "INSERT INTO trips(day,trip_key,soll,line,dirc,direction,train_num,state,final_delay,cancel_lead_min,esc,note,avg) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(day.isoformat(), r["trip_key"], r["soll"], r["line"], r["dirc"], r["direction"], r["train_num"], r["state"],
          r["final_delay"], r["cancel_lead_min"], json.dumps(r["esc"]), r["note"],
          json.dumps(r["avg"], ensure_ascii=False)) for r in data["res"]])
    final = now >= rep.day_start(day + dt.timedelta(days=1)) + FINAL_AFTER_SEC
    con.execute("INSERT OR REPLACE INTO trip_days VALUES (?,?,?,?,?,?,?)",
                (day.isoformat(), now, rep.CLASSIFY_VERSION, int(final), len(data["res"]), data["coverage"],
                 int(day not in data["no_soll_days"])))
    con.commit()


def ensure(con, d0, d1, now=None):
    """Fehlende, veraltete oder noch offene Tagespartitionen in [d0, d1) neu berechnen. Gibt Anzahl zurueck."""
    now = int(time.time()) if now is None else now
    known = {r[0]: r[1:] for r in con.execute(
        "SELECT day,version,final,computed_at FROM trip_days WHERE day>=? AND day<?", (d0.isoformat(), d1.isoformat()))}
    n = 0
    d = d0
    while d < d1 and rep.day_start(d) < now:
        k = known.get(d.isoformat())
        stale = not k or k[0] != rep.CLASSIFY_VERSION or (not k[1] and now - k[2] >= REFRESH_SEC)
        if stale:
            materialize(con, d, now)
            n += 1
        d += dt.timedelta(days=1)
    return n


def load(con, d0, d1):
    cols = "day,trip_key,soll,line,dirc,direction,train_num,state,final_delay,cancel_lead_min,esc,note,avg"
    trips = [dict(zip(cols.split(","), r)) for r in con.execute(
        f"SELECT {cols} FROM trips WHERE day>=? AND day<? ORDER BY soll", (d0.isoformat(), d1.isoformat()))]
    for t in trips:
        t["esc"] = {int(k): v for k, v in json.loads(t["esc"] or "{}").items()}
        t["avg"] = json.loads(t["avg"] or '{"level": "keine Daten"}')
    days = [dict(zip(("day", "computed_at", "final", "n", "coverage", "has_soll"), r)) for r in con.execute(
        "SELECT day,computed_at,final,n,coverage,has_soll FROM trip_days WHERE day>=? AND day<? ORDER BY day",
        (d0.isoformat(), d1.isoformat()))]
    return trips, days
