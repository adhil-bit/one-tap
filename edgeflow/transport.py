"""Transport: TLS-pinned TCP with challenge-response pairing.

Both roles share the same handshake shape:

    server -> CHALLENGE {nonce, v}
    client -> AUTH      {proof, id, name, platform, w, h}
    server -> WELCOME   {id, name, platform, w, h}   (or REJECT {why})
"""
from __future__ import annotations

import select
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import protocol as P
from . import tlsutil
from .util import emit

HANDSHAKE_TIMEOUT = 8.0
# A TLS client speaks first (ClientHello, first byte 0x16). The Android app
# (plain TCP) sends a PING frame straight away (first byte 0x00), so it is told
# apart at once. Older apps send nothing and wait for our challenge: they are
# recognised when this timeout runs out. It must be generous - at 1 s a busy CI
# runner once took longer to send its ClientHello and was mistaken for plain.
PLAIN_SNIFF_TIMEOUT = 3.0


def _client_speaks_tls(raw) -> bool:
    try:
        raw.settimeout(PLAIN_SNIFF_TIMEOUT)
        first = raw.recv(1, socket.MSG_PEEK)
        return first == b"\x16"
    except socket.timeout:
        return False
    finally:
        raw.settimeout(HANDSHAKE_TIMEOUT)
DEFAULT_PORT = 47821

OnMsg = Callable[["Connection", P.Msg], None]
OnClose = Callable[["Connection", str], None]


@dataclass
class PeerInfo:
    id: str
    name: str
    platform: str
    w: int
    h: int
    # Which edge of the host screen this device wants to sit on ("" = any).
    edge: str = ""
    # "" = a device on a screen edge; "screen" = a remote-screen viewer
    role: str = ""
    # what this side supports, e.g. ["screen"] (sent by hosts in WELCOME)
    caps: tuple = ()

    def to_dict(self) -> dict:
        d = {"id": self.id, "name": self.name, "platform": self.platform,
             "w": self.w, "h": self.h}
        if self.edge:
            d["edge"] = self.edge
        if self.role:
            d["role"] = self.role
        if self.caps:
            d["caps"] = list(self.caps)
        return d

    @staticmethod
    def from_dict(d: dict) -> "PeerInfo":
        edge = str(d.get("edge", "")).lower()
        role = str(d.get("role", "")).lower()
        caps = d.get("caps") or ()
        return PeerInfo(str(d.get("id", "")), str(d.get("name", "peer")),
                        str(d.get("platform", "unknown")),
                        int(d.get("w", 0)), int(d.get("h", 0)),
                        edge if edge in ("left", "right", "top", "bottom") else "",
                        role if role in ("screen",) else "",
                        tuple(str(c) for c in caps) if isinstance(caps, (list, tuple)) else ())


class Connection:
    """One authenticated, framed link to a peer."""

    def __init__(self, sock, peer: PeerInfo, fingerprint: str = "",
                 reader: "P.FrameReader | None" = None) -> None:
        self.sock = sock
        self.peer = peer
        self.fingerprint = fingerprint
        # Keep the handshake reader: it may already hold pipelined frames.
        self.reader = reader or P.FrameReader()
        self._sendlock = threading.Lock()   # one sender at a time
        # One TLS object must never be read and written by two threads at once
        # (OpenSSL doesn't allow it), so every recv/send on the socket holds
        # this lock. The socket is non-blocking: nobody holds the lock while
        # waiting, so a long upload can't starve input events or vice versa.
        self._io = threading.Lock()
        self._closed = threading.Event()
        self._why = ""                      # reason given to close()
        self.on_msg: OnMsg | None = None
        self.on_close: OnClose | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle --------------------------------------------------------
    def start(self) -> "Connection":
        self._thread = threading.Thread(target=self._loop, name=f"ef-{self.peer.id}",
                                        daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        reason = "closed"
        try:
            self.sock.setblocking(False)
            # frames that came in the same packet as the handshake reply are
            # already buffered in the reader: handle them before waiting
            backlog = self.reader.pending() > 0
            while not self._closed.is_set():
                pending = getattr(self.sock, "pending", lambda: 0)
                if backlog:
                    backlog = False
                    msgs = self.reader.feed(b"")    # what's already buffered
                elif not pending():
                    try:
                        ready, _, _ = select.select([self.sock], [], [], 0.5)
                    except (OSError, ValueError):
                        reason = "socket closed"
                        break
                    if not ready:
                        continue
                    msgs = None
                else:
                    msgs = None
                if msgs is None:
                    try:
                        with self._io:
                            chunk = self.sock.recv(65536)
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError,
                            InterruptedError):
                        continue
                    except OSError as exc:
                        reason = f"socket error: {exc}"
                        break
                    if not chunk:
                        reason = "peer closed"
                        break
                    msgs = self.reader.feed(chunk)
                for msg in msgs:
                    if msg.type == P.PING:
                        self.send(P.PONG)
                        continue
                    if msg.type == P.PONG:
                        continue
                    if msg.type == P.BYE:
                        reason = str(msg.get("why", "bye"))
                        self._closed.set()
                        break
                    if self.on_msg:
                        try:
                            self.on_msg(self, msg)
                        except Exception as exc:  # keep the link alive
                            emit(f"[edgeflow] handler error: {exc!r}")
                if self._closed.is_set():
                    break
        finally:
            if self._why:
                reason = self._why     # we closed it ourselves, on purpose
            self.close()
            if self.on_close:
                self.on_close(self, reason)

    def send(self, mtype: str, header: dict | None = None, payload: bytes = b"") -> bool:
        if self._closed.is_set():
            return False
        data = P.pack(mtype, header, payload)
        try:
            with self._sendlock:
                self._send_all(data)
            return True
        except OSError:
            self.close()
            return False

    SEND_STALL = 30.0   # give up when the peer accepts nothing for this long

    def _send_all(self, data: bytes, stall: float | None = None,
                  closing: bool = False) -> None:
        limit = self.SEND_STALL if stall is None else stall
        view = memoryview(data)
        stalled_since = time.monotonic()
        while view:
            if not closing and self._closed.is_set() and len(view) == len(data):
                raise OSError("connection closed")
            sent = 0
            want_read = False
            try:
                with self._io:
                    sent = self.sock.send(view)
            except ssl.SSLWantReadError:
                want_read = True
            except (ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
                pass
            if sent:
                view = view[sent:]
                stalled_since = time.monotonic()
                continue
            if time.monotonic() - stalled_since > limit:
                raise OSError("send stalled")
            try:
                select.select([self.sock] if want_read else [],
                              [] if want_read else [self.sock], [], 0.5)
            except (OSError, ValueError) as exc:
                raise OSError("socket closed") from exc

    def join(self, timeout: float = 1.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def close(self, why: str = "closed") -> None:
        if self._closed.is_set():
            return
        self._why = why if why != "closed" else ""
        self._closed.set()
        try:
            # best effort, and never wait long for a sender that is mid-upload
            if self._sendlock.acquire(timeout=0.5):
                try:
                    self._send_all(P.pack(P.BYE, {"why": why}), stall=1.0, closing=True)
                finally:
                    self._sendlock.release()
        except OSError:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    @property
    def closed(self) -> bool:
        return self._closed.is_set()


# ---- handshake -----------------------------------------------------------
def _read_one(sock, reader, want, deadline: float) -> P.Msg | None:
    """Read frames until one of `want` (a type or a set of types) arrives."""
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            return None
        if not chunk:
            return None
        for msg in reader.feed(chunk):
            if msg.type == want or (isinstance(want, (set, tuple, list))
                                    and msg.type in want):
                return msg
    return None


def _server_handshake(sock, reader, key: bytes, me: PeerInfo) -> PeerInfo:
    nonce = P.new_nonce()
    sock.sendall(P.pack(P.CHALLENGE, {"nonce": nonce, "v": P.VERSION}))
    msg = _read_one(sock, reader, P.AUTH, time.monotonic() + HANDSHAKE_TIMEOUT)
    if msg is None:
        raise ConnectionError("no auth reply")
    if not P.verify_proof(key, nonce, str(msg.get("name", "")), msg.get("proof", "")):
        sock.sendall(P.pack(P.REJECT, {"why": "bad pairing code"}))
        raise ConnectionError("bad pairing code")
    peer = PeerInfo.from_dict(msg.header)
    sock.sendall(P.pack(P.WELCOME, me.to_dict()))
    return peer


def _client_handshake(sock, reader, key: bytes, me: PeerInfo) -> PeerInfo:
    challenge = _read_one(sock, reader, P.CHALLENGE, time.monotonic() + HANDSHAKE_TIMEOUT)
    if challenge is None:
        raise ConnectionError("no challenge from host")
    nonce = str(challenge.get("nonce", ""))
    sock.sendall(P.pack(P.AUTH, {**me.to_dict(),
                                 "proof": P.make_proof(key, nonce, me.name)}))
    reply = _read_one(sock, reader, (P.WELCOME, P.REJECT),
                      time.monotonic() + HANDSHAKE_TIMEOUT)
    if reply is None:
        raise ConnectionError("no reply from host")
    if reply.type == P.REJECT:
        raise ConnectionError(str(reply.get("why", "rejected")))
    return PeerInfo.from_dict(reply.header)


# ---- public API ----------------------------------------------------------
class Server:
    def __init__(self, code: str, me: PeerInfo, port: int = DEFAULT_PORT,
                 cert_dir: str | None = None, use_tls: bool = True,
                 bind: str = "0.0.0.0", allow_plain: bool = True) -> None:
        self.key = P.pairing_key(code)
        # The Android app connects without TLS. With allow_plain a TLS host
        # still accepts it (the pairing code is checked either way), so phones
        # work without starting the host with --no-tls.
        self.allow_plain = allow_plain
        self.me = me
        self.port = port
        self.bind = bind
        self.use_tls = use_tls
        self.on_peer: Callable[[Connection], None] | None = None
        self.on_msg: OnMsg | None = None
        self.on_close: OnClose | None = None
        self.fingerprint = ""
        self._ctx = None
        if use_tls:
            import os
            cert_dir = cert_dir or os.path.expanduser("~/.config/edgeflow")
            os.makedirs(cert_dir, exist_ok=True)
            cert = os.path.join(cert_dir, "cert.pem")
            keyf = os.path.join(cert_dir, "key.pem")
            tlsutil.ensure_cert(cert, keyf)
            self.fingerprint = tlsutil.fingerprint(cert)
            self._ctx = tlsutil.server_context(cert, keyf)
        self._srv: socket.socket | None = None
        self._stop = threading.Event()

    def start(self) -> int:
        srv = socket.socket(socket.AF_INET6 if ":" in self.bind else socket.AF_INET,
                            socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.bind, self.port))
        srv.listen(8)
        srv.settimeout(0.5)
        self.port = srv.getsockname()[1]
        self._srv = srv
        threading.Thread(target=self._accept_loop, name="ef-accept", daemon=True).start()
        return self.port

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                raw, addr = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(raw, addr),
                             name="ef-peer", daemon=True).start()

    def _handle(self, raw, addr) -> None:
        raw.settimeout(HANDSHAKE_TIMEOUT)
        fp = ""
        sock = raw
        reader = P.FrameReader()
        try:
            if self._ctx is not None and (not self.allow_plain
                                          or _client_speaks_tls(raw)):
                sock = self._ctx.wrap_socket(raw, server_side=True)
                fp = tlsutil.peer_fingerprint(sock)
            peer = _server_handshake(sock, reader, self.key, self.me)
        except (OSError, ssl.SSLError, ConnectionError) as exc:
            emit(f"[edgeflow] {addr[0]} rejected: {exc}")
            try:
                raw.close()
            except OSError:
                pass
            return
        conn = Connection(sock, peer, fp, reader)
        conn.on_msg = self.on_msg
        conn.on_close = self.on_close
        conn.start()
        if self.on_peer:
            self.on_peer(conn)

    def stop(self) -> None:
        self._stop.set()
        if self._srv:
            try:
                self._srv.close()
            except OSError:
                pass


def connect(host: str, port: int, code: str, me: PeerInfo,
            expected_fp: str | None = None, use_tls: bool = True,
            timeout: float = HANDSHAKE_TIMEOUT) -> Connection:
    raw = socket.create_connection((host, port), timeout=timeout)
    raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock = raw
    reader = P.FrameReader()
    fp = ""
    try:
        if use_tls:
            ctx = tlsutil.client_context("", expected_fp)
            sock = ctx.wrap_socket(raw, server_hostname=None)
            fp = tlsutil.peer_fingerprint(sock)
            if expected_fp and fp != expected_fp:
                raise ConnectionError(f"certificate changed: expected {expected_fp}, got {fp}")
        peer = _client_handshake(sock, reader, P.pairing_key(code), me)
    except (OSError, ssl.SSLError, ConnectionError):
        try:
            raw.close()
        except OSError:
            pass
        raise
    sock.settimeout(1.0)
    return Connection(sock, peer, fp, reader)
