#!/usr/bin/env python3
"""Share original-quality photos and videos between phones.

Run `python3 share.py` for phones on the same Wi-Fi, or
`python3 share.py --online` for phones anywhere (needs cloudflared).
Then open the printed link on both phones.
"""
import argparse
import hmac
import json
import mimetypes
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
CHUNK = 1024 * 1024
MAX_PIECE = 32 * CHUNK  # phones upload files in pieces smaller than this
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
    # The server object carries: folder, key, online, lock, finished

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
            secure = "; Secure" if self.server.online else ""
            return self.reply(
                303, Location="/",
                Set_Cookie=f"share_key={self.server.key}; Path=/; HttpOnly; SameSite=Lax{secure}")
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
        """Receive one piece of a file.

        Pieces keep each request small enough for the tunnel, and let a phone
        with a weak signal resend one piece instead of the whole file.
        """
        if not self.allowed():
            return
        url = urlsplit(self.path)
        if not url.path.startswith("/files/"):
            return self.reply(404, "Not found")
        name = clean_name(unquote(url.path[len("/files/"):]))
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        upload_id = query.get("id", "")
        numbers = (self.headers.get("Content-Length", ""),
                   query.get("offset", ""), query.get("total", ""))
        if (not re.fullmatch(r"[a-z0-9]{8,40}", upload_id)
                or not all(re.fullmatch(r"[0-9]{1,15}", n) for n in numbers)):
            return self.reply(400, "Invalid upload")
        length, offset, total = map(int, numbers)
        if length > MAX_PIECE or offset + length > total:
            return self.reply(413, "Upload piece too large")

        # Read it all before saving, so a dropped connection saves nothing.
        try:
            piece = self.rfile.read(length)
        except OSError:
            piece = b""
        if len(piece) != length:
            self.close_connection = True
            return
        try:
            with self.server.lock:
                status, body = self.store(name, upload_id, offset, total, piece)
        except OSError as error:
            print(f"Upload of {name} failed: {error}")
            status, body = 507, "The sharing device could not save the file."
        self.reply(status, body)

    def store(self, name, upload_id, offset, total, piece):
        if upload_id in self.server.finished:  # the last reply got lost
            return 201, self.server.finished[upload_id]
        folder = self.server.folder
        partial = folder / f".{upload_id}.part"
        have = partial.stat().st_size if partial.exists() else 0
        if total - have > shutil.disk_usage(folder).free:
            return 507, "Not enough free space on the sharing device."
        if offset > have:
            return 409, "The sharing device was restarted. Send the file again."
        if offset + len(piece) > have or not partial.exists():
            with partial.open("r+b" if partial.exists() else "xb") as out:
                out.seek(offset)
                out.write(piece)
        if partial.stat().st_size < total:
            return 200, "Piece saved"
        target, n = folder / name, 1
        while target.exists():  # never overwrite an existing file
            n += 1
            target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        partial.rename(target)
        self.server.finished[upload_id] = target.name
        return 201, target.name

    def do_DELETE(self):
        if not self.allowed():
            return
        target = self.shared_file(urlsplit(self.path).path)
        if target:
            target.unlink(missing_ok=True)
            self.reply(200, "Deleted")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # a phone leaving is normal
            super().handle_error(request, client_address)


def make_server(folder, port, key, online=False):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    # Online, only the tunnel on this device needs to reach the server.
    server = Server(("127.0.0.1" if online else "0.0.0.0", port), Handler)
    server.folder, server.key, server.online = folder, key, online
    server.lock, server.finished = threading.Lock(), {}
    for leftover in folder.glob(".*.part"):  # uploads cut off by a restart
        leftover.unlink()
    return server


def local_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # picks a route; sends nothing
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


class TunnelError(Exception):
    pass


def open_tunnel(port, command="cloudflared", timeout=60):
    """Start a Cloudflare quick tunnel; return (process, public https address)."""
    if not shutil.which(command):
        raise TunnelError("Online sharing needs cloudflared. See README.md to install it.")
    process = subprocess.Popen(
        [command, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")
    state = {"address": None, "log": []}
    ready = threading.Event()

    def read_log():  # keeps reading, or cloudflared would stall on a full pipe
        for line in process.stderr:
            if not ready.is_set():
                state["log"].append(line.rstrip())
            found = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", line)
            if found:
                state["address"] = found.group()
            if state["address"] and "Registered tunnel connection" in line:
                ready.set()
        process.stderr.close()
        ready.set()

    threading.Thread(target=read_log, daemon=True).start()
    connected = ready.wait(timeout)
    if not connected or not state["address"] or process.poll() is not None:
        close_tunnel(process)
        raise TunnelError("Could not open the tunnel. cloudflared said:\n  "
                          + "\n  ".join(state["log"][-5:]))
    return process, state["address"]


def close_tunnel(process):
    process.terminate()
    try:
        process.wait(10)
    except subprocess.TimeoutExpired:
        process.kill()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--online", action="store_true",
                        help="share over the internet through a Cloudflare tunnel")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--folder", default=HERE / "shared")
    args = parser.parse_args()
    key = "".join(secrets.choice(KEY_ALPHABET) for _ in range(20))
    server = make_server(args.folder, args.port, key, args.online)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tunnel = None
    try:
        if args.online:
            print("Opening the tunnel...", flush=True)
            tunnel, address = open_tunnel(args.port)
        else:
            address = f"http://{local_ip()}:{args.port}"
        print(f"\nOpen this link on both phones"
              f"{'' if args.online else ' (same Wi-Fi)'}:\n\n"
              f"  {address}/k/{key}\n\n"
              f"Files are kept in {server.folder}\nPress Ctrl+C to stop.", flush=True)
        while tunnel is None or tunnel.poll() is None:
            time.sleep(1)
        sys.exit("The tunnel closed. Start again to get a new link.")
    except TunnelError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        if tunnel:
            close_tunnel(tunnel)
        server.server_close()


if __name__ == "__main__":
    main()
