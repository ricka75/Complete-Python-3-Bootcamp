#!/usr/bin/env python3
"""Share original-quality photos and videos between phones on the same Wi-Fi.

Run `python3 share.py`, then open the printed link on both phones.
Uses only the Python standard library.
"""
import argparse
import hmac
import json
import mimetypes
import re
import secrets
import shutil
import socket
import threading
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
CHUNK = 1024 * 1024
KEY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alike characters

MEDIA_TYPES = {
    ".heic": "image/heic", ".heif": "image/heif", ".avif": "image/avif",
    ".webp": "image/webp", ".dng": "image/x-adobe-dng",
    ".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".3gp": "video/3gpp", ".webm": "video/webm", ".mkv": "video/x-matroska",
}


def media_type(name):
    ext = Path(name).suffix.lower()
    return (MEDIA_TYPES.get(ext) or mimetypes.guess_type(name)[0]
            or "application/octet-stream")


def kind_of(name):
    """image/video files may be shown in the browser; all others only download."""
    mime = media_type(name)
    if mime.startswith("image/") and "svg" not in mime:  # SVG can run scripts
        return "image"
    return "video" if mime.startswith("video/") else "file"


def clean_name(raw):
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", name).strip().lstrip(".")
    stem, suffix = Path(name).stem, Path(name).suffix
    # Most filesystems limit names to 255 bytes; leave room for " (n)".
    suffix = suffix.encode()[:20].decode(errors="ignore")
    stem = stem.encode()[:200].decode(errors="ignore")
    return (stem + suffix) or "file"


def parse_range(header, size):
    """Return (start, end) inclusive, None for no range, or False if invalid."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not match or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    if first == "":
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end and start < size else False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120
    save_lock = threading.Lock()

    # The server object carries: .folder (Path) and .key (str)

    def log_message(self, *args):
        pass  # the default log would print the access key

    def reply(self, status, body=b"", ctype="text/plain; charset=utf-8", **headers):
        if isinstance(body, str):
            body = body.encode()
        if status >= 400:
            self.close_connection = True  # a request body may be left unread
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def key_matches(self, value):
        return hmac.compare_digest(value.encode(), self.server.key.encode())

    def allowed(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("share_key")
        except CookieError:
            cookie = None
        if cookie and self.key_matches(cookie.value):
            return True
        self.reply(403, "Open the full link shown by share.py, including the key.")
        return False

    def shared_file(self, path):
        name = unquote(path[len("/files/"):])
        target = self.server.folder / name
        if name != clean_name(name) or not target.is_file():
            self.reply(404, "File not found")
            return None
        return target

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith("/k/"):
            if not self.key_matches(url.path[3:]):
                return self.reply(403, "Wrong key")
            return self.reply(
                303, Location="/",
                Set_Cookie=f"share_key={self.server.key}; Path=/; HttpOnly; SameSite=Lax")
        if not self.allowed():
            return
        if url.path == "/":
            self.reply(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/files":
            self.reply(200, json.dumps(self.list_files()), "application/json")
        elif url.path.startswith("/files/"):
            target = self.shared_file(url.path)
            if target:
                self.send_file(target, "download" in parse_qs(url.query, True))
        else:
            self.reply(404, "Not found")

    def list_files(self):
        found = []
        for path in self.server.folder.iterdir():
            if path.name.startswith(".") or not path.is_file():
                continue
            info = path.stat()
            found.append((info.st_mtime, {
                "name": path.name, "size": info.st_size, "kind": kind_of(path.name)}))
        return [item for _, item in sorted(found, key=lambda f: f[0], reverse=True)]

    def send_file(self, path, download):
        with path.open("rb") as source:
            size = path.stat().st_size
            span = parse_range(self.headers.get("Range"), size)  # needed by Safari video
            if span is False:
                return self.reply(416, Content_Range=f"bytes */{size}")
            start, end = span or (0, size - 1)
            inline = kind_of(path.name) != "file" and not download
            self.send_response(206 if span else 200)
            self.send_header("Content-Type", media_type(path.name))
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Disposition",
                             ("inline" if inline else "attachment")
                             + f"; filename*=UTF-8''{quote(path.name, safe='')}")
            if span:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            source.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    data = source.read(min(CHUNK, left))
                    if not data:
                        self.close_connection = True
                        break
                    self.wfile.write(data)
                    left -= len(data)
            except OSError:  # phone cancelled, or left the Wi-Fi
                self.close_connection = True

    def do_PUT(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        if not url.path.startswith("/files/"):
            return self.reply(404, "Not found")
        length = self.headers.get("Content-Length", "")
        if not length.isdigit():
            return self.reply(411, "File size missing")
        size = int(length)
        if size > shutil.disk_usage(self.server.folder).free:
            return self.reply(507, "Not enough free space on the sharing device")
        name = clean_name(unquote(url.path[len("/files/"):]))
        partial = self.server.folder / f".{secrets.token_hex(8)}.part"
        try:
            left = size
            with partial.open("xb") as out:
                while left > 0:
                    data = self.rfile.read(min(CHUNK, left))
                    if not data:
                        raise ConnectionError("upload interrupted")
                    out.write(data)
                    left -= len(data)
            with self.save_lock:  # never overwrite an existing file
                target, n = self.server.folder / name, 1
                while target.exists():
                    n += 1
                    target = self.server.folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
                partial.rename(target)
        except OSError as error:
            print(f"Upload of {name} failed: {error}")
            self.close_connection = True
            try:
                self.reply(500, "Upload failed")
            except OSError:
                pass
            return
        finally:
            partial.unlink(missing_ok=True)
        self.reply(201, json.dumps({"name": target.name, "size": size}), "application/json")

    def do_DELETE(self):
        if not self.allowed():
            return
        target = self.shared_file(urlsplit(self.path).path)
        if target:
            target.unlink(missing_ok=True)
            self.reply(200, "Deleted")


def make_server(folder, port, key):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    server.folder, server.key = folder, key
    return server


def local_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # picks a route; sends nothing
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--folder", default=HERE / "shared")
    args = parser.parse_args()
    key = "".join(secrets.choice(KEY_ALPHABET) for _ in range(12))
    server = make_server(args.folder, args.port, key)
    print(f"\nOpen this link on both phones (same Wi-Fi):\n\n"
          f"  http://{local_ip()}:{args.port}/k/{key}\n\n"
          f"Files are kept in {server.folder}\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
