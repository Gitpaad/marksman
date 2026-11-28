"""End-to-end tests: real server on a free port with a temporary database."""

from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

import server

# Expected warnings (failed logins) stay out of the test output.
server.logger.addHandler(logging.NullHandler())
server.logger.propagate = False

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-token-0123456789abcdef"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


ADMIN_PASSWORD = "correct horse battery"
# Few iterations: fast tests; the format is the same as in production.
ADMIN_HASH = server.hash_password(ADMIN_PASSWORD, iterations=1000)


class ServerTestCase(unittest.TestCase):
    token = TOKEN
    admin_hash = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "marksman.db")
        self.httpd = server.MarksmanServer(("127.0.0.1", 0), server.Store(self.db), self.token,
                                           admin_hash=self.admin_hash)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, method, path, body=None, headers=None, token=True, raw=None):
        h = {"Host": f"127.0.0.1:{self.port}"}
        if token and self.token:
            h["X-Marksman-Token"] = self.token
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            payload = r.read()
            ctype = r.getheader("Content-Type", "")
            parsed = json.loads(payload) if ctype.startswith("application/json") and payload else payload
            return r.status, parsed, dict(r.getheaders())
        finally:
            conn.close()

    def add(self, **fields):
        fields.setdefault("url", "https://example.com/")
        status, b, _ = self.call("POST", "/api/bookmarks", fields)
        self.assertEqual(status, 201, b)
        return b


class TestAccess(ServerTestCase):
    def test_token_required(self):
        status, body, _ = self.call("GET", "/api/bookmarks", token=False)
        self.assertEqual(status, 401)
        status, _, _ = self.call("GET", "/api/bookmarks", headers={"X-Marksman-Token": "wrong"}, token=False)
        self.assertEqual(status, 401)
        status, _, _ = self.call("GET", "/api/bookmarks", headers={"X-Marksman-Token": "ä"}, token=False)
        self.assertEqual(status, 401)

    def test_ui_needs_no_token(self):
        status, body, headers = self.call("GET", "/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(b"/static/app.js", body)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_foreign_host_rejected(self):
        status, _, _ = self.call("GET", "/", headers={"Host": "evil.example:6600"})
        self.assertEqual(status, 403)

    def test_foreign_origin_rejected(self):
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.com"},
                                 headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.com"},
                                 headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 201)

    def test_json_required_for_writes(self):
        status, _, _ = self.call("POST", "/api/bookmarks", raw=b"url=https://example.com",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 415)

    def test_no_cors(self):
        _, _, headers = self.call("GET", "/api/bookmarks", headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_static_whitelist(self):
        for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/server.py", "/static/x.js"):
            status, _, _ = self.call("GET", path)
            self.assertEqual(status, 404, path)
        for path in ("/static/app.js", "/static/style.css", "/favicon.ico"):
            status, _, _ = self.call("GET", path)
            self.assertEqual(status, 200, path)

    def test_oversized_request(self):
        status, _, _ = self.call("POST", "/api/bookmarks", raw=b"{}",
                                 headers={"Content-Type": "application/json",
                                          "Content-Length": str(server.MAX_REQUEST_BYTES + 1)})
        self.assertEqual(status, 413)


class TestNoToken(ServerTestCase):
    token = None

    def test_open_without_token(self):
        status, _, _ = self.call("GET", "/api/bookmarks")
        self.assertEqual(status, 200)


class TestBookmarks(ServerTestCase):
    def test_crud(self):
        b = self.add(url="example.com/page", title="", tags=" dev , Python,dev ,, ")
        self.assertEqual(b["url"], "https://example.com/page")
        self.assertEqual(b["title"], "https://example.com/page")
        self.assertEqual(b["tags"], "dev,Python")
        self.assertIsNone(b["icon_id"])
        self.assertNotIn("favicon", b)
        status, got, _ = self.call("GET", f"/api/bookmarks/{b['id']}")
        self.assertEqual((status, got["id"]), (200, b["id"]))
        status, upd, _ = self.call("PUT", f"/api/bookmarks/{b['id']}", {"starred": True, "title": "T"})
        self.assertEqual(status, 200)
        self.assertTrue(upd["starred"])
        self.assertEqual(upd["title"], "T")
        self.assertEqual(upd["url"], b["url"])
        status, _, _ = self.call("DELETE", f"/api/bookmarks/{b['id']}")
        self.assertEqual(status, 200)
        for method in ("GET", "DELETE"):
            status, _, _ = self.call(method, f"/api/bookmarks/{b['id']}")
            self.assertEqual(status, 404)
        status, _, _ = self.call("PUT", "/api/bookmarks/999", {"title": "x"})
        self.assertEqual(status, 404)

    def test_dangerous_urls_rejected(self):
        for url in ("javascript:alert(1)", "JavaScript:alert(1)", "data:text/html,<script>",
                    "vbscript:x", "file:///etc/passwd", "https://", "http://exa\nmple.com", ""):
            status, body, _ = self.call("POST", "/api/bookmarks", {"url": url})
            self.assertEqual(status, 400, url)
            self.assertIn("error", body)
        b = self.add()
        status, _, _ = self.call("PUT", f"/api/bookmarks/{b['id']}", {"url": "javascript:alert(1)"})
        self.assertEqual(status, 400)

    def test_field_limits(self):
        status, _, _ = self.call("POST", "/api/bookmarks",
                                 {"url": "https://example.com", "title": "x" * (server.MAX_TITLE + 1)})
        self.assertEqual(status, 400)
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.com", "starred": "yes"})
        self.assertEqual(status, 400)
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": ["https://example.com"]})
        self.assertEqual(status, 400)

    def test_search_filters_and_paging(self):
        self.add(url="https://example.com/a", title="Python docs", tags="python,dev")
        self.add(url="https://example.com/b", title="Cooking", tags="food", starred=True)
        self.add(url="https://example.com/c", title="Pythonic tips", tags="py")
        _, d, _ = self.call("GET", "/api/bookmarks?q=pyth")
        self.assertEqual(d["total"], 2)
        # Special characters must not break FTS5 (used to be a 500).
        for q in ('"', "-", "a OR", "NEAR(", "*", "'; DROP TABLE bookmarks; --", "c++"):
            status, d, _ = self.call("GET", "/api/bookmarks?q=" + quote(q))
            self.assertEqual(status, 200, q)
        # Exact tag match: 'py' must not match 'python'.
        _, d, _ = self.call("GET", "/api/bookmarks?tag=py")
        self.assertEqual([b["title"] for b in d["bookmarks"]], ["Pythonic tips"])
        _, d, _ = self.call("GET", "/api/bookmarks?tag=%25")
        self.assertEqual(d["total"], 0)
        # Combined filters and filtered total.
        _, d, _ = self.call("GET", "/api/bookmarks?q=python&tag=dev")
        self.assertEqual(d["total"], 1)
        _, d, _ = self.call("GET", "/api/bookmarks?starred=true")
        self.assertEqual((d["total"], d["counts"]), (1, {"all": 3, "starred": 1}))
        _, d, _ = self.call("GET", "/api/bookmarks?limit=2&page=2")
        self.assertEqual((len(d["bookmarks"]), d["total"]), (1, 3))
        _, d, _ = self.call("GET", "/api/bookmarks?limit=-1&page=-5")
        self.assertEqual((d["limit"], d["page"]), (1, 1))
        status, _, _ = self.call("GET", "/api/bookmarks?limit=abc")
        self.assertEqual(status, 400)

    def test_tags(self):
        self.add(url="https://example.com/1", tags="a,B")
        self.add(url="https://example.com/2", tags="b")
        _, tags, _ = self.call("GET", "/api/tags")
        self.assertEqual(tags, [{"name": "B", "count": 2}, {"name": "a", "count": 1}])


class TestIcons(ServerTestCase):
    def test_upload_get_remove(self):
        b = self.add()
        status, upd, _ = self.call("PUT", f"/api/bookmarks/{b['id']}/icon", {"data": PNG_URL})
        self.assertEqual(status, 200, upd)
        status, data, headers = self.call("GET", f"/api/icons/{upd['icon_id']}")
        self.assertEqual((status, data, headers["Content-Type"]), (200, PNG, "image/png"))
        self.assertIn("sandbox", headers["Content-Security-Policy"])
        status, _, _ = self.call("GET", f"/api/icons/{upd['icon_id']}", token=False)
        self.assertEqual(status, 401)
        # Same picture on a second bookmark is stored once.
        b2 = self.add(url="https://example.org/")
        _, upd2, _ = self.call("PUT", f"/api/bookmarks/{b2['id']}/icon", {"data": PNG_URL})
        self.assertEqual(upd2["icon_id"], upd["icon_id"])
        status, cleared, _ = self.call("DELETE", f"/api/bookmarks/{b['id']}/icon")
        self.assertIsNone(cleared["icon_id"])
        self.call("DELETE", f"/api/bookmarks/{b2['id']}")
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM icons").fetchone()[0], 0)

    def test_svg_allowed(self):
        b = self.add()
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>'
        url = "data:image/svg+xml;base64," + base64.b64encode(svg).decode()
        status, upd, _ = self.call("PUT", f"/api/bookmarks/{b['id']}/icon", {"data": url})
        self.assertEqual(status, 200)
        _, _, headers = self.call("GET", f"/api/icons/{upd['icon_id']}")
        self.assertEqual(headers["Content-Type"], "image/svg+xml")
        self.assertIn("sandbox", headers["Content-Security-Policy"])

    def test_rejects_non_images(self):
        b = self.add()
        html = "data:image/png;base64," + base64.b64encode(b"<html><script>x</script>").decode()
        big = "data:image/png;base64," + base64.b64encode(PNG + b"\0" * server.MAX_ICON_BYTES).decode()
        for payload, code in ((html, 415), (big, 413), ("not base64 !!", 400),
                              ("data:image/png,plain", 400), (123, 400)):
            status, _, _ = self.call("PUT", f"/api/bookmarks/{b['id']}/icon", {"data": payload})
            self.assertEqual(status, code, str(payload)[:40])
        status, _, _ = self.call("PUT", "/api/bookmarks/999/icon", {"data": PNG_URL})
        self.assertEqual(status, 404)


NETSCAPE = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>
<DL><p>
<DT><H3>Folder</H3>
<DL><p>
<DT><A HREF="https://example.com/one" ADD_DATE="1600000000" ICON="{icon}" TAGS="a,b">One &amp; only</A>
<DT><A HREF="https://example.com/one" ADD_DATE="1600000001">Duplicate</A>
<DT><A HREF="javascript:alert(1)">Bookmarklet</A>
<DT><A HREF="place:sort=8">Firefox query</A>
<DT><A HREF="https://example.com/two">Two</A>
</DL><p>
</DL><p>
""".format(icon=PNG_URL)


class TestImportExport(ServerTestCase):
    def test_html_import(self):
        status, d, _ = self.call("POST", "/api/import", {"content": NETSCAPE})
        self.assertEqual(status, 200, d)
        self.assertEqual(d, {"imported": 2, "total_found": 5, "duplicates": 1, "skipped": 2})
        _, lst, _ = self.call("GET", "/api/bookmarks")
        one = next(b for b in lst["bookmarks"] if b["url"].endswith("/one"))
        self.assertEqual(one["title"], "One & only")
        self.assertEqual(one["tags"], "a,b")
        self.assertEqual(one["created_at"], 1600000000)
        self.assertIsNotNone(one["icon_id"])
        # Importing again adds nothing.
        _, d, _ = self.call("POST", "/api/import", {"content": NETSCAPE})
        self.assertEqual(d["imported"], 0)

    def test_export_roundtrip(self):
        b = self.add(url="https://example.com/x", title="X", tags="t", description="d", starred=True)
        self.call("PUT", f"/api/bookmarks/{b['id']}/icon", {"data": PNG_URL})
        status, data, headers = self.call("GET", "/api/export")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(data["bookmarks"][0]["icon"], PNG_URL)
        self.call("DELETE", f"/api/bookmarks/{b['id']}")
        _, d, _ = self.call("POST", "/api/import", {"content": json.dumps(data)})
        self.assertEqual(d["imported"], 1)
        _, lst, _ = self.call("GET", "/api/bookmarks")
        got = lst["bookmarks"][0]
        for key in ("url", "title", "tags", "description", "starred", "created_at"):
            self.assertEqual(got[key], b[key], key)
        self.assertIsNotNone(got["icon_id"])
        # Version 1 export (plain list) is accepted too.
        _, d, _ = self.call("POST", "/api/import",
                            {"content": json.dumps([{"url": "https://example.com/old", "title": "Old"}])})
        self.assertEqual(d["imported"], 1)

    def test_bad_import(self):
        for content in ("{not json", '{"bookmarks": 5}', 7):
            status, _, _ = self.call("POST", "/api/import", {"content": content})
            self.assertEqual(status, 400, content)


class TestMigration(unittest.TestCase):
    def test_version1_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "marksman.db")
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE bookmarks (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL,
                  title TEXT NOT NULL DEFAULT '', description TEXT DEFAULT '', tags TEXT DEFAULT '',
                  favicon TEXT DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
                  starred INTEGER DEFAULT 0);
            """)
            conn.execute("INSERT INTO bookmarks (url, title, tags, favicon, created_at, updated_at) "
                         "VALUES ('https://example.com', 'E', 'a, b ,a', "
                         "'https://www.google.com/s2/favicons?domain=x', 1, 1)")
            conn.commit()
            conn.close()
            store = server.Store(path)
            listed = store.list("", "b", False, 1, 50)
            self.assertEqual(listed["total"], 1)
            self.assertEqual(listed["bookmarks"][0]["tags"], "a,b")
            conn = sqlite3.connect(path)
            self.assertEqual(conn.execute("SELECT favicon FROM bookmarks").fetchone()[0], "")
            conn.close()


class TestNoThirdParty(unittest.TestCase):
    """No Google, no CDN, no inline code in the UI."""

    def test_no_external_hosts(self):
        for name in ("server.py", "static/index.html", "static/app.js", "static/style.css"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)google|gstatic|googleapis|cdn\.|unpkg|jsdelivr", name)

    def test_no_inline_handlers_or_styles(self):
        html = (ROOT / "static/index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"(?i)\son[a-z]+\s*=")
        self.assertNotRegex(html, r"(?i)\sstyle\s*=")
        self.assertNotRegex(html, r"(?i)<script>(?!</script>)")
        self.assertNotRegex(html, r"(?i)<style")

    def test_ui_never_uses_inner_html(self):
        js = (ROOT / "static/app.js").read_text(encoding="utf-8")
        self.assertNotRegex(js, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(")

    def test_standard_library_only(self):
        import ast
        import sys
        stdlib = getattr(sys, "stdlib_module_names", None)
        if stdlib is None:
            self.skipTest("Python < 3.10")
        tree = ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                self.assertTrue(top in stdlib or top == "__future__", n)


@unittest.skipUnless(shutil.which("openssl"), "openssl is missing")
class TestTLS(unittest.TestCase):
    def test_https_with_hsts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", key, "-out", cert],
                           check=True, capture_output=True)
            httpd = server.MarksmanServer(("127.0.0.1", 0), server.Store(os.path.join(tmp, "m.db")),
                                          TOKEN, cert=cert, key=key)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                # A client that never finishes the handshake must not block others.
                stuck = socket.create_connection(httpd.server_address)
                ctx = ssl.create_default_context(cafile=cert)
                ctx.check_hostname = False
                conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_address[1],
                                                   context=ctx, timeout=5)
                conn.request("GET", "/api/health")
                r = conn.getresponse()
                self.assertEqual(json.loads(r.read())["status"], "ready")
                self.assertIn("max-age", r.getheader("Strict-Transport-Security", ""))
                conn.close()
                stuck.close()
            finally:
                httpd.shutdown()
                httpd.server_close()


class TestAdmin(ServerTestCase):
    admin_hash = ADMIN_HASH

    def login(self, password=ADMIN_PASSWORD):
        return self.call("POST", "/api/admin/login", {"password": password})

    def test_viewers_read_but_do_not_edit(self):
        _, info, _ = self.call("GET", "/api/info")
        self.assertEqual((info["admin_enabled"], info["can_edit"]), (True, False))
        status, _, _ = self.call("GET", "/api/bookmarks")
        self.assertEqual(status, 200)
        for method, path, body in (("POST", "/api/bookmarks", {"url": "https://example.com"}),
                                   ("PUT", "/api/bookmarks/1", {"title": "x"}),
                                   ("DELETE", "/api/bookmarks/1", None),
                                   ("PUT", "/api/bookmarks/1/icon", {"data": PNG_URL}),
                                   ("DELETE", "/api/bookmarks/1/icon", None),
                                   ("POST", "/api/import", {"content": NETSCAPE})):
            status, err, _ = self.call(method, path, body)
            self.assertEqual(status, 403, (method, path))
            self.assertIn("Admin login", err["error"])
        status, _, _ = self.call("GET", "/api/export")
        self.assertEqual(status, 200)

    def test_login_edit_logout(self):
        status, err, _ = self.login("wrong password!")
        self.assertEqual(status, 403, err)
        self.assertEqual(err["error"], "Wrong admin password.")
        status, body, _ = self.login()
        self.assertEqual(status, 200, body)
        admin = {"X-Marksman-Admin": body["session"]}
        _, info, _ = self.call("GET", "/api/info", headers=admin)
        self.assertTrue(info["can_edit"])
        status, b, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.com"}, headers=admin)
        self.assertEqual(status, 201, b)
        status, _, _ = self.call("PUT", f"/api/bookmarks/{b['id']}", {"starred": True}, headers=admin)
        self.assertEqual(status, 200)
        # The session works only together with the access token.
        status, _, _ = self.call("GET", "/api/info", headers=admin, token=False)
        self.assertEqual(status, 401)
        status, _, _ = self.call("POST", "/api/admin/logout", {}, headers=admin)
        self.assertEqual(status, 200)
        status, _, _ = self.call("DELETE", f"/api/bookmarks/{b['id']}", headers=admin)
        self.assertEqual(status, 403)
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.org"},
                                 headers={"X-Marksman-Admin": "made-up"})
        self.assertEqual(status, 403)

    def test_session_expires(self):
        _, body, _ = self.login()
        admin = {"X-Marksman-Admin": body["session"]}
        with self.httpd.admin._lock:
            self.httpd.admin._sessions[body["session"]] = time.time() - 1
        status, _, _ = self.call("POST", "/api/bookmarks", {"url": "https://example.com"}, headers=admin)
        self.assertEqual(status, 403)

    def test_lockout_after_failed_attempts(self):
        for _ in range(server.LOGIN_MAX_FAILURES):
            status, _, _ = self.login("wrong password!")
            self.assertEqual(status, 403)
        # Locked: even the right password is refused for a while.
        status, err, _ = self.login()
        self.assertEqual(status, 429, err)
        self.assertIn("Too many", err["error"])
        with self.httpd.admin._lock:
            self.httpd.admin._failures.clear()
        status, _, _ = self.login()
        self.assertEqual(status, 200)

    def test_bad_login_input(self):
        for body in ({"password": 5}, {"password": "x" * 2000}, {}):
            status, _, _ = self.call("POST", "/api/admin/login", body)
            self.assertEqual(status, 400, body)


    def test_only_admin_renames(self):
        _, info, _ = self.call("GET", "/api/info")
        self.assertEqual(info["name"], "Marksman")
        status, _, _ = self.call("PUT", "/api/settings", {"name": "Team Links"})
        self.assertEqual(status, 403)
        _, body, _ = self.login()
        admin = {"X-Marksman-Admin": body["session"]}
        status, r, _ = self.call("PUT", "/api/settings", {"name": "  Team \t Links  "}, headers=admin)
        self.assertEqual((status, r), (200, {"name": "Team Links"}))
        _, info, _ = self.call("GET", "/api/info")          # viewers see the new name
        self.assertEqual(info["name"], "Team Links")
        self.assertEqual(server.Store(self.db).name(), "Team Links")   # stored in the database
        for bad in (5, None, "x" * (server.MAX_NAME + 1), "a\x00b", "a\x9bb"):
            status, _, _ = self.call("PUT", "/api/settings", {"name": bad}, headers=admin)
            self.assertEqual(status, 400, repr(bad))
        status, _, _ = self.call("PUT", "/api/settings", {}, headers=admin)
        self.assertEqual(status, 400)
        status, r, _ = self.call("PUT", "/api/settings", {"name": "   "}, headers=admin)
        self.assertEqual(r["name"], "Marksman")             # empty: default again
        status, r, _ = self.call("PUT", "/api/settings", {"name": "<b>Ünïcode ✓</b>"}, headers=admin)
        self.assertEqual(r["name"], "<b>Ünïcode ✓</b>")     # stored as text; the UI uses textContent


class TestAdminOff(ServerTestCase):
    def test_everyone_edits_without_admin_password(self):
        _, info, _ = self.call("GET", "/api/info")
        self.assertEqual((info["admin_enabled"], info["can_edit"]), (False, True))
        status, r, _ = self.call("PUT", "/api/settings", {"name": "Mine"})
        self.assertEqual((status, r["name"]), (200, "Mine"))
        status, _, _ = self.call("POST", "/api/admin/login", {"password": "whatever-whatever"})
        self.assertEqual(status, 404)


class TestPasswordHash(unittest.TestCase):
    def test_format_and_verify(self):
        stored = server.hash_password("a long admin password")
        self.assertTrue(stored.startswith("pbkdf2_sha256:600000:"))
        self.assertNotRegex(stored, r"[$'\"\\\s]")      # fits a systemd environment file
        self.assertTrue(server.verify_password("a long admin password", stored))
        self.assertFalse(server.verify_password("a long admin passworD", stored))
        self.assertNotEqual(stored, server.hash_password("a long admin password"))  # salted
        for bad in ("", "plain", "pbkdf2_sha256:x:y:z", "md5:1:2:3"):
            self.assertFalse(server.verify_password("x", bad))
            with self.assertRaises(ValueError):
                server.AdminAuth(bad or "x")

    def test_cli(self):
        script = str(ROOT / "server.py")
        run = subprocess.run([sys.executable, script, "--hash-password"], input="short\n",
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("at least 12", run.stderr)
        run = subprocess.run([sys.executable, script, "--hash-password"],
                             input="a long admin password\n", capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(server.verify_password("a long admin password", run.stdout.strip()))
        env = dict(os.environ, MARKSMAN_ADMIN_HASH="broken")
        run = subprocess.run([sys.executable, script, "--port", "0"], env=env,
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 2)
        self.assertIn("MARKSMAN_ADMIN_HASH", run.stderr)


class TestHelpers(unittest.TestCase):
    def test_fts_query_quotes(self):
        self.assertEqual(server.fts_query('a "b'), '"a"* """b"*')

    def test_timestamp(self):
        self.assertEqual(server.timestamp("1600000000", 5), 1600000000)
        self.assertEqual(server.timestamp(1600000000000, 5), 1600000000)
        self.assertEqual(server.timestamp(1600000000000000, 5), 1600000000)
        self.assertEqual(server.timestamp("x", 5), 5)
        self.assertEqual(server.timestamp(-1, 5), 5)

    def test_host_name(self):
        self.assertEqual(server.host_name("[::1]:6600"), "::1")
        self.assertEqual(server.host_name("LocalHost:1"), "localhost")

    def test_token_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t")
            t1 = server.load_or_create_token(path)
            self.assertGreaterEqual(len(t1), 16)
            self.assertEqual(server.load_or_create_token(path), t1)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
