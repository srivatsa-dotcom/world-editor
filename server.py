#!/usr/bin/env python3
"""
World Editor website: accounts plus per-person storage for the Gazebo world editor.

    python3 server.py                      # http://localhost:8000
    python3 server.py --port 8080 --data /var/lib/world-editor

Standard library only (Python 3.9+). Everything a person saves (worlds, library items and
their pictures, uploaded meshes and model folders) is kept per account in DATA/app.db and
DATA/blobs/<user id>/. Put it behind HTTPS (Caddy or nginx) when it goes on a domain.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/login": "login.html", "/editor": "gazebo_world_editor.html"}
STORES = {"worlds", "assets", "meta"}
COOKIE = "gwe_session"
SESSION_DAYS = 30
MAX_JSON = 20 * 1024 * 1024
MAX_FILE = 100 * 1024 * 1024
PBKDF2_ITER = 310_000
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")


class Store:
    def __init__(self, data_dir, quota):
        self.dir = os.path.abspath(data_dir)
        self.quota = quota
        os.makedirs(os.path.join(self.dir, "blobs"), exist_ok=True)
        self.db = sqlite3.connect(os.path.join(self.dir, "app.db"), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE COLLATE NOCASE NOT NULL,
                name TEXT NOT NULL, pw TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS items(user_id INTEGER NOT NULL, store TEXT NOT NULL, key TEXT NOT NULL,
                value TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(user_id, store, key));
            CREATE TABLE IF NOT EXISTS files(user_id INTEGER NOT NULL, path TEXT NOT NULL, blob TEXT NOT NULL,
                size INTEGER NOT NULL, updated REAL NOT NULL, PRIMARY KEY(user_id, path));
        """)

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
        return (rows[0] if rows else None) if one else rows

    # ---- accounts
    @staticmethod
    def hash_pw(pw, salt=None):
        salt = salt or secrets.token_hex(16)
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), PBKDF2_ITER).hex()
        return f"pbkdf2${PBKDF2_ITER}${salt}${h}"

    @staticmethod
    def check_pw(pw, stored):
        try:
            _, it, salt, h = stored.split("$")
            got = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
            return hmac.compare_digest(got, h)
        except ValueError:
            return False

    def new_session(self, user_id):
        token = secrets.token_urlsafe(32)
        self.q("INSERT INTO sessions VALUES(?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), user_id,
                                                      time.time() + SESSION_DAYS * 86400))
        return token

    def user_for(self, token):
        if not token:
            return None
        row = self.q("SELECT u.id, u.email, u.name FROM sessions s JOIN users u ON u.id = s.user_id "
                     "WHERE s.token = ? AND s.expires > ?", (hashlib.sha256(token.encode()).hexdigest(), time.time()), one=True)
        return {"id": row[0], "email": row[1], "name": row[2]} if row else None

    def end_session(self, token):
        if token:
            self.q("DELETE FROM sessions WHERE token = ?", (hashlib.sha256(token.encode()).hexdigest(),))

    def usage(self, uid):
        b = self.q("SELECT COALESCE(SUM(size), 0), COUNT(*) FROM files WHERE user_id = ?", (uid,), one=True)
        counts = dict(self.q("SELECT store, COUNT(*) FROM items WHERE user_id = ? GROUP BY store", (uid,)))
        return {"bytes": b[0], "files": b[1], "worlds": counts.get("worlds", 0), "assets": counts.get("assets", 0),
                "quota": self.quota}

    # ---- blobs
    def blob_path(self, uid, blob):
        d = os.path.join(self.dir, "blobs", str(int(uid)))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, blob)


class Handler(BaseHTTPRequestHandler):
    store: Store = None
    secure_cookies = False
    fails = {}                                       # email -> [timestamps] of failed sign-ins

    def log_message(self, fmt, *args):
        if os.environ.get("GWE_LOG"):
            super().log_message(fmt, *args)

    # ---- helpers
    def send(self, code, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def err(self, code, msg):
        self.send(code, {"error": msg})

    def token(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c[COOKIE].value if COOKIE in c else None

    def user(self):
        return self.store.user_for(self.token())

    def body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n) if n else b""

    def json_body(self):
        try:
            return json.loads(self.body(MAX_JSON) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return None

    def cookie(self, token, max_age):
        secure = self.secure_cookies or self.headers.get("X-Forwarded-Proto") == "https"
        return {"Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}" + ("; Secure" if secure else "")}

    def same_origin(self):                           # block cross-site writes (cookies are SameSite=Lax as well)
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "")
        return urlparse(origin).netloc == host

    def page(self, name):
        try:
            with open(os.path.join(ROOT, name), "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        except FileNotFoundError:
            self.err(404, "not found")

    # ---- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"
        if path in ("/", "/login"):
            if path == "/" and self.user():
                return self.send(302, headers={"Location": "/editor"})
            return self.page("login.html")
        if path == "/editor":
            if not self.user():
                return self.send(302, headers={"Location": "/login?next=editor"})
            return self.page(PAGES["/editor"])
        if path.startswith("/api/"):
            return self.api("GET", path, parse_qs(u.query))
        self.err(404, "not found")

    def do_POST(self):
        self.api("POST", urlparse(self.path).path.rstrip("/"), {})

    def do_PUT(self):
        self.api("PUT", urlparse(self.path).path.rstrip("/"), {})

    def do_DELETE(self):
        self.api("DELETE", urlparse(self.path).path.rstrip("/"), {})

    def api(self, method, path, query):
        try:
            if method != "GET" and not self.same_origin():
                return self.err(403, "cross-site request refused")
            if path == "/api/register" and method == "POST":
                return self.register()
            if path == "/api/login" and method == "POST":
                return self.login()
            if path == "/api/logout" and method == "POST":
                self.store.end_session(self.token())
                return self.send(200, {"ok": True}, headers=self.cookie("", 0))
            user = self.user()
            if not user:
                return self.err(401, "sign in first")
            uid = user["id"]
            if path == "/api/me" and method == "GET":
                return self.send(200, {**user, "usage": self.store.usage(uid)})
            parts = [unquote(p) for p in path.split("/")[2:]]
            if parts[0] == "store" and len(parts) in (2, 3) and parts[1] in STORES:
                return self.items(method, uid, parts[1], parts[2] if len(parts) == 3 else None, query)
            if parts[0] == "files":
                return self.files(method, uid, "/".join(parts[1:]) or None)
            self.err(404, "not found")
        except ValueError as e:
            self.err(413 if "large" in str(e) else 400, str(e))

    def register(self):
        d = self.json_body() or {}
        email, name, pw = str(d.get("email", "")).strip(), str(d.get("name", "")).strip(), str(d.get("password", ""))
        if not EMAIL_RE.match(email):
            return self.err(400, "Enter a valid email address.")
        if not name or len(name) > 80:
            return self.err(400, "Enter your name.")
        if len(pw) < 8:
            return self.err(400, "Use at least 8 characters for the password.")
        try:
            self.store.q("INSERT INTO users(email, name, pw, created) VALUES(?,?,?,?)",
                         (email, name, Store.hash_pw(pw), time.time()))
        except sqlite3.IntegrityError:
            return self.err(409, "An account with this email already exists. Sign in instead.")
        uid = self.store.q("SELECT id FROM users WHERE email = ?", (email,), one=True)[0]
        token = self.store.new_session(uid)
        self.send(200, {"id": uid, "email": email, "name": name}, headers=self.cookie(token, SESSION_DAYS * 86400))

    def login(self):
        d = self.json_body() or {}
        email, pw = str(d.get("email", "")).strip().lower(), str(d.get("password", ""))
        now = time.time()
        recent = [t for t in self.fails.get(email, []) if now - t < 900]
        if len(recent) >= 8:
            return self.err(429, "Too many attempts. Try again in 15 minutes.")
        row = self.store.q("SELECT id, email, name, pw FROM users WHERE email = ?", (email,), one=True)
        if not row or not Store.check_pw(pw, row[3]):
            self.fails[email] = recent + [now]
            return self.err(401, "Email or password is wrong.")
        self.fails.pop(email, None)
        token = self.store.new_session(row[0])
        self.send(200, {"id": row[0], "email": row[1], "name": row[2]}, headers=self.cookie(token, SESSION_DAYS * 86400))

    def items(self, method, uid, store, key, query):
        S = self.store
        if method == "GET" and key is None:
            if "keys" in query:
                return self.send(200, [r[0] for r in S.q("SELECT key FROM items WHERE user_id=? AND store=?", (uid, store))])
            rows = S.q("SELECT value FROM items WHERE user_id=? AND store=? ORDER BY updated DESC", (uid, store))
            return self.send(200, "[" + ",".join(r[0] for r in rows) + "]")
        if method == "GET":
            row = S.q("SELECT value FROM items WHERE user_id=? AND store=? AND key=?", (uid, store, key), one=True)
            return self.send(200, row[0]) if row else self.err(404, "not found")
        if method == "PUT" and key:
            raw = self.body(MAX_JSON)
            try:
                json.loads(raw)
            except json.JSONDecodeError:
                return self.err(400, "not JSON")
            S.q("INSERT INTO items VALUES(?,?,?,?,?) ON CONFLICT(user_id, store, key) DO UPDATE SET value=excluded.value, "
                "updated=excluded.updated", (uid, store, key, raw.decode(), time.time()))
            return self.send(200, {"ok": True})
        if method == "DELETE":
            if key:
                S.q("DELETE FROM items WHERE user_id=? AND store=? AND key=?", (uid, store, key))
            else:
                S.q("DELETE FROM items WHERE user_id=? AND store=?", (uid, store))
            return self.send(200, {"ok": True})
        self.err(405, "method not allowed")

    def files(self, method, uid, path):
        S = self.store
        if method == "GET" and not path:
            return self.send(200, [r[0] for r in S.q("SELECT path FROM files WHERE user_id=?", (uid,))])
        if method == "DELETE" and not path:
            for (blob,) in S.q("SELECT blob FROM files WHERE user_id=?", (uid,)):
                try:
                    os.remove(S.blob_path(uid, blob))
                except FileNotFoundError:
                    pass
            S.q("DELETE FROM files WHERE user_id=?", (uid,))
            return self.send(200, {"ok": True})
        if not path or len(path) > 1024:
            return self.err(400, "bad path")
        blob = hashlib.sha256(path.encode()).hexdigest()     # stored by hash: no path ever touches the disk
        if method == "GET":
            row = S.q("SELECT blob FROM files WHERE user_id=? AND path=?", (uid, path), one=True)
            if not row:
                return self.err(404, "not found")
            try:
                with open(S.blob_path(uid, row[0]), "rb") as f:
                    return self.send(200, f.read(), "application/octet-stream")
            except FileNotFoundError:
                return self.err(404, "not found")
        if method == "PUT":
            data = self.body(MAX_FILE)
            used = S.q("SELECT COALESCE(SUM(size),0) FROM files WHERE user_id=? AND path<>?", (uid, path), one=True)[0]
            if used + len(data) > S.quota:
                return self.err(413, f"Storage is full ({S.quota // 2**20} MB per account). Remove some library items.")
            dest = S.blob_path(uid, blob)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest))
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
            S.q("INSERT INTO files VALUES(?,?,?,?,?) ON CONFLICT(user_id, path) DO UPDATE SET blob=excluded.blob, "
                "size=excluded.size, updated=excluded.updated", (uid, path, blob, len(data), time.time()))
            return self.send(200, {"ok": True})
        if method == "DELETE":
            S.q("DELETE FROM files WHERE user_id=? AND path=?", (uid, path))
            try:
                os.remove(S.blob_path(uid, blob))
            except FileNotFoundError:
                pass
            return self.send(200, {"ok": True})
        self.err(405, "method not allowed")


def main():
    ap = argparse.ArgumentParser(description="World Editor website with accounts")
    ap.add_argument("--host", default=os.environ.get("GWE_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("GWE_PORT", 8000)))
    ap.add_argument("--data", default=os.environ.get("GWE_DATA", os.path.join(ROOT, "data")))
    ap.add_argument("--quota-mb", type=int, default=int(os.environ.get("GWE_QUOTA_MB", 2048)), help="storage per account")
    ap.add_argument("--secure-cookies", action="store_true", default=bool(os.environ.get("GWE_SECURE")),
                    help="mark the sign-in cookie Secure (use when served over HTTPS)")
    a = ap.parse_args()
    Handler.store = Store(a.data, a.quota_mb * 2**20)
    Handler.secure_cookies = a.secure_cookies
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"World Editor website on http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}/  (data in {Handler.store.dir})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nBye")


if __name__ == "__main__":
    sys.exit(main())
