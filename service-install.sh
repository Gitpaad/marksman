#!/usr/bin/env bash
# Install and start Marksman as a service of your own user. The service keeps
# running after you log out and starts again after a reboot (systemd user
# service with linger).
#
# Usage (as the user the service should run as, not as root):
#   ./service-install.sh            # asks for the access token and the admin password
#   ./service-install.sh --no-token # without access token (only you on this machine)
#   ./service-install.sh --host 0.0.0.0 --hostname bookmarks.example.com \
#       --cert ~/marksman.pem --key ~/marksman.key
#
# Without options the script asks in the terminal for what is missing; Enter
# keeps the previous value. Never pass the token as an argument: 'ps' and the
# shell history show arguments. It is stored only in
# ~/.config/marksman/service.env (readable only by the user).
# Stop: ./service-stop.sh

set -euo pipefail

SERVICE="marksman"
PROGRAM="$(cd "$(dirname "$0")" && pwd)"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
ENV_FILE="$CONFIG/marksman/service.env"
UNIT_FILE="$CONFIG/systemd/user/$SERVICE.service"

HOST=""
PORT=""
CERT=""
KEY=""
DB=""
TOKEN_FILE=""
ADMIN_FILE=""
USE_TOKEN=""          # yes / no / empty: ask (terminal) or keep the previous choice
HOSTNAMES=()
EXTRA=()

usage() {
    sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'TEXT'

Options:
  --token-file FILE     read the token from the first line of FILE
  --admin-password-file FILE  read the admin password from the first line of FILE
  --with-token          protect with an access token (default)
  --no-token            no access token: only if you alone use this machine, or
                        behind a reverse proxy with its own login
  --host ADDRESS        bind address (default 127.0.0.1: local / SSH tunnel only)
  --port PORT           port (default 6600)
  --cert FILE           TLS certificate (PEM); use it when reachable from the network
  --key FILE            private key for the certificate
  --hostname NAME       name used in the browser (repeatable); set it for network use
  --db FILE             database (default marksman.db in the program folder)
  -- OPTIONS...         further options passed unchanged to server.py
Token without prompt: environment variable MARKSMAN_TOKEN.
Without --with-token/--no-token the script asks in a terminal; otherwise the
previous choice applies (first time: with token).
The admin password is required (at least 12 characters): only the admin may add,
edit and delete bookmarks. Only its hash is stored.
A second call keeps the previous settings unless an option changes them.
TEXT
}

fail() {
    echo "Error: $*" >&2
    exit 1
}

need_value() {
    [[ $# -ge 2 && -n "$2" ]] || fail "$1 needs a value."
}

absolute() {
    # Relative paths are relative to the caller; the service runs in the program folder.
    local path="${1/#\~/$HOME}"
    [[ "$path" == /* ]] || path="$PWD/$path"
    printf '%s' "$path"
}

# Accept --option=value like --option value (only before '--').
ARGS=()
AFTER_SEPARATOR=0
for arg in "$@"; do
    [[ "$arg" != "--" ]] || AFTER_SEPARATOR=1
    if [[ "$AFTER_SEPARATOR" -eq 0 && "$arg" == --*=* ]]; then
        ARGS+=("${arg%%=*}" "${arg#*=}")
    else
        ARGS+=("$arg")
    fi
done
set -- ${ARGS[@]+"${ARGS[@]}"}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --token)
            fail "--token does not exist here: 'ps' shows arguments to every user." \
                 "Without options the script asks for the token (hidden input)." ;;
        --token-file) need_value "$@"; TOKEN_FILE="$(absolute "$2")"; USE_TOKEN="yes"; shift 2 ;;
        --admin-password-file) need_value "$@"; ADMIN_FILE="$(absolute "$2")"; shift 2 ;;
        --admin-password|--admin-password=*)
            fail "--admin-password does not exist: 'ps' shows arguments to every user." \
                 "Without options the script asks for it (hidden input)." ;;
        --with-token) USE_TOKEN="yes"; shift ;;
        --no-token) USE_TOKEN="no"; shift ;;
        --host) need_value "$@"; HOST="$2"; shift 2 ;;
        --port) need_value "$@"; PORT="$2"; shift 2 ;;
        --cert) need_value "$@"; CERT="$(absolute "$2")"; shift 2 ;;
        --key) need_value "$@"; KEY="$(absolute "$2")"; shift 2 ;;
        --hostname) need_value "$@"; HOSTNAMES+=("$2"); shift 2 ;;
        --db) need_value "$@"; DB="$(absolute "$2")"; shift 2 ;;
        --) shift; EXTRA=("$@"); break ;;
        *) fail "unknown option '$1' (help: $0 --help)" ;;
    esac
done

for arg in ${EXTRA[@]+"${EXTRA[@]}"}; do
    case "$arg" in
        --token|--token=*)
            fail "'$arg' is not allowed here: the token comes from $ENV_FILE." ;;
        --no-token|--host|--host=*|--port|--port=*|--db|--db=*|--cert|--cert=*|--key|--key=*|--hostname|--hostname=*)
            fail "'$arg' not after '--': this script has its own option for it (--help)." ;;
    esac
done

# -- Previous settings ---------------------------------------------------------

previous() {
    [[ -f "$ENV_FILE" ]] || return 0
    sed -n "s/^$1=//p" "$ENV_FILE" | head -n 1
}

[[ -n "$HOST" ]] || HOST="$(previous MARKSMAN_HOST)"
[[ -n "$HOST" ]] || HOST="127.0.0.1"
[[ -n "$PORT" ]] || PORT="$(previous MARKSMAN_PORT)"
[[ -n "$PORT" ]] || PORT="6600"
[[ -n "$DB" ]] || DB="$(previous MARKSMAN_DB)"
[[ -n "$DB" ]] || DB="$PROGRAM/marksman.db"
if [[ -z "$CERT" && -z "$KEY" ]]; then
    CERT="$(previous MARKSMAN_CERT)"
    KEY="$(previous MARKSMAN_KEY)"
fi
if [[ ${#HOSTNAMES[@]} -eq 0 ]]; then
    IFS=',' read -r -a HOSTNAMES <<< "$(previous MARKSMAN_HOSTNAMES)"
fi

# -- Requirements ----------------------------------------------------------------

[[ "$(id -u)" -ne 0 ]] || fail "do not run as root, but as the user the service" \
    "should run as."
[[ -f "$PROGRAM/server.py" && -f "$PROGRAM/static/app.js" ]] || fail "the script must" \
    "be in the program folder (where server.py is)."
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT >= 1 && PORT <= 65535 )) || fail "invalid port '$PORT'."
[[ "$HOST" =~ ^[A-Za-z0-9.:-]+$ ]] || fail "invalid bind address '$HOST'."
for name in ${HOSTNAMES[@]+"${HOSTNAMES[@]}"}; do
    [[ "$name" =~ ^[A-Za-z0-9.:-]+$ ]] || fail "invalid host name '$name'."
done
if [[ -n "$CERT" && ! -f "$CERT" ]]; then
    fail "certificate '$CERT' not found."
fi
if [[ -n "$KEY" && ! -f "$KEY" ]]; then
    fail "key '$KEY' not found."
fi
if [[ -n "$KEY" && -z "$CERT" ]]; then
    fail "--key only together with --cert."
fi
# The paths go into the systemd environment file, where quotes, backslash and
# $ have a meaning of their own.
for path in "$DB" "$CERT" "$KEY"; do
    [[ "$path" != *[$'\n'\"\'\\\$]* ]] || fail "path '$path' contains characters that" \
        "cannot be used (newline, quotes, backslash or \$)."
done

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || fail "python3 not found."
"$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' \
    || fail "Python 3.9 or newer required ($("$PYTHON" -V 2>&1))."
(cd "$PROGRAM" && "$PYTHON" -c 'import server' >/dev/null 2>&1) \
    || fail "server.py cannot be loaded ($PROGRAM)."
command -v systemctl >/dev/null 2>&1 || fail "systemd (systemctl) is missing on this machine."

# After 'su -' the variables for the user systemd are often missing.
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$(id -u)" ]]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    fail "the user systemd is not reachable. Log in as this user directly via SSH" \
         "(do not switch with su/sudo) and run again."
fi

# -- Token --------------------------------------------------------------------

check_token() {
    # The token is stored in a systemd environment file and used in the address
    # (#token=): only characters that need no escaping there.
    [[ "$1" =~ ^[A-Za-z0-9._~+/=-]{16,}$ ]] || fail "the token needs at least 16" \
        "characters from A-Z a-z 0-9 . _ ~ + / = - (no spaces)."
}

# Yes / no question with default y or n; 0 means yes.
yes_no() {
    local answer choice="y/N"
    [[ "$2" == "y" ]] && choice="Y/n"
    while true; do
        read -rp "$1 [$choice]: " answer
        case "$(printf '%s' "${answer:-$2}" | tr '[:upper:]' '[:lower:]')" in
            y|yes) return 0 ;;
            n|no) return 1 ;;
        esac
        echo "Please answer y or n." >&2
    done
}

case "$HOST" in
    127.0.0.1|::1|localhost) LOCAL_ONLY=1 ;;
    *) LOCAL_ONLY=0 ;;
esac

if [[ -z "$USE_TOKEN" && -n "${MARKSMAN_TOKEN:-}" ]]; then
    USE_TOKEN="yes"
fi
if [[ -z "$USE_TOKEN" ]]; then
    PREVIOUS_CHOICE="yes"
    [[ "$(previous MARKSMAN_NO_TOKEN)" != "1" ]] || PREVIOUS_CHOICE="no"
    if [[ -t 0 ]]; then
        echo "Access token: the browser asks for it once and then remembers it."
        echo "Without a token, every program on this machine (and with --host also"
        echo "everyone on the network) can read and change your bookmarks."
        if yes_no "Protect Marksman with an access token?" "${PREVIOUS_CHOICE:0:1}"; then
            USE_TOKEN="yes"
        else
            USE_TOKEN="no"
            if [[ "$LOCAL_ONLY" -eq 0 ]] && ! yes_no "Marksman is reachable from the network ($HOST). Really without token?" n; then
                USE_TOKEN="yes"
            fi
        fi
    else
        USE_TOKEN="$PREVIOUS_CHOICE"
    fi
fi

PREVIOUS_TOKEN="$(previous MARKSMAN_TOKEN)"
TOKEN=""
GENERATED=0
if [[ "$USE_TOKEN" == "no" ]]; then
    # Keep a previous token in the file: switching it back on restores it.
    TOKEN="$PREVIOUS_TOKEN"
elif [[ -n "$TOKEN_FILE" ]]; then
    [[ -r "$TOKEN_FILE" ]] || fail "token file '$TOKEN_FILE' is not readable."
    TOKEN="$(head -n 1 "$TOKEN_FILE" | tr -d '\r' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    [[ -n "$TOKEN" ]] || fail "token file '$TOKEN_FILE' is empty."
elif [[ -n "${MARKSMAN_TOKEN:-}" ]]; then
    TOKEN="$MARKSMAN_TOKEN"
elif [[ -t 0 ]]; then
    if [[ -n "$PREVIOUS_TOKEN" ]]; then
        echo "Enter the access token (empty: keep the previous token)."
    else
        echo "Enter the access token (empty: generate a random token)."
    fi
    read -rsp "Token: " TOKEN; echo
    if [[ -n "$TOKEN" ]]; then
        read -rsp "Repeat token: " SECOND; echo
        [[ "$TOKEN" == "$SECOND" ]] || fail "the two entries do not match."
        unset SECOND
    fi
fi
if [[ "$USE_TOKEN" == "yes" && -z "$TOKEN" ]]; then
    if [[ -n "$PREVIOUS_TOKEN" ]]; then
        TOKEN="$PREVIOUS_TOKEN"
    else
        TOKEN="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(32))')"
        GENERATED=1
    fi
fi
[[ -z "$TOKEN" ]] || check_token "$TOKEN"

# -- Admin password ---------------------------------------------------------------

# Only the hash is stored (PBKDF2); the password goes to Python via stdin,
# never as an argument.
admin_hash() {
    printf '%s\n' "$1" | (cd "$PROGRAM" && "$PYTHON" server.py --hash-password) \
        || fail "the admin password needs at least 12 characters."
}

ADMIN_HASH="$(previous MARKSMAN_ADMIN_HASH)"
if [[ -n "$ADMIN_FILE" ]]; then
    [[ -r "$ADMIN_FILE" ]] || fail "admin password file '$ADMIN_FILE' is not readable."
    ADMIN_HASH="$(admin_hash "$(head -n 1 "$ADMIN_FILE" | tr -d '\r')")"
elif [[ -t 0 ]]; then
    echo
    echo "Admin password: only the admin may add, edit and delete bookmarks"
    echo "(button 'Admin' in the web page). Everyone else can view and search."
    while true; do
        if [[ -n "$ADMIN_HASH" ]]; then
            echo "Enter the admin password (empty: keep the previous one)."
        else
            echo "Enter the admin password (at least 12 characters)."
        fi
        IFS= read -rsp "Admin password: " ADMIN_PW; echo
        if [[ -z "$ADMIN_PW" ]]; then
            [[ -n "$ADMIN_HASH" ]] && break
            echo "The admin password is required." >&2
            continue
        fi
        if [[ ${#ADMIN_PW} -lt 12 ]]; then
            echo "Too short: at least 12 characters." >&2
            continue
        fi
        IFS= read -rsp "Repeat admin password: " ADMIN_PW2; echo
        if [[ "$ADMIN_PW" != "$ADMIN_PW2" ]]; then
            echo "The two entries do not match." >&2
            continue
        fi
        ADMIN_HASH="$(admin_hash "$ADMIN_PW")"
        break
    done
    unset ADMIN_PW ADMIN_PW2
fi
[[ -n "$ADMIN_HASH" ]] || fail "an admin password is required: run in a terminal or pass" \
    "--admin-password-file FILE."
[[ "$ADMIN_HASH" =~ ^pbkdf2_sha256:[0-9]+:[A-Za-z0-9_-]+:[A-Za-z0-9_-]+$ ]] \
    || fail "the stored admin password hash is invalid; set a new admin password."

# -- Write files ---------------------------------------------------------------

# One argument for ExecStart: in quotes, \ and " escaped, % and $ doubled
# (otherwise systemd replaces them as specifier or variable).
systemd_arg() {
    local s="$1"
    [[ "$s" != *$'\n'* ]] || fail "newline in an argument."
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//%/%%}"
    s="${s//\$/\$\$}"
    printf '"%s"' "$s"
}

# A path for WorkingDirectory= and EnvironmentFile=: without quotes (not
# supported there), only % doubled.
systemd_path() {
    [[ "$1" != *$'\n'* ]] || fail "newline in path '$1'."
    printf '%s' "${1//%/%%}"
}

# Settings live in the environment file (server.py reads MARKSMAN_*);
# ExecStart only carries what came after '--'.
COMMAND=("$PYTHON" "$PROGRAM/server.py" ${EXTRA[@]+"${EXTRA[@]}"})
EXEC=""
for arg in "${COMMAND[@]}"; do EXEC+="$(systemd_arg "$arg") "; done

HOSTNAMES_TEXT=""
if [[ ${#HOSTNAMES[@]} -gt 0 ]]; then
    HOSTNAMES_TEXT="$(IFS=','; printf '%s' "${HOSTNAMES[*]}")"
fi

umask 077
mkdir -p "$(dirname "$ENV_FILE")" "$(dirname "$UNIT_FILE")" "$(dirname "$DB")"
chmod 700 "$(dirname "$ENV_FILE")"
NEW_ENV="$(mktemp "$ENV_FILE.XXXXXX")"
{
    [[ -z "$TOKEN" ]] || printf 'MARKSMAN_TOKEN=%s\n' "$TOKEN"
    [[ "$USE_TOKEN" == "yes" ]] || printf 'MARKSMAN_NO_TOKEN=1\n'
    printf 'MARKSMAN_ADMIN_HASH=%s\n' "$ADMIN_HASH"
    printf 'MARKSMAN_HOST=%s\n' "$HOST"
    printf 'MARKSMAN_PORT=%s\n' "$PORT"
    printf 'MARKSMAN_DB=%s\n' "$DB"
    [[ -z "$HOSTNAMES_TEXT" ]] || printf 'MARKSMAN_HOSTNAMES=%s\n' "$HOSTNAMES_TEXT"
    [[ -z "$CERT" ]] || printf 'MARKSMAN_CERT=%s\n' "$CERT"
    [[ -z "$KEY" ]] || printf 'MARKSMAN_KEY=%s\n' "$KEY"
} > "$NEW_ENV"
mv -f "$NEW_ENV" "$ENV_FILE"
chmod 600 "$ENV_FILE"

cat > "$UNIT_FILE" <<UNIT
# Generated by service-install.sh; regenerate instead of editing by hand.
[Unit]
Description=Marksman bookmark manager

[Service]
Type=simple
WorkingDirectory=$(systemd_path "$PROGRAM")
EnvironmentFile=$(systemd_path "$ENV_FILE")
Environment=PYTHONUNBUFFERED=1
ExecStart=${EXEC% }
# The start message (stdout) contains the token; it does not belong in the
# journal. Errors and the access log (stderr) go there.
StandardOutput=null
StandardError=journal
Restart=on-failure
RestartSec=5
# Exit code 2 = wrong start options: no restart loop.
RestartPreventExitStatus=2
UMask=0077

[Install]
WantedBy=default.target
UNIT

# -- Linger and start -------------------------------------------------------------

LINGER_OK=1
if [[ "$(loginctl show-user "$USER" --property=Linger --value 2>/dev/null || true)" != "yes" ]]; then
    if ! loginctl enable-linger "$USER" >/dev/null 2>&1; then
        LINGER_OK=0
    fi
fi

systemctl --user daemon-reload
if ! OUTPUT="$(systemctl --user enable "$SERVICE.service" 2>&1)"; then
    fail "the service could not be enabled: $OUTPUT"
fi
systemctl --user restart "$SERVICE.service"

case "$HOST" in
    0.0.0.0|127.0.0.1|localhost) CHECK_HOST="127.0.0.1" ;;
    ::|::1) CHECK_HOST="::1" ;;
    *) CHECK_HOST="$HOST" ;;
esac
SCHEME="http"; [[ -z "$CERT" ]] || SCHEME="https"

# Ready when /api/health answers (up to 20 s). Only a local reachability check:
# nobody checks the certificate here, the browser does.
if ! "$PYTHON" - "$SCHEME" "$CHECK_HOST" "$PORT" <<'PY'
import json, ssl, sys, time, urllib.request
scheme, host, port = sys.argv[1:4]
url = f"{scheme}://[{host}]:{port}/api/health" if ":" in host else f"{scheme}://{host}:{port}/api/health"
context = ssl._create_unverified_context() if scheme == "https" else None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                     urllib.request.HTTPSHandler(context=context))
deadline = time.time() + 20
while time.time() < deadline:
    try:
        with opener.open(url, timeout=2) as response:
            if json.loads(response.read().decode("utf-8")).get("status") == "ready":
                raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass
    time.sleep(1)
raise SystemExit(1)
PY
then
    echo "The service does not answer. Last messages:" >&2
    systemctl --user status "$SERVICE.service" --no-pager -n 0 >&2 || true
    journalctl --user -u "$SERVICE.service" -n 25 --no-pager >&2 || true
    exit 1
fi

# -- Summary ------------------------------------------------------------------------

SHOWN="$HOST"
case "$HOST" in
    127.0.0.1|::1|localhost) SHOWN="localhost" ;;
    0.0.0.0|::) SHOWN="${HOSTNAMES[0]:-$(hostname -f 2>/dev/null || hostname)}" ;;
esac

echo
echo "Service '$SERVICE' is running."
echo "  Address      : $SCHEME://$SHOWN:$PORT/"
echo "  Program      : $PROGRAM"
echo "  Database     : $DB"
echo "  Admin mode   : on (editing only after 'Admin' login in the web page)"
if [[ "$USE_TOKEN" == "yes" ]]; then
    echo "  Access token : on (stored in $ENV_FILE, readable only by $USER)"
else
    echo "  Access token : OFF (settings in $ENV_FILE)"
fi
echo "  Unit file    : $UNIT_FILE"
if [[ "$GENERATED" -eq 1 ]]; then
    echo
    echo "  New access token (write it down now, it does not appear in the log):"
    echo "    $TOKEN"
fi
echo
if [[ "$USE_TOKEN" == "yes" ]]; then
    echo "  Log in       : $SCHEME://$SHOWN:$PORT/#token=<token> (once per browser)"
    echo "                 (the token is in $ENV_FILE, line MARKSMAN_TOKEN)"
else
    echo "  Open         : $SCHEME://$SHOWN:$PORT/"
fi
echo "  Status       : systemctl --user status $SERVICE"
echo "  Log          : journalctl --user -u $SERVICE -f"
echo "  Stop         : $PROGRAM/service-stop.sh"
case "$HOST" in
    127.0.0.1|::1|localhost)
        echo
        echo "  Reachable from this machine only. From another machine use an SSH tunnel:"
        echo "    ssh -L $PORT:127.0.0.1:$PORT $USER@$(hostname -f 2>/dev/null || hostname)"
        echo "  then open http://localhost:$PORT/ in the browser." ;;
    *)
        if [[ -z "$CERT" ]]; then
            echo
            echo "  WARNING: reachable from the network, but without TLS: token and bookmarks"
            echo "  travel unencrypted. Set --cert or put a proxy with TLS in front."
        fi
        if [[ "$USE_TOKEN" == "no" ]]; then
            echo
            echo "  WARNING: reachable from the network WITHOUT access token: everyone who"
            echo "  reaches this port can read and change the bookmarks."
        fi
        if [[ ${#HOSTNAMES[@]} -eq 0 ]]; then
            echo "  WARNING: without --hostname the service accepts any host name"
            echo "  (DNS rebinding)."
        fi ;;
esac

if [[ "$LINGER_OK" -eq 0 ]]; then
    echo
    echo "  WARNING: linger could not be enabled. The service runs now, but stops" >&2
    echo "  when you log out. An administrator enables it once with:" >&2
    echo "    sudo loginctl enable-linger $USER" >&2
    exit 3
fi
