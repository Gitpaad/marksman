#!/usr/bin/env bash
# Marksman im Vordergrund starten und den Browser öffnen (zum Ausprobieren
# oder auf dem eigenen Rechner). Als Dienst, der nach dem Abmelden und nach
# einem Neustart weiterläuft: ./dienst-einrichten.sh
#
# Aufruf im Terminal:  ./start-web.sh
# Doppelklick im Dateimanager öffnet selbst ein Terminalfenster.
#
# Das Zugangstoken liegt neben der Datenbank (marksman.token, nur für den
# Benutzer lesbar) und bleibt über Neustarts gleich. Es geht über die Adresse
# (#token=…) an den Browser, nie als Argument an den Server.
# Port und Datenbank: Umgebungsvariablen MARKSMAN_PORT und MARKSMAN_DB.

cd "$(cd "$(dirname "$0")" && pwd)" || exit 1

# Vom Dateimanager ohne Terminal gestartet: in einem Terminal neu aufmachen,
# sonst verschwindet die Fehlermeldung sofort und der Server läuft unsichtbar.
if [[ -z "${MARKSMAN_IN_TERM:-}" && ! -t 1 ]]; then
    export MARKSMAN_IN_TERM=1
    SCRIPT="$PWD/start-web.sh"
    if command -v x-terminal-emulator >/dev/null 2>&1; then
        exec x-terminal-emulator -e "$SCRIPT"
    elif command -v gnome-terminal >/dev/null 2>&1; then
        exec gnome-terminal -- "$SCRIPT"
    elif command -v konsole >/dev/null 2>&1; then
        exec konsole -e "$SCRIPT"
    elif command -v xfce4-terminal >/dev/null 2>&1; then
        exec xfce4-terminal -e "$SCRIPT"
    elif command -v xterm >/dev/null 2>&1; then
        exec xterm -e "$SCRIPT"
    fi
fi

set -u

PORT="${MARKSMAN_PORT:-6600}"
DB="${MARKSMAN_DB:-$PWD/marksman.db}"
BASIS="http://127.0.0.1:${PORT}/"
URL="${BASIS}"
export PYTHONUNBUFFERED=1

pause() {
    [[ -t 0 ]] || return 0
    echo
    echo "Fenster mit Enter schliessen."
    read -r _ || true
}

if command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
elif command -v python >/dev/null 2>&1; then
    PYTHON=python
else
    echo "Python 3 wurde nicht gefunden. Bitte python3 installieren." >&2
    pause
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))'; then
    echo "Python 3.9 oder neuer nötig ($("$PYTHON" -V 2>&1))." >&2
    pause
    exit 1
fi
if [[ ! "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
    echo "Ungültiger Port '$PORT' (MARKSMAN_PORT)." >&2
    pause
    exit 1
fi

port_belegt() {
    "$PYTHON" -c "
import socket, sys
s = socket.socket()
s.settimeout(0.4)
try:
    s.connect(('127.0.0.1', int(sys.argv[1])))
except OSError:
    raise SystemExit(1)
finally:
    s.close()
" "$PORT"
}

# Antwortet auf dem Port wirklich Marksman? Ein anderer Dienst auf dem Port
# würde sonst im Browser geöffnet, als wäre er Marksman.
ist_marksman() {
    "$PYTHON" -c "
import json, sys, urllib.request
oeffner = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with oeffner.open('http://127.0.0.1:' + sys.argv[1] + '/api/health', timeout=2) as antwort:
        daten = json.loads(antwort.read().decode('utf-8'))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if daten.get('app') == 'marksman' and daten.get('status') == 'ready' else 1)
" "$PORT"
}

browser_oeffnen() {
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL" >/dev/null 2>&1 || true
    elif command -v open >/dev/null 2>&1; then
        open "$URL" >/dev/null 2>&1 || true
    fi
}

# Token: das des eingerichteten Dienstes, sonst das neben der Datenbank.
token_lesen() {
    local env_datei="${XDG_CONFIG_HOME:-$HOME/.config}/marksman/dienst.env"
    local datei="$(dirname "$DB")/marksman.token"
    if [[ -r "$env_datei" ]]; then
        sed -n 's/^MARKSMAN_TOKEN=//p' "$env_datei" | head -n 1
    elif [[ -r "$datei" ]]; then
        head -n 1 "$datei" | tr -d '\r[:space:]'
    fi
}

if port_belegt; then
    if ist_marksman; then
        TOKEN="$(token_lesen)"
        [[ -z "$TOKEN" ]] || URL="${BASIS}#token=${TOKEN}"
        echo "Auf Port ${PORT} läuft Marksman bereits. Browser wird geöffnet."
        browser_oeffnen
        pause
        exit 0
    fi
    echo "Port ${PORT} ist von einem anderen Dienst belegt. Diesen beenden oder" >&2
    echo "Marksman mit einem anderen Port starten:" >&2
    echo "  MARKSMAN_PORT=6601 ./start-web.sh" >&2
    pause
    exit 1
fi

# Token anlegen wie der Server (load_or_create_token), damit die Adresse schon
# vor dem Start feststeht.
TOKEN="$(MARKSMAN_DB="$DB" "$PYTHON" -c "
import os, sys
sys.path.insert(0, os.getcwd())
import server
ordner = os.path.dirname(os.path.abspath(os.environ['MARKSMAN_DB']))
os.makedirs(ordner, exist_ok=True)
print(server.load_or_create_token(os.path.join(ordner, 'marksman.token')))
")" || {
    echo "Das Zugangstoken konnte nicht angelegt werden." >&2
    pause
    exit 1
}
URL="${BASIS}#token=${TOKEN}"

echo
echo "Marksman"
echo "  Adresse   : ${BASIS}"
echo "  Token     : ${TOKEN}"
echo "  Datenbank : ${DB}"
echo
echo "Beenden mit Strg+C."
echo

# Browser kurz verzögert öffnen, damit der Server Zeit zum Start hat.
(sleep 2 && browser_oeffnen) &

# Token über die Umgebung, nicht als Argument: die Prozessliste ist auf einem
# Mehrbenutzer-Host für alle lesbar, die Umgebung eines Prozesses nicht.
# Die Startmeldung des Servers (mit Token) steht oben schon.
MARKSMAN_TOKEN="${TOKEN}" MARKSMAN_DB="$DB" "$PYTHON" server.py \
    --host 127.0.0.1 --port "${PORT}" >/dev/null
status=$?
if [[ "$status" -ne 0 && "$status" -ne 130 ]]; then
    echo "Start fehlgeschlagen (Ende ${status})." >&2
    pause
fi
exit "$status"
