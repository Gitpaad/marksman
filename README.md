# 🔖 Marksman

A fast, self-hosted bookmark manager with tags, search, and import/export.
Python standard library only — no dependencies, no third-party requests.

## Features

- 📂 Organize bookmarks with tags (exact tag filter, combinable with search and ⭐)
- 🔍 Full-text search across titles, URLs, descriptions, tags (SQLite FTS5, prefix match)
- 🖼 Icons without Google: kept from browser imports, uploadable per bookmark
  (PNG, JPEG, GIF, WebP, ICO, SVG ≤ 256 KB); otherwise a coloured letter
- 📥 Import browser HTML (Chrome/Firefox/Edge/Safari export, incl. icons, tags, dates)
  and Marksman JSON
- 📤 Export to JSON (with icons) — a complete backup that can be imported again
- 🌓 Dark/Light themes (follows the system by default)
- 💾 SQLite storage (zero-config), old databases are migrated on start
- 🔒 Access token, strict Content-Security-Policy, no CORS, localhost by default

## Quick Start

Requires Python 3.9 or newer. Nothing to install.

```bash
python3 server.py
```

The server prints the address including the access token:

```
Open: http://127.0.0.1:6600/#token=…
```

Open that address once; the browser keeps the token. The token is generated on
first start and stored in `marksman.token` next to the database.

### Options

| Option | Environment | Default |
| --- | --- | --- |
| `--host` | `MARKSMAN_HOST` | `127.0.0.1` |
| `--port` | `MARKSMAN_PORT` | `6600` |
| `--db` | `MARKSMAN_DB` | `marksman.db` next to `server.py` |
| `--token` | `MARKSMAN_TOKEN` | generated, stored in `marksman.token` |
| `--no-token` | `MARKSMAN_NO_TOKEN=1` | off — only behind a reverse proxy with its own login |
| `--hostname` | `MARKSMAN_HOSTNAMES` (comma separated) | any name when not bound to localhost |

When Marksman is reachable from the network, put a reverse proxy with HTTPS in
front of it and set `--hostname` to the public name.

## Docker

```bash
docker compose up -d --build
docker compose logs marksman   # shows the address with the token
```

Data (database and token) lives in the volume `marksman-data`. The port is
bound to `127.0.0.1` by default; see `docker-compose.yml` to change it.

### Upgrading from 1.x

The database is migrated automatically. Icons from the old Google favicon
service are dropped (re-import your browser bookmarks to get their icons, or
upload them). With Docker, copy the old database into the volume once:

```bash
docker compose up -d --build
docker compose cp ./marksman.db marksman:/app/data/marksman.db
docker compose exec -u 0 marksman chown marksman /app/data/marksman.db
docker compose restart marksman
```

## Development

```bash
python3 -m unittest discover -s tests -t .
```

See `AGENTS.md` for project rules and `docs/entscheidungen.md` for design decisions.
