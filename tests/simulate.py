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


def item(soll, real, line, train, dirc, mot="1", status="MONITORED", delay=None, direction="X", halt=None):
    sl = dict(number=line, motType=mot, direction=direction, trainNum=train,
              realtime="1" if real else "0", liErgRiProj=dict(direction=dirc))
    if delay is not None:
        sl["delay"] = str(delay)
    it = dict(stopID="7001531", dateTime=tparts(soll), servingLine=sl, platformName="Gleis 2")
    if real:
        it["realDateTime"] = tparts(real)
    if status:
        it["realtimeTripStatus"] = status
    if halt:
        it["realtimeStatus"] = halt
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
        (H(9, 30), "85522", "H", "delay3"),          # knapp unter der Schwelle: puenktlich
        (H(9, 50), "85524", "H", "delay4"),          # genau an der Schwelle: verspaetet
        (H(9, 40), "85514", "H", "flap"),            # Ausfall T-40..T-30 gemeldet, dann zurueckgenommen
        (H(10, 10), "85516", "H", "nokey"),          # Soll-Abfrage ohne Zugnummer -> Fallback-Zuordnung
        (H(10, 20), "85518", "R", "delay_gap"),      # +20 Min, Luecke nach Soll vor Prognose -> unklar
        (H(10, 30), "85457", "R", "halt_entfaellt"),  # Umleitung: Zug faehrt, Halt in Joehlingen faellt aus
        (H(9, 20), "85520", "H", "nur_9999"),        # delay=-9999 ohne Ausfall-Kennzeichen -> kein Ausfall
    ]
    con = c.connect()
    for soll, tn, dirc, sc in trips:
        key, stn = (f"S4|{dirc}|{int(soll.timestamp())}", None) if sc == "nokey" else (f"{tn}|{int(soll.timestamp())}", tn)
        con.execute("INSERT OR REPLACE INTO soll VALUES (?,?,?,?,?,?,?,?)",
                    (key, int(soll.timestamp()), "S4", "X", dirc, stn, "1", 0))
    con.commit()
    gaps = [(H(8, 30), H(8, 52)), (H(10, 25), H(10, 45))]
    t = H(6, 30)
    end = H(11, 0)
    while t < end:
        ts = int(t.timestamp())
        if any(a <= t < b for a, b in gaps):
            col.store_poll(con, ts, 0, None, None, 0, "simulated outage")
            t += dt.timedelta(seconds=60)
            continue
        deps = []
        for soll, tn, dirc, sc in trips:
            mins_to = (soll - t).total_seconds() / 60
            late = {"late_grow": 8, "delay3": 3, "delay4": 4, "delay5": 5, "vanish": 2, "delay_gap": 20}.get(sc, 0)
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
            elif sc in ("delay3", "delay4", "delay5"):
                deps.append(item(soll, soll + dt.timedelta(minutes=late), "S4", tn, dirc, delay=late))
            elif sc == "flap":
                if 30 < mins_to <= 40:
                    deps.append(item(soll, None, "S4", tn, dirc, status="TRIP_CANCELLED", delay=-9999))
                else:
                    deps.append(item(soll, soll + dt.timedelta(minutes=1), "S4", tn, dirc, delay=1))
            elif sc == "halt_entfaellt":
                deps.append(item(soll, None, "S4", tn, dirc, status="EXTRA_STOPS|DEVIATION|MONITORED", delay=-9999, halt="DEPARTURE_CANCELLED"))
            elif sc == "nur_9999":
                deps.append(item(soll, None, "S4", tn, dirc, delay=-9999))
            elif sc == "delay_gap":
                deps.append(item(soll, soll + dt.timedelta(minutes=20), "S4", tn, dirc, delay=20))
            elif sc in ("gap", "nokey"):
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

    data = rep.build(con, day, day + dt.timedelta(days=2))  # Folgetag ohne Soll-Fahrplan
    assert data["no_soll_days"] == [day + dt.timedelta(days=1)], data["no_soll_days"]
    assert data["merged"] == 1, data["merged"]
    expect = {"85404": "gefahren", "85490": "gefahren", "85473": "Ausfall (gemeldet)", "85408": "verschwunden",
              "85410": "gefahren", "15811": "nie gelistet", "85421": "unklar (Messluecke)", "85512": "gefahren", "85522": "gefahren", "85524": "gefahren",
              "85514": "gefahren", "85516": "gefahren", "85518": "unklar (Messluecke)",
              "85457": "Ausfall (gemeldet)", "85520": "ohne Echtzeit"}
    got = {r["train_num"]: r for r in data["res"]}
    assert len(data["res"]) == len(trips), "Fallback-Zuordnung darf keine Doppelfahrt erzeugen"
    bad = 0
    for tn, st in expect.items():
        ok = got[tn]["state"] == st
        bad += not ok
        print(("OK  " if ok else "FAIL"), tn, got[tn]["state"], "| delay", got[tn]["final_delay"],
              "| lead", got[tn]["cancel_lead_min"], "| esc", got[tn]["esc"])
    assert got["85490"]["final_delay"] == 8 and got["85512"]["final_delay"] == 5
    assert got["85473"]["cancel_lead_min"] in (4.0, 5.0)  # erster Ausfall-Poll bei T-4 Min
    assert got["85514"]["final_delay"] == 1 and "zwischenzeitlich" in got["85514"]["note"]
    h, cs, overall = rep.write_outputs(data, day, day + dt.timedelta(days=2), os.path.join(c.DATA_DIR, "reports"))
    assert (overall["spaet"], overall["ab6"]) == (3, 1), overall  # +4, +5, +8 verspaetet, +3 nicht
    print("Bericht:", h, "\nCSV:", cs, "\nGesamt:", overall)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
