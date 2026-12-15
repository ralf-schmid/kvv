# kvv – Pünktlichkeitsmonitor Bahn Jöhlingen

Erfasst lückenlos, welche Bahn in **Jöhlingen** (KVV-Haltestellen-ID `7001531`) verspätet ist oder ausfällt, in beide Richtungen (Karlsruhe / Bretten–Heilbronn), und erzeugt daraus einen Wochenbericht mit nachprüfbaren Zahlen für AVG, Gemeinde, Landkreis und Verkehrsministerium.

Läuft als zwei kleine Docker-Container (nur Python-Standardbibliothek, keine externen Abhängigkeiten außer `tzdata`) auf der UGREEN/TrueNAS.

## Wie es funktioniert

```
KVV EFA-JSON (Abfahrtsmonitor)
      │  alle 60 s, 30 s in den 12 Min vor einer Abfahrt
      ▼
collector.py ──► data/raw/YYYY-MM-DD.jsonl.gz   (Rohantwort jedes Abrufs = Beweissicherung)
      │      ──► data/bahn.sqlite               (polls, obs, soll, notices, status_seen)
      │  nachts 03:00: Soll-Fahrplan des Folgetags (useRealtime=0)
      ▼
report.py ──► data/reports/bericht_*.html + fahrten_*.csv + summary_*.json
run_reports.py: Montag 05:00 für die Vorwoche (Mo–So)
```

**Ergebnis pro Fahrt** (`classify` in `report.py`):

| Ergebnis | Bedeutung |
|---|---|
| `gefahren` | Letzte Echtzeit-Prognose kurz vor Abfahrt = gewertete Verspätung |
| `Ausfall (gemeldet)` | Letzter Stand vor Abfahrt: System kennzeichnet die Fahrt als ausgefallen; Vorlauf ab der Meldung, die bis zur Abfahrt bestehen blieb. Zurückgenommene Meldungen zählen nicht |
| `verschwunden` | Fahrt war gelistet und verschwand >2 Min vor der prognostizierten Abfahrt ohne Kennzeichnung, Collector lief in den 15 Min davor lückenlos (sehr wahrscheinlich Ausfall) |
| `nie gelistet` | Im Soll-Fahrplan, aber nie in der Echtzeitliste (früh gestrichen) |
| `unklar (Messluecke)` | Abfahrtsfenster liegt in einer Messlücke des Collectors, wird **nicht** als Ausfall gezählt |
| `ohne Echtzeit` | Keine Echtzeitdaten, Prognose = Soll |

Findet der Bericht eine Soll-Fahrt nicht unter ihrer Zugnummer in der Echtzeit, ordnet er sie eindeutig über Soll-Zeit, Linie und Richtung zu (Schutz vor falschem `nie gelistet`). Tage ohne Soll-Fahrplan weist der Bericht unter „Datenqualität“ aus.

Zusätzlich je Fahrt die Prognose-Entwicklung bei T‑30/‑15/‑10/‑5/‑2 Min. Daraus entstehen die Kennzahlen „Verspätung wuchs kurz vor Abfahrt“ und „Ausfall wurde nur X Min vorher gemeldet“.

## Inbetriebnahme (UGREEN / TrueNAS)

```bash
git clone https://github.com/ralf-schmid/kvv && cd kvv
docker compose build
docker compose run --rm collector python probe.py   # Livetest: zeigt geparste Fahrten + Status-Werte
docker compose up -d
docker compose ps                                   # collector muss "healthy" werden
```

`./data` am besten auf ein eigenes ZFS-Dataset legen (Snapshots, Quota). Platzbedarf grob 3–10 MB/Tag für die Rohdaten (komprimiert), die Rohdaten werden nach 120 Tagen gelöscht (`RAW_KEEP_DAYS`).

Bericht von Hand erzeugen:

```bash
docker compose run --rm reporter python report.py --from 2026-12-16 --to 2026-12-23   # [from, to)
```

### Konfiguration (Umgebungsvariablen)

| Variable | Default | Zweck |
|---|---|---|
| `STOP_ID` | `7001531` | KVV-Haltestellen-ID |
| `POLL_SEC` / `FAST_POLL_SEC` | `60` / `30` | Abrufintervall normal / 12 Min vor Abfahrt |
| `LIMIT` | `40` | Abfahrten pro Abruf (Echtzeit reicht ca. 2,5 h voraus) |
| `RAIL_MOT` | `0,1,2,3,4,13,14,15,16,17` | Verkehrsmittel-Typen, die gewertet werden (Busse bleiben draußen) |
| `BASE_URL` | `https://projekte.kvv-efa.de/sl3-alone/XSLT_DM_REQUEST` | EFA-Endpunkt |
| `REPORT_DOW` / `REPORT_HOUR` | `0` / `5` | Berichtstermin (Montag 05:00) |
| `REPORT_MAIL` | `0` | `1` = Bericht per SMTP versenden (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM`, `MAIL_TO`) |

**Schulferien:** Datei `data/ferien.txt` mit Zeilen `2026-12-23..2027-01-08  # Weihnachtsferien`. Daraus entsteht die Auswertung „nur Schultage“.

**Mailversand erst aktivieren, wenn du die ersten Berichte selbst geprüft hast.**

## Tests

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_parse.py`: Parser gegen eine echte Live-Antwort vom 15.12.2026 (`fixture_live_2026-12-15.json`).
- `tests/simulate.py` / `test_simulation.py`: End-to-End mit synthetischen Szenarien (pünktlich, Verspätung wächst, Ausfall spät gemeldet, zurückgenommene Ausfallmeldung, verschwunden, nie gelistet, Messlücke, Messlücke bei verspäteter Fahrt, Zugnummer fehlt im Soll, Tag ohne Soll).
- `tests/test_classify.py`: Invariantentest – eine gefahrene Fahrt wird bei keiner Lage und Länge einer Messlücke (Sweep über Verspätung 0–45 Min) als Ausfall gezählt; dazu Einheitentests der Hilfsfunktionen.
- `tests/test_run_reports.py`: Wochenplanung und Nachholen eines verpassten Berichts.

## Bekannte Grenzen

- Die Verspätung ist die **letzte Prognose**, keine gemessene Ist-Abfahrt. Das steht auch im Bericht.
- Der EFA-Endpunkt ist inoffiziell und kann sich ändern. Stabile Alternative: EFA-JSON/TRIAS von MobiData BW (Zugang prüfen).
- Wie das System einen Ausfall kennzeichnet (`realtimeTripStatus`), war am Entwicklungstag nicht live zu beobachten. Die Erkennung ist breit angelegt (`CANCEL` im Status, `delay=-9999`, Attribute); unbekannte Status-Werte werden in `status_seen` gezählt und im Bericht aufgelistet. **Nach dem ersten Ausfall prüfen, was dort steht.**
- Jöhlingen West wird bewusst nicht erfasst (rund 500 m entfernt, gerade Strecke).

Siehe auch `docs/DESIGN.md` (Entscheidungen, Schwächen, Roadmap) und `CLAUDE.md`.
