"""A local stand-in for the PeerJS signaling server (0.peerjs.com), for tests.

It follows peerjs-server's behaviour: ws(s)://host/peerjs?key=&id=&token=,
replies {"type": "OPEN"} or {"type": "ID-TAKEN"}, overwrites "src" with the
sender's id, relays OFFER/ANSWER/CANDIDATE/LEAVE/EXPIRE to "dst", queues
messages for a peer that isn't connected and sends EXPIRE back after 5 s.

    python3 tools/peerjs_mock.py 9000
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import wsock  # noqa: E402

RELAYED = {"OFFER", "ANSWER", "CANDIDATE", "LEAVE", "EXPIRE"}
EXPIRE_AFTER = 5.0


class MockPeerServer:
    def __init__(self, port: int = 0, key: str = "peerjs") -> None:
        self.key = key
        self.clients: dict[str, tuple[str, wsock.WebSocket]] = {}
        self.queue: list[tuple[float, dict]] = []
        self.lock = threading.Lock()
        self.log: list[dict] = []
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(16)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()

    def start(self) -> "MockPeerServer":
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._expire_loop, daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass
        with self.lock:
            for _tok, ws in self.clients.values():
                ws.close()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(sock,), daemon=True).start()

    def _client(self, sock) -> None:
        try:
            data = wsock.read_http_head(sock)
            head, rest = data.split(b"\r\n\r\n", 1)
            _m, target, headers = wsock.parse_head(head + b"\r\n\r\n")
            url = urlparse(target)
            if not url.path.endswith("/peerjs"):
                sock.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                sock.close()
                return
            ws = wsock.server_handshake(sock, headers, rest)
        except (OSError, wsock.Closed):
            sock.close()
            return
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        pid, token = q.get("id"), q.get("token")
        if not pid or not token or "key" not in q:
            ws.send(json.dumps({"type": "ERROR", "payload": {"msg": "INVALID_WS_PARAMETERS"}}))
            ws.close()
            return
        if q["key"] != self.key:
            ws.send(json.dumps({"type": "ERROR", "payload": {"msg": "Invalid key provided"}}))
            ws.close()
            return
        with self.lock:
            old = self.clients.get(pid)
            if old and old[0] != token:
                ws.send(json.dumps({"type": "ID-TAKEN", "payload": {"msg": "ID is taken"}}))
                ws.close()
                return
            self.clients[pid] = (token, ws)
            pending = [m for _t, m in self.queue if m.get("dst") == pid]
            self.queue = [(t, m) for t, m in self.queue if m.get("dst") != pid]
        ws.send(json.dumps({"type": "OPEN"}))
        for m in pending:
            ws.send(json.dumps(m))
        try:
            while True:
                try:
                    msg = json.loads(ws.recv())
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "HEARTBEAT":
                    continue
                if msg.get("type") not in RELAYED:
                    continue
                msg = {"type": msg["type"], "src": pid, "dst": msg.get("dst"),
                       "payload": msg.get("payload")}
                self.log.append(msg)
                self._transmit(msg)
        except (OSError, wsock.Closed):
            pass
        finally:
            with self.lock:
                if self.clients.get(pid, (None, None))[1] is ws:
                    del self.clients[pid]

    def _transmit(self, msg: dict) -> None:
        with self.lock:
            dst = self.clients.get(msg.get("dst") or "")
        if dst is not None:
            try:
                dst[1].send(json.dumps(msg))
                return
            except (OSError, wsock.Closed):
                pass
        if msg["type"] not in ("LEAVE", "EXPIRE") and msg.get("dst"):
            with self.lock:
                self.queue.append((time.monotonic(), msg))

    def _expire_loop(self) -> None:
        while not self._stop.wait(0.5):
            now = time.monotonic()
            with self.lock:
                old = [m for t, m in self.queue if now - t > EXPIRE_AFTER]
                self.queue = [(t, m) for t, m in self.queue if now - t <= EXPIRE_AFTER]
            for m in old:
                self._transmit({"type": "EXPIRE", "src": m["dst"], "dst": m["src"]})


class MockNtfy:
    """A local stand-in for ntfy.sh: POST /<topic> publishes the body,
    GET /<topic>/ws subscribes (events: open, message, keepalive)."""

    def __init__(self, port: int = 0) -> None:
        self.subs: dict[str, list[wsock.WebSocket]] = {}
        self.lock = threading.Lock()
        self.published: list[tuple[str, str]] = []
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(16)
        self.port = self._srv.getsockname()[1]

    def start(self) -> "MockNtfy":
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self) -> None:
        try:
            self._srv.close()
        except OSError:
            pass
        with self.lock:
            for lst in self.subs.values():
                for ws in lst:
                    ws.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(sock,), daemon=True).start()

    def _client(self, sock) -> None:
        try:
            data = wsock.read_http_head(sock)
            head, rest = data.split(b"\r\n\r\n", 1)
            method, target, headers = wsock.parse_head(head + b"\r\n\r\n")
            path = urlparse(target).path.strip("/")
            cors = b"Access-Control-Allow-Origin: *\r\n"
            if method == "OPTIONS":
                sock.sendall(b"HTTP/1.1 204 No Content\r\n" + cors +
                             b"Access-Control-Allow-Methods: GET, POST\r\n"
                             b"Access-Control-Allow-Headers: *\r\nContent-Length: 0\r\n\r\n")
                sock.close()
                return
            if method == "POST" and "/" not in path:
                n = int(headers.get("content-length", "0"))
                while len(rest) < n:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    rest += chunk
                body = rest[:n].decode("utf-8", "replace")
                self.published.append((path, body))
                if len(body) > 4096:
                    sock.sendall(b"HTTP/1.1 413 Too Large\r\n" + cors +
                                 b"Content-Length: 0\r\n\r\n")
                else:
                    with self.lock:
                        targets = list(self.subs.get(path, []))
                    for ws in targets:
                        try:
                            ws.send(json.dumps({"event": "message", "topic": path,
                                                "message": body}))
                        except (OSError, wsock.Closed):
                            pass
                    sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n" +
                                 cors + b"Content-Length: 2\r\n\r\n{}")
                sock.close()
                return
            if method == "GET" and path.endswith("/ws"):
                topic = path[:-3]
                ws = wsock.server_handshake(sock, headers, rest)
                with self.lock:
                    self.subs.setdefault(topic, []).append(ws)
                ws.send(json.dumps({"event": "open", "topic": topic}))
                try:
                    while True:
                        ws.recv()
                except (OSError, wsock.Closed):
                    pass
                finally:
                    with self.lock:
                        if ws in self.subs.get(topic, []):
                            self.subs[topic].remove(ws)
                return
            sock.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            sock.close()
        except (OSError, wsock.Closed):
            try:
                sock.close()
            except OSError:
                pass


if __name__ == "__main__":
    srv = MockPeerServer(int(sys.argv[1]) if len(sys.argv) > 1 else 9000).start()
    nt = MockNtfy(int(sys.argv[2]) if len(sys.argv) > 2 else 0).start()
    print(f"mock PeerJS server on ws://127.0.0.1:{srv.port}/peerjs, "
          f"mock ntfy on http://127.0.0.1:{nt.port}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()


class MockMqtt:
    """A local MQTT 3.1.1 broker over WebSockets (just what the pages use:
    CONNECT, SUBSCRIBE, PUBLISH QoS 0, PINGREQ, DISCONNECT)."""

    def __init__(self, port: int = 0) -> None:
        self.subs: dict[str, list[wsock.WebSocket]] = {}
        self.lock = threading.Lock()
        self.published: list[tuple[str, bytes]] = []
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(16)
        self.port = self._srv.getsockname()[1]

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/mqtt"

    def start(self) -> "MockMqtt":
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self) -> None:
        try:
            self._srv.close()
        except OSError:
            pass
        with self.lock:
            for lst in self.subs.values():
                for ws in lst:
                    ws.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(sock,), daemon=True).start()

    @staticmethod
    def _packet(first: int, body: bytes) -> bytes:
        n, out = len(body), bytearray()
        while True:
            b = n % 128
            n //= 128
            out.append(b | (128 if n else 0))
            if not n:
                break
        return bytes([first]) + bytes(out) + body

    def _client(self, sock) -> None:
        ws = None
        topics: list[str] = []
        try:
            data = wsock.read_http_head(sock)
            head, rest = data.split(b"\r\n\r\n", 1)
            _method, _target, headers = wsock.parse_head(head + b"\r\n\r\n")
            proto = "mqtt" if "mqtt" in headers.get("sec-websocket-protocol", "") else ""
            ws = wsock.server_handshake(sock, headers, rest, protocol=proto)
            buf = b""
            while True:
                buf += ws.recv_bytes()
                while len(buf) >= 2:
                    n, mul, j = 0, 1, 1
                    while True:
                        if j >= len(buf):
                            break
                        b = buf[j]
                        j += 1
                        n += (b & 127) * mul
                        mul *= 128
                        if not b & 128:
                            break
                    if j + n > len(buf):
                        break
                    first, body, buf = buf[0], buf[j:j + n], buf[j + n:]
                    kind = first >> 4
                    if kind == 1:                                   # CONNECT
                        ws.send_bytes(self._packet(0x20, b"\x00\x00"))
                    elif kind == 8:                                 # SUBSCRIBE
                        pid, tl = body[:2], int.from_bytes(body[2:4], "big")
                        topic = body[4:4 + tl].decode()
                        topics.append(topic)
                        with self.lock:
                            self.subs.setdefault(topic, []).append(ws)
                        ws.send_bytes(self._packet(0x90, pid + b"\x00"))
                    elif kind == 3:                                 # PUBLISH
                        tl = int.from_bytes(body[:2], "big")
                        topic = body[2:2 + tl].decode()
                        self.published.append((topic, bytes(body[2 + tl:])))
                        with self.lock:
                            targets = list(self.subs.get(topic, []))
                        for t in targets:
                            try:
                                t.send_bytes(self._packet(0x30, body))
                            except (OSError, wsock.Closed):
                                pass
                    elif kind == 12:                                # PINGREQ
                        ws.send_bytes(b"\xd0\x00")
                    elif kind == 14:                                # DISCONNECT
                        raise wsock.Closed("disconnect")
        except (OSError, wsock.Closed, ValueError):
            pass
        finally:
            with self.lock:
                for t in topics:
                    if ws in self.subs.get(t, []):
                        self.subs[t].remove(ws)
            try:
                sock.close()
            except OSError:
                pass
