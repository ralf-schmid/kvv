# CLAUDE.md – kvv

Pünktlichkeitsmonitor für die Bahn in Jöhlingen (KVV-ID 7001531). Ziel: nachprüfbare Statistik für Beschwerden bei AVG, Gemeinde, Landkreis und Verkehrsministerium. Betreiber: Ralf (duzen, Deutsch, englische Fachbegriffe im Original).

## Befehle
- Tests: `python3 -m unittest discover -s tests -v`
- Browser-Tests: `cd e2e && npm test`. Beides läuft auch bei jedem PR (`.github/workflows/tests.yml`).
- Livetest gegen KVV (nur wo das Netz es erlaubt, z. B. auf der NAS): `python probe.py`
- Bericht: `python report.py --from YYYY-MM-DD --to YYYY-MM-DD [--verify]` (Intervall `[from, to)`, lokale Tage)
- Nachrechnung aus Rohdaten: `python replay.py --from … --to …`
- DB komplett aus Rohdaten neu bauen: `python replay.py --rebuild [--install]` (`--install` nur bei gestopptem Collector)
- Weboberfläche: `python web.py` (Port 8080) oder `python web.py --export datei.html --from … --to …`
- Deploy vom Mac nach dem Merge auf `main`: `./deploy.sh [dienst …]`; nur prüfen, ändert nichts: `./deploy.sh --check [dienst …]`
- NAS: `ssh atlas-ugreen`, Projekt in `/mnt/apps/docker/kvv`, Docker dort nur mit `sudo -n docker …` (geht ohne Passwort). Befehle für Ralf immer mit `ssh atlas-ugreen '…'` davor, der Run-Button startet sie auf dem Mac.
- Daten liegen in `./data` (nicht committen)

## Architektur
`common.py` (Parser, DB-Schema) · `collector.py` (Abruf, Rohdaten, Soll-Snapshot, `ingest` = einziger Weg Rohdaten → DB) · `report.py` (Klassifikation, Kennzahlen, Wilson-KI, HTML/CSV, Mail) · `replay.py` (DB aus Rohdaten neu bauen, vergleichen) · `gold.py` (klassifizierte Fahrten je Tag) · `ticker.py` (Verkehrsmeldungen der AVG archivieren und Fahrten zuordnen) · `web.py` + `web/dashboard.html` (Oberfläche) · `publish.py` (öffentliche Fassung per FTPS) · `feedback.py` (Rückmeldeformular, eigener Container in dtadmin, siehe `docs/FEEDBACK.md`) · `metrics.py` + `grafana/` (Kennzahlen nach InfluxDB, Grafana-Dashboard, siehe `docs/GRAFANA.md`) · `run_reports.py` (Wochenplanung). Details: `docs/DESIGN.md`.

## Regeln für Änderungen
- Nur Python-Standardbibliothek (plus `tzdata`). Keine neuen Abhängigkeiten ohne Grund.
- Zeiten sind intern Epoch-Sekunden; Anzeige und Tagesgrenzen immer `Europe/Berlin`.
- Rohdaten (`data/raw`) sind unveränderlich. Nie nachträglich korrigieren.
- Die Klassifikation (`classify` in `report.py`) ist die Grundlage von Beschwerden: Messlücken dürfen nie als Ausfall zählen. Jede Änderung an Kategorien oder Schwellen braucht einen Test in `tests/simulate.py` und Anpassung der Methodik im Bericht (und in `web/dashboard.html`). Jede Änderung an `classify`/`build` erhöht `CLASSIFY_VERSION`, sonst zeigt die Weboberfläche alte Ergebnisse.
- Grafana rechnet nicht selbst: `metrics.py` nutzt `gold` und `report.agg_row`/`avg_row`; Quoten über Zeiträume aus Summen der Zähler. Das Dashboard-JSON nur über `grafana/build_dashboard.py` ändern.
- Dashboard und Bericht müssen dieselben Zahlen liefern: Aggregation in `dashboard.html` (`agg`, `wilson`, `wilsonTage`, `avgAgg`, `avgLabel`) spiegelt `agg_row`/`wilson`/`wilson_tage`/`avg_row`/`avg_label` in `report.py`.
- Verspätungsschwelle: `SCHWELLE` in `report.py` und `setLimit(4)` in `dashboard.html` müssen gleich sein, ebenso die Titel in `grafana/build_dashboard.py`. Liniennamen immer über `common.linie` (RE 45 = RB45).
- AVG-Meldungen (`ticker.py`) annotieren nur, sie ändern nie die Einstufung einer Fahrt. Züge der DB (RB/RE 45) nie mit AVG-Meldungen abgleichen, ihr Grund kommt im Wortlaut aus der KVV-Auskunft (`obs.grund`). Bei der S4 steht dieser Hinweis zusätzlich neben der AVG-Meldung und ersetzt sie nie. Unbekannte Seitenstruktur ist ein Fehl-Abruf, nie „keine Meldung“. avg.info nicht öfter als alle 15 Min abfragen (Liste), Details nur bei Änderung bzw. stündlich.
- Bericht benennt Grenzen offen (Prognose ≠ Ist). Keine Formulierungen, die mehr behaupten als die Daten belegen.
- Keine personenbezogenen Daten speichern. Nutzungsstatistik nur aus dem anonymisierten nginx-Log (gekürzte IP), IP und User-Agent landen nie in `nutzung.sqlite`; Logdateien auf dem Server nach der Auswertung löschen. Das Rückmeldeformular schickt nur an die feste Adresse `MAIL_TO`, nie an eine Adresse aus dem Formular (keine Kopie, keine Bestätigung).
- Der EFA-Endpunkt ist inoffiziell: nicht schneller als alle 30 s abfragen, User-Agent beibehalten.
- Ausfall-Kennzeichen des Systems: `TRIP_CANCELLED` (ganze Fahrt) oder `DEPARTURE_CANCELLED` in `realtimeStatus` (Halt in Jöhlingen entfällt). `delay=-9999` allein ist keins.
- Aus der Cloud-Sandbox ist `kvv.de`/`projekte.kvv-efa.de` gesperrt: Livetests nur auf der NAS oder im Browser des Nutzers. `www.avg.info` ist erreichbar.

Build a self-healing delivery workflow for this repo. First read the existing Playwright suite, CI config and deployment docs, then show me a short plan. After I approve it: 1) Write failing tests for the next feature I describe, covering desktop, mobile widths, dark mode and a fallback-font environment like Linux CI. 2) Implement until all tests pass, without weakening or skipping any test. 3) Add data freshness checks that query each data source and fail if a Grafana panel would be empty, a series has duplicate rows, or the newest data point is older than its expected interval. 4) Open a PR, watch CI, and diagnose and fix any failures. 5) After I merge, verify the live deployment, including that the running container was actually replaced, and report the evidence for each check. Stop and ask me before any destructive action or credential change. Finally, document the workflow in CLAUDE.md so that future sessions follow it by default.