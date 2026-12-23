"""Testserver: synthetische Messung der letzten 9 Tage bis jetzt ueber den echten Ingest-Pfad, ausgeliefert von web.py.

Mit eingebaut: Stunden ohne Fahrten (10, 11), eine Stunde mit nur unklaren Fahrten (14, Messluecke; heute nicht, sonst waere die Frische nicht pruefbar),
Verspaetungen aller Klassen, gemeldete und verschwundene Ausfaelle.
"""
import datetime as dt
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PORT, DIR = int(sys.argv[1]), sys.argv[2]
if not os.path.basename(os.path.normpath(DIR)).startswith("kvv-e2e-"):
    sys.exit(f"{DIR}: wird geloescht, darum nur Verzeichnisse namens kvv-e2e-*")
shutil.rmtree(DIR, ignore_errors=True)
os.makedirs(DIR)
os.environ["DATA_DIR"] = DIR
sys.path[:0] = [os.path.join(HERE, ".."), os.path.join(HERE, "..", "tests")]
import collector as col  # noqa: E402
import common as c  # noqa: E402
import synth  # noqa: E402
import web  # noqa: E402

HOURS = [5, 6, 7, 8, 9, 12, 13, 14, 15, 16, 17, 18, 19, 20]
DELAYS = [0, 1, 0, 4, 0, 2, 7, 0, 3, 0, 16, 0, 5]
DAYS = 9


def at(day, h, m=0):
    return int(dt.datetime(day.year, day.month, day.day, h, m, tzinfo=c.TZ).timestamp())


def main():
    now = int(time.time()) - 60 * int(os.environ.get("E2E_STALE_MIN", "0"))  # mutants.py: Collector steht
    today = dt.datetime.now(c.TZ).date()
    days = [today - dt.timedelta(days=i) for i in range(DAYS, -1, -1)]
    trips, n = [], 0
    for day in days:
        for h in HOURS:
            for m, dirc in ((10, "H"), (40, "R")):
                n += 1
                t = synth.trip(at(day, h, m), str(1000 + n), dirc, delay=DELAYS[n * 5 % 13], line="RE 45" if n % 18 == 0 else "RB45" if n % 9 == 0 else "S4")
                if n % 17 == 0:
                    t.update(delay=0, cancel_from=[3, 10, 40, 90][n // 17 % 4], hints=("Klimaanlage", "Kurzfristiger Personalausfall"))
                elif n % 23 == 0:
                    t.update(delay=0, vanish_min=6)
                trips.append(t)
    raw = os.path.join(DIR, "raw")
    con = c.connect(os.path.join(DIR, "bahn.sqlite"))
    con.execute("PRAGMA synchronous=OFF")
    for day in days:
        synth.soll_snapshot(con, raw, day, trips, at(day, 0), archive=False)
    col.archive_raw = lambda *a, **k: None  # Rohdaten braucht hier niemand
    for i, day in enumerate(days):
        mine = [t for t in trips if at(day, 0) - 7200 <= t["soll"] < at(day, 0) + 97200]
        end = at(days[i + 1], 0) if i + 1 < len(days) else now + 1
        synth.run(con, raw, mine, at(day, 0), end, gaps=[(at(day, 13, 58), at(day, 15, 4))] if day < today else [], step=120)
    con.execute("INSERT INTO polls(ts,ok) VALUES (?,1)", (now,))
    con.commit()
    con.close()
    web.PAGE = os.environ.get("E2E_PAGE", web.PAGE)  # mutants.py: absichtlich kaputte Seite
    web.ThreadingHTTPServer(("127.0.0.1", PORT), web.Handler).serve_forever()


if __name__ == "__main__":
    main()
