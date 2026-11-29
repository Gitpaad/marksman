# Project context

Marksman is a self-hosted bookmark manager: bookmarks with tags, full-text
search, favourites, import (browser HTML, own JSON export) and export (JSON
with icons). Backend `server.py` (one process, SQLite), UI under `static/`.

The program version is in `server.py` (`__version__`).

The repository is public. Code, commits, issues, PRs and docs contain no
personal data, no internal names, hosts, addresses, tokens or references to
other (private) projects. Examples use `example.com`. Everything is written in
English.

## Boundaries

- Python 3.9+ and the standard library only (`http.server`, `sqlite3`,
  `json`, `html.parser`, `hmac`, `secrets`, `unittest`). No third-party
  packages, no `pip install`, no build step. A new dependency only with a
  reason in `docs/decisions.md`.
- No requests to third-party services, neither from the server nor from the
  browser: no Google (favicon service, fonts), no CDN, no analytics. Icons
  come from the import (`ICON=` of browser exports), are uploaded, or are
  fetched from the bookmarked website itself (never via a third party);
  otherwise the UI draws a letter icon.
- Fetching from websites only in `find_icon`/`fetch_url` (`server.py`):
  started by the admin button or when the admin adds a bookmark, in background
  workers, only `http`/`https`, connection pinned to the checked IP address
  (`fetch_ip_allowed`: no loopback, link-local, multicast or reserved
  addresses), size and time limits, only content that sniffs as an image is
  stored, and only for bookmarks without an icon. `--no-fetch` switches it
  off; tests never reach the internet (`fetch_icons=False`, local sites).
- The UI loads only its own files. CSP without `unsafe-inline`: no inline
  script, no `onclick` attributes, no `style=` in the HTML; events via
  `addEventListener`. Never insert API data via `innerHTML`, only via
  `textContent`/DOM nodes.
- Access only with the access token (header `X-Marksman-Token`), compared
  with `hmac.compare_digest`. Writing requests only as `application/json`
  with our own `Origin`; the `Host` header is checked (DNS rebinding). No
  CORS. Default bind address `127.0.0.1`.
- Admin mode: with `MARKSMAN_ADMIN_HASH` set, settings, import and the icon
  fetch call `_require_admin()` (header `X-Marksman-Admin`, session from
  `/api/admin/login`). Bookmarks: admin links (`pinned`) only via
  `_require_edit()` = admin; user links everyone with access may add, change
  and delete; only the admin sets `pinned` (`_check_pin`). Reading stays open
  to everyone with access. Only the
  PBKDF2 hash is stored, never the password; the hash comes from the
  environment only. A wrong admin password answers 403 (401 means "access
  token wrong" to the UI). `service-install.sh` requires an admin password.
- URLs only with `http`, `https`, `ftp` or `mailto`. Uploaded icons are
  checked by content (magic bytes), not by extension; size limited. SVG is
  served with its own sandboxing CSP.
- Every input has an upper limit (request size, field lengths, `limit`).
  SQL only with placeholders; search terms for FTS5 are quoted.
- Existing databases stay readable: schema changes as a migration in
  `Store._migrate` (check the column, then `ALTER TABLE`), never discard data.
- Start and operation via the scripts in the root folder: `start-web.sh`
  (foreground, opens the browser), `service-install.sh` / `service-stop.sh`
  (systemd user service with linger; asks whether to use a token,
  `--with-token`/`--no-token`, and for the admin password). Never pass the token as an argument
  (process list), only via the environment or the file
  `~/.config/marksman/service.env` (`0600`); the start message with the token
  stays out of the journal (`StandardOutput=null`).
- Every PR ships an update script (one file, copy and paste instead of Git):
  after the last commit run `git fetch origin main` and
  `python3 tools/update_script.py`, then commit `updates/update_NNNN.py`;
  regenerate after further commits (same number). CI checks it (`--check`).
  See `updates/README.md`.

## Where the truth is

- Usage, start, service, update: `README.md`
- Start and service scripts: `start-web.sh`, `service-install.sh`,
  `service-stop.sh` (tests `tests/test_scripts.py`)
- Update scripts: tool `tools/update_script.py`, scripts and usage `updates/`
  (tests `tests/test_update_script.py`)
- Why it is the way it is: `docs/decisions.md`
- Server, API, schema, security checks: `server.py`
- UI: `static/index.html`, `static/app.js`, `static/style.css` (views tiles
  (default), large cards with picture and description, list; own choice per
  browser, otherwise the admin's default view; buttons per row set by the
  admin, sizes scale with container query units. Name, logo, default view and
  columns from `/api/info`, changed via `PUT /api/settings`)
- Tests: `python3 -m unittest discover -s tests -t .`
  (`tests/test_server.py` starts the server with a temporary database)
- CI: `.github/workflows/tests.yml` (Python 3.9 and current)

## Saving tokens

A large context window is not a budget. This file is the table of contents;
open a file only when the task needs that place.

- Smallest place first: search with path and pattern, then read only the
  hit. Whole files only below about 200 lines or when the task is the file
  itself.
- Do not reread what is already in context. No subagent for a question a
  search answers.
- Run only the affected tests, without `-v`. On a failure read only the test
  name and message.
- Limit shell output. Keep databases, exports and `updates/update_*.py`
  (Base64 content) out of the context.
- Short answers: changed place and result. Do not rewrite a file to change a
  local spot.

## When the chat is full

This file is already present in the next chat. It does not carry over the
conversation. For the last task, one sentence on what is being worked on, or
show the open diff.
