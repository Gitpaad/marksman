#!/usr/bin/env bash
# Marksman als Dienst des eigenen Benutzers einrichten und starten. Der
# Dienst läuft weiter, wenn man sich abmeldet, und startet nach einem
# Neustart des Servers wieder (systemd-User-Dienst mit Linger).
#
# Aufruf (als der Benutzer, unter dem der Dienst laufen soll, nicht als root):
#   ./dienst-einrichten.sh            # fragt das Zugangstoken ab
#   ./dienst-einrichten.sh --host 0.0.0.0 --hostname bookmarks.example.com \
#       --zertifikat ~/marksman.pem --schluessel ~/marksman.key
#
# Ohne Option fragt das Skript im Terminal nach, was fehlt; Enter übernimmt
# die bisherige Angabe. Das Token nie als Argument: 'ps' und die
# Shell-Historie zeigen Argumente. Es steht nur in
# ~/.config/marksman/dienst.env (nur für den Benutzer lesbar).
# Beenden: ./dienst-stoppen.sh

set -euo pipefail

DIENST="marksman"
PROGRAMM="$(cd "$(dirname "$0")" && pwd)"
KONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
ENV_DATEI="$KONFIG/marksman/dienst.env"
UNIT_DATEI="$KONFIG/systemd/user/$DIENST.service"

HOST=""
PORT=""
ZERTIFIKAT=""
SCHLUESSEL=""
DATENBANK=""
TOKEN_DATEI=""
HOSTNAMEN=()
WEITERE=()

hilfe() {
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'TEXT'

Optionen:
  --token-datei DATEI   Token aus der ersten Zeile dieser Datei lesen
  --host ADRESSE        Bindeadresse (Vorgabe 127.0.0.1, nur lokal / SSH-Tunnel)
  --port PORT           Port (Vorgabe 6600)
  --zertifikat DATEI    TLS-Zertifikat (PEM); im Netzbetrieb vorsehen
  --schluessel DATEI    Privater Schlüssel zum Zertifikat
  --hostname NAME       Name im Browser (mehrfach möglich), im Netzbetrieb setzen
  --datenbank DATEI     Datenbank (Vorgabe marksman.db im Programmordner)
  -- OPTIONEN...        weitere Optionen für server.py unverändert übernehmen
Token ohne Abfrage: Umgebungsvariable MARKSMAN_TOKEN.
Beim zweiten Aufruf gelten die bisherigen Angaben, soweit keine Option sie ändert.
TEXT
}

fehler() {
    echo "Fehler: $*" >&2
    exit 1
}

wert() {
    [[ $# -ge 2 && -n "$2" ]] || fehler "$1 braucht einen Wert."
}

absolut() {
    # Relative Pfade gelten ab dem Aufrufort; der Dienst startet im Programmordner.
    local pfad="${1/#\~/$HOME}"
    [[ "$pfad" == /* ]] || pfad="$PWD/$pfad"
    printf '%s' "$pfad"
}

# --option=wert wie --option wert lesen (nur vor '--').
ARGS=()
NACH_TRENNER=0
for arg in "$@"; do
    [[ "$arg" != "--" ]] || NACH_TRENNER=1
    if [[ "$NACH_TRENNER" -eq 0 && "$arg" == --*=* ]]; then
        ARGS+=("${arg%%=*}" "${arg#*=}")
    else
        ARGS+=("$arg")
    fi
done
set -- ${ARGS[@]+"${ARGS[@]}"}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help|--hilfe) hilfe; exit 0 ;;
        --token)
            fehler "--token gibt es hier nicht: Argumente zeigt 'ps' jedem Benutzer." \
                   "Ohne Option fragt das Skript das Token verdeckt ab." ;;
        --token-datei) wert "$@"; TOKEN_DATEI="$(absolut "$2")"; shift 2 ;;
        --host) wert "$@"; HOST="$2"; shift 2 ;;
        --port) wert "$@"; PORT="$2"; shift 2 ;;
        --zertifikat) wert "$@"; ZERTIFIKAT="$(absolut "$2")"; shift 2 ;;
        --schluessel) wert "$@"; SCHLUESSEL="$(absolut "$2")"; shift 2 ;;
        --hostname) wert "$@"; HOSTNAMEN+=("$2"); shift 2 ;;
        --datenbank) wert "$@"; DATENBANK="$(absolut "$2")"; shift 2 ;;
        --) shift; WEITERE=("$@"); break ;;
        *) fehler "unbekannte Option '$1' (Hilfe: $0 --hilfe)" ;;
    esac
done

for arg in ${WEITERE[@]+"${WEITERE[@]}"}; do
    case "$arg" in
        --token|--token=*|--no-token)
            fehler "'$arg' ist hier nicht erlaubt: das Token kommt aus $ENV_DATEI." ;;
        --host|--host=*|--port|--port=*|--db|--db=*|--cert|--cert=*|--key|--key=*|--hostname|--hostname=*)
            fehler "'$arg' hier nicht nach '--': dafür gibt es eine eigene Option (--hilfe)." ;;
    esac
done

# -- Bisherige Angaben ---------------------------------------------------------

bisher_env() {
    [[ -f "$ENV_DATEI" ]] || return 0
    sed -n "s/^$1=//p" "$ENV_DATEI" | head -n 1
}

[[ -n "$HOST" ]] || HOST="$(bisher_env MARKSMAN_HOST)"
[[ -n "$HOST" ]] || HOST="127.0.0.1"
[[ -n "$PORT" ]] || PORT="$(bisher_env MARKSMAN_PORT)"
[[ -n "$PORT" ]] || PORT="6600"
[[ -n "$DATENBANK" ]] || DATENBANK="$(bisher_env MARKSMAN_DB)"
[[ -n "$DATENBANK" ]] || DATENBANK="$PROGRAMM/marksman.db"
if [[ -z "$ZERTIFIKAT" && -z "$SCHLUESSEL" ]]; then
    ZERTIFIKAT="$(bisher_env MARKSMAN_CERT)"
    SCHLUESSEL="$(bisher_env MARKSMAN_KEY)"
fi
if [[ ${#HOSTNAMEN[@]} -eq 0 ]]; then
    IFS=',' read -r -a HOSTNAMEN <<< "$(bisher_env MARKSMAN_HOSTNAMES)"
fi

# -- Voraussetzungen ---------------------------------------------------------

[[ "$(id -u)" -ne 0 ]] || fehler "nicht als root ausführen, sondern als der Benutzer," \
    "unter dem der Dienst laufen soll."
[[ -f "$PROGRAMM/server.py" && -f "$PROGRAMM/static/app.js" ]] || fehler "das Skript muss" \
    "im Programmordner liegen (dort, wo server.py steht)."
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT >= 1 && PORT <= 65535 )) || fehler "ungültiger Port '$PORT'."
[[ "$HOST" =~ ^[A-Za-z0-9.:-]+$ ]] || fehler "ungültige Bindeadresse '$HOST'."
for name in ${HOSTNAMEN[@]+"${HOSTNAMEN[@]}"}; do
    [[ "$name" =~ ^[A-Za-z0-9.:-]+$ ]] || fehler "ungültiger Host-Name '$name'."
done
if [[ -n "$ZERTIFIKAT" && ! -f "$ZERTIFIKAT" ]]; then
    fehler "Zertifikat '$ZERTIFIKAT' nicht gefunden."
fi
if [[ -n "$SCHLUESSEL" && ! -f "$SCHLUESSEL" ]]; then
    fehler "Schlüssel '$SCHLUESSEL' nicht gefunden."
fi
if [[ -n "$SCHLUESSEL" && -z "$ZERTIFIKAT" ]]; then
    fehler "--schluessel nur zusammen mit --zertifikat."
fi
# Die Pfade stehen in der systemd-Umgebungsdatei: dort werten Anführungszeichen,
# Backslash und $ anders.
for pfad in "$DATENBANK" "$ZERTIFIKAT" "$SCHLUESSEL"; do
    [[ "$pfad" != *[$'\n'\"\'\\\$]* ]] || fehler "Pfad '$pfad' enthält Zeichen, die" \
        "nicht gehen (Zeilenumbruch, Anführungszeichen, Backslash oder \$)."
done

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || fehler "python3 wurde nicht gefunden."
"$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' \
    || fehler "Python 3.9 oder neuer nötig ($("$PYTHON" -V 2>&1))."
(cd "$PROGRAMM" && "$PYTHON" -c 'import server' >/dev/null 2>&1) \
    || fehler "server.py lässt sich nicht laden ($PROGRAMM)."
command -v systemctl >/dev/null 2>&1 || fehler "systemd (systemctl) fehlt auf diesem Rechner."

# Nach 'su -' fehlen oft die Variablen zum Benutzer-systemd.
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$(id -u)" ]]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    fehler "das Benutzer-systemd ist nicht erreichbar. Direkt per SSH als dieser" \
           "Benutzer anmelden (nicht mit su/sudo wechseln) und erneut aufrufen."
fi

# -- Token --------------------------------------------------------------------

token_pruefen() {
    # Das Token steht in einer systemd-Umgebungsdatei und in der Adresse (#token=):
    # nur Zeichen, die dort ohne Maskierung gehen.
    [[ "$1" =~ ^[A-Za-z0-9._~+/=-]{16,}$ ]] || fehler "das Token braucht mindestens" \
        "16 Zeichen aus A-Z a-z 0-9 . _ ~ + / = - (keine Leerzeichen)."
}

BISHER="$(bisher_env MARKSMAN_TOKEN)"
TOKEN=""
NEU_ERZEUGT=0
if [[ -n "$TOKEN_DATEI" ]]; then
    [[ -r "$TOKEN_DATEI" ]] || fehler "Token-Datei '$TOKEN_DATEI' nicht lesbar."
    TOKEN="$(head -n 1 "$TOKEN_DATEI" | tr -d '\r' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    [[ -n "$TOKEN" ]] || fehler "Token-Datei '$TOKEN_DATEI' ist leer."
elif [[ -n "${MARKSMAN_TOKEN:-}" ]]; then
    TOKEN="$MARKSMAN_TOKEN"
elif [[ -t 0 ]]; then
    if [[ -n "$BISHER" ]]; then
        echo "Zugangstoken eingeben (leer: bisheriges Token behalten)."
    else
        echo "Zugangstoken eingeben (leer: zufälliges Token erzeugen)."
    fi
    read -rsp "Token: " TOKEN; echo
    if [[ -n "$TOKEN" ]]; then
        read -rsp "Token wiederholen: " ZWEITES; echo
        [[ "$TOKEN" == "$ZWEITES" ]] || fehler "die beiden Eingaben stimmen nicht überein."
        unset ZWEITES
    fi
fi
if [[ -z "$TOKEN" ]]; then
    if [[ -n "$BISHER" ]]; then
        TOKEN="$BISHER"
    else
        TOKEN="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(32))')"
        NEU_ERZEUGT=1
    fi
fi
token_pruefen "$TOKEN"

# -- Dateien schreiben ---------------------------------------------------------

# Ein Argument für ExecStart: in Anführungszeichen, \ und " maskiert, % und $
# verdoppelt (sonst ersetzt systemd sie als Platzhalter bzw. Variable).
systemd_arg() {
    local s="$1"
    [[ "$s" != *$'\n'* ]] || fehler "Zeilenumbruch in einem Argument."
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//%/%%}"
    s="${s//\$/\$\$}"
    printf '"%s"' "$s"
}

# Ein Pfad für WorkingDirectory= und EnvironmentFile=: ohne Anführungszeichen
# (dort nicht vorgesehen), nur % verdoppelt.
systemd_pfad() {
    [[ "$1" != *$'\n'* ]] || fehler "Zeilenumbruch im Pfad '$1'."
    printf '%s' "${1//%/%%}"
}

# Einstellungen stehen in der Umgebungsdatei (server.py liest MARKSMAN_*);
# ExecStart trägt nur, was nach '--' kam.
BEFEHL=("$PYTHON" "$PROGRAMM/server.py" ${WEITERE[@]+"${WEITERE[@]}"})
EXEC=""
for arg in "${BEFEHL[@]}"; do EXEC+="$(systemd_arg "$arg") "; done

HOSTNAMEN_TEXT=""
if [[ ${#HOSTNAMEN[@]} -gt 0 ]]; then
    HOSTNAMEN_TEXT="$(IFS=','; printf '%s' "${HOSTNAMEN[*]}")"
fi

umask 077
mkdir -p "$(dirname "$ENV_DATEI")" "$(dirname "$UNIT_DATEI")" "$(dirname "$DATENBANK")"
chmod 700 "$(dirname "$ENV_DATEI")"
NEU_ENV="$(mktemp "$ENV_DATEI.XXXXXX")"
{
    printf 'MARKSMAN_TOKEN=%s\n' "$TOKEN"
    printf 'MARKSMAN_HOST=%s\n' "$HOST"
    printf 'MARKSMAN_PORT=%s\n' "$PORT"
    printf 'MARKSMAN_DB=%s\n' "$DATENBANK"
    [[ -z "$HOSTNAMEN_TEXT" ]] || printf 'MARKSMAN_HOSTNAMES=%s\n' "$HOSTNAMEN_TEXT"
    [[ -z "$ZERTIFIKAT" ]] || printf 'MARKSMAN_CERT=%s\n' "$ZERTIFIKAT"
    [[ -z "$SCHLUESSEL" ]] || printf 'MARKSMAN_KEY=%s\n' "$SCHLUESSEL"
} > "$NEU_ENV"
mv -f "$NEU_ENV" "$ENV_DATEI"
chmod 600 "$ENV_DATEI"

cat > "$UNIT_DATEI" <<UNIT
# Erzeugt von dienst-einrichten.sh; neu erzeugen statt von Hand ändern.
[Unit]
Description=Marksman bookmark manager

[Service]
Type=simple
WorkingDirectory=$(systemd_pfad "$PROGRAMM")
EnvironmentFile=$(systemd_pfad "$ENV_DATEI")
Environment=PYTHONUNBUFFERED=1
ExecStart=${EXEC% }
# Die Startmeldung (Standardausgabe) nennt das Token; sie gehört nicht ins
# Journal. Fehler und Zugriffsprotokoll (Standardfehler) landen dort.
StandardOutput=null
StandardError=journal
Restart=on-failure
RestartSec=5
# Ende 2 = falsche Startoptionen: kein Neustart in einer Schleife.
RestartPreventExitStatus=2
UMask=0077

[Install]
WantedBy=default.target
UNIT

# -- Linger und Start -----------------------------------------------------------

LINGER_OK=1
if [[ "$(loginctl show-user "$USER" --property=Linger --value 2>/dev/null || true)" != "yes" ]]; then
    if ! loginctl enable-linger "$USER" >/dev/null 2>&1; then
        LINGER_OK=0
    fi
fi

systemctl --user daemon-reload
if ! AUSGABE="$(systemctl --user enable "$DIENST.service" 2>&1)"; then
    fehler "Dienst liess sich nicht aktivieren: $AUSGABE"
fi
systemctl --user restart "$DIENST.service"

case "$HOST" in
    0.0.0.0|127.0.0.1|localhost) PRUEF_HOST="127.0.0.1" ;;
    ::|::1) PRUEF_HOST="::1" ;;
    *) PRUEF_HOST="$HOST" ;;
esac
SCHEMA="http"; [[ -z "$ZERTIFIKAT" ]] || SCHEMA="https"

# Bereit, wenn /api/health antwortet (bis 20 s). Nur eine lokale
# Erreichbarkeitsprobe: das Zertifikat prüft hier niemand, der Browser prüft es.
if ! "$PYTHON" - "$SCHEMA" "$PRUEF_HOST" "$PORT" <<'PY'
import json, ssl, sys, time, urllib.request
schema, host, port = sys.argv[1:4]
adresse = f"{schema}://[{host}]:{port}/api/health" if ":" in host else f"{schema}://{host}:{port}/api/health"
kontext = ssl._create_unverified_context() if schema == "https" else None
oeffner = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                      urllib.request.HTTPSHandler(context=kontext))
ende = time.time() + 20
while time.time() < ende:
    try:
        with oeffner.open(adresse, timeout=2) as antwort:
            if json.loads(antwort.read().decode("utf-8")).get("status") == "ready":
                raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass
    time.sleep(1)
raise SystemExit(1)
PY
then
    echo "Der Dienst antwortet nicht. Letzte Meldungen:" >&2
    systemctl --user status "$DIENST.service" --no-pager -n 0 >&2 || true
    journalctl --user -u "$DIENST.service" -n 25 --no-pager >&2 || true
    exit 1
fi

# -- Zusammenfassung ---------------------------------------------------------------

ANZEIGE="$HOST"
case "$HOST" in
    127.0.0.1|::1|localhost) ANZEIGE="localhost" ;;
    0.0.0.0|::) ANZEIGE="${HOSTNAMEN[0]:-$(hostname -f 2>/dev/null || hostname)}" ;;
esac

echo
echo "Dienst '$DIENST' läuft."
echo "  Adresse      : $SCHEMA://$ANZEIGE:$PORT/"
echo "  Programm     : $PROGRAMM"
echo "  Datenbank    : $DATENBANK"
echo "  Token-Datei  : $ENV_DATEI (nur für $USER lesbar)"
echo "  Dienstdatei  : $UNIT_DATEI"
if [[ "$NEU_ERZEUGT" -eq 1 ]]; then
    echo
    echo "  Neues Zugangstoken (jetzt notieren, es erscheint nicht im Protokoll):"
    echo "    $TOKEN"
fi
echo
echo "  Anmelden     : $SCHEMA://$ANZEIGE:$PORT/#token=<Token>"
echo "                 (Token steht in $ENV_DATEI, Zeile MARKSMAN_TOKEN)"
echo "  Status       : systemctl --user status $DIENST"
echo "  Protokoll    : journalctl --user -u $DIENST -f"
echo "  Beenden      : $PROGRAMM/dienst-stoppen.sh"
case "$HOST" in
    127.0.0.1|::1|localhost)
        echo
        echo "  Nur auf diesem Rechner erreichbar. Von einem anderen Rechner aus per SSH-Tunnel:"
        echo "    ssh -L $PORT:127.0.0.1:$PORT $USER@$(hostname -f 2>/dev/null || hostname)"
        echo "  dann im Browser http://localhost:$PORT/ öffnen." ;;
    *)
        if [[ -z "$ZERTIFIKAT" ]]; then
            echo
            echo "  ACHTUNG: im Netz erreichbar, aber ohne TLS: Token und Lesezeichen gehen"
            echo "  unverschlüsselt durchs Netz. --zertifikat setzen oder einen Proxy mit TLS"
            echo "  vorschalten."
        fi
        if [[ ${#HOSTNAMEN[@]} -eq 0 ]]; then
            echo "  ACHTUNG: ohne --hostname nimmt der Dienst jeden Host-Namen an"
            echo "  (DNS-Rebinding; das Token schützt die Daten trotzdem)."
        fi ;;
esac

if [[ "$LINGER_OK" -eq 0 ]]; then
    echo
    echo "  ACHTUNG: Linger liess sich nicht einschalten. Der Dienst läuft jetzt, endet" >&2
    echo "  aber beim Abmelden. Ein Administrator schaltet es einmalig ein:" >&2
    echo "    sudo loginctl enable-linger $USER" >&2
    exit 3
fi
