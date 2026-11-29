# 🔖 Marksman

A fast, self-hosted bookmark manager with tags, search, and import/export.
Python standard library only — no dependencies, no third-party requests.

## Features

- 🔲 Three views: tiles (icon and title), large cards (picture, title and
  description) and list; the admin sets the default view and how many buttons
  per row (fewer = bigger), everyone can switch views (remembered per browser)
- 📂 Organize bookmarks with tags (exact tag filter, combinable with search and ⭐)
- 🔍 Full-text search across titles, URLs, descriptions, tags (SQLite FTS5, prefix match)
- 🖼 Icons without Google: kept from browser imports, fetched from the website
  itself (automatically when adding, or with one button for all), or uploaded
  (PNG, JPEG, GIF, WebP, ICO, SVG ≤ 256 KB); otherwise a coloured letter
- 🏞 A picture per bookmark for the large view (e.g. a wide logo, ≤ 1 MB)
- 📥 Import browser HTML (Chrome/Firefox/Edge/Safari export, incl. icons, tags, dates)
  and Marksman JSON
- 📤 Export to JSON (with icons) — a complete backup that can be imported again
- 🌓 Dark/Light themes (follows the system by default)
- 💾 SQLite storage (zero-config), old databases are migrated on start
- 🔒 Access token, strict Content-Security-Policy, no CORS, localhost by default
- 🛡 Admin mode: admin links (🔒) only the admin can change, plus user links
  everyone can add and change
- ⚙️ The admin can rename the tool and replace its logo (header and browser tab),
  optionally with a separate logo for dark mode
- 🌗 Dark mode keeps dark logos, icons and pictures readable on a light plate

## Quick Start

Requires Python 3.9 or newer. Nothing to install.

```bash
./start-web.sh
```

Starts Marksman in the foreground and opens the browser with the access token
(`#token=…` in the address; the browser keeps it). The token is generated on
first start and stored in `marksman.token` next to the database (`0600`).
Stop with Ctrl+C. Port and database: `MARKSMAN_PORT`, `MARKSMAN_DB`.

Without the script: `python3 server.py` prints the same address.

## Service (systemd, Linux)

Runs as a systemd user service: keeps running after logout and starts again
after a reboot (linger).

```bash
./service-install.sh     # asks for the access token and the admin password
./service-stop.sh        # stop; --remove also deletes the unit file and token file
```

Run both as the user the service should run as, not as root. Options
(`./service-install.sh --help`): `--host`, `--port`, `--hostname`,
`--db`, `--cert`/`--key` (HTTPS), `--token-file`, `--with-token`/`--no-token`,
`--admin-password-file`.

The access token is entered once per browser, which then remembers it. The
install script asks whether you want one (default: yes). Without a token every
program on the machine (and, with `--host`, everyone on the network) can read
and change the bookmarks; turn it off only if you alone use the machine or a
reverse proxy with its own login is in front. Turning it on again restores
the previous token.
A second call keeps the previous settings and token. The token is never passed
as an argument; it lives in `~/.config/marksman/service.env` (`0600`).

Status and log: `systemctl --user status marksman`,
`journalctl --user -u marksman -f`.

## Admin mode

With an admin password set there are two kinds of links:

- **Admin links** (🔒) are always there and come first. Only the admin can
  add, change, star and delete them.
- **User links** can be added, changed and deleted by everyone with access
  (a shared board). The admin turns a user link into an admin link (or back)
  with the checkbox **🔒 Admin link** when editing it; new links of the admin
  are admin links by default. Links from before version 2.3 are user links.

Only the admin can import, fetch missing icons (icons are fetched
automatically only for links the admin adds), and change the name, logo and
default view of the tool (⚙️; an empty
name restores "Marksman", "Remove logo" restores 🔖). The default view is what
visitors see first; whoever switches the view keeps their own choice in that
browser. "Buttons per row" sets the tiles (Auto or 2–12) and the large cards
(Auto or 1–6) per row: fewer per row makes them wider and taller, icon and text
grow with them. Phones show at most 4 tiles or 2 large cards per row.

In dark mode, a logo, icon or picture with dark content (e.g. black lettering
on a transparent background) would vanish; they are shown on a light plate.
For the logo there is also an optional **Logo for dark mode** (e.g. a white
version), shown instead in dark mode, without plate. Also under ⚙️: **Fetch missing icons**
— the server briefly opens every bookmark without an icon and takes the icon
of the website; newly added bookmarks get their icon this way automatically.
Icons set by hand are never replaced. Addresses on the server itself and
link-local addresses are never contacted; `--no-fetch` switches fetching off. The admin logs in with the button **🔒 Admin** in the web page; the
login lasts 12 hours and ends when the browser tab is closed. After 5 wrong
passwords from one address, login is blocked for 5 minutes.

`service-install.sh` requires an admin password (at least 12 characters,
entered hidden; empty input keeps the previous one). Only a salted PBKDF2 hash
is stored, in `~/.config/marksman/service.env` as `MARKSMAN_ADMIN_HASH`.
Without `MARKSMAN_ADMIN_HASH` (e.g. with `start-web.sh`) the admin mode is off
and everyone with access may edit. To set the hash by hand:

```bash
python3 server.py --hash-password    # type the password, Enter; prints the hash
```

## Updates (one file)

Every change ships an update script `updates/update_NNNN.py` — a single text
file with all changes. Copy it to the machine (or paste it), then in the
Marksman folder:

```bash
python3 update_NNNN.py --check      # check only
python3 update_NNNN.py              # apply (with backup, --undo to undo)
systemctl --user restart marksman   # if the service runs
```

Needs neither Git nor network. The database is not touched. Details:
`updates/README.md`.

## Server options

| Option | Environment | Default |
| --- | --- | --- |
| `--host` | `MARKSMAN_HOST` | `127.0.0.1` |
| `--port` | `MARKSMAN_PORT` | `6600` |
| `--db` | `MARKSMAN_DB` | `marksman.db` next to `server.py` |
| `--token` | `MARKSMAN_TOKEN` | generated, stored in `marksman.token` |
| `--no-token` | `MARKSMAN_NO_TOKEN=1` | off — only behind a reverse proxy with its own login |
| `--hostname` | `MARKSMAN_HOSTNAMES` (comma separated) | any name when not bound to localhost |
| `--cert`, `--key` | `MARKSMAN_CERT`, `MARKSMAN_KEY` | off — HTTPS with your own certificate (PEM) |
| `--no-fetch` | `MARKSMAN_NO_FETCH=1` | off — never fetch icons from the websites |
| — | `MARKSMAN_ADMIN_HASH` | off — admin mode (hash from `--hash-password`; environment only) |

When Marksman is reachable from the network, use HTTPS (`--cert`/`--key` or a
reverse proxy) and set `--hostname` to the public name.

## Upgrading from 1.x

Apply `updates/update_0001.py` in the Marksman folder (see "Updates" above).
The database stays where it is and is migrated on the next start. Icons from
the old Google favicon service are dropped (re-import your browser bookmarks
to get their icons, or upload them). FastAPI, Uvicorn and aiosqlite are no
longer needed and can be uninstalled.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

See `AGENTS.md` for project rules and `docs/decisions.md` for design decisions.
