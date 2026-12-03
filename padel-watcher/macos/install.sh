#!/bin/bash
# Richtet den Padel-Watcher als launchd-Dienst (LaunchAgent) für den angemeldeten Benutzer ein.
# Startet automatisch beim Login, wird bei Absturz neu gestartet.
#
#   ./macos/install.sh            installieren / aktualisieren
#   ./macos/install.sh uninstall  entfernen
set -euo pipefail

LABEL="de.padel-watcher"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PY="$DIR/.venv/bin/python"

if [[ "${1:-}" == "uninstall" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Dienst entfernt."
  exit 0
fi

[[ -x "$PY" ]] || { echo "Fehlt: $PY – zuerst venv anlegen (siehe README)."; exit 1; }
[[ -f "$DIR/config.toml" ]] || { echo "Fehlt: $DIR/config.toml"; exit 1; }
"$PY" -c 'import playwright' 2>/dev/null || { echo "Playwright fehlt: pip install -r requirements.txt"; exit 1; }

ENV_XML=""
if [[ -n "${NTFY_TOPIC:-}" ]]; then
  ENV_XML="<key>EnvironmentVariables</key><dict><key>NTFY_TOPIC</key><string>${NTFY_TOPIC}</string></dict>"
elif grep -q 'topic *= *"env:NTFY_TOPIC"' "$DIR/config.toml"; then
  echo "Hinweis: config.toml liest das Topic aus NTFY_TOPIC, die Variable ist aber nicht gesetzt."
  echo "         Entweder 'export NTFY_TOPIC=...' und erneut ausführen, oder das Topic direkt in config.toml eintragen."
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$DIR/padel_watcher.py</string>
    <string>-c</string><string>$DIR/config.toml</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  $ENV_XML
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>StandardOutPath</key><string>$DIR/watcher.log</string>
  <key>StandardErrorPath</key><string>$DIR/watcher.log</string>
</dict>
</plist>
EOF
chmod 600 "$PLIST"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Dienst läuft. Log: tail -f $DIR/watcher.log"
echo "Stoppen/Entfernen: $0 uninstall"
