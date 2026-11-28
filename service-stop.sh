#!/usr/bin/env bash
# Stop the service installed with service-install.sh. Afterwards it no longer
# starts by itself, not even after a reboot.
#
# Usage (as the same user as for the installation):
#   ./service-stop.sh            # stop; installation and token are kept
#   ./service-stop.sh --remove   # also delete the unit file and the token file
#
# Start again: ./service-install.sh (empty token input keeps the token).
# The database with the bookmarks is always kept.

set -euo pipefail

SERVICE="marksman"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
ENV_FILE="$CONFIG/marksman/service.env"
UNIT_FILE="$CONFIG/systemd/user/$SERVICE.service"

REMOVE=0
case "${1:-}" in
    "") ;;
    --remove) REMOVE=1 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Error: unknown option '$1' (help: $0 --help)" >&2; exit 1 ;;
esac

if [[ "$(id -u)" -eq 0 ]]; then
    echo "Error: do not run as root, but as the user of the service." >&2
    exit 1
fi
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$(id -u)" ]]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "Error: the user systemd is not reachable. Log in as this user directly" >&2
    echo "via SSH (do not switch with su/sudo) and run again." >&2
    exit 1
fi

if [[ ! -f "$UNIT_FILE" ]]; then
    echo "No service '$SERVICE' installed for $USER ($UNIT_FILE is missing)."
    exit 0
fi

# Stop; afterwards the database is complete in one file (the WAL file is
# written back) -- important before a backup or an update.
systemctl --user disable --now "$SERVICE.service" >/dev/null 2>&1 || true

if systemctl --user is-active --quiet "$SERVICE.service"; then
    echo "Error: the service is still running. Status:" >&2
    systemctl --user status "$SERVICE.service" --no-pager >&2 || true
    exit 1
fi
echo "Service '$SERVICE' stopped; it no longer starts by itself."

if [[ "$REMOVE" -eq 1 ]]; then
    rm -f "$UNIT_FILE" "$ENV_FILE"
    systemctl --user daemon-reload
    systemctl --user reset-failed "$SERVICE.service" >/dev/null 2>&1 || true
    echo "Unit file and token file deleted."
else
    echo "Start again: ./service-install.sh (empty input keeps the token)."
fi
