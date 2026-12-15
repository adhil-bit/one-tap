"""Find edgeflow PCs on the local network without typing an address.

A sharing PC runs a Beacon on UDP DISCOVERY_PORT:
  * it answers {"edgeflow": "find"} queries with an "here" reply, and
  * it broadcasts the same "here" message every ANNOUNCE_EVERY seconds.

The reply carries the PC's name and TCP port - never the pairing code, so
being discoverable does not let anyone connect.

    {"edgeflow": "here", "v": 1, "name": "lithos-PC", "port": 47821,
     "platform": "linux"}

The Android app sends "find" to the broadcast address and lists the replies;
`discover()` does the same from another PC.
"""
from __future__ import annotations

import json
import socket
import threading
import time

DISCOVERY_PORT = 47820
ANNOUNCE_EVERY = 2.0
MAGIC = "edgeflow"


def _here(name: str, port: int, platform: str) -> bytes:
    return json.dumps({MAGIC: "here", "v": 1, "name": name, "port": port,
                       "platform": platform}).encode()


def parse(data: bytes) -> dict | None:
    try:
        msg = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return msg if isinstance(msg, dict) and msg.get(MAGIC) in ("find", "here") else None


class Beacon:
    """Answers discovery queries and announces this PC while it shares."""

    def __init__(self, name: str, port: int, platform: str,
                 udp_port: int = DISCOVERY_PORT, announce: bool = True) -> None:
        self.reply = _here(name, port, platform)
        self.udp_port = udp_port
        self.announce = announce
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        """Returns False (and stays off) if the UDP port can't be opened;
        discovery is a convenience, typing the address still works."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("", self.udp_port))
        except OSError:
            s.close()
            return False
        s.settimeout(0.5)
        self._sock = s
        self._thread = threading.Thread(target=self._loop, name="ef-beacon", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        next_announce = 0.0
        s = self._sock
        while not self._stop.is_set() and s is not None:
            now = time.monotonic()
            if self.announce and now >= next_announce:
                next_announce = now + ANNOUNCE_EVERY
                try:
                    s.sendto(self.reply, ("255.255.255.255", self.udp_port))
                except OSError:
                    pass
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = parse(data)
            if msg and msg.get(MAGIC) == "find":
                try:
                    s.sendto(self.reply, addr)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)


def discover(timeout: float = 1.5, targets: list[str] | None = None,
             udp_port: int = DISCOVERY_PORT) -> list[dict]:
    """Ask the network who is sharing. Returns [{"address", "name", "port",
    "platform"}], one per PC."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("", 0))
    s.settimeout(0.2)
    query = json.dumps({MAGIC: "find", "v": 1}).encode()
    found: dict[tuple[str, int], dict] = {}
    try:
        for t in targets or ["255.255.255.255"]:
            try:
                s.sendto(query, (t, udp_port))
            except OSError:
                pass
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, (addr, _p) = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = parse(data)
            if not msg or msg.get(MAGIC) != "here":
                continue
            port = int(msg.get("port", 47821))
            found[(addr, port)] = {"address": addr, "port": port,
                                   "name": str(msg.get("name", addr)),
                                   "platform": str(msg.get("platform", ""))}
    finally:
        s.close()
    return sorted(found.values(), key=lambda d: d["name"].lower())


def pair_uri(address: str, port: int, code: str, name: str) -> str:
    """What the QR code holds. Scanning it with the phone camera opens the
    edgeflow app (it registers the edgeflow:// scheme) already filled in."""
    from urllib.parse import quote
    digits = "".join(ch for ch in code if ch.isalnum())
    return (f"edgeflow://pair?h={address}&p={port}&c={digits}"
            f"&n={quote(name, safe='')}")
