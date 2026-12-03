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

## Betrieb auf der Synology (empfohlen)

Bei jedem Push auf `main` testet GitHub Actions den Code, baut das Docker-Image und legt es unter `ghcr.io/ebse/padel-watcher:latest` ab. Die Synology lädt nur noch dieses fertige Image herunter.

### Einmalig: Zugang zur GitHub-Registry
Das Image ist privat. Die Synology braucht deshalb einen Lesezugang:
1. GitHub → Settings → Developer settings → Personal access tokens → **Tokens (classic)** → *Generate new token*, nur das Recht **`read:packages`**, Ablaufdatum nach Wahl.
2. Synology **Container Manager → Registry → Einstellungen → Hinzufügen**: Name `ghcr`, URL `https://ghcr.io`, Benutzername `ebse`, Passwort = das Token.
   Alternativ per SSH: `sudo docker login ghcr.io -u ebse` und das Token als Passwort eingeben.

### Einrichten
1. In der **File Station** den Ordner `docker/padel-watcher/data` anlegen.
2. `synology/docker-compose.yml` nach `docker/padel-watcher/` kopieren.
3. `config.example.toml` als `docker/padel-watcher/data/config.toml` ablegen. Das ntfy-Topic **direkt** eintragen (`topic = "padel-…"`) statt `env:NTFY_TOPIC`.
4. **Container Manager → Projekt → Erstellen**: Name `padel-watcher`, Pfad `/docker/padel-watcher`, Quelle „vorhandene docker-compose.yml verwenden“ → Fertig.
5. Unter **Container → padel-watcher → Protokoll** sollte nach etwa einer Minute „HTTP-Abruf wird blockiert – wechsle auf Browser“ und danach „… passende freie Slots …“ erscheinen. Nach rund 5 Minuten zeigt der Container den Status **gesund**.

### Updates
Neue Version gepusht → **Container Manager → Projekt → padel-watcher → Aktion → Erstellen** (lädt das neue Image und startet den Container neu).
Per SSH: `cd /volume1/docker/padel-watcher && sudo docker compose pull && sudo docker compose up -d`.

### Selbstüberwachung
- **Warn-Push:** Schlagen 5 Durchläufe in Folge fehl (ca. 10 Minuten), kommt „⚠️ Padel-Watcher gestört“, sobald es wieder läuft „✅ läuft wieder“. Die Schwelle stellst Du mit `alert_after_failures` ein.
- **Docker-Healthcheck:** Der Container gilt als *ungesund*, wenn die Prüfschleife hängt oder die Abfragen dauerhaft fehlschlagen. Das siehst Du direkt im Container Manager.

## Weitere Betriebsarten

**Docker Compose (beliebiger Linux-Rechner mit normalem Internetanschluss)**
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

**Nicht geeignet:** Cloud-Server (Playtomic blockiert Rechenzentrums-IPs) und GitHub Actions als Zeitplan (höchstens alle 5 Minuten, oft verspätet).

## Konfiguration (Auszug)

| Schlüssel | Bedeutung |
|---|---|
| `general.interval_seconds` | Prüfintervall im `run`-Modus (Standard 120) |
| `general.days_ahead` | Wie viele Tage im Voraus geprüft werden |
| `general.alert_after_failures` | Warn-Push nach X fehlgeschlagenen Durchläufen in Folge (0 = aus) |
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
