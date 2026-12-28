import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from share import clean_name, make_server

KEY = "testkey"


class ShareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = make_server(self.tmp.name, 0, KEY)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, key=KEY, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request(method, path, body, {"Cookie": f"share_key={key}", **headers})
        reply = conn.getresponse()
        data = reply.read()
        conn.close()
        return reply, data

    def test_round_trip_is_byte_identical(self):
        original = os.urandom(5_000_001)
        self.assertEqual(self.call("PUT", "/files/IMG%201.HEIC", original)[0].status, 201)
        self.assertEqual(self.call("GET", "/files/IMG%201.HEIC?download")[1], original)

    def test_same_name_is_not_overwritten(self):
        self.call("PUT", "/files/a.jpg", b"one")
        self.call("PUT", "/files/a.jpg", b"two")
        self.assertEqual(self.call("GET", "/files/a.jpg")[1], b"one")
        self.assertEqual(self.call("GET", "/files/a%20(2).jpg")[1], b"two")

    def test_ranges(self):
        self.call("PUT", "/files/v.mov", b"0123456789")
        for header, expected in (("bytes=0-1", b"01"), ("bytes=7-", b"789"), ("bytes=-2", b"89")):
            reply, data = self.call("GET", "/files/v.mov", Range=header)
            self.assertEqual((reply.status, data), (206, expected))
        self.assertEqual(self.call("GET", "/files/v.mov", Range="bytes=50-")[0].status, 416)

    def test_key_is_required(self):
        for method, path in (("GET", "/"), ("GET", "/api/files"), ("PUT", "/files/a"), ("DELETE", "/files/a")):
            self.assertEqual(self.call(method, path, key="wrong")[0].status, 403)
        self.assertEqual(self.call("GET", "/k/wrong")[0].status, 403)
        self.assertEqual(self.call("GET", f"/k/{KEY}", key="")[0].status, 303)

    def test_cannot_leave_folder(self):
        self.assertEqual(self.call("GET", "/files/..%2F..%2Fetc%2Fpasswd")[0].status, 404)
        self.call("PUT", "/files/..%2F..%2Fevil.jpg", b"x")
        self.assertTrue((Path(self.tmp.name) / "evil.jpg").exists())
        self.assertEqual(clean_name("../.."), "file")

    def test_scriptable_files_are_downloaded_not_opened(self):
        for name in ("x.html", "x.svg"):
            self.call("PUT", f"/files/{name}", b"x")
            reply, _ = self.call("GET", f"/files/{name}")
            self.assertTrue(reply.headers["Content-Disposition"].startswith("attachment"))

    def test_delete(self):
        self.call("PUT", "/files/a.jpg", b"x")
        self.assertEqual(self.call("DELETE", "/files/a.jpg")[0].status, 200)
        self.assertEqual(json.loads(self.call("GET", "/api/files")[1]), [])


if __name__ == "__main__":
    unittest.main()
