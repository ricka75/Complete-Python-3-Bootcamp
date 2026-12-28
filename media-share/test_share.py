import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from share import TunnelError, clean_name, close_tunnel, make_server, open_tunnel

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

    def put(self, name, body, upload_id=None, offset=0, total=None):
        upload_id = upload_id or os.urandom(8).hex()
        total = len(body) if total is None else total
        path = f"/files/{name}?id={upload_id}&offset={offset}&total={total}"
        return self.call("PUT", path, body)

    def test_pieces_with_lost_replies(self):
        data = os.urandom(3000)
        for offset, status in ((0, 200), (0, 200), (1000, 200), (2000, 201), (2000, 201)):
            reply, _ = self.put("v.mov", data[offset:offset + 1000], "a" * 12, offset, 3000)
            self.assertEqual(reply.status, status)
        self.assertEqual(self.call("GET", "/files/v.mov")[1], data)
        self.assertEqual(len(json.loads(self.call("GET", "/api/files")[1])), 1)

    def test_bad_pieces_are_refused(self):
        self.assertEqual(self.put("a", b"x", "b" * 12, 5, 10)[0].status, 409)
        self.assertEqual(self.put("a", b"xx", "b" * 12, 0, 1)[0].status, 413)
        self.assertEqual(self.put("a", b"x", "../../evil")[0].status, 400)
        self.assertEqual(self.put("empty.txt", b"")[0].status, 201)

    def test_round_trip_is_byte_identical(self):
        original = os.urandom(5_000_001)
        self.assertEqual(self.put("IMG%201.HEIC", original)[0].status, 201)
        self.assertEqual(self.call("GET", "/files/IMG%201.HEIC?download")[1], original)

    def test_same_name_is_not_overwritten(self):
        self.put("a.jpg", b"one")
        self.put("a.jpg", b"two")
        self.assertEqual(self.call("GET", "/files/a.jpg")[1], b"one")
        self.assertEqual(self.call("GET", "/files/a%20(2).jpg")[1], b"two")

    def test_ranges(self):
        self.put("v.mov", b"0123456789")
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
        self.put("..%2F..%2Fevil.jpg", b"x")
        self.assertTrue((Path(self.tmp.name) / "evil.jpg").exists())
        self.assertEqual(clean_name("../.."), "file")

    def test_scriptable_files_are_downloaded_not_opened(self):
        for name in ("x.html", "x.svg"):
            self.put(f"{name}", b"x")
            reply, _ = self.call("GET", f"/files/{name}")
            self.assertTrue(reply.headers["Content-Disposition"].startswith("attachment"))

    def test_delete(self):
        self.put("a.jpg", b"x")
        self.assertEqual(self.call("DELETE", "/files/a.jpg")[0].status, 200)
        self.assertEqual(json.loads(self.call("GET", "/api/files")[1]), [])


@unittest.skipIf(os.name == "nt", "uses shell scripts as a stand-in for cloudflared")
class TunnelTest(unittest.TestCase):
    def fake(self, script):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "cloudflared"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)
        return str(path)

    def test_address_is_found(self):
        process, address = open_tunnel(1, self.fake(
            "echo 'INF |  https://two-blue-cats.trycloudflare.com  |' >&2\n"
            "echo 'INF Registered tunnel connection' >&2\nexec sleep 30\n"))
        close_tunnel(process)
        self.assertEqual(address, "https://two-blue-cats.trycloudflare.com")

    def test_failure_is_reported(self):
        with self.assertRaisesRegex(TunnelError, "no route"):
            open_tunnel(1, self.fake(
                "echo 'Post https://api.trycloudflare.com/tunnel: no route' >&2\nexit 1\n"))
        with self.assertRaisesRegex(TunnelError, "README"):
            open_tunnel(1, "/nonexistent/cloudflared")


if __name__ == "__main__":
    unittest.main()
