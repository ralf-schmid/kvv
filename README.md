# kvv – Pünktlichkeitsmonitor Bahn Jöhlingen

Erfasst lückenlos, welche Bahn in **Jöhlingen** (KVV-Haltestellen-ID `7001531`) verspätet ist oder ausfällt, in beide Richtungen (Karlsruhe / Bretten–Heilbronn), und erzeugt daraus einen Wochenbericht mit nachprüfbaren Zahlen für AVG, Gemeinde, Landkreis und Verkehrsministerium.

Läuft als sechs kleine Docker-Container (nur Python-Standardbibliothek, keine externen Abhängigkeiten außer `tzdata`) auf der UGREEN/TrueNAS.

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
run_reports.py: Montag 05:00 für die Vorwoche (Mo–So), mit Nachrechnung aus Rohdaten (replay.py)
web.py ──► http://<nas>:8080/  Fahrten, Verspätungen, Ausfälle interaktiv (gold.py: je Tag klassifiziert)

AVG-Verkehrsmeldungen (avg.info/fahrplan/verkehrsmeldungen.html)
      │  Liste alle 15 Min, Detailseite bei neuer/geänderter Meldung, kurze Meldungen stündlich
      ▼
ticker.py ──► data/raw/ticker/YYYY-MM-DD.jsonl.gz (jede Seite unverändert)
          ──► data/bahn.sqlite (ticker_polls, avg_notices, avg_notice_trains)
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

**Verkehrsmeldungen der AVG** (`ticker.py`): Die AVG nennt auf ihrer Meldungsseite bei Ausfällen oft die Ursache („wegen Engpässen beim Fahrpersonal der AVG“) und die betroffenen Zugnummern. Abgelaufene Meldungen löscht die Seite, darum archiviert der Dienst `bahn-ticker` sie fortlaufend. Der Bericht ordnet jeder Fahrt eine Meldung zu:

| Bezug | Regel |
|---|---|
| `Zug` | Zugnummer steht in der Zugliste der Meldung, Abfahrt im Gültigkeitszeitraum ±3 Std. |
| `Linie` | Linie im Betreff/Text, Meldung höchstens 30 Std. gültig und ohne eigene Zugliste (Störung des Tages, keine Bauphase) |
| `keine` | keine passende Meldung, obwohl die Seite in der Stunde um die Abfahrt abgerufen wurde |
| `keine Daten` | Seite nicht abgerufen (z. B. vor Beginn der Archivierung): Meldungslage unbekannt |
| `DB` | RB 45 (in der Auskunft teils noch RE 45), Betreiber DB: kein Abgleich mit AVG-Meldungen. Grund im Wortlaut aus der KVV-Fahrplanauskunft (`servingLine.hints`), z. B. „Kurzfristiger Personalausfall“ |

Nennt die KVV-Auskunft auch zu einem S4-Ausfall einen Grund, steht er im Wortlaut als „KVV: …“ dahinter (`avg.grund`, CSV-Spalte `KVV_Grund`). Bei verschwundenen Zügen ist es der letzte Hinweis vor dem Verschwinden, kein Beleg für die Ausfallursache.

Die Meldung ändert nie die Einstufung der Fahrt; sie liefert nur die **Ursache laut AVG** (per Stichwort gruppiert: Personal, Fahrzeug, Streik, extern, Infrastruktur/Bau, ohne Angabe) und den **Vorlauf** ab dem ersten Abruf, der sie enthielt. Damit lässt sich trennen, was die AVG selbst verursacht, und zeigen, welche Ausfälle gar nicht angekündigt waren.

Zusätzlich je Fahrt die Prognose-Entwicklung bei T‑30/‑15/‑10/‑5/‑2 Min. Daraus entstehen die Kennzahlen „Verspätung wuchs kurz vor Abfahrt“ und „Ausfall wurde nur X Min vorher gemeldet“.

## Inbetriebnahme (UGREEN / TrueNAS)

```bash
git clone https://github.com/ralf-schmid/kvv && cd kvv
docker compose build
docker compose run --rm collector python probe.py   # Livetest: zeigt geparste Fahrten + Status-Werte
docker compose up -d
docker compose ps                                   # collector muss "healthy" werden
docker compose logs ticker --tail 5                 # "Verkehrsmeldungen abgerufen, N Detailseiten"
```

`./data` am besten auf ein eigenes ZFS-Dataset legen (Snapshots, Quota). Platzbedarf grob 3–10 MB/Tag für die Rohdaten (komprimiert), also 1–4 GB pro Jahr, dazu rund 2 MB/Tag (0,7 GB/Jahr) für die Verkehrsmeldungen. Sie werden nach 730 Tagen gelöscht (`RAW_KEEP_DAYS`, `0` = nie).

### Neue Version einspielen

Nach dem Merge auf `main`, auf dem Mac:

```bash
./deploy.sh web publish      # ohne Namen: alle Dienste
./deploy.sh --check          # nur prüfen, ändert nichts
```

Das Skript holt den Stand auf die NAS, baut, ersetzt die Container und prüft dann, ob sie auf dem neuen Image laufen und ob die öffentliche `data.json` frisch ist. Bei `FEHLER` endet es mit Exit-Code 1.

Von Hand im Projektordner auf der NAS (Docker braucht dort `sudo`):

```bash
git pull --ff-only
sudo docker compose up -d --build --force-recreate
sudo docker compose ps                              # collector muss wieder "healthy" werden
sudo docker compose logs publish --tail 5           # "hochgeladen: data.json … KB, index.html … KB"
```

`--build` ist nötig: Code und Dashboard stecken im Image, ein Neustart allein zeigt weiter die alte Version. Hat sich nur die Oberfläche geändert, genügt `./deploy.sh web publish`; der Collector läuft dann ohne Unterbrechung weiter. `data/` und `.env` bleiben unberührt. Zeigt der Browser noch die alte Seite, einmal ohne Cache neu laden.

## Weboberfläche

`docker compose up -d` startet zusätzlich `bahn-web` auf Port 8080 (nur im Heimnetz, ohne Login, nur lesend). Ist 8080 belegt: `echo WEB_PORT_HOST=8091 > .env` im Projektordner, dann `docker compose up -d` (die `.env` ist nicht versioniert). Sie zeigt:

- Anteil pünktlicher Fahrten (Gegenwert der Problemquote, die im Satz darunter steht) mit Anteilsbalken (unter 4 Min, 4–5 Min, ab 6 Min, Ausfall; Schwelle auf 3, 4 oder 6 Min umschaltbar) und Kennzahlen mit 95-%-Konfidenzintervall (Wilson, ab 5 Messtagen dazu ein vorsichtigeres „nach Tagen“), Filter nach Zeitraum, Richtung, Linie, Schultag/Wochenende, Tageszeit
- Bildfahrplan: jede einzelne Fahrt der letzten 7 Tage der Auswahl nach Uhrzeit und Richtung
- Probleme je Tag (gestapelt: 4–5 Min, ab 6 Min, Ausfall), Wochentrend mit KI-Band, Problemquote je Abfahrtsstunde und je Wochentag, Heatmap Wochentag × Stunde, Verteilung der Verspätungen, Vorlauf von Ausfallmeldungen
- Ausfälle gegen Verkehrsmeldungen der AVG: Anteil mit Meldung, Ursache laut AVG, Ausfälle ohne Meldung, Liste der Meldungen zu den eigenen Linien
- Datenqualität je Tag (Messabdeckung, Soll-Fahrplan vorhanden, vorläufig/endgültig), Hinweise des Betreibers
- Aufbau: Kennzahlen und Verlauf offen, alles Weitere in Klappbereichen, deren Zeile schon das Ergebnis nennt; Links wie `#claims` öffnen ihren Bereich
- Haken „Auswahl auf diesem Gerät merken“: Filter, Schwelle und offene Bereiche bleiben im Browser (`localStorage`, kein Cookie), ohne Haken wird davon nichts gespeichert
- Liste aller Fahrten, letzte Prognose neben der Soll-Zeit, mit Prognoseverlauf T‑30…T‑2 und zugeordneter AVG-Meldung, sortier- und filterbar, CSV-Download der Auswahl

**Öffentliche Fassung** (`publish.py`, Container `bahn-publish`): lädt alle 5 Min per FTPS zwei Dateien hoch, `index.html` (das Dashboard, lädt die Daten nach) und `data.json` (derselbe Datensatz wie `/api/data`, ab Messbeginn, nur Fahrten bis 5 Min vor jetzt). Ziel ist ein Ordner, den der Webserver unter `/kvv/` ausliefert. Jede Datei geht erst als `*.tmp` hoch und wird dann umbenannt. Zugang in der `.env` (`KVV_FTP_USER=…`, `KVV_FTP_PASS='…'`, Passwort in einfachen Anführungszeichen, falls es `$` enthält); ohne Zugang bleibt der Dienst untätig. Gab es seit 30 Min keinen erfolgreichen Abruf, lädt der Dienst nichts hoch: Die Seite altert dann sichtbar, und ein Alarm auf das `Last-Modified` von `data.json` meldet den Ausfall der ganzen Kette. Einmal von Hand: `docker compose run --rm publish python publish.py --once`, nur lokal ansehen: `… python publish.py --out /data/public`.

Für Weitergabe (Gemeinde, Ministerium) ohne Server: `docker compose run --rm web python web.py --export /data/reports/dashboard.html --from 2026-12-16 --to 2027-01-13` erzeugt eine einzelne HTML-Datei mit eingebetteten Daten.

## Nachrechnung (Replay)

`python replay.py --from … --to …` baut die Datenbank aus den Rohdaten über denselben Code-Pfad neu auf und vergleicht jede Fahrt und jede Messlücke. Der Wochenbericht macht das automatisch (`--verify`) und nennt das Ergebnis unter „Datenqualität“; bei Abweichung wird keine Mail verschickt. Soll-Fahrpläne werden seit dieser Version ebenfalls als Rohdaten archiviert; für ältere Tage übernimmt das Replay sie aus der DB und sagt das. Die Verkehrsmeldungen spielt das Replay immer ab der ersten Ticker-Datei ein, weil Meldungen oft wochenlang gelten und der Vorlauf am ersten Abruf hängt; unveränderte Seiten werden dabei nur einmal geparst.

## Sicherung und Wiederherstellung

Die Daten liegen per Bind Mount in `./data` auf dem Host; Neustart, Rebuild und `docker compose down` lassen sie unberührt. Gefährlich sind nur `git clean -fdx` (löscht das ignorierte `data/`) und das Löschen des Projektordners. Zu sichern sind vor allem `data/raw/` (ZFS-Snapshot des Datasets plus eine Kopie außerhalb der NAS): Die Datenbank lässt sich daraus vollständig neu bauen.

Neuaufbau, z. B. nach Verlust oder Beschädigung von `bahn.sqlite`:

```bash
docker compose stop
# 2 Minuten warten (Heartbeat des Collectors muss älter als 120 s sein)
docker compose run --rm --no-deps reporter python replay.py --rebuild --install
docker compose up -d
```

`--rebuild` schreibt zuerst `data/bahn.rebuilt.sqlite` und fasst die bestehende DB nicht an. `--install` tauscht erst danach, und nur wenn der Collector seit mindestens 120 s nicht mehr geschrieben hat; die alte DB bleibt als `bahn.sqlite.bak-<Zeitstempel>` liegen. Ohne `--install` lässt sich die neue Datei vorher prüfen. Nicht enthalten sind fehlgeschlagene Abrufe (die haben keine Rohdaten); für die Messlücken zählen ohnehin nur erfolgreiche Abrufe. Die Weboberfläche rechnet ihre Tagesergebnisse beim nächsten Aufruf neu.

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
| `TICKER_LIST_SEC` | `900` | Abruf der AVG-Meldungsliste |
| `TICKER_DETAIL_REFRESH_SEC` / `TICKER_DETAIL_REFRESH_LONG_SEC` | `3600` / `86400` | Detailseite erneut laden: Meldungen bis 30 Std. Gültigkeit / länger (Bauphasen) |
| `AVG_TICKER_URL` | `https://www.avg.info/fahrplan/verkehrsmeldungen.html` | Meldungsseite |
| `PUBLISH_SEC` | `300` | Öffentliche Fassung hochladen (5 Min) |
| `MESSBEGINN` | leer (Compose: `2026-12-16`) | Erster voll gemessener Tag für Dashboard und öffentliche Fassung; der angebrochene Starttag hätte fast nur „unklare“ Fahrten. Rohdaten und Wochenbericht bleiben unberührt |
| `FTP_HOST` / `FTP_PORT` | `ftpserver.capps.dtcloud.de` / `2221` | FTPS-Ziel der öffentlichen Fassung (`FTP_USER`, `FTP_PASS` aus `.env`) |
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
- `tests/test_pipeline.py`: Lücke über Mitternacht/Wochengrenze, Tagespartitionen == Gesamtzeitraum, Replay (identisch, manipulierte DB, fehlende Rohdaten), Wilson-Referenzwerte, Intervall nach Tagen.
- `tests/test_web.py`: API, Fehlerfälle, sicheres Einbetten im Export.
- `tests/test_publish.py`: öffentliche Fassung (nur abgefahrene Fahrten, Seite lädt Daten nach, Upload atomar per `.tmp` + Umbenennen).
- `tests/test_ticker.py`: Parser gegen echte AVG-Seiten vom 16.12.2026 (`tests/fixtures/avg_*.html`), Ursachen-Stichwörter, Abrufpolitik, Zuordnung (Zug, Linie, keine, keine Daten, Meldung nach Abfahrt), Meldung ändert nie die Einstufung, Replay inkl. Vorlauf über Tagesgrenzen, Migration alter DBs.
- `tests/synth.py`: synthetische EFA-Antworten und AVG-Seiten über den echten Ingest-Pfad (Rohdaten → DB).

Bei jedem Pull Request und auf `main` laufen Unit- und Browser-Tests auf GitHub (`.github/workflows/tests.yml`).

### Browser-Tests (Playwright)

Prüfen die gerenderte Seite auf Desktop und Handy, hell und dunkel: Darstellung, Achsenbeschriftung, leere Stunden, Diagrammwerte gegen die Quelle (nachgerechnet mit `report.agg_row`), Animation beim Hereinscrollen, Konsole, Alter der Daten, schneller Filterwechsel. Node wird nur dafür gebraucht, nicht im Betrieb.

```bash
cd e2e && npm ci && npx playwright install chromium
npm test                  # synthetische Messung, ohne Netz
npm run test:nas          # NAS (Port 8091)
npm run test:live         # öffentliche Seite, Sollwerte von der NAS (nur im Heimnetz)
python3 mutants.py        # Gegenprobe: baut je Anforderung einen Fehler ein, der passende Test muss anschlagen
```

Screenshots liegen danach in `e2e/shots/`. Der User-Agent enthält „bot“, damit die Läufe in Grafana nicht als Besucher zählen.

## Bekannte Grenzen

- Die Verspätung ist die **letzte Prognose**, keine gemessene Ist-Abfahrt. Das steht auch im Bericht.
- Der EFA-Endpunkt ist inoffiziell und kann sich ändern. Stabile Alternative: EFA-JSON/TRIAS von MobiData BW (Zugang prüfen).
- Einen Ausfall kennzeichnet das System mit `TRIP_CANCELLED` (ganze Fahrt) oder `DEPARTURE_CANCELLED` im Feld `realtimeStatus` (nur der Halt in Jöhlingen, z. B. bei Umleitung oder Teilausfall). Beides zählt als Ausfall, weil in Jöhlingen niemand einsteigen kann. `delay=-9999` ohne Kennzeichen zählt nicht; in den Rohdaten vom 15. bis 22.12.2026 kam das nie vor. Werte von `realtimeTripStatus` werden in `status_seen` gezählt und im Bericht aufgelistet.
- Jöhlingen West wird bewusst nicht erfasst (rund 500 m entfernt, gerade Strecke).
- Die AVG-Meldungsseite ist HTML ohne Schnittstelle. Baut die AVG sie um, protokolliert `ticker_polls` Fehl-Abrufe („Seitenstruktur unbekannt“) statt leerer Listen, und der Bericht nennt die Abrufquote unter „Datenqualität“. Eine Meldung zur Zugnummer kann einen Teilausfall auf einem anderen Abschnitt meinen; solche Fahrten bleiben `gefahren` und werden gesondert gezählt.

Siehe auch `docs/DESIGN.md` (Entscheidungen, Schwächen, Roadmap) und `CLAUDE.md`.
