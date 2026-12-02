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

python3 padel_watcher.py club-info https://playtomic.com/clubs/padelmotion     # tenant_id + Plätze
python3 padel_watcher.py test-notify          # Push testen
python3 padel_watcher.py check                # Zeigt passende freie Slots an, ohne Push
python3 padel_watcher.py run                  # Dauerbetrieb, prüft alle 120 s
```

**Handy einrichten:** Installiere die ntfy-App (iOS/Android), tippe auf „+“ und abonniere den Topic-Namen aus `NTFY_TOPIC`. Wer den Namen kennt, kann die Nachrichten mitlesen. Nimm deshalb einen langen Zufallsnamen.

## Club-ID (`tenant_id`) finden

Öffne den Club auf playtomic.com und übergib die URL an `club-info`:

```bash
python3 padel_watcher.py club-info https://playtomic.com/clubs/tennishalle-berg
```

Der Befehl gibt einen fertigen `[[clubs]]`-Block mit allen Plätzen und deren Typ aus. Alternativ sucht `find-clubs --lat … --lon …` Clubs in der Umgebung; das läuft über api.playtomic.io.

Bereits eingetragen in `config.example.toml`:

| Club | Slug | tenant_id | Plätze |
|---|---|---|---|
| Halle 11, Berg | `tennishalle-berg` | `a8b0e7b9-7db0-4c45-8569-28bf775e9208` | 6× indoor, 1× roofed outdoor (Kalthalle) |
| Padelmotion, Weingarten | `padelmotion` | `a51996c7-343f-4ff5-b6c9-902fbf06ba7a` | 4× indoor |

## Datenquelle

Der Job liest die Daten genauso wie die Playtomic-Website im Browser:

- **Plätze, Zeitzone, Öffnungszeiten:** stehen im HTML der Club-Seite (`playtomic.com/clubs/<slug>`).
- **Freie Slots:** `playtomic.com/api/clubs/availability?tenant_id=…&date=YYYY-MM-DD&sport_id=PADEL`. Diesen Endpunkt ruft die Club-Seite selbst auf. Als Fallback dient `api.playtomic.io/v1/availability`.
- **Format:** Beide Quellen liefern `[{resource_id, start_date, slots: [{start_time, duration, price}]}]`. Die Zeiten sind UTC und werden in die Zeitzone des Clubs umgerechnet, genau wie im Website-Code.

**Wichtig:** Playtomic sperrt per Web-Firewall (CloudFront) Anfragen aus Rechenzentren, z. B. aus Cloud-Umgebungen. Der Job sollte deshalb über einen normalen Internetanschluss laufen (zu Hause, im Büro). Antwortet er mit „von der Web-Firewall (CloudFront) blockiert“, liegt das an der IP-Adresse und nicht am Code.

## Betrieb

Der Job braucht einen Rechner, der dauerhaft läuft und über einen normalen Internetanschluss online ist, z. B. ein Raspberry Pi oder ein NAS. Cloud-Server (VPS, Azure, AWS) werden von Playtomic voraussichtlich blockiert, siehe „Datenquelle“.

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
| `general.source` | `auto` (Website, dann API), `web` oder `api` |
| `general.api_times_are_utc` | Playtomic liefert UTC (aus dem Website-Code verifiziert) |
| `[[watch]] weekdays/from/to` | Wochentage und Zeitfenster für den **Start** des Slots |
| `[[watch]] durations` | z. B. `[90]` |
| `[[watch]] court_types` | `["indoor"]`, `["outdoor"]`, `["roofed outdoor"]` |
| `[[watch]] clubs` | Regel nur auf bestimmte Clubs anwenden (Name oder tenant_id) |
| `[[watch]] dates` | Konkrete Daten statt Wochentagen |

Secrets kannst du überall als `"env:VARIABLE"` angeben. Sie werden dann aus den Umgebungsvariablen gelesen.

## Tests

```bash
python3 -m unittest -v
```

## Hinweise

- Die genutzten Endpunkte sind nicht offiziell dokumentiert und können sich ohne Vorankündigung ändern. Prüf nach dem Einrichten einmal mit `check`, ob die angezeigten Slots mit der App übereinstimmen.
- Die Last ist gering: Pro Durchlauf gibt es eine Anfrage je Club und relevantem Tag, und Tage ohne passende Regel werden ausgelassen. Halte das Intervall trotzdem nicht unter 2 Minuten und beachte die Nutzungsbedingungen von Playtomic.
- Der Job sucht nur und **bucht nicht automatisch**. Gebucht wird weiter in der App.
