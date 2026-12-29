"""edgeflow wire protocol.

Frame layout (all integers big-endian):

    +----------------+----------------+------------------+---------+
    | body_len (u32) | json_len (u16) | header json      | payload |
    +----------------+----------------+------------------+---------+

The header is a JSON object with at least a "t" key (message type).
Binary payloads (file chunks, image data) avoid base64 entirely.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Iterator

VERSION = "1"
MAX_BODY = 16 * 1024 * 1024  # 16 MiB per frame
_HDR = struct.Struct(">IH")

# ---- message types -------------------------------------------------------
CHALLENGE = "challenge"      # server -> client, carries nonce
AUTH = "auth"                # client -> server, carries proof + device info
WELCOME = "welcome"          # server -> client, session accepted
REJECT = "reject"            # either way, carries reason
INPUT = "in"                 # input event (see events.py)
CLIP = "clip"                # clipboard text / small binary
FILE_OFFER = "foffer"        # incoming file announcement
FILE_DATA = "fdata"          # file chunk (binary payload)
FILE_DONE = "fdone"          # file finished
CAM = "cam"                  # phone camera frame (JPEG payload), for the webcam
PING = "ping"
PONG = "pong"
BYE = "bye"


@dataclass
class Msg:
    type: str
    header: dict = field(default_factory=dict)
    payload: bytes = b""

    def __getitem__(self, key: str):
        return self.header[key]

    def get(self, key: str, default=None):
        return self.header.get(key, default)


class ProtocolError(Exception):
    pass


def pack(mtype: str, header: dict | None = None, payload: bytes = b"") -> bytes:
    hdr = dict(header or {})
    hdr["t"] = mtype
    js = json.dumps(hdr, separators=(",", ":")).encode("utf-8")
    if len(js) > 65535:
        raise ProtocolError("header too large")
    body = len(js) + len(payload)
    if body > MAX_BODY:
        raise ProtocolError("frame too large")
    return _HDR.pack(body, len(js)) + js + payload


class FrameReader:
    """Incremental frame decoder. Feed it socket bytes, get complete messages."""

    __slots__ = ("_buf",)

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> Iterator[Msg]:
        self._buf += data
        while True:
            if len(self._buf) < _HDR.size:
                return
            body_len, json_len = _HDR.unpack_from(self._buf, 0)
            if body_len > MAX_BODY or json_len > body_len:
                raise ProtocolError("corrupt frame header")
            total = _HDR.size + body_len
            if len(self._buf) < total:
                return
            js = bytes(self._buf[_HDR.size:_HDR.size + json_len])
            payload = bytes(self._buf[_HDR.size + json_len:total])
            del self._buf[:total]
            try:
                header = json.loads(js.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProtocolError(f"bad header json: {exc}") from exc
            mtype = header.pop("t", None)
            if not isinstance(mtype, str):
                raise ProtocolError("frame without type")
            yield Msg(mtype, header, payload)

    def pending(self) -> int:
        return len(self._buf)


# ---- pairing / auth ------------------------------------------------------
def pairing_key(code: str) -> bytes:
    """Derive the shared auth key from a short human-typeable pairing code."""
    norm = "".join(ch for ch in code if ch.isalnum()).upper()
    if len(norm) < 6:
        raise ProtocolError("pairing code must have at least 6 alphanumeric characters")
    return hashlib.sha256(b"edgeflow-pair-v1:" + norm.encode()).digest()


def new_nonce(nbytes: int = 16) -> str:
    return os.urandom(nbytes).hex()


def make_proof(key: bytes, nonce: str, device_name: str) -> str:
    msg = f"edgeflow-auth:{nonce}:{device_name}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_proof(key: bytes, nonce: str, device_name: str, proof: str) -> bool:
    if not isinstance(proof, str):
        return False
    return hmac.compare_digest(make_proof(key, nonce, device_name), proof)


def make_code(nbytes: int = 4) -> str:
    """Six-ish digit pairing code, grouped for reading aloud: 482-913."""
    raw = os.urandom(nbytes)
    num = str(int.from_bytes(raw, "big") % 1_000_000).zfill(6)
    return f"{num[:3]}-{num[3:]}"
