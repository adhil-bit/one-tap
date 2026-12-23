"""A stand-in for the Android app's LocalBridge (LocalBridge.kt), for tests.

When the tablet is the one being viewed ("Use this tablet from anywhere"), the
app runs web/host.html in a WebView and talks to it over plain HTTP on
127.0.0.1 (every request but the two page files carries ?t=<token>):

    GET  /host.html, /common.js       the page, from the app's assets
    GET  /poll?after=N                long poll (about 1 s): {"next": M, "msgs": [...]}
                                      messages for the page: config, mode, kick, cursor
    POST /event                       one message from the page (hello, captured,
                                      status, viewer, in, text, log)
    GET  /frame?after=N               the latest screen as a JPEG once its number is
                                      above N (header X-Seq), else 204 after about 1 s

The page answers "hello" with nothing; the bridge then queues the config.
"""
from __future__ import annotations

import io
import json
import os
import secrets
import socket
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "edgeflow", "web")


class MockAndroidBridge:
    def __init__(self, config: dict, size=(1280, 800)) -> None:
        self.token = secrets.token_urlsafe(16)
        self.config = dict(config, t="config", source="frames", probe=False)
        self.size = size
        self.events: list[dict] = []
        self.posts = 0
        self.msgs: list[dict] = []
        self.cv = threading.Condition()
        self.frame = b""
        self.seq = 0
        self.colour = 0
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()

    # -- the "tablet screen": a frame every 100 ms that changes colour
    def _frames(self) -> None:
        from PIL import Image, ImageDraw
        while not self._stop.wait(0.1):
            self.colour = (self.colour + 7) % 256
            img = Image.new("RGB", self.size, (20, 60 + self.colour // 2, 200))
            ImageDraw.Draw(img).rectangle((100, 100, 400, 300), fill=(240, 240, 240))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=70)
            with self.cv:
                self.frame = buf.getvalue()
                self.seq += 1
                self.cv.notify_all()

    def start(self) -> "MockAndroidBridge":
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._frames, daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/host.html?t={self.token}&bridge=http"

    def push(self, msg: dict) -> None:
        with self.cv:
            self.msgs.append(msg)
            self.cv.notify_all()

    def of(self, t: str) -> list[dict]:
        return [e for e in list(self.events) if e.get("t") == t]

    # -- HTTP
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _reply(self, sock, status: str, body: bytes = b"", ctype: str = "text/plain",
               extra: str = "") -> None:
        sock.sendall((f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\n"
                      f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n{extra}"
                      "Connection: close\r\n\r\n").encode() + body)

    def _serve(self, sock) -> None:
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    return
                data += chunk
            head, rest = data.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            method, target = lines[0].split(" ")[:2]
            headers = {l.split(":", 1)[0].strip().lower(): l.split(":", 1)[1].strip()
                       for l in lines[1:] if ":" in l}
            n = int(headers.get("content-length", "0"))
            while len(rest) < n:
                rest += sock.recv(65536)
            url = urlparse(target)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            static = method == "GET" and url.path in ("/host.html", "/common.js")
            if q.get("t") != self.token and not static:   # the page files hold no secret
                self._reply(sock, "403 Forbidden")
                return
            if static:
                with open(os.path.join(WEB, url.path[1:]), "rb") as fh:
                    body = fh.read()
                ctype = "text/html" if url.path.endswith("html") else "text/javascript"
                self._reply(sock, "200 OK", body, ctype + "; charset=utf-8")
            elif method == "POST" and url.path == "/event":
                got = json.loads(rest[:n].decode("utf-8") or "{}")
                self.posts += 1
                for msg in (got if isinstance(got, list) else [got]):   # batches, in order
                    self.events.append(msg)
                    if msg.get("t") == "hello":
                        self.push(self.config)
                self._reply(sock, "200 OK", b"{}", "application/json")
            elif method == "GET" and url.path == "/poll":
                after = int(q.get("after", "0"))
                with self.cv:
                    self.cv.wait_for(lambda: len(self.msgs) > after, timeout=1.0)
                    msgs, nxt = self.msgs[after:], len(self.msgs)
                self._reply(sock, "200 OK", json.dumps({"next": nxt, "msgs": msgs}).encode(),
                            "application/json")
            elif method == "GET" and url.path == "/frame":
                after = int(q.get("after", "0"))
                with self.cv:
                    self.cv.wait_for(lambda: self.seq > after and self.frame, timeout=1.0)
                    seq, frame = self.seq, self.frame
                if seq > after and frame:
                    self._reply(sock, "200 OK", frame, "image/jpeg", f"X-Seq: {seq}\r\n")
                else:
                    self._reply(sock, "204 No Content")
            else:
                self._reply(sock, "404 Not Found")
        except (OSError, ValueError):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass


if __name__ == "__main__":
    b = MockAndroidBridge({"id": sys.argv[1] if len(sys.argv) > 1 else "555666777",
                           "code": "123-456", "name": "Xiaomi Pad 7", "mode": "control",
                           "ice": [], "signal": None}).start()
    print(b.url(), flush=True)
    while True:
        time.sleep(3600)
