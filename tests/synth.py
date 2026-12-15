"""Synthetische EFA-Antworten fuer Tests, eingespielt ueber den echten Livepfad
(archive_raw -> ingest bzw. store_soll_page), damit Replay und Gold-Layer pruefbar sind."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import collector as col  # noqa: E402
import common as c  # noqa: E402

MIN = 60


def tp(epoch):
    d = dt.datetime.fromtimestamp(epoch, c.TZ)
    return dict(year=str(d.year), month=str(d.month), day=str(d.day), hour=str(d.hour), minute=str(d.minute))


def efa(soll, real, train, dirc, status="MONITORED", line="S4", mot="1", delay=None):
    sl = dict(number=line, motType=mot, direction="Ziel " + dirc, trainNum=train,
              realtime="1" if real else "0", liErgRiProj=dict(direction=dirc))
    if delay is not None:
        sl["delay"] = str(delay)
    it = dict(stopID=c.STOP_ID, dateTime=tp(soll), servingLine=sl, platformName="1")
    if real:
        it["realDateTime"] = tp(real)
    if status:
        it["realtimeTripStatus"] = status
    return it


def trip(soll, train, dirc="H", delay=0, vanish_min=None, cancel_from=None, line="S4"):
    """vanish_min: verschwindet so viele Min vor Prognose; cancel_from: ab so vielen Min vor Soll als Ausfall."""
    return dict(soll=int(soll), train=train, dirc=dirc, delay=delay, vanish_min=vanish_min, cancel_from=cancel_from, line=line)


def body_at(ts, trips):
    deps = []
    for t in trips:
        dep = t["soll"] + t["delay"] * MIN
        if not (t["soll"] - 150 * MIN <= ts <= dep):
            continue
        if t["vanish_min"] is not None and ts > dep - t["vanish_min"] * MIN:
            continue
        if t["cancel_from"] is not None and ts >= t["soll"] - t["cancel_from"] * MIN:
            deps.append(efa(t["soll"], None, t["train"], t["dirc"], status="TRIP_CANCELLED", delay=-9999, line=t["line"]))
        else:
            deps.append(efa(t["soll"], dep, t["train"], t["dirc"], delay=t["delay"], line=t["line"]))
    deps.append(efa(ts + 9 * MIN, ts + 9 * MIN, None, "H", line="159", mot="6"))  # Bus, wird gefiltert
    return json.dumps({"departureList": deps}).encode("utf-8")


def run(con, raw_dir, trips, t_start, t_end, gaps=(), step=60):
    ts = int(t_start)
    while ts < t_end:
        if any(a <= ts < b for a, b in gaps):
            col.store_poll(con, ts, 0, None, None, 0, "simulierter Ausfall")
        else:
            body = body_at(ts, trips)
            col.archive_raw(ts, 200, body, raw_dir=raw_dir)
            col.ingest(con, ts, 200, body)
        ts += step
    con.commit()


def soll_snapshot(con, raw_dir, day, trips, fetched, archive=True):
    a = int(dt.datetime(day.year, day.month, day.day, tzinfo=c.TZ).timestamp())
    deps = [efa(t["soll"], None, t["train"], t["dirc"], status=None, line=t["line"]) for t in trips if a <= t["soll"] < a + 86400]
    body = json.dumps({"departureList": deps}).encode("utf-8")
    if archive:
        col.archive_raw(fetched, 200, body, kind="soll", day=day.isoformat(), raw_dir=raw_dir)
    col.store_soll_page(con, body, day, fetched)
    con.commit()
