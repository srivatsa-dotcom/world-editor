"""Self-check for server.py: python3 -m unittest test_server -v"""
import http.cookiejar
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import server


class Client:
    def __init__(self, base):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method, path, body=None, raw=False, headers=None):
        data = body if raw else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with self.op.open(req) as r:
                out = r.read()
                return r.status, out if raw else (json.loads(out) if out else None)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.Handler.store = server.Store(cls.tmp.name, quota=1000)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def test_accounts_storage_and_isolation(self):
        a, b, anon = Client(self.base), Client(self.base), Client(self.base)
        self.assertEqual(anon.call("GET", "/api/me")[0], 401)
        self.assertEqual(a.call("POST", "/api/register", {"email": "a@x.io", "name": "Ann", "password": "short"})[0], 400)
        self.assertEqual(a.call("POST", "/api/register", {"email": "a@x.io", "name": "Ann", "password": "password1"})[0], 200)
        self.assertEqual(b.call("POST", "/api/register", {"email": "A@x.io", "name": "Dup", "password": "password1"})[0], 409)
        self.assertEqual(b.call("POST", "/api/register", {"email": "b@x.io", "name": "Bob", "password": "password2"})[0], 200)

        world = {"id": "w:lab.world", "name": "lab.world", "text": "<sdf/>"}
        self.assertEqual(a.call("PUT", "/api/store/worlds/w%3Alab.world", world)[0], 200)
        self.assertEqual(a.call("GET", "/api/store/worlds")[1], [world])
        self.assertEqual(a.call("GET", "/api/store/worlds/w%3Alab.world")[1], world)
        self.assertEqual(b.call("GET", "/api/store/worlds")[1], [])                       # Bob can't see Ann's world
        self.assertEqual(a.call("PUT", "/api/store/secrets/x", {})[0], 404)              # only known stores

        self.assertEqual(a.call("PUT", "/api/files/lib/m/mesh.stl", b"solid x", raw=True)[0], 200)
        self.assertEqual(a.call("GET", "/api/files")[1], ["lib/m/mesh.stl"])
        self.assertEqual(a.call("GET", "/api/files/lib/m/mesh.stl", raw=True)[1], b"solid x")
        self.assertEqual(b.call("GET", "/api/files/lib/m/mesh.stl", raw=True)[0], 404)
        self.assertEqual(a.call("PUT", "/api/files/big.bin", b"x" * 2000, raw=True)[0], 413)  # quota of 1000 bytes
        self.assertEqual(a.call("GET", "/api/me")[1]["usage"]["bytes"], 7)

        self.assertEqual(a.call("PUT", "/api/store/worlds/z", {}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(a.call("POST", "/api/logout", {})[0], 200)
        self.assertEqual(a.call("GET", "/api/store/worlds")[0], 401)
        self.assertEqual(a.call("POST", "/api/login", {"email": "a@x.io", "password": "wrong"})[0], 401)
        self.assertEqual(a.call("POST", "/api/login", {"email": "A@X.IO", "password": "password1"})[0], 200)
        self.assertEqual(len(a.call("GET", "/api/store/worlds")[1]), 1)                 # work is still there


if __name__ == "__main__":
    unittest.main()
