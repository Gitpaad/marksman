# Decisions

Why Marksman is built the way it is. Append new decisions at the end.

## Standard library only

Up to 1.x Marksman ran on FastAPI, Uvicorn and aiosqlite (aiosqlite was never
used). Since 2.0 `http.server` (`ThreadingHTTPServer`) with `sqlite3` is
enough: no `pip install`, no supply chain, runs wherever Python 3.9+ runs.
Uploads are sent as JSON (file read in the browser), so no multipart parser is
needed (`cgi` is gone in Python 3.13).

## No third-party services

1.x fetched favicons from Google's favicon service: every stored domain went
to Google, and without network there were no icons. Now:

- Browser exports carry icons as `ICON="data:…"`; the import keeps them.
- Icons can be uploaded per bookmark.
- Otherwise the UI shows a coloured initial letter.

The server deliberately does not fetch favicons from the target sites: that
would be a request to arbitrary user-chosen addresses (SSRF) and would reveal
the bookmarks to those sites.

Icons live in the table `icons` (BLOB, deduplicated by SHA-256); the content
is recognised by its magic bytes. SVG is allowed; the server delivers icons
only with the token and with `Content-Security-Policy: sandbox`, and the UI
shows them via `<img>` (no scripts run there).

## Access token and origin checks

1.x had no protection, bound to `0.0.0.0` and allowed CORS from any origin:
any website open in the browser could read, change and delete all bookmarks.
Now:

- Default bind address `127.0.0.1`; network access only explicitly (`--host`),
  then with HTTPS (`--cert`/`--key` or a reverse proxy).
- Token in the header `X-Marksman-Token` (no cookie, hence no CSRF), generated
  on first start and stored next to the database (mode `0600`), so the address
  stays the same across restarts. Can only be disabled explicitly
  (`--no-token`) for a reverse proxy with its own login.
- `Host` header checked (DNS rebinding), foreign `Origin` rejected, writes
  only as `application/json`, no CORS.
- The UI runs under a strict CSP (`script-src 'self'`, no `unsafe-inline`);
  API data reaches the DOM only via `textContent`.

## Admin mode

The access token decides who may use Marksman at all; the admin password
decides who may change it. With `MARKSMAN_ADMIN_HASH` set, reading (list,
search, tags, icons, export) stays open to everyone with access, every write
needs an admin session.

- Only a salted PBKDF2-SHA256 hash (600 000 iterations) is stored, written as
  `pbkdf2_sha256:<iterations>:<salt>:<hash>` without `$` or quotes, so it fits
  a systemd environment file. It is read from the environment only, never
  from the command line (process list).
- `POST /api/admin/login` returns a random session (12 hours, in memory: a
  restart logs out). The UI keeps it in `sessionStorage`, so it ends with the
  tab, and sends it as `X-Marksman-Admin`; no cookie, hence no CSRF.
- 5 wrong passwords from one address block the login for 5 minutes.
- A wrong admin password answers 403, because 401 means "access token wrong"
  to the UI.
- `service-install.sh` requires an admin password; `start-web.sh` (local, in
  the foreground) runs without, then everyone with access may edit.

## Input

- URL schemes only `http`, `https`, `ftp`, `mailto` (1.x stored `javascript:`
  and ran it on click). Without a scheme `https://` is added.
- Search terms are quoted for FTS5 (1.x: special characters such as `"` or `-`
  caused a server error).
- Tags are stored normalised (`a,b`) and filtered exactly (1.x: `py` also
  found `python`, `%` found everything).
- Upper limits for request (20 MB), fields, tags, icons and `limit`.

## Operation without containers

Marksman runs directly with Python: `start-web.sh` in the foreground, or as a
systemd user service (`service-install.sh`). There is no Docker setup; a
single Python file with the standard library needs no image.

## Updates as one file

Every PR ships `updates/update_NNNN.py`: one ASCII file with all changes,
checksums before and after, backup and undo. It reaches machines without Git
or file transfer by copy and paste. `updates/` itself is not part of an
update.

## Tile view and name

The default view shows every bookmark as a big button (icon, title below),
like a start page; the list view with URL, description and tags stays one
click away (☰). The choice is a per-browser convenience in `localStorage`,
not a server setting.

The name of the tool is a server setting (table `settings`, key `name`) that
the admin changes in the web page; everyone sees it. It is plain text (at most
60 characters, no control characters) and reaches the page only via
`textContent`.
