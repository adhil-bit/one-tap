"""A small WebSocket (RFC 6455) implementation on the standard library.

Used for the local bridge between edgeflow and the browser that carries the
internet remote screen, and by the tests' stand-in signaling server. Text
messages only; ping/pong and close are handled.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 8 * 1024 * 1024


class Closed(Exception):
    pass


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def read_http_head(sock, limit: int = 16384) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise Closed("closed during handshake")
        data += chunk
        if len(data) > limit:
            raise Closed("header too large")
    return data


def parse_head(data: bytes) -> tuple[str, str, dict]:
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    method, target = (parts[0], parts[1]) if len(parts) >= 2 else ("", "/")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, target, headers


class WebSocket:
    """One open WebSocket. send() is thread-safe; recv() from one thread."""

    def __init__(self, sock, client: bool = False, buffered: bytes = b"") -> None:
        self.sock = sock
        self.client = client          # clients mask what they send
        self._buf = buffered
        self._lock = threading.Lock()
        self.closed = False

    # -- framing
    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise Closed("peer closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        head = bytes([0x80 | opcode])
        n = len(payload)
        mask_bit = 0x80 if self.client else 0
        if n < 126:
            head += bytes([mask_bit | n])
        elif n < 65536:
            head += bytes([mask_bit | 126]) + struct.pack(">H", n)
        else:
            head += bytes([mask_bit | 127]) + struct.pack(">Q", n)
        if self.client:
            mask = os.urandom(4)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            head += mask
        with self._lock:
            if self.closed:
                raise Closed("closed")
            self.sock.sendall(head + payload)

    def send(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def send_bytes(self, data: bytes) -> None:
        self._send_frame(0x2, bytes(data))

    def recv(self) -> str:
        """Next text message. Raises Closed when the connection ends."""
        return self.recv_bytes().decode("utf-8", "replace")

    def recv_bytes(self) -> bytes:
        """Next message (text or binary) as bytes. Raises Closed at the end."""
        message = b""
        while True:
            b1, b2 = self._read(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > MAX_MESSAGE:
                raise Closed("message too large")
            mask = self._read(4) if b2 & 0x80 else None
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                try:
                    self._send_frame(0x8, payload[:2])
                except (OSError, Closed):
                    pass
                self.close()
                raise Closed("close frame")
            if opcode == 0x9:
                try:
                    self._send_frame(0xA, payload)
                except OSError:
                    pass
                continue
            if opcode == 0xA:
                continue
            message += payload
            if len(message) > MAX_MESSAGE:
                raise Closed("message too large")
            if fin:
                return message

    def close(self) -> None:
        if self.closed:
            return
        try:
            self._send_frame(0x8, struct.pack(">H", 1000))
        except (OSError, Closed):
            pass
        self.closed = True
        for fn in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                fn()
            except OSError:
                pass


def server_handshake(sock, headers: dict, rest: bytes = b"", protocol: str = "") -> WebSocket:
    key = headers.get("sec-websocket-key", "")
    if not key or "websocket" not in headers.get("upgrade", "").lower():
        sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        raise Closed("not a websocket request")
    sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                  "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                  f"{accept_key(key)}\r\n" +
                  (f"Sec-WebSocket-Protocol: {protocol}\r\n" if protocol else "") +
                  "\r\n").encode())
    return WebSocket(sock, client=False, buffered=rest)


def connect(host: str, port: int, path: str, timeout: float = 5.0) -> WebSocket:
    """Plain ws:// client (tests and local tools)."""
    sock = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    data = read_http_head(sock)
    head, rest = data.split(b"\r\n\r\n", 1)
    if b" 101 " not in head.split(b"\r\n")[0]:
        sock.close()
        raise Closed(head.split(b"\r\n")[0].decode("latin-1"))
    _m, _t, headers = parse_head(head + b"\r\n\r\n")
    if headers.get("sec-websocket-accept") != accept_key(key):
        sock.close()
        raise Closed("bad accept key")
    sock.settimeout(None)
    return WebSocket(sock, client=True, buffered=rest)
