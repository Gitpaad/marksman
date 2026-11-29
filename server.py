"""Marksman -- self-hosted bookmark manager.

Standard library only (Python 3.9+): ``http.server`` + ``sqlite3``.
No requests to third-party services: icons come from browser imports or
uploads, otherwise the UI draws a letter icon.

Run ``python3 server.py --help`` for options.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import socket
import sqlite3
import ssl
import sys
import threading
import time
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlsplit

__version__ = "2.3.0"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

logger = logging.getLogger("marksman")

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

MAX_REQUEST_BYTES = 20 * 1024 * 1024   # browser exports with icons can be large
MAX_ICON_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 1024 * 1024    # picture of a bookmark (large view) and logo of the tool
MAX_URL = 4096
MAX_TITLE = 500
MAX_DESCRIPTION = 5000
MAX_TAG = 50
MAX_TAGS = 30
MAX_QUERY = 200
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
DEFAULT_NAME = "Marksman"
MAX_NAME = 60
VIEWS = ("tiles", "cards", "list")      # tiles, large cards, list
DEFAULT_VIEW = "tiles"
#: Buttons per row the admin may choose per view; 0 = automatic (as many as fit).
COLUMNS = {"tiles": (2, 12), "cards": (1, 6)}

ALLOWED_SCHEMES = ("http", "https", "ftp", "mailto")
TOKEN_HEADER = "X-Marksman-Token"
ADMIN_HEADER = "X-Marksman-Admin"
ADMIN_ITERATIONS = 600_000
MIN_ADMIN_PASSWORD = 12
MAX_ADMIN_PASSWORD = 1024
ADMIN_SESSION_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 300
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "favicon.svg": "image/svg+xml",
}

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
# Icons may be SVG: never let them run scripts or load anything.
ICON_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    favicon TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    starred INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_tags ON bookmarks(tags);
CREATE INDEX IF NOT EXISTS idx_bookmarks_starred ON bookmarks(starred);
CREATE INDEX IF NOT EXISTS idx_bookmarks_url ON bookmarks(url);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS icons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    mime TEXT NOT NULL,
    data BLOB NOT NULL,
    created_at REAL NOT NULL
);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS bookmarks_fts USING fts5(
    title, url, description, tags, content='bookmarks', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS bookmarks_ai AFTER INSERT ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(rowid, title, url, description, tags)
    VALUES (new.id, new.title, new.url, new.description, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS bookmarks_ad AFTER DELETE ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(bookmarks_fts, rowid, title, url, description, tags)
    VALUES ('delete', old.id, old.title, old.url, old.description, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS bookmarks_au AFTER UPDATE ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(bookmarks_fts, rowid, title, url, description, tags)
    VALUES ('delete', old.id, old.title, old.url, old.description, old.tags);
    INSERT INTO bookmarks_fts(rowid, title, url, description, tags)
    VALUES (new.id, new.title, new.url, new.description, new.tags);
END;
"""


class Store:
    """All database access. One connection per call; safe across threads."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.has_fts = False
        self._init()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = self.connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            fts_existed = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'bookmarks_fts'").fetchone() is not None
            try:
                conn.executescript(FTS_SCHEMA)
                self.has_fts = True
                if not fts_existed:     # index rows that predate the search table
                    conn.execute("INSERT INTO bookmarks_fts(bookmarks_fts) VALUES ('rebuild')")
            except sqlite3.OperationalError:
                logger.warning("SQLite without FTS5: search falls back to LIKE")
            self._migrate(conn)
            conn.commit()
        finally:
            conn.close()

    def _migrate(self, conn: sqlite3.Connection) -> None:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(bookmarks)")}
        if "icon_id" not in columns:
            conn.execute("ALTER TABLE bookmarks ADD COLUMN icon_id INTEGER")
        if "pinned" not in columns:            # 2.3: admin links; existing ones are user links
            conn.execute("ALTER TABLE bookmarks ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "image_id" not in columns:          # 2.1: picture for the large view
            conn.execute("ALTER TABLE bookmarks ADD COLUMN image_id INTEGER")
        # Version 1 stored third-party favicon URLs; they are no longer used.
        conn.execute("UPDATE bookmarks SET favicon = '' WHERE favicon != ''")
        # Version 1 stored tags as typed ("a, b"); normalise for exact matching.
        for row in conn.execute("SELECT id, tags FROM bookmarks WHERE tags != ''").fetchall():
            normalised = normalise_tags(row["tags"], strict=False)
            if normalised != row["tags"]:
                conn.execute("UPDATE bookmarks SET tags = ? WHERE id = ?", (normalised, row["id"]))

    # -- queries ------------------------------------------------------------

    def list(self, q: str, tag: str, starred: bool, page: int, limit: int) -> Dict[str, Any]:
        where: List[str] = []
        params: List[Any] = []
        join = ""
        if q:
            if self.has_fts:
                join = "JOIN bookmarks_fts f ON b.id = f.rowid"
                where.append("bookmarks_fts MATCH ?")
                params.append(fts_query(q))
            else:
                for term in q.split():
                    like = "%" + like_escape(term) + "%"
                    where.append(
                        "(b.title LIKE ? ESCAPE '\\' OR b.url LIKE ? ESCAPE '\\' "
                        "OR b.description LIKE ? ESCAPE '\\' OR b.tags LIKE ? ESCAPE '\\')")
                    params.extend([like] * 4)
        if tag:
            where.append("(',' || b.tags || ',') LIKE ? ESCAPE '\\'")
            params.append("%," + like_escape(tag) + ",%")
        if starred:
            where.append("b.starred = 1")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        conn = self.connect()
        try:
            total = conn.execute(
                f"SELECT COUNT(*) FROM bookmarks b {join} {clause}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT b.* FROM bookmarks b {join} {clause} "
                "ORDER BY b.pinned DESC, b.created_at DESC, b.id DESC LIMIT ? OFFSET ?",
                (*params, limit, (page - 1) * limit)).fetchall()
            all_count = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
            starred_count = conn.execute(
                "SELECT COUNT(*) FROM bookmarks WHERE starred = 1").fetchone()[0]
        finally:
            conn.close()
        return {
            "bookmarks": [bookmark_out(r) for r in rows],
            "total": total,
            "page": page,
            "limit": limit,
            "counts": {"all": all_count, "starred": starred_count},
        }

    def get(self, bid: int) -> Dict[str, Any]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM bookmarks WHERE id = ?", (bid,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Bookmark not found.")
        return bookmark_out(row)

    def create(self, data: Dict[str, Any]) -> Dict[str, Any]:
        fields = validate_bookmark(data, partial=False)
        now = time.time()
        conn = self.connect()
        try:
            cur = conn.execute(
                "INSERT INTO bookmarks (url, title, description, tags, created_at, updated_at, starred, "
                "pinned) VALUES (?,?,?,?,?,?,?,?)",
                (fields["url"], fields.get("title") or fields["url"], fields.get("description", ""),
                 fields.get("tags", ""), now, now, int(fields.get("starred", False)),
                 int(fields.get("pinned", False))))
            conn.commit()
            bid = cur.lastrowid
        finally:
            conn.close()
        return self.get(bid)

    def update(self, bid: int, data: Dict[str, Any]) -> Dict[str, Any]:
        fields = validate_bookmark(data, partial=True)
        if "title" in fields and not fields["title"]:
            fields["title"] = fields.get("url") or self.get(bid)["url"]
        for flag in ("starred", "pinned"):
            if flag in fields:
                fields[flag] = int(fields[flag])
        fields["updated_at"] = time.time()
        conn = self.connect()
        try:
            columns = ", ".join(f"{k} = ?" for k in fields)   # keys from a fixed set
            cur = conn.execute(f"UPDATE bookmarks SET {columns} WHERE id = ?", (*fields.values(), bid))
            conn.commit()
            if cur.rowcount == 0:
                raise ApiError(HTTPStatus.NOT_FOUND, "Bookmark not found.")
        finally:
            conn.close()
        return self.get(bid)

    def delete(self, bid: int) -> None:
        conn = self.connect()
        try:
            cur = conn.execute("DELETE FROM bookmarks WHERE id = ?", (bid,))
            if cur.rowcount == 0:
                raise ApiError(HTTPStatus.NOT_FOUND, "Bookmark not found.")
            self._drop_orphan_icons(conn)
            conn.commit()
        finally:
            conn.close()

    # -- settings -----------------------------------------------------------

    def name(self) -> str:
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'name'").fetchone()
        finally:
            conn.close()
        return row["value"] if row else DEFAULT_NAME

    def default_view(self) -> str:
        """View for visitors who have not chosen one themselves (set by the admin)."""
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'default_view'").fetchone()
        finally:
            conn.close()
        return row["value"] if row and row["value"] in VIEWS else DEFAULT_VIEW

    @staticmethod
    def clean_view(value: Any) -> str:
        if value not in VIEWS:
            raise ApiError(HTTPStatus.BAD_REQUEST,
                           f"'default_view' must be one of: {', '.join(VIEWS)}.")
        return value

    def set_default_view(self, value: Any) -> str:
        view = self.clean_view(value)
        conn = self.connect()
        try:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('default_view', ?)",
                         (view,))
            conn.commit()
        finally:
            conn.close()
        return view

    def columns(self) -> Dict[str, int]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE 'columns_%'").fetchall()
        finally:
            conn.close()
        stored = {r["key"][len("columns_"):]: r["value"] for r in rows}
        out = {}
        for view, (low, high) in COLUMNS.items():
            try:
                n = int(stored.get(view, 0))
            except ValueError:
                n = 0
            out[view] = n if low <= n <= high else 0
        return out

    @staticmethod
    def clean_columns(value: Any) -> Dict[str, int]:
        if not isinstance(value, dict) or not value:
            raise ApiError(HTTPStatus.BAD_REQUEST, "'columns' must be an object such as {\"tiles\": 6}.")
        out = {}
        for view, n in value.items():
            if view not in COLUMNS:
                raise ApiError(HTTPStatus.BAD_REQUEST, f"No columns for view '{view}'.")
            low, high = COLUMNS[view]
            if isinstance(n, bool) or not isinstance(n, int) or not (n == 0 or low <= n <= high):
                raise ApiError(HTTPStatus.BAD_REQUEST,
                               f"Buttons per row for '{view}': 0 (automatic) or {low} to {high}.")
            out[view] = n
        return out

    def set_columns(self, value: Any) -> Dict[str, int]:
        columns = self.clean_columns(value)
        conn = self.connect()
        try:
            for view, n in columns.items():
                if n:
                    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                                 (f"columns_{view}", str(n)))
                else:
                    conn.execute("DELETE FROM settings WHERE key = ?", (f"columns_{view}",))
            conn.commit()
        finally:
            conn.close()
        return self.columns()

    #: Logos of the tool: the normal one, and an optional one for dark mode.
    LOGOS = {"logo": "logo_id", "logo_dark": "logo_dark_id"}

    def logo_id(self, kind: str = "logo") -> Optional[int]:
        key = self.LOGOS[kind]
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        finally:
            conn.close()
        return int(row["value"]) if row else None

    @staticmethod
    def check_logo(payload: Any) -> None:
        if payload not in (None, ""):
            decode_image(payload, MAX_IMAGE_BYTES, "Logo")

    def set_logo(self, payload: Any, kind: str = "logo") -> Optional[int]:
        """A logo of the tool: a data URL, or None/'' to remove it."""
        key = self.LOGOS[kind]
        conn = self.connect()
        try:
            if payload in (None, ""):
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                mime, data = decode_image(payload, MAX_IMAGE_BYTES, "Logo")
                image_id = self._store_icon(conn, mime, data)
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                             (key, str(image_id)))
            self._drop_orphan_icons(conn)
            conn.commit()
        finally:
            conn.close()
        return self.logo_id(kind)

    @staticmethod
    def clean_name(value: Any) -> str:
        if not isinstance(value, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "'name' must be text.")
        name = " ".join(value.split())           # trim, no line breaks or tabs
        if any(ord(c) < 0x20 or 0x7f <= ord(c) < 0xa0 for c in name):
            raise ApiError(HTTPStatus.BAD_REQUEST, "The name contains control characters.")
        if len(name) > MAX_NAME:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"The name is longer than {MAX_NAME} characters.")
        return name

    def set_name(self, value: Any) -> str:
        name = self.clean_name(value)
        conn = self.connect()
        try:
            if name:
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('name', ?)",
                             (name,))
            else:                                 # empty: back to the default name
                conn.execute("DELETE FROM settings WHERE key = 'name'")
            conn.commit()
        finally:
            conn.close()
        return self.name()

    def tags(self) -> List[Dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT tags FROM bookmarks WHERE tags != ''").fetchall()
        finally:
            conn.close()
        counts: Dict[str, int] = {}
        display: Dict[str, str] = {}
        for r in rows:
            for tag in r["tags"].split(","):
                key = tag.lower()
                if key:
                    display.setdefault(key, tag)
                    counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [{"name": display[k], "count": c} for k, c in ordered]

    # -- icons --------------------------------------------------------------

    def _store_icon(self, conn: sqlite3.Connection, mime: str, data: bytes) -> int:
        digest = hashlib.sha256(data).hexdigest()
        # INSERT OR IGNORE, then look up: two background fetches may store the
        # same picture at the same time (one site, one favicon).
        conn.execute(
            "INSERT OR IGNORE INTO icons (sha256, mime, data, created_at) VALUES (?,?,?,?)",
            (digest, mime, sqlite3.Binary(data), time.time()))
        return int(conn.execute("SELECT id FROM icons WHERE sha256 = ?", (digest,)).fetchone()["id"])

    @staticmethod
    def _drop_orphan_icons(conn: sqlite3.Connection) -> None:
        # The table icons holds every stored picture: icons, large-view pictures
        # and the logo. Each branch excludes NULL (NOT IN with NULL keeps all).
        conn.execute(
            "DELETE FROM icons WHERE id NOT IN ("
            "SELECT icon_id FROM bookmarks WHERE icon_id IS NOT NULL "
            "UNION SELECT image_id FROM bookmarks WHERE image_id IS NOT NULL "
            "UNION SELECT CAST(value AS INTEGER) FROM settings "
            "WHERE key IN ('logo_id', 'logo_dark_id'))")

    # Picture columns of a bookmark: (column, size limit, name in messages).
    PICTURES = {"icon": ("icon_id", MAX_ICON_BYTES, "Icon"),
                "image": ("image_id", MAX_IMAGE_BYTES, "Picture")}

    def set_icon(self, bid: int, payload: Any, kind: str = "icon") -> Dict[str, Any]:
        column, limit, label = self.PICTURES[kind]      # fixed set: safe in SQL
        mime, data = decode_image(payload, limit, label)
        conn = self.connect()
        try:
            if conn.execute("SELECT 1 FROM bookmarks WHERE id = ?", (bid,)).fetchone() is None:
                raise ApiError(HTTPStatus.NOT_FOUND, "Bookmark not found.")
            icon_id = self._store_icon(conn, mime, data)
            conn.execute(f"UPDATE bookmarks SET {column} = ?, updated_at = ? WHERE id = ?",
                         (icon_id, time.time(), bid))
            self._drop_orphan_icons(conn)
            conn.commit()
        finally:
            conn.close()
        return self.get(bid)

    def clear_icon(self, bid: int, kind: str = "icon") -> Dict[str, Any]:
        column = self.PICTURES[kind][0]
        conn = self.connect()
        try:
            cur = conn.execute(f"UPDATE bookmarks SET {column} = NULL, updated_at = ? WHERE id = ?",
                               (time.time(), bid))
            if cur.rowcount == 0:
                raise ApiError(HTTPStatus.NOT_FOUND, "Bookmark not found.")
            self._drop_orphan_icons(conn)
            conn.commit()
        finally:
            conn.close()
        return self.get(bid)

    def without_icon(self) -> List[Tuple[int, str]]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT id, url FROM bookmarks WHERE icon_id IS NULL "
                                "AND (url LIKE 'http://%' OR url LIKE 'https://%') ORDER BY id").fetchall()
        finally:
            conn.close()
        return [(r["id"], r["url"]) for r in rows]

    def set_icon_if_missing(self, bid: int, mime: str, data: bytes) -> bool:
        """Fetched icon: only for a bookmark that still has none (never over a manual one)."""
        conn = self.connect()
        try:
            if conn.execute("SELECT 1 FROM bookmarks WHERE id = ? AND icon_id IS NULL",
                            (bid,)).fetchone() is None:
                return False
            icon_id = self._store_icon(conn, mime, data)
            cur = conn.execute("UPDATE bookmarks SET icon_id = ? WHERE id = ? AND icon_id IS NULL",
                               (icon_id, bid))
            self._drop_orphan_icons(conn)
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def icon(self, icon_id: int) -> Tuple[str, bytes]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT mime, data FROM icons WHERE id = ?", (icon_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Icon not found.")
        return row["mime"], bytes(row["data"])

    # -- import / export ------------------------------------------------------

    def import_items(self, items: Iterable[Dict[str, Any]]) -> Dict[str, int]:
        imported = skipped = duplicates = found = 0
        now = time.time()
        conn = self.connect()
        try:
            seen = {r["url"] for r in conn.execute("SELECT url FROM bookmarks")}
            for item in items:
                found += 1
                try:
                    fields = validate_bookmark(item, partial=False, strict=False)
                except ApiError:
                    skipped += 1
                    continue
                if fields["url"] in seen:
                    duplicates += 1
                    continue
                seen.add(fields["url"])
                pictures = {}
                for kind, (column, limit, label) in self.PICTURES.items():
                    pictures[column] = None
                    if item.get(kind):
                        try:
                            pictures[column] = self._store_icon(
                                conn, *decode_image(item[kind], limit, label))
                        except ApiError:
                            pass
                created = timestamp(item.get("created_at"), now)
                updated = timestamp(item.get("updated_at"), created)
                conn.execute(
                    "INSERT INTO bookmarks (url, title, description, tags, created_at, updated_at, "
                    "starred, icon_id, image_id, pinned) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (fields["url"], fields.get("title") or fields["url"],
                     fields.get("description", ""), fields.get("tags", ""), created, updated,
                     int(fields.get("starred", False)), pictures["icon_id"], pictures["image_id"],
                     int(fields.get("pinned", False))))
                imported += 1
            conn.commit()
        finally:
            conn.close()
        return {"imported": imported, "total_found": found,
                "duplicates": duplicates, "skipped": skipped}

    def export(self) -> Dict[str, Any]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT b.*, i.mime AS icon_mime, i.data AS icon_data, "
                "p.mime AS image_mime, p.data AS image_data FROM bookmarks b "
                "LEFT JOIN icons i ON i.id = b.icon_id LEFT JOIN icons p ON p.id = b.image_id "
                "ORDER BY b.created_at DESC, b.id DESC"
            ).fetchall()
        finally:
            conn.close()

        def data_url(mime: Optional[str], data: Optional[bytes]) -> Optional[str]:
            if data is None:
                return None
            return f"data:{mime};base64,{base64.b64encode(bytes(data)).decode('ascii')}"

        out = []
        for r in rows:
            item = bookmark_out(r)
            item.pop("icon_id", None)
            item.pop("image_id", None)
            item["icon"] = data_url(r["icon_mime"], r["icon_data"])
            item["image"] = data_url(r["image_mime"], r["image_data"])
            out.append(item)
        return {"app": "marksman", "version": __version__, "exported_at": time.time(),
                "bookmarks": out}


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def bookmark_out(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "url": row["url"],
        "title": row["title"],
        "description": row["description"] or "",
        "tags": row["tags"] or "",
        "starred": bool(row["starred"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "icon_id": row["icon_id"],
        "image_id": row["image_id"],
        "pinned": bool(row["pinned"]),
    }


def normalise_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, "URL must be text.")
    url = value.strip()
    if not url:
        raise ApiError(HTTPStatus.BAD_REQUEST, "URL is required.")
    if len(url) > MAX_URL:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"URL is longer than {MAX_URL} characters.")
    if any(ord(c) < 0x20 or c == "\x7f" for c in url):
        raise ApiError(HTTPStatus.BAD_REQUEST, "URL contains control characters.")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        url = "https://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ApiError(HTTPStatus.BAD_REQUEST,
                       f"URL scheme '{scheme}' is not allowed (use {', '.join(ALLOWED_SCHEMES)}).")
    if scheme != "mailto" and not parts.netloc:
        raise ApiError(HTTPStatus.BAD_REQUEST, "URL has no host.")
    return url


def normalise_tags(value: Any, strict: bool = True) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        parts = [str(v) for v in value]
    elif isinstance(value, str):
        parts = value.split(",")
    else:
        raise ApiError(HTTPStatus.BAD_REQUEST, "Tags must be text or a list.")
    result: List[str] = []
    seen = set()
    for part in parts:
        tag = " ".join(part.split())          # trim and collapse whitespace
        if not tag:
            continue
        if len(tag) > MAX_TAG:
            if strict:
                raise ApiError(HTTPStatus.BAD_REQUEST, f"Tag longer than {MAX_TAG} characters.")
            tag = tag[:MAX_TAG]
        if tag.lower() in seen:
            continue
        seen.add(tag.lower())
        result.append(tag)
    if len(result) > MAX_TAGS:
        if strict:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"At most {MAX_TAGS} tags per bookmark.")
        result = result[:MAX_TAGS]
    return ",".join(result)


def _text(data: Dict[str, Any], key: str, limit: int, strict: bool) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"'{key}' must be text.")
    value = value.strip()
    if len(value) > limit:
        if strict:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"'{key}' is longer than {limit} characters.")
        value = value[:limit]
    return value


def validate_bookmark(data: Any, partial: bool, strict: bool = True) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise ApiError(HTTPStatus.BAD_REQUEST, "Bookmark must be an object.")
    out: Dict[str, Any] = {}
    if "url" in data or not partial:
        out["url"] = normalise_url(data.get("url"))
    if "title" in data or not partial:
        out["title"] = _text(data, "title", MAX_TITLE, strict)
    if "description" in data or not partial:
        out["description"] = _text(data, "description", MAX_DESCRIPTION, strict)
    if "tags" in data or not partial:
        out["tags"] = normalise_tags(data.get("tags"), strict)
    for flag in ("starred", "pinned"):
        if flag in data or not partial:
            value = data.get(flag, False)
            if isinstance(value, int) and value in (0, 1):
                value = bool(value)
            if not isinstance(value, bool):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"'{flag}' must be true or false.")
            out[flag] = value
    return out


def timestamp(value: Any, default: float) -> float:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return default
    if ts > 1e11:            # milliseconds or microseconds
        ts /= 1000 if ts < 1e14 else 1_000_000
    return ts if 0 < ts < 4102444800 else default    # before 2100


def like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def fts_query(q: str) -> str:
    """User input as FTS5 query: every word a quoted prefix term, all required."""
    terms = []
    for word in q.split():
        word = word.replace('"', '""')
        terms.append(f'"{word}"*')
    return " ".join(terms) if terms else '""'


def sniff_image(data: bytes) -> Optional[str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if (head.startswith((b"<svg", b"<?xml", b"<!--", b"<!DOCTYPE svg"))
            and re.search(rb"<svg[\s>]", head, re.I)):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return "image/svg+xml"
    return None


def decode_image(payload: Any, max_bytes: int = MAX_ICON_BYTES,
                 label: str = "Icon") -> Tuple[str, bytes]:
    """Picture from a data URL (``data:image/png;base64,...``) or ``{"data": ...}``."""
    if isinstance(payload, dict):
        payload = payload.get("data")
    if not isinstance(payload, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} must be a data URL.")
    raw = payload.strip()
    if raw.startswith("data:"):
        header, sep, raw = raw.partition(",")
        if not sep or ";base64" not in header.lower():
            raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} data URL must be base64.")
    too_large = f"{label} is larger than {max_bytes // 1024} KB."
    if len(raw) > max_bytes * 4 // 3 + 8:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, too_large)
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} is not valid base64.") from None
    if not data:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} is empty.")
    if len(data) > max_bytes:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, too_large)
    mime = sniff_image(data)
    if mime is None:
        raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                       f"{label} must be PNG, JPEG, GIF, WebP, ICO or SVG.")
    return mime, data


decode_icon = decode_image   # name used up to 2.0


# ---------------------------------------------------------------------------
# Import parsers
# ---------------------------------------------------------------------------

class BookmarkHTMLParser(HTMLParser):
    """Netscape bookmark file (Chrome, Firefox, Edge, Safari exports)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.bookmarks: List[Dict[str, Any]] = []
        self._current: Optional[Dict[str, str]] = None
        self._text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "a":
            self._current = {k: (v or "") for k, v in attrs}
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current is not None:
            a = self._current
            self._current = None
            self.bookmarks.append({
                "url": a.get("href", ""),
                "title": "".join(self._text).strip(),
                "tags": a.get("tags", ""),
                "icon": a.get("icon") or None,
                "created_at": a.get("add_date"),
                "updated_at": a.get("last_modified"),
            })

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._text.append(data)


def parse_import(content: str) -> List[Dict[str, Any]]:
    text = content.lstrip("﻿ \t\r\n")
    if text.startswith(("[", "{")):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "File is not valid JSON.") from None
        if isinstance(data, dict):
            data = data.get("bookmarks")
        if not isinstance(data, list):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON must be a Marksman export.")
        return [item if isinstance(item, dict) else {} for item in data]
    parser = BookmarkHTMLParser()
    parser.feed(text)
    parser.close()
    return parser.bookmarks


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def host_name(value: str) -> str:
    """Host header without port ('[::1]:6600' -> '::1')."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def is_loopback(address: str) -> bool:
    if address.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False

# ---------------------------------------------------------------------------
# Icons from the websites themselves (admin button, and when adding)
# ---------------------------------------------------------------------------

FETCH_TIMEOUT = 8                  # seconds per request
FETCH_MAX_PAGE = 1024 * 1024       # bytes of HTML read to find the icon links
FETCH_MAX_REDIRECTS = 4
FETCH_WORKERS = 4
FETCH_USER_AGENT = "Mozilla/5.0 (compatible; Marksman bookmark icons)"
#: Loopback (this machine) is refused; tests switch it on for a local web server.
FETCH_ALLOW_LOOPBACK = False


class FetchError(Exception):
    pass


def fetch_ip_allowed(ip: str) -> bool:
    """Where the server may connect to fetch an icon.

    Refused: this machine (loopback), link-local (cloud metadata such as
    169.254.169.254), unspecified, multicast and reserved addresses.
    Private networks stay allowed: intranet sites have icons too.
    """
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    if addr.is_loopback:
        return FETCH_ALLOW_LOOPBACK
    return not (addr.is_link_local or addr.is_unspecified or addr.is_multicast or addr.is_reserved)


def _resolve(host: str, port: int) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise FetchError(f"cannot resolve {host}: {e}") from None
    for info in infos:
        ip = info[4][0]
        if fetch_ip_allowed(ip):
            return ip
    raise FetchError(f"address of {host} not allowed")


class _PinnedHTTP(http.client.HTTPConnection):
    """Connects to the checked IP address (no second DNS lookup)."""

    def __init__(self, host: str, port: int, ip: str, **kw: Any) -> None:
        super().__init__(host, port, **kw)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, ip: str, **kw: Any) -> None:
        super().__init__(host, port, context=ssl.create_default_context(), **kw)
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch_url(url: str, max_bytes: int) -> Tuple[str, str, bytes]:
    """GET with redirects; returns (final URL, content type, body). No cookies, no proxy."""
    for _ in range(FETCH_MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise FetchError("only http and https")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = _resolve(parts.hostname, port)
        cls = _PinnedHTTPS if parts.scheme == "https" else _PinnedHTTP
        conn = cls(parts.hostname, port, ip, timeout=FETCH_TIMEOUT)
        try:
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            conn.request("GET", path, headers={"User-Agent": FETCH_USER_AGENT, "Accept": "*/*"})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                if not location:
                    raise FetchError("redirect without location")
                url = urljoin(url, location)
                continue
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status}")
            data = resp.read(max_bytes + 1)
            return url, resp.getheader("Content-Type", ""), data
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise FetchError(str(e) or e.__class__.__name__) from None
        finally:
            conn.close()
    raise FetchError("too many redirects")


class IconLinkParser(HTMLParser):
    """Collects <link rel="...icon..." href sizes type> of a page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: List[Tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag != "link":
            return
        a = {k: (v or "") for k, v in attrs}
        rel = a.get("rel", "").lower().split()
        href = a.get("href", "").strip()
        if not href or "icon" not in " ".join(rel) or "mask-icon" in rel:
            return
        score = 16
        if "apple-touch-icon" in rel or "apple-touch-icon-precomposed" in rel:
            score = 180
        for size in a.get("sizes", "").lower().split():
            if size == "any":
                score = max(score, 512)
            elif "x" in size and size.split("x", 1)[0].isdigit():
                score = max(score, int(size.split("x", 1)[0]))
        if a.get("type", "").lower() == "image/svg+xml" or href.lower().split("?")[0].endswith(".svg"):
            score = max(score, 512)
        self.links.append((score, href))


def find_icon(page_url: str) -> Tuple[str, bytes]:
    """Icon of a website: the links in its HTML (largest first), then /favicon.ico."""
    candidates: List[str] = []
    try:
        final, ctype, html = fetch_url(page_url, FETCH_MAX_PAGE)
        if "html" in ctype.lower() or html.lstrip()[:1] == b"<":
            parser = IconLinkParser()
            try:
                parser.feed(html[:FETCH_MAX_PAGE].decode("utf-8", "replace"))
            except Exception:                      # broken HTML: use what was found
                pass
            for _score, href in sorted(parser.links, key=lambda x: -x[0]):
                candidates.append(href if href.startswith("data:") else urljoin(final, href))
        base = final
    except FetchError:
        base = page_url
    candidates.append(urljoin(base, "/favicon.ico"))
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            if candidate.startswith("data:"):
                return decode_image(candidate)
            _url, _ctype, data = fetch_url(candidate, MAX_ICON_BYTES)
            if len(data) > MAX_ICON_BYTES:
                continue
            mime = sniff_image(data)
            if mime:
                return mime, data
        except (FetchError, ApiError):
            continue
    raise FetchError("no icon found")


class IconFetcher:
    """Background workers that fetch missing icons; progress for the admin page."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._queue: "queue.Queue[Tuple[int, str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._started = False
        self._pending: set = set()
        self.counts = {"queued": 0, "done": 0, "found": 0, "failed": 0}

    def _start(self) -> None:
        if self._started:
            return
        self._started = True
        for _ in range(FETCH_WORKERS):
            threading.Thread(target=self._work, daemon=True, name="icon-fetch").start()

    def add(self, items: Iterable[Tuple[int, str]]) -> int:
        added = 0
        with self._lock:
            if not self._pending:                  # new round: start counting afresh
                self.counts = {"queued": 0, "done": 0, "found": 0, "failed": 0}
            self._start()
            for bid, url in items:
                if bid in self._pending:
                    continue
                self._pending.add(bid)
                self.counts["queued"] += 1
                self._queue.put((bid, url))
                added += 1
        return added

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.counts, running=bool(self._pending))

    def _work(self) -> None:
        while True:
            bid, url = self._queue.get()
            found = False
            try:
                mime, data = find_icon(url)
                found = self.store.set_icon_if_missing(bid, mime, data)
            except FetchError as e:
                logger.info("icon for bookmark %s: %s", bid, e)
            except Exception:
                logger.exception("icon for bookmark %s failed", bid)
            with self._lock:
                self._pending.discard(bid)
                self.counts["done"] += 1
                self.counts["found" if found else "failed"] += 1


# ---------------------------------------------------------------------------
# Admin mode
# ---------------------------------------------------------------------------

def hash_password(password: str, iterations: int = ADMIN_ITERATIONS,
                  salt: Optional[bytes] = None) -> str:
    """PBKDF2-SHA256 as 'pbkdf2_sha256:<iterations>:<salt>:<hash>' (base64url).

    No '$' or quotes: the value goes into a systemd environment file.
    """
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    enc = lambda b: base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")   # noqa: E731
    return f"pbkdf2_sha256:{iterations}:{enc(salt)}:{enc(digest)}"


def _parse_hash(stored: str) -> Optional[Tuple[int, bytes, bytes]]:
    parts = stored.strip().split(":")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return None
    try:
        iterations = int(parts[1])
        dec = lambda t: base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))      # noqa: E731
        salt, digest = dec(parts[2]), dec(parts[3])
    except (ValueError, binascii.Error):
        return None
    if not 1000 <= iterations <= 10_000_000 or len(salt) < 8 or len(digest) != 32:
        return None
    return iterations, salt, digest


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse_hash(stored)
    if parsed is None:
        return False
    iterations, salt, digest = parsed
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, digest)


class AdminAuth:
    """Admin password (hash only) and the admin sessions in memory.

    Without a hash the admin mode is off and everyone with access may edit.
    """

    def __init__(self, stored_hash: Optional[str]) -> None:
        if stored_hash and _parse_hash(stored_hash) is None:
            raise ValueError("invalid admin password hash")
        self.stored_hash = stored_hash or None
        self._sessions: Dict[str, float] = {}
        self._failures: Dict[str, Tuple[int, float]] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.stored_hash is not None

    def login(self, password: Any, client: str) -> str:
        if not self.enabled:
            raise ApiError(HTTPStatus.NOT_FOUND, "Admin mode is not set up.")
        if not isinstance(password, str) or len(password) > MAX_ADMIN_PASSWORD:
            raise ApiError(HTTPStatus.BAD_REQUEST, "'password' must be text.")
        now = time.time()
        with self._lock:
            count, since = self._failures.get(client, (0, now))
            if count >= LOGIN_MAX_FAILURES and now - since < LOGIN_LOCK_SECONDS:
                wait = int(LOGIN_LOCK_SECONDS - (now - since)) // 60 + 1
                raise ApiError(HTTPStatus.TOO_MANY_REQUESTS,
                               f"Too many failed attempts. Try again in {wait} minute(s).")
        if not verify_password(password, self.stored_hash or ""):
            with self._lock:
                count, since = self._failures.get(client, (0, now))
                if now - since >= LOGIN_LOCK_SECONDS:
                    count, since = 0, now
                self._failures[client] = (count + 1, since if count else now)
            logger.warning("%s admin login failed", client)
            # 403, not 401: 401 means "access token wrong" to the UI.
            raise ApiError(HTTPStatus.FORBIDDEN, "Wrong admin password.")
        session = secrets.token_urlsafe(32)
        with self._lock:
            self._failures.pop(client, None)
            self._sessions = {k: v for k, v in self._sessions.items() if v > now}
            self._sessions[session] = now + ADMIN_SESSION_SECONDS
        logger.info("%s admin login", client)
        return session

    def logout(self, session: str) -> None:
        with self._lock:
            self._sessions.pop(session, None)

    def is_admin(self, session: str) -> bool:
        if not self.enabled:
            return True
        if not session:
            return False
        with self._lock:
            for known, expires in self._sessions.items():
                if hmac.compare_digest(known.encode("utf-8", "replace"),
                                       session.encode("utf-8", "replace")):
                    return expires > time.time()
        return False


class MarksmanServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: Tuple[str, int], store: Store, token: Optional[str],
                 hostnames: Iterable[str] = (), cert: Optional[str] = None,
                 key: Optional[str] = None, admin_hash: Optional[str] = None,
                 fetch_icons: bool = True) -> None:
        self.store = store
        self.token = token
        self.admin = AdminAuth(admin_hash)
        self.fetcher = IconFetcher(store) if fetch_icons else None
        self.hostnames = frozenset(h.strip().lower() for h in hostnames if h.strip())
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, Handler)
        self.tls = bool(cert)
        if cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cert, key or None)
            # Handshake in the request thread (Handler.setup), not in accept():
            # a slow client must not block the server.
            self.socket = ctx.wrap_socket(self.socket, server_side=True,
                                          do_handshake_on_connect=False)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Broken connections and failed TLS handshakes: one line, no traceback.
        exc = sys.exc_info()[1]
        if isinstance(exc, (OSError, ssl.SSLError)):
            logger.info("%s connection error: %s", client_address[0], exc.__class__.__name__)
        else:
            logger.exception("Request failed")


ROUTE_BOOKMARK = re.compile(r"^/api/bookmarks/(\d{1,12})$")
ROUTE_BOOKMARK_ICON = re.compile(r"^/api/bookmarks/(\d{1,12})/(icon|image)$")
ROUTE_ICON = re.compile(r"^/api/icons/(\d{1,12})$")


class Handler(BaseHTTPRequestHandler):
    server: MarksmanServer
    server_version = "Marksman"
    sys_version = ""
    timeout = 30            # seconds per socket operation (slow clients)

    def setup(self) -> None:
        super().setup()
        if isinstance(self.connection, ssl.SSLSocket):
            self.connection.do_handshake()

    # -- origin checks --------------------------------------------------------

    def _host_allowed(self) -> bool:
        """Reject foreign Host headers (DNS rebinding)."""
        name = host_name(self.headers.get("Host", ""))
        if name in LOOPBACK_NAMES:
            return True
        bound = str(self.server.server_address[0]).lower()
        if is_loopback(bound):
            return False
        if self.server.hostnames:
            return name in self.server.hostnames or name == bound
        return True

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        if origin == "null":
            return False
        netloc = urlsplit(origin).netloc.lower()
        if not netloc:
            return False
        if netloc in (self.headers.get("Host", "").lower(),
                      self.headers.get("X-Forwarded-Host", "").lower()):
            return True
        return host_name(netloc) in self.server.hostnames

    def _authorised(self) -> bool:
        expected = self.server.token
        if not expected:
            return True
        supplied = self.headers.get(TOKEN_HEADER, "")
        return hmac.compare_digest(supplied.encode("utf-8", "replace"),
                                   expected.encode("utf-8", "replace"))

    def _is_admin(self) -> bool:
        return self.server.admin.is_admin(self.headers.get(ADMIN_HEADER, ""))

    def _require_admin(self) -> None:
        if not self._is_admin():
            raise ApiError(HTTPStatus.FORBIDDEN, "Admin login required to edit.")

    def _require_edit(self, bid: int) -> Dict[str, Any]:
        """User links: everyone with access. Admin links (pinned): only the admin."""
        bookmark = self.server.store.get(bid)              # 404 if missing
        if bookmark["pinned"] and not self._is_admin():
            raise ApiError(HTTPStatus.FORBIDDEN, "Admin login required to change an admin link.")
        return bookmark

    def _check_pin(self, body: Dict[str, Any]) -> None:
        if "pinned" in body and not self._is_admin():
            raise ApiError(HTTPStatus.FORBIDDEN, "Admin login required for admin links.")

    # -- dispatch -----------------------------------------------------------

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        try:
            if not self._host_allowed():
                raise ApiError(HTTPStatus.FORBIDDEN, "Unknown host name.")
            parts = urlsplit(self.path)
            path = parts.path
            if method == "GET" and not path.startswith("/api/"):
                self._serve_static(path)
                return
            if not path.startswith("/api/"):
                raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")
            if path == "/api/health" and method == "GET":
                # Without token: service scripts check readiness (no data here).
                self._send_json({"status": "ready", "app": "marksman", "version": __version__})
                return
            if method != "GET":
                if not self._origin_allowed():
                    raise ApiError(HTTPStatus.FORBIDDEN, "Request from foreign origin rejected.")
            if not self._authorised():
                raise ApiError(HTTPStatus.UNAUTHORIZED, "Access token missing or wrong.")
            self._api(method, path, parse_qs(parts.query))
        except ApiError as e:
            self._send_error(e.status, e.message)
        except Exception:                      # never leak internals
            logger.exception("Request failed")
            self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "Internal error.")

    def _api(self, method: str, path: str, query: Dict[str, List[str]]) -> None:
        store = self.server.store
        if path == "/api/bookmarks":
            if method == "GET":
                self._send_json(store.list(**list_params(query)))
            elif method == "POST":
                body = self._read_json()
                if body.get("pinned"):
                    self._check_pin(body)
                created = store.create(body)
                # Fetch its icon in the background; an icon uploaded right after
                # wins (the fetch only fills bookmarks that still have none).
                # Only for the admin: otherwise any visitor could make the server
                # contact addresses of their choice. User links get theirs from
                # the admin button "Fetch missing icons".
                if (self.server.fetcher and self._is_admin()
                        and created["url"].startswith(("http://", "https://"))):
                    self.server.fetcher.add([(created["id"], created["url"])])
                self._send_json(created, HTTPStatus.CREATED)
            else:
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")
            return
        m = ROUTE_BOOKMARK.match(path)
        if m:
            bid = int(m.group(1))
            if method == "GET":
                self._send_json(store.get(bid))
            elif method == "PUT":
                self._require_edit(bid)
                body = self._read_json()
                self._check_pin(body)
                self._send_json(store.update(bid, body))
            elif method == "DELETE":
                self._require_edit(bid)
                store.delete(bid)
                self._send_json({"status": "deleted"})
            else:
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")
            return
        m = ROUTE_BOOKMARK_ICON.match(path)
        if m:
            bid, kind = int(m.group(1)), m.group(2)
            if method == "PUT":
                self._require_edit(bid)
                self._send_json(store.set_icon(bid, self._read_json(), kind))
            elif method == "DELETE":
                self._require_edit(bid)
                self._send_json(store.clear_icon(bid, kind))
            else:
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")
            return
        if path == "/api/icons/fetch":
            self._require_admin()
            if self.server.fetcher is None:
                raise ApiError(HTTPStatus.NOT_FOUND, "Fetching icons is switched off (--no-fetch).")
            if method == "POST":
                self.server.fetcher.add(store.without_icon())
            elif method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")
            self._send_json(self.server.fetcher.status())
            return
        m = ROUTE_ICON.match(path)
        if m and method == "GET":
            mime, data = store.icon(int(m.group(1)))
            self._send_bytes(data, mime, extra_csp=ICON_CSP, cache="private, max-age=86400")
            return
        if path == "/api/tags" and method == "GET":
            self._send_json(store.tags())
            return
        if path == "/api/import" and method == "POST":
            self._require_admin()
            body = self._read_json()
            content = body.get("content")
            if not isinstance(content, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "'content' must be the file text.")
            self._send_json(store.import_items(parse_import(content)))
            return
        if path == "/api/export" and method == "GET":
            data = json.dumps(store.export(), ensure_ascii=False, indent=1).encode("utf-8")
            name = time.strftime("marksman-%Y%m%d.json")
            self._send_bytes(data, "application/json; charset=utf-8",
                             disposition=f'attachment; filename="{name}"')
            return
        if path == "/api/info" and method == "GET":
            self._send_json({"version": __version__, "search": "fts5" if store.has_fts else "like",
                             "admin_enabled": self.server.admin.enabled,
                             "can_edit": self._is_admin(), "name": store.name(),
                             "logo_id": store.logo_id(),
                             "logo_dark_id": store.logo_id("logo_dark"),
                             "fetch_icons": self.server.fetcher is not None,
                             "default_view": store.default_view(),
                             "columns": store.columns()})
            return
        if path == "/api/settings" and method == "PUT":
            self._require_admin()
            body = self._read_json()
            keys = ("name", "logo", "logo_dark", "default_view", "columns")
            if not any(k in body for k in keys):
                raise ApiError(HTTPStatus.BAD_REQUEST,
                               f"Nothing to change ({', '.join(repr(k) for k in keys)}).")
            # Check first: a bad value changes nothing.
            if "name" in body:
                store.clean_name(body["name"])
            if "default_view" in body:
                store.clean_view(body["default_view"])
            if "columns" in body:
                store.clean_columns(body["columns"])
            for kind in Store.LOGOS:
                if kind in body:
                    store.check_logo(body[kind])
            for kind in Store.LOGOS:
                if kind in body:
                    store.set_logo(body[kind], kind)
            if "name" in body:
                store.set_name(body["name"])
            if "default_view" in body:
                store.set_default_view(body["default_view"])
            if "columns" in body:
                store.set_columns(body["columns"])
            self._send_json({"name": store.name(), "logo_id": store.logo_id(),
                             "logo_dark_id": store.logo_id("logo_dark"),
                             "default_view": store.default_view(), "columns": store.columns()})
            return
        if path == "/api/admin/login" and method == "POST":
            session = self.server.admin.login(self._read_json().get("password"),
                                              self.client_address[0])
            self._send_json({"session": session, "expires_in": ADMIN_SESSION_SECONDS})
            return
        if path == "/api/admin/logout" and method == "POST":
            self.server.admin.logout(self.headers.get(ADMIN_HEADER, ""))
            self._send_json({"status": "logged out"})
            return
        raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")

    # -- input / output -------------------------------------------------------

    def _read_json(self) -> Dict[str, Any]:
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Requests must be application/json.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.") from None
        if length < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
        if length > MAX_REQUEST_BYTES:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                           f"Request is larger than {MAX_REQUEST_BYTES // (1024 * 1024)} MB.")
        if length == 0:
            return {}
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Request is not valid JSON.") from None
        if not isinstance(payload, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Request must be a JSON object.")
        return payload

    def _serve_static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path == "/favicon.ico":
            name = "favicon.svg"
        elif path.startswith("/static/"):
            name = path[len("/static/"):]
        else:
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")
        mime = STATIC_FILES.get(name)       # fixed list: no path traversal
        if mime is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")
        try:
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                data = f.read()
        except OSError:
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.") from None
        self._send_bytes(data, mime, cache="no-cache")

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status=status)

    def _send_error(self, status: int, message: str) -> None:
        try:
            self._send_json({"error": message}, status)
        except OSError:
            pass

    def _send_bytes(self, data: bytes, mime: str, status: int = HTTPStatus.OK,
                    extra_csp: Optional[str] = None, cache: str = "no-store",
                    disposition: Optional[str] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if getattr(self.server, "tls", False):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Content-Security-Policy", extra_csp or CSP)
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        # Path without query string: searches are private.
        logger.info("%s %s", self.address_string(), (format % args).split("?", 1)[0])

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        method, _, rest = (self.requestline or "").partition(" ")
        path = rest.split(" ", 1)[0].split("?", 1)[0]
        logger.info("%s %s %s %s", self.address_string(), method, path,
                    getattr(code, "value", code))


def list_params(query: Dict[str, List[str]]) -> Dict[str, Any]:
    def one(key: str, default: str = "") -> str:
        values = query.get(key)
        return values[0] if values else default

    def number(key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(one(key, str(default)))
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"'{key}' must be a number.") from None
        return max(low, min(high, value))

    q = one("q").strip()
    if len(q) > MAX_QUERY:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"Search is longer than {MAX_QUERY} characters.")
    return {
        "q": q,
        "tag": " ".join(one("tag").split())[:MAX_TAG],
        "starred": one("starred").lower() in ("1", "true", "yes"),
        "page": number("page", 1, 1, 1_000_000),
        "limit": number("limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
    }


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------

def load_or_create_token(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            token = f.read().strip()
        if len(token) >= 16:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return token


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(description="Marksman bookmark manager")
    p.add_argument("--host", default=env("MARKSMAN_HOST", "127.0.0.1"),
                   help="bind address (default 127.0.0.1; env MARKSMAN_HOST)")
    p.add_argument("--port", type=int, default=int(env("MARKSMAN_PORT", "6600")),
                   help="port (default 6600; env MARKSMAN_PORT)")
    p.add_argument("--db", default=env("MARKSMAN_DB", os.path.join(BASE_DIR, "marksman.db")),
                   help="SQLite file (env MARKSMAN_DB)")
    p.add_argument("--token", default=env("MARKSMAN_TOKEN"),
                   help="access token (env MARKSMAN_TOKEN; default: generated and "
                        "stored next to the database)")
    p.add_argument("--no-token", action="store_true", default=env_flag("MARKSMAN_NO_TOKEN"),
                   help="disable the access token, e.g. behind an authenticating "
                        "reverse proxy (env MARKSMAN_NO_TOKEN=1)")
    p.add_argument("--hostname", action="append",
                   default=[h for h in env("MARKSMAN_HOSTNAMES", "").split(",") if h.strip()],
                   help="allowed Host name when not bound to localhost; repeatable "
                        "(env MARKSMAN_HOSTNAMES, comma separated)")
    p.add_argument("--cert", default=env("MARKSMAN_CERT"),
                   help="TLS certificate (PEM) for HTTPS (env MARKSMAN_CERT)")
    p.add_argument("--key", default=env("MARKSMAN_KEY"),
                   help="private key for --cert, if not in the same file (env MARKSMAN_KEY)")
    p.add_argument("--no-fetch", action="store_true", default=env_flag("MARKSMAN_NO_FETCH"),
                   help="never fetch icons from the websites (env MARKSMAN_NO_FETCH=1)")
    p.add_argument("--hash-password", action="store_true",
                   help="read an admin password from stdin, print its hash for "
                        f"MARKSMAN_ADMIN_HASH and exit (at least {MIN_ADMIN_PASSWORD} characters)")
    args = p.parse_args(argv)
    # Only from the environment: a hash in the process list helps guessing offline.
    args.admin_hash = env("MARKSMAN_ADMIN_HASH") or None
    if args.key and not args.cert:
        p.error("--key needs --cert")
    return args


def main(argv: Optional[List[str]] = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args(argv)
    if args.hash_password:
        password = sys.stdin.readline().rstrip("\r\n")
        if len(password) < MIN_ADMIN_PASSWORD:
            print(f"The admin password needs at least {MIN_ADMIN_PASSWORD} characters.",
                  file=sys.stderr)
            sys.exit(1)
        if len(password) > MAX_ADMIN_PASSWORD:
            print("The admin password is too long.", file=sys.stderr)
            sys.exit(1)
        print(hash_password(password))
        return
    if args.admin_hash and _parse_hash(args.admin_hash) is None:
        print("MARKSMAN_ADMIN_HASH is not a valid hash (python3 server.py --hash-password).",
              file=sys.stderr)
        sys.exit(2)
    store = Store(os.path.abspath(args.db))
    if args.no_token:
        token = None
    elif args.token:
        token = args.token
    else:
        token = load_or_create_token(os.path.join(os.path.dirname(store.path), "marksman.token"))
    try:
        server = MarksmanServer((args.host, args.port), store, token, args.hostname,
                                args.cert, args.key, args.admin_hash, not args.no_fetch)
    except (OSError, ssl.SSLError) as e:
        print(f"Cannot start on {args.host}:{args.port}: {e}", file=sys.stderr)
        sys.exit(2)
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    if ":" in shown:
        shown = f"[{shown}]"
    url = f"{'https' if server.tls else 'http'}://{shown}:{args.port}/"
    print(f"Marksman {__version__} on {args.host}:{args.port}, database {store.path}", flush=True)
    if token:
        print(f"Open: {url}#token={token}", flush=True)
    else:
        print(f"Open: {url}  (no access token: protect it otherwise)", flush=True)
    print("Admin mode: " + ("on (editing needs the admin password)" if server.admin.enabled
                             else "off (everyone with access may edit)"), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main(sys.argv[1:])
