#!/usr/bin/env bash
# Start Marksman in the foreground and open the browser (to try it out or on
# your own machine). As a service that keeps running after logout and after a
# reboot: ./service-install.sh
#
# Usage in a terminal:  ./start-web.sh
# A double click in the file manager opens a terminal window by itself.
#
# The access token is stored next to the database (marksman.token, readable
# only by the user) and stays the same across restarts. It goes to the
# browser via the address (#token=...), never as an argument to the server.
# Port and database: environment variables MARKSMAN_PORT and MARKSMAN_DB.

cd "$(cd "$(dirname "$0")" && pwd)" || exit 1

# Started from the file manager without a terminal: reopen in a terminal,
# otherwise error messages vanish at once and the server runs invisibly.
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
BASE="http://127.0.0.1:${PORT}/"
URL="${BASE}"
export PYTHONUNBUFFERED=1

pause() {
    [[ -t 0 ]] || return 0
    echo
    echo "Press Enter to close the window."
    read -r _ || true
}

if command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
elif command -v python >/dev/null 2>&1; then
    PYTHON=python
else
    echo "Python 3 not found. Please install python3." >&2
    pause
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))'; then
    echo "Python 3.9 or newer required ($("$PYTHON" -V 2>&1))." >&2
    pause
    exit 1
fi
if [[ ! "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
    echo "Invalid port '$PORT' (MARKSMAN_PORT)." >&2
    pause
    exit 1
fi

port_in_use() {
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

# Is it really Marksman answering on the port? Otherwise another service would
# be opened in the browser as if it were Marksman.
is_marksman() {
    "$PYTHON" -c "
import json, sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open('http://127.0.0.1:' + sys.argv[1] + '/api/health', timeout=2) as response:
        data = json.loads(response.read().decode('utf-8'))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if data.get('app') == 'marksman' and data.get('status') == 'ready' else 1)
" "$PORT"
}

open_browser() {
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL" >/dev/null 2>&1 || true
    elif command -v open >/dev/null 2>&1; then
        open "$URL" >/dev/null 2>&1 || true
    fi
}

# Token: the one of the installed service, otherwise the one next to the database.
read_token() {
    local env_file="${XDG_CONFIG_HOME:-$HOME/.config}/marksman/service.env"
    local file
    file="$(dirname "$DB")/marksman.token"
    if [[ -r "$env_file" ]]; then
        # Service without access token: open without #token=.
        grep -q '^MARKSMAN_NO_TOKEN=1$' "$env_file" && return 0
        sed -n 's/^MARKSMAN_TOKEN=//p' "$env_file" | head -n 1
    elif [[ -r "$file" ]]; then
        head -n 1 "$file" | tr -d '\r[:space:]'
    fi
}

if port_in_use; then
    if is_marksman; then
        TOKEN="$(read_token)"
        [[ -z "$TOKEN" ]] || URL="${BASE}#token=${TOKEN}"
        echo "Marksman is already running on port ${PORT}. Opening the browser."
        open_browser
        pause
        exit 0
    fi
    echo "Port ${PORT} is used by another service. Stop it or start Marksman" >&2
    echo "on another port:" >&2
    echo "  MARKSMAN_PORT=6601 ./start-web.sh" >&2
    pause
    exit 1
fi

# Create the token the same way the server does (load_or_create_token), so the
# address is known before the start.
TOKEN="$(MARKSMAN_DB="$DB" "$PYTHON" -c "
import os, sys
sys.path.insert(0, os.getcwd())
import server
folder = os.path.dirname(os.path.abspath(os.environ['MARKSMAN_DB']))
os.makedirs(folder, exist_ok=True)
print(server.load_or_create_token(os.path.join(folder, 'marksman.token')))
")" || {
    echo "The access token could not be created." >&2
    pause
    exit 1
}
URL="${BASE}#token=${TOKEN}"

echo
echo "Marksman"
echo "  Address  : ${BASE}"
echo "  Token    : ${TOKEN}"
echo "  Database : ${DB}"
echo
echo "Stop with Ctrl+C."
echo

# Open the browser a little later, so the server has time to start.
(sleep 2 && open_browser) &

# Token via the environment, not as an argument: the process list is readable
# by everyone on a multi-user host, the environment of a process is not.
# The server's start message (with the token) is shown above already.
MARKSMAN_TOKEN="${TOKEN}" MARKSMAN_DB="$DB" "$PYTHON" server.py \
    --host 127.0.0.1 --port "${PORT}" >/dev/null
status=$?
if [[ "$status" -ne 0 && "$status" -ne 130 ]]; then
    echo "Start failed (exit code ${status})." >&2
    pause
fi
exit "$status"
