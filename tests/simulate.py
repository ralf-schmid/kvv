"""Simulation: synthetische EFA-Antworten (Format wie live gesehen) -> Parser -> DB -> Bericht.
Aufruf: DATA_DIR=/tmp/sim python tests/simulate.py
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import common as c
import collector as col
import report as rep

TZ = c.TZ


def tparts(d):
    return dict(year=str(d.year), month=str(d.month), day=str(d.day), hour=str(d.hour), minute=str(d.minute))


def item(soll, real, line, train, dirc, mot="1", status="MONITORED", delay=None, direction="X"):
    sl = dict(number=line, motType=mot, direction=direction, trainNum=train,
              realtime="1" if real else "0", liErgRiProj=dict(direction=dirc))
    if delay is not None:
        sl["delay"] = str(delay)
    it = dict(stopID="7001531", dateTime=tparts(soll), servingLine=sl, platformName="Gleis 2")
    if real:
        it["realDateTime"] = tparts(real)
    if status:
        it["realtimeTripStatus"] = status
    return it


def main():
    day = (dt.datetime.now(TZ) - dt.timedelta(days=3)).date()
    base = dt.datetime(day.year, day.month, day.day, tzinfo=TZ)
    H = lambda h, m: base + dt.timedelta(hours=h, minutes=m)
    # Fahrten: (Soll, Zugnr, dirc, Szenario)
    trips = [
        (H(7, 10), "85404", "H", "ontime"),
        (H(7, 27), "85490", "H", "late_grow"),       # 0 -> 3 -> 8 Min kurz vor Abfahrt
        (H(7, 46), "85473", "R", "cancel_late"),     # 4 Min vorher als Ausfall gemeldet
        (H(7, 50), "85408", "H", "vanish"),          # verschwindet 6 Min vorher
        (H(8, 10), "85410", "H", "ontime"),
        (H(8, 28), "15811", "R", "never", ),         # nie gelistet (nur Soll)
        (H(8, 46), "85421", "R", "gap"),             # Abfahrt in Messluecke -> unklar
        (H(9, 10), "85512", "H", "delay5"),
    ]
    con = c.connect()
    for soll, tn, dirc, _ in trips:
        con.execute("INSERT OR REPLACE INTO soll VALUES (?,?,?,?,?,?,?,?)",
                    (f"{tn}|{int(soll.timestamp())}", int(soll.timestamp()), "S4", "X", dirc, tn, "1", 0))
    con.commit()
    gap = (H(8, 30), H(8, 52))
    t = H(6, 30)
    end = H(9, 30)
    while t < end:
        ts = int(t.timestamp())
        if gap[0] <= t < gap[1]:
            col.store_poll(con, ts, 0, None, None, 0, "simulated outage")
            t += dt.timedelta(seconds=60)
            continue
        deps = []
        for soll, tn, dirc, sc in trips:
            mins_to = (soll - t).total_seconds() / 60
            late = {"late_grow": 8, "delay5": 5, "vanish": 2}.get(sc, 0)
            if mins_to > 150 or mins_to < -late:  # EFA listet bis zur (prognostizierten) Abfahrt
                continue
            if sc == "ontime":
                deps.append(item(soll, soll, "S4", tn, dirc, delay=0))
            elif sc == "late_grow":
                d = 0 if mins_to > 15 else (3 if mins_to > 4 else 8)
                deps.append(item(soll, soll + dt.timedelta(minutes=d), "S4", tn, dirc, delay=d))
            elif sc == "cancel_late":
                if mins_to > 4:
                    deps.append(item(soll, soll, "S4", tn, dirc, delay=0))
                else:
                    deps.append(item(soll, None, "S4", tn, dirc, status="TRIP_CANCELLED", delay=-9999))
            elif sc == "vanish":
                if mins_to > 6:
                    deps.append(item(soll, soll + dt.timedelta(minutes=2), "S4", tn, dirc, delay=2))
            elif sc == "delay5":
                deps.append(item(soll, soll + dt.timedelta(minutes=5), "S4", tn, dirc, delay=5))
            elif sc == "gap":
                deps.append(item(soll, soll, "S4", tn, dirc, delay=0))
        # Bus + Einzeleintrag als dict statt Liste testen
        deps.append(item(t + dt.timedelta(minutes=9), t + dt.timedelta(minutes=9), "159", None, "H", mot="6", delay=0))
        j = {"departureList": deps}
        obs, notices, statuses = c.parse_departures(j, ts)
        col.store_poll(con, ts, 1, 200, 120, len(obs), None, obs, notices, statuses)
        t += dt.timedelta(seconds=60)

    # Parser-Einzeltests
    single = c.parse_departures({"departureList": item(H(9, 0), H(9, 0), "S4", "1", "H", delay=0)}, 1)[0]
    assert len(single) == 1, "Einzel-Dict als departureList muss funktionieren"
    assert not c.parse_departures({"departureList": [item(H(9, 0), H(9, 0), "159", None, "H", mot="6")]}, 1)[0], "Bus muss draussen bleiben"

    data = rep.build(con, day, day + dt.timedelta(days=1))
    expect = {"85404": "gefahren", "85490": "gefahren", "85473": "Ausfall (gemeldet)", "85408": "verschwunden",
              "85410": "gefahren", "15811": "nie gelistet", "85421": "unklar (Messluecke)", "85512": "gefahren"}
    got = {r["train_num"]: r for r in data["res"]}
    bad = 0
    for tn, st in expect.items():
        ok = got[tn]["state"] == st
        bad += not ok
        print(("OK  " if ok else "FAIL"), tn, got[tn]["state"], "| delay", got[tn]["final_delay"],
              "| lead", got[tn]["cancel_lead_min"], "| esc", got[tn]["esc"])
    assert got["85490"]["final_delay"] == 8 and got["85512"]["final_delay"] == 5
    assert got["85473"]["cancel_lead_min"] in (4.0, 5.0)  # erster Ausfall-Poll bei T-4 Min
    h, cs, overall = rep.write_outputs(data, day, day + dt.timedelta(days=1), os.path.join(c.DATA_DIR, "reports"))
    print("Bericht:", h, "\nCSV:", cs, "\nGesamt:", overall)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
