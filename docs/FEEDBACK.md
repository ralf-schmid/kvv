# Rückmeldeformular (feedback.py)

Die öffentliche Seite (`www.ralf-schmid.de/kvv`) ist statisch und kann keine Formulare annehmen.
Darum läuft `feedback.py` als eigener kleiner Container in dtadmin, im bestehenden Stack `webseite`
(das Produkt erlaubt 10 Stacks, sie sind belegt). Das Dashboard zeigt das Formular nur, wenn
`publish.py` mit `FEEDBACK_URL` läuft; lokal (`web.py`) bleibt es ausgeblendet.

Das Kontaktformular der Website (`/contact/`, Repo `ralf-schmid.de`) nutzt denselben Dienst mit `kind: "kontakt"`.
Es hat einen eigenen Betreff und zählt nur als `sent_kontakt`, nicht als KVV-Rückmeldung (`sent`). Die Grenzen
je Absender und Tag gelten für beide Formulare zusammen.

## Schutz gegen Missbrauch

| Maßnahme | Wirkung |
|---|---|
| Empfänger fest (`MAIL_TO`), Betreff fest | Das Formular kann nur dem Betreiber schreiben. Keine Kopie, keine Bestätigungsmail an den Absender. |
| Absenderadresse nur als `Reply-To`, streng geprüft | Keine Header-Injection (Zeilenumbrüche, Kommalisten werden abgewiesen). |
| Signiertes Token, nur einmal gültig, 4 s bis 2 Std. alt | Bots, die sofort absenden oder alte Formulare wiederholen, scheitern. |
| Proof-of-Work (SHA-256, 16 Bit) | Ca. 1 s Rechenzeit im Browser je Nachricht; Massenversand wird teuer. Kein Drittanbieter-Captcha. |
| Lockfeld `website` | Bot bekommt „ok“, es geht nichts raus. |
| Je Absender 5/Std., insgesamt 30/Tag | Begrenzung im Dienst (IP nur gehasht, nur im Speicher; IPv6 je /64); zusätzlich Traefik-Ratenbegrenzung. |
| Origin-Prüfung, nur JSON, max. 16 KB, max. 3 Links | Fremde Seiten und Formular-Spam-Skripte werden abgewiesen. |
| Kein Zugriffsprotokoll | Das Log nennt nur „verarbeitet“ oder den Ablehnungsgrund, nie Inhalt oder IP. |

## Einrichtung (einmalig)

1. **Postfach** in dtadmin → Mailing → `ralf-schmid.de`: `kvv-feedback@ralf-schmid.de` anlegen
   (Passwort erzeugen lassen). SMTP-Host aus den Verbindungsinformationen des Postfachs übernehmen.
2. **Image**: Der Workflow `feedback-image` baut `ghcr.io/ralf-schmid/kvv-feedback:latest` bei jedem Push
   auf `main` und montags neu (Sicherheitsupdates); danach den Container in dtadmin neu ziehen.
   Paket auf GitHub öffentlich stellen oder in dtadmin ein Pull-Secret hinterlegen.
3. **Container** im Stack `webseite` ergänzen:

```json
{
  "image": "ghcr.io/ralf-schmid/kvv-feedback:latest",
  "alias": "feedback",
  "env": [
    {"key": "SMTP_HOST", "value": "<aus den Verbindungsinformationen>", "secret": false},
    {"key": "SMTP_PORT", "value": "465", "secret": false},
    {"key": "SMTP_USER", "value": "kvv-feedback@ralf-schmid.de", "secret": false},
    {"key": "SMTP_PASS", "value": "<Postfach-Passwort>", "secret": true},
    {"key": "FEEDBACK_SECRET", "value": "<64 zufällige Hex-Zeichen>", "secret": true},
    {"key": "MAIL_TO", "value": "mail@ralf-schmid.de", "secret": false},
    {"key": "STATS_TOKEN", "value": "<zufälliger Token für die NAS>", "secret": true},
    {"key": "STATS_FILE", "value": "/data/stats.json", "secret": false}
  ],
  "mounts": [{"name": "feedbackstats", "value": "/data"}],
  "resources": {"limits": {"cpu": "200m", "memory": "64Mi"}, "requests": {"cpu": "10m", "memory": "32Mi"}},
  "healthCheck": {"path": "/healthz", "port": 8080}
}
```

   Domain dazu: `kontakt.ralf-schmid.de` → Alias `feedback`, Port `8080`, mit
   `ingress.traefik.rateLimitAverage: 10`, `rateLimitBurst: 20`. WAF erst `DetectionOnly`, nach einem
   Test `On`.
4. **NAS**: in `.env` `KVV_FEEDBACK_URL=https://kontakt.ralf-schmid.de` setzen, `docker compose up -d publish`.
   Beim nächsten Upload erscheint das Formular.

## Zähler für Grafana

`GET /api/stats` mit `Authorization: Bearer <STATS_TOKEN>` liefert nur Anzahlen je Tag (gesendet je Art,
Ablehnungsgründe, Lockfeld, Formular geladen), keine Inhalte. Ohne `STATS_TOKEN` antwortet der Pfad mit 404.
Abgeholt von `metrics.py` auf der NAS, siehe `docs/GRAFANA.md`.

## Test nach dem Einrichten

```bash
curl -s -H 'Origin: https://www.ralf-schmid.de' https://kontakt.ralf-schmid.de/api/challenge
```

Danach eine echte Nachricht über die Seite schicken. Kommt sie nicht an: Container-Log in dtadmin
ansehen (`abgelehnt (versand)` = SMTP-Problem, z. B. Port aus dem Cluster gesperrt).
