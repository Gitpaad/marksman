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

Since 2.1 the server can also fetch the icon from the bookmarked website
itself (see "Icons from the websites" below); still never via a third party.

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

## Large view, pictures and logo (2.1)

A third view shows bigger cards with a picture on top and the description
below. The picture is separate from the icon (column `image_id`): a wide logo
or a screenshot fits there, an icon would look lost. Without a picture the
card shows the icon. Pictures and the logo of the tool may have 1 MB (icons
256 KB); all are stored in the table `icons`, deduplicated, and are removed
when nothing refers to them any more. The logo is the setting `logo_id`; it
replaces 🔖 in the header and the icon in the browser tab.

## Icons from the websites (2.1)

Asked for explicitly: the admin can fetch the missing icons with a button, and
a newly added bookmark gets its icon the same way in the background. The
server opens the page, reads `<link rel="icon">` / `apple-touch-icon` (largest
first) and falls back to `/favicon.ico`.

This is a request from the server to an address the admin chose, so:

- only the admin triggers it (button, or adding a bookmark);
- only `http`/`https`; the host is resolved once and the connection goes to
  that checked IP address (no second lookup, no DNS rebinding in between);
- refused: loopback (this machine), link-local (cloud metadata such as
  169.254.169.254), unspecified, multicast and reserved addresses; private
  networks stay allowed, because intranet sites are typical bookmarks;
- at most 1 MB of HTML, 256 KB per icon, 8 s per request, 4 redirects, no
  cookies, no proxy, certificates are verified;
- only content that sniffs as an image is stored, and only for bookmarks
  that still have no icon: an icon set by hand is never replaced;
- `--no-fetch` (`MARKSMAN_NO_FETCH=1`) switches it off completely, e.g. for a
  server that must not make outgoing requests.

The website learns the address of the Marksman server and that someone keeps
a bookmark of it; that is the price of the feature.

## Default view (2.2)

The admin chooses the view visitors see first (setting `default_view`:
`tiles`, `cards` or `list`). A visitor who switches the view keeps that choice
in `localStorage`; the admin's default applies only where nobody chose. This
way the admin can present the bookmarks as a start page without taking the
choice away from the people using it.

## Buttons per row (2.2)

The admin can fix the number of buttons per row for tiles (2–12) and large
cards (1–6); 0 means automatic (as many as fit). The grid then has exactly
that many columns, and the buttons grow with them: tiles stay square
(`aspect-ratio`), pictures of large cards stay 16:9, and icon and text sizes
use container query units (`cqw`) of their button, with pixel values as
fallback for old browsers. Phones cap the number (4 tiles, 2 large cards) so a
setting meant for a wide screen does not make the buttons unusable there. The
columns are set through the CSSOM (`style.gridTemplateColumns`), which the
strict CSP allows, not through a `style` attribute.

## Pictures in dark mode (2.2)

Many logos and icons are black on a transparent background and vanish on the
dark theme. In dark mode, image icons, pictures and the logo therefore sit on
a light plate (`--plate`); letter icons need none. Inverting colours with a
CSS filter was rejected: it ruins coloured logos. For the logo of the tool,
the admin can additionally upload a version for dark mode (setting
`logo_dark_id`); the header holds both images and CSS shows the one that fits
the theme, so switching the theme needs no reload.

## Admin links and user links (2.3)

Asked for: the admin defines links that are always there, and everybody else
may add links too. There are no user accounts (one shared access token), so
user links are a shared board: everyone with access sees, changes and deletes
them. Admin links (column `pinned`) are protected: only the admin creates,
changes, stars or deletes them, and only the admin moves a link between the
two kinds. Admin links come first in every view. The migration adds `pinned`
with 0, so links that existed before are user links.

Icons are fetched automatically only for links the admin adds: otherwise any
visitor could make the server contact addresses of their choice. The admin
fetches icons for user links with the button "Fetch missing icons".
