"""Sollwerte fuer die Playwright-Tests, gerechnet mit report.agg_row statt mit dem JavaScript der Seite.

  python expected.py QUELLE           # QUELLE = Pfad zu bahn.sqlite oder Basis-URL (NAS: /api/data, oeffentlich: data.json)

Stichprobe: die drei letzten abgeschlossenen Tage. Dazu eine Auswahl (Tag, Richtung, Linie), in der zwischen
erster und letzter Fahrt mindestens eine Stunde ohne Fahrten liegt.
"""
import collections
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import common as c  # noqa: E402
import report as rep  # noqa: E402

TODAY = dt.datetime.now(c.TZ).date()
UA = {"User-Agent": "kvv-e2e-bot"}


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.load(r)


def rows_from(src, d0, d1):
    """[(Tag, Stunde, Wochentag, Richtung, Linie, Status, Verspaetung, Vorlauf)] als dicts, direkt aus der Quelle."""
    if not src.startswith("http"):
        res = rep.build(c.connect(src), d0, d1)["res"]
        out = []
        for r in res:
            s = dt.datetime.fromtimestamp(r["soll"], c.TZ)
            out.append(dict(day=s.date().isoformat(), h=s.hour, wd=s.weekday(), dirc=r["dirc"], line=r["linie"],
                            state=r["state"], final_delay=r["final_delay"], lead=r["cancel_lead_min"], avg=r["avg"]))
        return out
    base = src.rstrip("/")
    try:
        data = fetch(f"{base}/api/data?from={d0}&to={d1}")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        data = fetch(f"{base}/data.json")
    return [dict(day=t["day"], h=int(t["t"][:2]), wd=dt.date.fromisoformat(t["day"]).weekday(), dirc=t["dirc"], line=t["line"],
                 state=t["state"], final_delay=t["delay"], lead=t["lead"], avg=t["avg"])
            for t in data["trips"] if d0.isoformat() <= t["day"] < d1.isoformat()]


def bucket(r):
    if r["state"] in rep.CANC:
        return "out"
    if r["state"] == "gefahren":
        d = r["final_delay"] or 0
        return "d6" if d >= 6 else "d3" if d >= rep.SCHWELLE else "ok"
    return "na"


def groups(rows, key):
    g = collections.defaultdict(list)
    for r in rows:
        g[key(r)].append(r)
    out = {}
    for k, rs in g.items():
        a = rep.agg_row(rs)
        out[k] = dict(n=a["n"], base=a["gewertet"], pct=a["problem_pct"], prob=a["ausfall"] + a["spaet"], canc=a["ausfall"], spaet=a["spaet"], ab6=a["ab6"])
    return out


def monday(iso):
    d = dt.date.fromisoformat(iso)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def sample(rows):
    a = rep.agg_row(rows)
    lead = [r["lead"] for r in rows if r["state"] == "Ausfall (gemeldet)"]
    n = lambda s: sum(r["state"] == s for r in rows)
    hist = collections.Counter(max(0, min(15, r["final_delay"] or 0)) for r in rows if r["state"] == "gefahren")
    return dict(
        total=dict(n=a["n"], base=a["gewertet"], pct=a["problem_pct"], canc_pct=a["ausfall_pct"], avg=a["avg"]),
        limits={m: rep.agg_row(rows, m)["problem_pct"] for m in (3, 4, 6)},
        day=groups(rows, lambda r: r["day"]), week=groups(rows, lambda r: monday(r["day"])),
        h=groups(rows, lambda r: r["h"]), wd=groups(rows, lambda r: r["wd"]), heat=groups(rows, lambda r: f"{r['wd']}|{r['h']}"),
        hist=[hist[i] for i in range(16)], plan=collections.Counter(bucket(r) for r in rows),
        lead=[sum(v < 5 for v in lead), sum(5 <= v < 15 for v in lead), sum(15 <= v < 60 for v in lead), sum(v >= 60 for v in lead),
              n("verschwunden"), n("nie gelistet")])


def find_gap(rows):
    """Kleinste Auswahl mit Stunden ohne Fahrten zwischen erster und letzter Fahrt."""
    for day in sorted({r["day"] for r in rows}, reverse=True):
        for line in ["", *sorted({r["line"] for r in rows if r["line"]})]:
            for dirc in ("", "H", "R"):
                rs = [r for r in rows if r["day"] == day and (not dirc or r["dirc"] == dirc) and (not line or r["line"] == line)]
                hs = {r["h"] for r in rs}
                empty = [h for h in range(min(hs), max(hs)) if h not in hs] if hs else []
                if empty and rep.agg_row(rs)["gewertet"]:
                    return dict(day=day, line=line, dirc=dirc, empty=empty, h=groups(rs, lambda r: r["h"]))
    return None


if __name__ == "__main__":
    d0, w0 = TODAY - dt.timedelta(days=3), TODAY - dt.timedelta(days=6)
    week = rows_from(sys.argv[1], w0, TODAY)
    rows, a = [r for r in week if r["day"] >= d0.isoformat()], rep.agg_row(week)
    ci = a["problem_ci_tage"]
    ontime = ci and (100 - ci[1], 100 - ci[0])  # die Seite nennt oben den puenktlichen Anteil
    print(json.dumps(dict(von=d0.isoformat(), bis=(TODAY - dt.timedelta(days=1)).isoformat(), sample=sample(rows),
                          tage=dict(von=w0.isoformat(), avg=rep.avg_row(week), label=sorted({rep.avg_label(r["avg"]) for r in week if r["state"] in rep.CANC}), ci=[rep.fmt_ci(ontime), rep.fmt_ci(a["ausfall_ci_tage"])]), gap=find_gap(rows),
                          dayH=collections.Counter(r["day"] for r in rows if r["dirc"] == "H"))))
