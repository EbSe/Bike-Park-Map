# Padel-Watcher

Prüft alle 2 Minuten bei Playtomic, ob in deinen Lieblingsclubs zu den von dir festgelegten Zeiten Padel-Plätze frei werden, und schickt dir dann eine Push-Nachricht aufs Handy.

- **Keine Abhängigkeiten**: läuft mit Python ≥ 3.11 und braucht nur die Standardbibliothek.
- **Regeln** pro Wochentag, Startzeit, Spieldauer, Club und Platztyp (indoor/outdoor) oder für ein bestimmtes Datum.
- **Keine Spam-Pushes**: Du bekommst nur neue Slots gemeldet. Wird ein Slot gebucht und danach wieder storniert, kommt erneut eine Push.
- **Robust**: Fällt ein Club bei der Abfrage aus, löst das keinen Fehlalarm aus. Bei HTTP 429/5xx wartet der Job mit Backoff.
- **Push** über [ntfy](https://ntfy.sh) (Standard, kostenlos, ohne Account), Pushover oder Telegram.

## Schnellstart

```bash
cp config.example.toml config.toml            # Clubs + Regeln eintragen
export NTFY_TOPIC="padel-$(openssl rand -hex 6)"; echo $NTFY_TOPIC

python3 padel_watcher.py find-clubs --lat 48.137 --lon 11.575 --radius-km 15   # tenant_ids finden
python3 padel_watcher.py test-notify          # Push testen
python3 padel_watcher.py check                # Zeigt passende freie Slots an, ohne Push
python3 padel_watcher.py run                  # Dauerbetrieb, prüft alle 120 s
```

**Handy einrichten:** Installiere die ntfy-App (iOS/Android), tippe auf „+“ und abonniere den Topic-Namen aus `NTFY_TOPIC`. Wer den Namen kennt, kann die Nachrichten mitlesen. Nimm deshalb einen langen Zufallsnamen.

## Club-ID (`tenant_id`) finden

1. `find-clubs` mit den Koordinaten deines Wohnorts, optional mit `--name "Padel"` gefiltert.
2. Alternativ: Öffne den Club auf playtomic.com, rufe die Entwicklertools auf (Netzwerk-Tab) und suche nach `tenant_id`.

## Betrieb

Der Job braucht einen Rechner, der dauerhaft läuft und ins Internet kommt, z. B. ein Raspberry Pi, ein NAS, ein kleiner VPS oder eine Azure Container App.

**Docker (empfohlen)**
```bash
mkdir data && cp config.example.toml data/config.toml   # anpassen
echo "NTFY_TOPIC=padel-xxxxxxxx" > .env
docker compose up -d --build
docker compose logs -f
```

**cron** (alternativ, ohne Docker; cron kann höchstens minütlich starten):
```
*/2 * * * * cd /opt/padel-watcher && /usr/bin/python3 padel_watcher.py once >> watcher.log 2>&1
```

**GitHub Actions eignet sich nicht.** Ein Schedule läuft dort höchstens alle 5 Minuten und startet unter Last oft deutlich verspätet.

## Konfiguration (Auszug)

| Schlüssel | Bedeutung |
|---|---|
| `general.interval_seconds` | Prüfintervall im `run`-Modus (Standard 120) |
| `general.days_ahead` | Wie viele Tage im Voraus geprüft werden |
| `general.active_hours` | Nur in diesem Zeitfenster prüfen, z. B. `"07:00-23:00"` |
| `general.min_lead_minutes` | Slots ignorieren, die zu kurzfristig beginnen |
| `general.api_times_are_utc` | Playtomic liefert UTC. Nur umstellen, wenn `check` verschobene Zeiten zeigt |
| `[[watch]] weekdays/from/to` | Wochentage und Zeitfenster für den **Start** des Slots |
| `[[watch]] durations` | z. B. `[90]` |
| `[[watch]] court_types` | `["indoor"]` / `["outdoor"]` |
| `[[watch]] clubs` | Regel nur auf bestimmte Clubs anwenden (Name oder tenant_id) |
| `[[watch]] dates` | Konkrete Daten statt Wochentagen |

Secrets kannst du überall als `"env:VARIABLE"` angeben. Sie werden dann aus den Umgebungsvariablen gelesen.

## Tests

```bash
python3 -m unittest -v
```

## Hinweise

- Der Job nutzt dieselbe öffentliche, aber **inoffizielle** API wie die Playtomic-Web-App. Sie ist nicht dokumentiert und kann sich ohne Vorankündigung ändern. Prüf nach dem Einrichten einmal mit `check`, ob die angezeigten Slots mit der App übereinstimmen.
- Die Last ist gering: Pro Durchlauf gibt es eine Anfrage je Club und relevantem Tag, und Tage ohne passende Regel werden ausgelassen. Halte das Intervall trotzdem nicht unter 2 Minuten und beachte die Nutzungsbedingungen von Playtomic.
- Der Job sucht nur und **bucht nicht automatisch**. Gebucht wird weiter in der App.
