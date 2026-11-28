#!/usr/bin/env bash
# Den mit dienst-einrichten.sh eingerichteten Dienst beenden. Er startet danach
# auch nach einem Neustart des Rechners nicht mehr von selbst.
#
# Aufruf (als derselbe Benutzer wie bei der Einrichtung):
#   ./dienst-stoppen.sh              # beenden; Einrichtung und Token bleiben
#   ./dienst-stoppen.sh --entfernen  # zusätzlich Dienstdatei und Token-Datei löschen
#
# Wieder starten: ./dienst-einrichten.sh (leere Token-Eingabe behält das Token).
# Die Datenbank mit den Lesezeichen bleibt in jedem Fall erhalten.

set -euo pipefail

DIENST="marksman"
KONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
ENV_DATEI="$KONFIG/marksman/dienst.env"
UNIT_DATEI="$KONFIG/systemd/user/$DIENST.service"

ENTFERNEN=0
case "${1:-}" in
    "") ;;
    --entfernen) ENTFERNEN=1 ;;
    -h|--help|--hilfe) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Fehler: unbekannte Option '$1' (Hilfe: $0 --hilfe)" >&2; exit 1 ;;
esac

if [[ "$(id -u)" -eq 0 ]]; then
    echo "Fehler: nicht als root ausführen, sondern als der Benutzer des Dienstes." >&2
    exit 1
fi
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$(id -u)" ]]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "Fehler: das Benutzer-systemd ist nicht erreichbar. Direkt per SSH als dieser" >&2
    echo "Benutzer anmelden (nicht mit su/sudo wechseln) und erneut aufrufen." >&2
    exit 1
fi

if [[ ! -f "$UNIT_DATEI" ]]; then
    echo "Kein Dienst '$DIENST' für $USER eingerichtet ($UNIT_DATEI fehlt)."
    exit 0
fi

# Beenden; die Datenbank ist danach vollständig in einer Datei (die WAL-Datei
# ist zurückgeschrieben) -- wichtig vor einer Sicherung oder einem Update.
systemctl --user disable --now "$DIENST.service" >/dev/null 2>&1 || true

if systemctl --user is-active --quiet "$DIENST.service"; then
    echo "Fehler: der Dienst läuft noch. Status:" >&2
    systemctl --user status "$DIENST.service" --no-pager >&2 || true
    exit 1
fi
echo "Dienst '$DIENST' beendet; er startet nicht mehr von selbst."

if [[ "$ENTFERNEN" -eq 1 ]]; then
    rm -f "$UNIT_DATEI" "$ENV_DATEI"
    systemctl --user daemon-reload
    systemctl --user reset-failed "$DIENST.service" >/dev/null 2>&1 || true
    echo "Dienstdatei und Token-Datei gelöscht."
else
    echo "Wieder starten: ./dienst-einrichten.sh (leere Eingabe behält das Token)."
fi
