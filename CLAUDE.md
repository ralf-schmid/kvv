# CLAUDE.md – kvv

Pünktlichkeitsmonitor für die Bahn in Jöhlingen (KVV-ID 7001531). Ziel: nachprüfbare Statistik für Beschwerden bei AVG, Gemeinde, Landkreis und Verkehrsministerium. Betreiber: Ralf (duzen, Deutsch, englische Fachbegriffe im Original).

## Befehle
- Tests: `python3 -m unittest discover -s tests -v`
- Livetest gegen KVV (nur wo das Netz es erlaubt, z. B. auf der NAS): `python probe.py`
- Bericht: `python report.py --from YYYY-MM-DD --to YYYY-MM-DD` (Intervall `[from, to)`, lokale Tage)
- Betrieb: `docker compose up -d`; Daten liegen in `./data` (nicht committen)

## Architektur
`common.py` (Parser, DB-Schema) · `collector.py` (Abruf, Rohdaten, Soll-Snapshot) · `report.py` (Klassifikation, Kennzahlen, HTML/CSV, Mail) · `run_reports.py` (Wochenplanung). Details: `docs/DESIGN.md`.

## Regeln für Änderungen
- Nur Python-Standardbibliothek (plus `tzdata`). Keine neuen Abhängigkeiten ohne Grund.
- Zeiten sind intern Epoch-Sekunden; Anzeige und Tagesgrenzen immer `Europe/Berlin`.
- Rohdaten (`data/raw`) sind unveränderlich. Nie nachträglich korrigieren.
- Die Klassifikation (`classify` in `report.py`) ist die Grundlage von Beschwerden: Messlücken dürfen nie als Ausfall zählen. Jede Änderung an Kategorien oder Schwellen braucht einen Test in `tests/simulate.py` und Anpassung der Methodik im Bericht.
- Bericht benennt Grenzen offen (Prognose ≠ Ist). Keine Formulierungen, die mehr behaupten als die Daten belegen.
- Keine personenbezogenen Daten speichern.
- Der EFA-Endpunkt ist inoffiziell: nicht schneller als alle 30 s abfragen, User-Agent beibehalten.
- Offen: genaues Ausfall-Flag des Systems (`realtimeTripStatus`). Nach dem ersten echten Ausfall `status_seen` prüfen und `_is_cancelled` in `common.py` samt Fixture/Test schärfen.
- Aus der Cloud-Sandbox ist `kvv.de`/`projekte.kvv-efa.de` gesperrt: Livetests nur auf der NAS oder im Browser des Nutzers.
