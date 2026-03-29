import os
import json
import time
import sqlite3
from contextlib import asynccontextmanager
from html.parser import HTMLParser

from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "marksman.db")
STATIC_DIR = os.path.join(BASE_DIR, "static")
os.makedirs(STATIC_DIR, exist_ok=True)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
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
    """)
    conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Marksman", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


class BookmarkCreate(BaseModel):
    url: str
    title: str = ""
    description: str = ""
    tags: str = ""
    starred: bool = False


class BookmarkUpdate(BaseModel):
    url: str | None = None
    title: str | None = None
    description: str | None = None
    tags: str | None = None
    starred: bool | None = None


# ========== API ==========

@app.get("/")
async def index():
    path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(path):
        with open(path, "r") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Marksman</h1>")


@app.get("/api/bookmarks")
async def list_bookmarks(q: str = "", tag: str = "", starred: bool = False, page: int = 1, limit: int = 50):
    db = get_db()
    offset = (page - 1) * limit

    if q:
        rows = db.execute(
            "SELECT b.* FROM bookmarks b JOIN bookmarks_fts f ON b.id = f.rowid WHERE bookmarks_fts MATCH ? ORDER BY b.created_at DESC LIMIT ? OFFSET ?",
            (q, limit, offset)
        ).fetchall()
    elif tag:
        rows = db.execute(
            "SELECT * FROM bookmarks WHERE tags LIKE ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (f"%{tag}%", limit, offset)
        ).fetchall()
    elif starred:
        rows = db.execute(
            "SELECT * FROM bookmarks WHERE starred = 1 ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset)
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM bookmarks ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset)
        ).fetchall()

    total = db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    db.close()

    return {
        "bookmarks": [dict(r) for r in rows],
        "total": total,
        "page": page,
    }


@app.post("/api/bookmarks")
async def create_bookmark(b: BookmarkCreate):
    db = get_db()
    now = time.time()
    favicon = f"https://www.google.com/s2/favicons?domain={b.url}&sz=32"
    cur = db.execute(
        "INSERT INTO bookmarks (url, title, description, tags, favicon, created_at, updated_at, starred) VALUES (?,?,?,?,?,?,?,?)",
        (b.url, b.title or b.url, b.description, b.tags, favicon, now, now, int(b.starred))
    )
    db.commit()
    row = db.execute("SELECT * FROM bookmarks WHERE id = ?", (cur.lastrowid,)).fetchone()
    db.close()
    return dict(row)


@app.put("/api/bookmarks/{bid}")
async def update_bookmark(bid: int, b: BookmarkUpdate):
    db = get_db()
    existing = db.execute("SELECT * FROM bookmarks WHERE id = ?", (bid,)).fetchone()
    if not existing:
        db.close()
        raise HTTPException(404)

    updates = {}
    if b.url is not None: updates["url"] = b.url
    if b.title is not None: updates["title"] = b.title
    if b.description is not None: updates["description"] = b.description
    if b.tags is not None: updates["tags"] = b.tags
    if b.starred is not None: updates["starred"] = int(b.starred)
    updates["updated_at"] = time.time()

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    db.execute(f"UPDATE bookmarks SET {set_clause} WHERE id = ?", (*updates.values(), bid))
    db.commit()
    row = db.execute("SELECT * FROM bookmarks WHERE id = ?", (bid,)).fetchone()
    db.close()
    return dict(row)


@app.delete("/api/bookmarks/{bid}")
async def delete_bookmark(bid: int):
    db = get_db()
    db.execute("DELETE FROM bookmarks WHERE id = ?", (bid,))
    db.commit()
    db.close()
    return {"status": "deleted"}


@app.get("/api/tags")
async def list_tags():
    db = get_db()
    rows = db.execute("SELECT tags FROM bookmarks WHERE tags != ''").fetchall()
    tag_counts = {}
    for r in rows:
        for tag in r["tags"].split(","):
            tag = tag.strip()
            if tag:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
    db.close()
    return [{"name": k, "count": v} for k, v in sorted(tag_counts.items(), key=lambda x: -x[1])]


@app.post("/api/import")
async def import_bookmarks(file: UploadFile = File(...)):
    """Import bookmarks from browser HTML export."""
    content = (await file.read()).decode("utf-8", errors="replace")
    parser = BookmarkHTMLParser()
    parser.feed(content)

    db = get_db()
    now = time.time()
    count = 0
    for item in parser.bookmarks:
        existing = db.execute("SELECT id FROM bookmarks WHERE url = ?", (item["url"],)).fetchone()
        if not existing:
            favicon = f"https://www.google.com/s2/favicons?domain={item['url']}&sz=32"
            db.execute(
                "INSERT INTO bookmarks (url, title, tags, favicon, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (item["url"], item["title"], item.get("tags", ""), favicon, now, now)
            )
            count += 1
    db.commit()
    db.close()
    return {"imported": count, "total_found": len(parser.bookmarks)}


@app.get("/api/export")
async def export_bookmarks():
    db = get_db()
    rows = db.execute("SELECT * FROM bookmarks ORDER BY created_at DESC").fetchall()
    db.close()
    return [dict(r) for r in rows]


class BookmarkHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.bookmarks = []
        self._in_a = False
        self._current = {}
        self._text = ""

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._in_a = True
            self._text = ""
            self._current = dict(attrs)

    def handle_endtag(self, tag):
        if tag == "a" and self._in_a:
            self._in_a = False
            url = self._current.get("href", "")
            if url.startswith("http"):
                self.bookmarks.append({
                    "url": url,
                    "title": self._text.strip(),
                    "tags": self._current.get("tags", ""),
                })

    def handle_data(self, data):
        if self._in_a:
            self._text += data


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=6600)
