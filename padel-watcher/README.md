# Padel-Watcher

Prüft alle 2 Minuten bei Playtomic, ob in deinen Lieblingsclubs zu den von dir festgelegten Zeiten Padel-Plätze frei werden, und schickt dir dann eine Push-Nachricht aufs Handy.

- **Python ≥ 3.11.** Für den Browser-Modus kommt nur Playwright dazu (`pip install -r requirements.txt && playwright install chromium`).
- **Regeln** pro Wochentag, Startzeit, Spieldauer, Club und Platztyp (indoor/outdoor) oder für ein bestimmtes Datum.
- **Keine Spam-Pushes**: Du bekommst nur neue Slots gemeldet. Wird ein Slot gebucht und danach wieder storniert, kommt erneut eine Push.
- **Robust**: Fällt ein Club bei der Abfrage aus, löst das keinen Fehlalarm aus. Bei HTTP 429/5xx wartet der Job mit Backoff.
- **Push** über [ntfy](https://ntfy.sh) (Standard, kostenlos, ohne Account), Pushover oder Telegram.

## Schnellstart

```bash
python3 --version                             # muss >= 3.11 sein (macOS-Standard ist 3.9 -> brew install python@3.12)
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && playwright install chromium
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

Der Befehl gibt einen fertigen `[[clubs]]`-Block mit allen Plätzen und deren Typ aus.

Bereits eingetragen in `config.example.toml`:

| Club | Slug | tenant_id | Plätze |
|---|---|---|---|
| Halle 11, Berg | `tennishalle-berg` | `a8b0e7b9-7db0-4c45-8569-28bf775e9208` | 6× indoor, 1× roofed outdoor (Kalthalle) |
| Padelmotion, Weingarten | `padelmotion` | `a51996c7-343f-4ff5-b6c9-902fbf06ba7a` | 4× indoor |

## Datenquelle

Der Job liest die Daten genauso wie die Playtomic-Website im Browser:

- **Plätze, Zeitzone, Öffnungszeiten:** stehen im HTML der Club-Seite (`playtomic.com/clubs/<slug>`).
- **Freie Slots:** `playtomic.com/api/clubs/availability?tenant_id=…&date=YYYY-MM-DD&sport_id=PADEL`. Diesen Endpunkt ruft die Club-Seite selbst auf. Er liefert `[{resource_id, start_date, slots: [{start_time, duration, price}]}]` mit Zeiten in UTC; der Job rechnet sie in die Zeitzone des Clubs um.

Playtomic schützt diesen Endpunkt mit einer Web-Firewall (CloudFront), die Abrufe ohne Browser blockiert. Deshalb gibt es zwei Modi (`general.source`):

| Modus | Funktionsweise |
|---|---|
| `http` | Direkter Abruf mit den Headern eines normalen Browsers. Schlank, wird aber unter Umständen geblockt. |
| `browser` | Ein echter Chromium öffnet die Club-Seite und ruft die Verfügbarkeit aus der Seite heraus ab, wie es deren eigenes JavaScript tut. Die Sitzung bleibt offen und wird alle `refresh_minutes` neu geladen. |
| `auto` (Standard) | Probiert zuerst `http` und wechselt nach dem ersten 403 für die restliche Laufzeit auf `browser`. |

Wird auch der Browser im Hintergrund (headless) geblockt, hilft oft `[browser] headless = false` (sichtbares Fenster) oder `channel = "chrome"` (Dein installiertes Google Chrome).

Anfragen aus Rechenzentren (Cloud-Server, VPS) werden zusätzlich blockiert. Betreib den Job deshalb über einen normalen Internetanschluss.

**Risiko:** Der Job gibt sich als Browser aus und umgeht damit den Bot-Schutz von Playtomic. Das verstößt sehr wahrscheinlich gegen die Nutzungsbedingungen. Im schlimmsten Fall sperrt Playtomic Deine IP-Adresse. Die Nutzung ist bewusst privat und mit geringer Last ausgelegt: Halte das Intervall bei mindestens 2 Minuten und beschränk die Regeln auf die Tage, die Du wirklich brauchst.

## Betrieb

Der Job braucht einen Rechner, der dauerhaft läuft und über einen normalen Internetanschluss online ist, z. B. ein Raspberry Pi oder ein NAS. Cloud-Server (VPS, Azure, AWS) werden von Playtomic voraussichtlich blockiert, siehe „Datenquelle“.

**Docker (empfohlen)**
```bash
mkdir data && cp config.example.toml data/config.toml   # anpassen
echo "NTFY_TOPIC=padel-xxxxxxxx" > .env
docker compose up -d --build
docker compose logs -f
```

**Mac als Dienst (launchd):** startet beim Login automatisch und wird bei Absturz neu gestartet.
```bash
export NTFY_TOPIC=padel-xxxxxxxx   # oder Topic direkt in config.toml eintragen
./macos/install.sh                 # installieren/aktualisieren
tail -f watcher.log                # Log ansehen
./macos/install.sh uninstall       # entfernen
```
Im Ruhezustand prüft der Mac nicht. Für Dauerbetrieb unter Systemeinstellungen → Batterie/Energie „Automatischen Ruhezustand bei Netzbetrieb verhindern“ aktivieren, oder später auf einen Raspberry Pi umziehen.

**cron** (alternativ; jeder Durchlauf startet den Browser neu, deshalb ist `run` effizienter):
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
| `general.source` | `auto` (Standard), `http` oder `browser` |
| `[browser] headless` / `channel` | Sichtbares Fenster bzw. installiertes Chrome verwenden |
| `general.api_times_are_utc` | Playtomic liefert UTC (aus dem Website-Code verifiziert) |
| `[[watch]] weekdays/from/to` | Wochentage und Zeitfenster für den **Start** des Slots |
| `[[watch]] end_by` | Spielende spätestens, z. B. `"19:00"` |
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
