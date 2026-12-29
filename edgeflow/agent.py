"""The agent: turns local input into remote input.

Two roles share one class.

host
    Owns the screen layout. Captures local input, decides local vs. remote,
    grabs the keyboard/pointer while the pointer lives on a peer, syncs the
    clipboard and sends files.

peer
    Connects to a host and injects whatever it is told to inject. A phone or
    tablet runs this role.

Coordinates: while the pointer is away, local deltas are scaled onto the peer's
screen, so a 1080p laptop can push a 4K Mac cursor across its whole width.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import dataclass, field

from . import audio as A
from . import events as E
from . import pricing
from . import protocol as P
from . import screen as S
from .backends.base import InputBackend
from .layout import Crossing, Device, Layout
from .transport import Connection, PeerInfo, Server, connect
from .util import emit, join_all
from .webcam import WebcamSink

CHUNK = 64 * 1024
CLIP_POLL = 0.6
# OneMouse-compatible default shortcuts (all with Ctrl+Alt held).
SHORTCUTS = {
    "return": True,      # Backspace (or H): bring the pointer home
    "switch": True,      # 1..9: jump to / release a device
    "quickdrop": True,   # D: show/hide the floating drop zone (window app)
    "capture": True,     # S: screenshot of the phone/tablet sent to this PC
    "copycode": True,    # V: copy the code from the last phone notification
}
DIGITS = {f"KEY_{n}": n for n in range(1, 10)}
CODE_RE = __import__("re").compile(r"(?<!\d)(\d{4,8})(?!\d)")

MODIFIERS = frozenset(f"KEY_{side}{m}" for side in ("LEFT", "RIGHT")
                      for m in ("CTRL", "ALT", "SHIFT", "META"))
CTRL = "ctl"


def log(msg: str) -> None:
    emit(f"[edgeflow] {msg}")


@dataclass
class EdgePeers:
    """Peer connections on a host, keyed by device id."""

    by_id: dict[str, Connection] = field(default_factory=dict)

    def add(self, conn: Connection):
        self.by_id[conn.peer.id] = conn

    def remove(self, dev_id: str):
        self.by_id.pop(dev_id, None)

    def get(self, dev_id: str):
        return self.by_id.get(dev_id)


class Agent:
    def __init__(self, me: PeerInfo, backend: InputBackend, code: str,
                 port: int = 47821, use_tls: bool = True, cert_dir: str | None = None,
                 preferred_edges: dict[str, str] | None = None) -> None:
        self.me = me
        self.backend = backend
        self.code = code
        self.port = port
        self.use_tls = use_tls
        self.cert_dir = cert_dir
        self.server: Server | None = None
        self.layout: Layout | None = None
        self.peers = EdgePeers()
        self.remote: Connection | None = None
        self.remote_dev: Device | None = None
        self.rpos = [0.0, 0.0]           # virtual pointer position on the peer
        self.park = (0, 0)               # local pointer spot saved on cross-over
        self._clip_hash = ""
        self._clip_stop = threading.Event()
        self._clip_thread: threading.Thread | None = None
        self.files_dir = os.path.expanduser("~/Downloads/edgeflow")
        self._incoming: dict[int, dict] = {}
        self._file_seq = 0
        self.on_status = None
        # peer name -> edge, from config: {"right": "Pixel"} reversed
        self.preferred = {v.lower(): k for k, v in (preferred_edges or {}).items()}
        # speaker sharing
        self.audio_tx: A.AudioSender | None = None
        self.audio_rx: A.AudioReceiver | None = None
        self.audio_port = 0
        self.clock = A.ClockSync()
        self._tsync_thread: threading.Thread | None = None
        self.beacon = None
        self._mods: set[str] = set()     # modifiers held right now
        self.shortcuts = dict(SHORTCUTS)
        self.on_shortcut = None          # window app: fn(name) for quickdrop
        self.on_notify = None            # window app: fn(peer_name, info dict)
        self.on_file = None              # window app: fn(path, peer_name)
        self.last_code = ""
        self.notifications: list[dict] = []
        self.webcam = WebcamSink()             # phone camera frames (premium)
        self._join_order: list[str] = []  # peer ids, for Ctrl+Alt+1..9
        self._park_jump: tuple[int, int, int, int] | None = None
        # remote screen: viewers that see (and maybe control) this screen
        self.screen_mode = "control"     # control | view | off
        self.screens: dict[int, S.ScreenSession] = {}
        self.on_screen = None            # window app: fn() when viewers change
        self.screen_grabber = None       # tests: a fake screen grabber
        self.internet = None             # internet.InternetHost while it's on

    # ---------------------------------------------------------------- host
    def start_host(self, layout: Layout) -> int:
        self.layout = layout
        if "screen" not in self.me.caps:
            self.me.caps = tuple(self.me.caps) + ("screen",)
        self.server = Server(self.code, self.me, port=self.port,
                             cert_dir=self.cert_dir, use_tls=self.use_tls)
        self.server.on_peer = self._peer_joined
        self.server.on_msg = self._host_msg
        self.server.on_close = self._peer_left
        port = self.server.start()
        if self.server.fingerprint:
            log(f"host fingerprint {self.server.fingerprint}")
        log(f"hosting on port {port}; pairing code {self.code}")
        self.backend.start_capture(self._on_local)
        self._start_clip_watch(broadcast=self._broadcast_clip)
        self._start_beacon(port)
        return port

    def _start_beacon(self, port: int) -> None:
        from .discovery import Beacon
        self.beacon = Beacon(self.me.name, port, self.me.platform)
        if not self.beacon.start():
            log("discovery port busy; phones must type this PC's address")
            self.beacon = None

    def _peer_addr(self, conn: Connection) -> tuple[str, int]:
        try:
            host = conn.sock.getpeername()[0]
        except OSError:
            host = "127.0.0.1"
        return host, self.audio_port

    def _peer_joined(self, conn: Connection) -> None:
        if conn.peer.role == S.ROLE:
            self._screen_joined(conn)
            return
        try:
            side = self._pick_side(conn.peer)
        except RuntimeError:
            # one device per screen edge: a fifth one is turned away, clearly
            log(f"{conn.peer.name} turned away: all four edges of this screen are in use")
            conn.close("all four sides of this PC already have a device")
            return
        dev = Device(conn.peer.id, conn.peer.name, conn.peer.w or 1080,
                     conn.peer.h or 1920, conn.peer.platform)
        self.layout.place(side, dev)
        self.peers.add(conn)
        if conn.peer.id in self._join_order:
            self._join_order.remove(conn.peer.id)
        self._join_order.append(conn.peer.id)
        log(f"{conn.peer.name} joined ({conn.peer.platform} "
            f"{dev.w}x{dev.h}) on the {side} edge")
        conn.send(CTRL, {"action": "layout", "w": self.layout.host_w,
                         "h": self.layout.host_h, "side": side})
        self.share_license(conn)
        if self.audio_tx is not None:
            target = self._peer_addr(conn)
            if target not in self.audio_tx.targets:
                self.audio_tx.targets.append(target)
            conn.send(CTRL, {"action": "audio", "port": self.audio_port,
                             "rate": self.audio_tx.rate,
                             "channels": self.audio_tx.channels,
                             "device": conn.peer.name})
        if self.on_status:
            self.on_status(self.status())

    def _pick_side(self, peer: PeerInfo) -> str:
        taken = set(self.layout.devices())
        for side, dev in self.layout.devices().items():
            if dev.id == peer.id:
                return side
        # the device's own choice first (set in the phone app), then config
        for want in (peer.edge, self.preferred.get(peer.name.lower())):
            if want and want not in taken:
                return want
        for side in ("right", "left", "bottom", "top"):
            if side not in taken:
                return side
        raise RuntimeError("all four edges are taken")

    def move_peer(self, conn: Connection, side: str) -> None:
        """Put a connected device on another edge (asked for by the device)."""
        if self.layout is None or side not in ("left", "right", "top", "bottom"):
            return
        devs = self.layout.devices()
        current = next((s for s, d in devs.items() if d.id == conn.peer.id), None)
        if current == side:
            return
        if side in devs and devs[side].id != conn.peer.id:
            conn.send(CTRL, {"action": "edge_taken", "side": side,
                             "by": devs[side].name})
            return
        if self.remote is conn:
            self._return_home(silent=True)
        dev = devs.get(current) if current else None
        if current:
            self.layout.unplace(current)
        conn.peer.edge = side
        self.layout.place(side, dev or Device(conn.peer.id, conn.peer.name,
                                              conn.peer.w or 1080, conn.peer.h or 1920,
                                              conn.peer.platform))
        conn.send(CTRL, {"action": "layout", "w": self.layout.host_w,
                         "h": self.layout.host_h, "side": side})
        log(f"{conn.peer.name} moved to the {side} edge")
        if self.on_status:
            self.on_status(self.status())

    def _peer_left(self, conn: Connection, why: str) -> None:
        if conn.peer.role == S.ROLE:
            self._screen_left(conn, why)
            return
        if self.peers.get(conn.peer.id) is not conn:
            # an older link of a device that has already reconnected
            log(f"{conn.peer.name}: old link closed ({why})")
            return
        self.peers.remove(conn.peer.id)
        if self.remote is conn:
            self._return_home(silent=True)
        if self.layout:
            for side, dev in self.layout.devices().items():
                if dev.id == conn.peer.id:
                    self.layout.unplace(side)
        log(f"{conn.peer.name} disconnected ({why})")
        if self.on_status:
            self.on_status(self.status())

    # ------------------------------------------------------- local capture
    def _shortcut(self, ev: E.InputEvent) -> bool:
        """Ctrl+Alt+<key> shortcuts. True if the key was a shortcut (and must
        not be passed on to a device)."""
        if ev.kind != E.KEY:
            return False
        if ev.key in MODIFIERS:
            (self._mods.add if ev.down else self._mods.discard)(ev.key)
            return False
        if not ev.down:
            return False
        held = {k.replace("RIGHT", "LEFT") for k in self._mods}
        if not {"KEY_LEFTCTRL", "KEY_LEFTALT"} <= held:
            return False
        sc = self.shortcuts
        if ev.key in ("KEY_BACKSPACE", "KEY_H") and sc.get("return", True):
            if self.remote is not None:
                log("cursor recovery shortcut (Ctrl+Alt+Backspace)")
                self._return_home()
            return True
        if ev.key in DIGITS and sc.get("switch", True) and "KEY_LEFTSHIFT" not in held:
            self.switch_to_number(DIGITS[ev.key])
            return True
        if ev.key == "KEY_D" and sc.get("quickdrop", True):
            if self.on_shortcut:
                self.on_shortcut("quickdrop")
            return True
        if ev.key == "KEY_S" and sc.get("capture", True):
            self.request_screenshot()
            return True
        if ev.key == "KEY_V" and sc.get("copycode", True):
            self.copy_last_code()
            return True
        return False

    def ordered_peers(self) -> list[Connection]:
        live = self.peers.by_id
        return [live[i] for i in self._join_order if i in live]

    def switch_to_number(self, n: int) -> None:
        peers = self.ordered_peers()
        if not 1 <= n <= len(peers):
            log(f"no device {n} (Ctrl+Alt+{n})")
            return
        conn = peers[n - 1]
        if self.remote is conn:
            self._return_home()
            return
        if self.remote is not None:
            self._return_home(silent=True)
        self.jump_to(conn)

    def jump_to(self, conn: Connection) -> None:
        """Hand the pointer to a device without crossing an edge."""
        if self.layout is None:
            return
        for side, dev in self.layout.devices().items():
            if dev.id == conn.peer.id:
                w, h = self.backend.screen_size()
                self._cross_to(Crossing(side, dev, 0.5, (dev.w // 2, dev.h // 2)),
                               w // 2, h // 2)
                return

    def request_screenshot(self) -> None:
        target = self.remote
        if target is None:
            phones = [c for c in self.ordered_peers() if c.peer.platform == "android"]
            target = phones[0] if len(phones) == 1 else None
        if target is None:
            log("screenshot: move the mouse onto the phone/tablet first (Ctrl+Alt+S)")
            return
        target.send(CTRL, {"action": "screenshot"})
        log(f"asked {target.peer.name} for a screenshot")

    def copy_last_code(self) -> None:
        if not self.last_code:
            log("no verification code from a phone notification yet")
            return
        try:
            self.backend.clipboard_set(self.last_code.encode())
            self._clip_hash = self._hash(self.last_code.encode())
            log(f"copied code {self.last_code}")
        except Exception as exc:
            log(f"could not copy the code: {exc}")

    def reply_notification(self, peer_id: str, key: str, text: str) -> bool:
        if not pricing.has("reply"):
            log(pricing.locked_note("reply"))
            return False
        conn = self.peers.get(peer_id)
        if conn is None:
            return False
        conn.send(CTRL, {"action": "reply", "key": key, "text": text})
        return True

    def _on_local(self, ev: E.InputEvent, x: int, y: int, dx: int, dy: int) -> None:
        if self._shortcut(ev):
            return
        if self.remote is None:
            if ev.kind == E.MOVE and self.layout is not None \
                    and not self._viewer_driving():
                crossing = self.layout.exit_edge(x, y, dx, dy)
                if crossing is not None:
                    self._cross_to(crossing, x, y)
            return
        # pointer currently lives on a peer
        if ev.kind == E.MOVE:
            jump = self._park_jump
            if jump is not None:
                self._park_jump = None
                # The park warp itself, reported as motion by a backend: not
                # the user. (It used to bounce the pointer straight home.)
                px, py, jx, jy = jump
                if (x, y) == (px, py) and abs(dx - jx) <= 2 and abs(dy - jy) <= 2:
                    return
            self._remote_motion(dx, dy)
            return
        self.remote.send(P.INPUT, ev.to_dict())

    def _cross_to(self, crossing: Crossing, x: int, y: int) -> None:
        conn = self.peers.get(crossing.device.id)
        if conn is None or conn.closed:
            return
        if not pricing.has("mouse_share"):
            now = time.monotonic()
            if now - getattr(self, "_locked_said", 0.0) > 30:
                self._locked_said = now
                log(pricing.locked_note("mouse_share"))
            return
        self.remote = conn
        self.remote_dev = crossing.device
        self.rpos = [float(crossing.entry_pos[0]), float(crossing.entry_pos[1])]
        self.park = (x, y)
        w, h = self.backend.screen_size()
        # set first (see _on_local): park point + the exact jump a backend
        # would report for this warp
        self._park_jump = (w // 2, h // 2, w // 2 - x, h // 2 - y)
        self.backend.warp(w // 2, h // 2)          # park so deltas keep flowing
        self.backend.grab_input(self._on_local)
        conn.send(CTRL, {"action": "enter", "x": crossing.entry_pos[0],
                         "y": crossing.entry_pos[1]})
        self._send_pos()
        log(f"-> {crossing.device.name}")

    def _remote_motion(self, dx: int, dy: int) -> None:
        if not self.remote or not self.remote_dev:
            return
        hw, hh = self.layout.host_w, self.layout.host_h
        dev = self.remote_dev
        sx = dev.w / max(hw, 1)
        sy = dev.h / max(hh, 1)
        nx = self.rpos[0] + dx * sx
        ny = self.rpos[1] + dy * sy
        side = None
        for s, d in self.layout.devices().items():
            if d.id == dev.id:
                side = s
                break
        # Pushing further out on the home-facing edge brings the pointer back.
        if side == "right" and nx <= 0 and dx < 0:
            return self._return_home()
        if side == "left" and nx >= dev.w - 1 and dx > 0:
            return self._return_home()
        if side == "bottom" and ny <= 0 and dy < 0:
            return self._return_home()
        if side == "top" and ny >= dev.h - 1 and dy > 0:
            return self._return_home()
        self.rpos = [min(max(nx, 0.0), dev.w - 1.0), min(max(ny, 0.0), dev.h - 1.0)]
        self._send_pos()

    def _send_pos(self) -> None:
        if not self.remote or not self.remote_dev:
            return
        dev = self.remote_dev
        self.remote.send(P.INPUT, E.move(self.rpos[0] / max(dev.w - 1, 1),
                                         self.rpos[1] / max(dev.h - 1, 1)).to_dict())

    def _return_home(self, silent: bool = False) -> None:
        conn, dev = self.remote, self.remote_dev
        self.remote = None
        self.remote_dev = None
        self.backend.release_input()
        if conn and not conn.closed:
            # let go of anything still held on the device (e.g. Ctrl from the
            # recovery shortcut) so it doesn't stay stuck down there
            for k in sorted(self._mods):
                conn.send(P.INPUT, E.key(k, False).to_dict())
            conn.send(CTRL, {"action": "leave"})
        if self.park != (0, 0):
            self.backend.warp(*self.park)
        if self.layout:
            self.layout.mark_crossed()
        if not silent and dev:
            log(f"<- {dev.name}")

    # -------------------------------------------------------- remote screen
    def _screen_joined(self, conn: Connection) -> None:
        if not pricing.has("remote_screen"):
            log(f"{conn.peer.name} wanted to see this screen: " + pricing.locked_note("remote_screen"))
            conn.send(CTRL, {"action": "screen_error", "why": pricing.locked_note("remote_screen")})
            conn.close("remote screen needs a license")
            return
        if self.screen_mode == "off":
            log(f"{conn.peer.name} wanted to see this screen: remote screen is off")
            conn.send(CTRL, {"action": "screen_error",
                             "why": "Remote screen is turned off on this PC "
                                    "(edgeflow window → Settings)."})
            conn.close("remote screen is off")
            return
        if self.remote is not None:
            # the viewer drives this PC's own pointer: bring it home first
            self._return_home(silent=True)
        sess = S.ScreenSession(conn, self.backend, mode=self.screen_mode,
                               grabber=self.screen_grabber)
        self.screens[id(conn)] = sess
        conn.send(CTRL, {"action": "screen", "mode": sess.mode,
                         "w": self.backend.screen_size()[0],
                         "h": self.backend.screen_size()[1]})
        sess.start()
        verb = "controlling" if sess.controlling else "viewing"
        log(f"{conn.peer.name} is {verb} this screen")
        self._screen_changed()

    def _screen_left(self, conn: Connection, why: str) -> None:
        sess = self.screens.pop(id(conn), None)
        if sess is not None:
            sess.stop()
            log(f"{conn.peer.name} stopped viewing this screen ({why})")
        self._screen_changed()

    def _screen_changed(self) -> None:
        if self.on_screen:
            try:
                self.on_screen()
            except Exception:  # noqa: BLE001
                pass
        if self.on_status:
            self.on_status(self.status())

    def _viewer_driving(self) -> bool:
        """A viewer touched the screen in the last second: its taps near an
        edge must not throw the pointer onto a device."""
        now = time.monotonic()
        return any(s.controlling and now - s.last_input < 1.0
                   for s in list(self.screens.values()))

    def screen_viewers(self) -> list[dict]:
        return [s.stats() for s in list(self.screens.values()) if s.active]

    def set_screen_mode(self, mode: str) -> None:
        if mode not in S.MODES:
            return
        self.screen_mode = mode
        if self.internet is not None:      # also for the next internet viewer
            self.internet.bridge_send({"t": "mode", "mode": mode})
        for sess in list(self.screens.values()):
            if mode == "off":
                sess.conn.send(CTRL, {"action": "screen_error",
                                      "why": "The PC turned remote screen off."})
                sess.conn.close("remote screen turned off")
            else:
                sess.mode = mode
                sess.conn.send(CTRL, {"action": "screen", "mode": mode})

    def start_internet(self, cfg: dict, signal: dict | None = None):
        """Internet access (see internet.py). Raises InternetUnavailable."""
        from .internet import InternetHost, InternetUnavailable
        if not pricing.has("remote_screen"):
            raise InternetUnavailable(pricing.locked_note("remote_screen"))
        self.stop_internet()
        host = InternetHost(self, cfg, signal=signal)
        host.start()
        self.internet = host
        return host

    def stop_internet(self) -> None:
        host, self.internet = self.internet, None
        if host is not None:
            host.stop()

    def stop_screens(self) -> None:
        """'Stop' in the window: end every remote-screen session now."""
        for sess in list(self.screens.values()):
            sess.conn.send(CTRL, {"action": "screen_error",
                                  "why": "The PC ended the remote screen session."})
            sess.conn.close("stopped on the PC")

    # ------------------------------------------------------- host messages
    def _host_msg(self, conn: Connection, msg: P.Msg) -> None:
        if conn.peer.role == S.ROLE:
            sess = self.screens.get(id(conn))
            if sess is not None:
                sess.handle(msg)
            return
        if msg.type == P.CLIP:
            self._apply_remote_clip(msg.payload)
        elif msg.type == P.FILE_OFFER:
            self._file_start(msg)
        elif msg.type == P.FILE_DATA:
            self._file_chunk(msg)
        elif msg.type == P.FILE_DONE:
            self._file_end(msg)
        elif msg.type == CTRL and msg.get("action") == "tsync_ack":
            try:
                self.clock.add(float(msg["t1"]), float(msg["t2"]), float(msg["t3"]),
                               time.monotonic())
            except (KeyError, TypeError, ValueError):
                pass
        elif msg.type == CTRL and msg.get("action") == "notify":
            info = {k: str(msg.get(k, "")) for k in ("app", "title", "text", "key")}
            info["reply"] = bool(msg.get("reply")) and pricing.has("reply")
            info["peer_id"] = conn.peer.id
            m = CODE_RE.search(f"{info['title']} {info['text']}")
            info["code"] = m.group(1) if m else ""
            if info["code"]:
                self.last_code = info["code"]
            self.notifications = (self.notifications + [info])[-50:]
            log(f"{conn.peer.name}: {info['app']} - {info['title']}: "
                f"{info['text'][:80]}")
            if self.on_notify:
                self.on_notify(conn.peer.name, info)
        elif msg.type == P.CAM:
            if pricing.has("webcam"):
                self.webcam.feed(msg.payload, int(msg.get("w", 0) or 0), int(msg.get("h", 0) or 0),
                                 conn.peer.name)
        elif msg.type == CTRL and msg.get("action") == "cam_state":
            if msg.get("on"):
                log(f"{conn.peer.name}: camera on" + ("" if pricing.has("webcam") else
                                                     " (" + pricing.locked_note("webcam") + ")"))
            else:
                self.webcam.source_stopped()
                log(f"{conn.peer.name}: camera off")
            if self.on_status:
                self.on_status(self.status())
        elif msg.type == CTRL and msg.get("action") == "license":
            self._take_license(conn, str(msg.get("key", "")))
        elif msg.type == CTRL and msg.get("action") == "set_edge":
            self.move_peer(conn, str(msg.get("side", "")).lower())
        elif msg.type == CTRL and msg.get("action") == "release":
            # "return cursor" from the phone's notification
            if self.remote is conn:
                self._return_home()
        elif msg.type == CTRL and msg.get("action") == "input":
            # a peer driving us (phone -> PC)
            try:
                self.backend.inject(E.InputEvent.from_dict(msg["ev"]))
            except (KeyError, ValueError):
                pass

    # ------------------------------------------------------------- peer role
    def join(self, host: str, port: int | None = None,
             expected_fp: str | None = None) -> Connection:
        conn = connect(host, port or self.port, self.code, self.me,
                       expected_fp=expected_fp, use_tls=self.use_tls)
        conn.on_msg = self._peer_msg
        conn.on_close = lambda c, why: log(f"host gone ({why})")
        conn.start()
        log(f"paired with {conn.peer.name} ({conn.peer.platform})")
        self._start_clip_watch(broadcast=lambda data: conn.send(P.CLIP, {}, data))
        return conn

    def _peer_msg(self, conn: Connection, msg: P.Msg) -> None:
        if msg.type == P.INPUT:
            try:
                self.backend.inject(E.InputEvent.from_dict(msg.header))
            except (KeyError, ValueError) as exc:
                log(f"bad input event: {exc}")
        elif msg.type == CTRL:
            action = msg.get("action")
            if action == "enter":
                self.backend.warp(int(msg.get("x", 0)), int(msg.get("y", 0)))
                self._driving = True
                log("host pointer entered this screen")
            elif action == "leave":
                self._driving = False
                log("host pointer left this screen")
            elif action == "tsync":
                t2 = time.monotonic()
                conn.send(CTRL, {"action": "tsync_ack", "t1": msg.get("t1", 0.0),
                                 "t2": t2, "t3": time.monotonic()})
            elif action == "audio":
                log(f"host audio stream on UDP port {msg.get('port')} "
                    f"({msg.get('rate')} Hz, {msg.get('channels')} ch)")
            elif action == "layout":
                log(f"host screen {msg.get('w')}x{msg.get('h')}, "
                    f"I am on its {msg.get('side')} edge")
        elif msg.type == P.CLIP:
            self._apply_remote_clip(msg.payload)
        elif msg.type == P.FILE_OFFER:
            self._file_start(msg)
        elif msg.type == P.FILE_DATA:
            self._file_chunk(msg)
        elif msg.type == P.FILE_DONE:
            self._file_end(msg)

    # --------------------------------------------------------------- audio
    def enable_audio(self, port: int | None = None, device: str | None = None,
                     target_ms: int = A.DEFAULT_TARGET_MS,
                     capture_cmd: list[str] | None = None,
                     sink=None) -> bool:
        """Start sharing speakers: host captures+sends, peer receives+plays."""
        self.audio_port = port or (self.port + 1)
        if self.layout is not None or self.server is not None:
            self.audio_tx = A.AudioSender([], device=device, capture_cmd=capture_cmd)
            if not self.audio_tx.start():
                log("audio: no capture tool found (pw-record / parec / ffmpeg). "
                    "Install one to share speakers.")
                self.audio_tx = None
                return False
            log(f"audio: capturing and sending to UDP port {self.audio_port}")
            # devices that joined before audio was switched on
            for conn in list(self.peers.by_id.values()):
                target = self._peer_addr(conn)
                if target not in self.audio_tx.targets:
                    self.audio_tx.targets.append(target)
                conn.send(CTRL, {"action": "audio", "port": self.audio_port,
                                 "rate": self.audio_tx.rate,
                                 "channels": self.audio_tx.channels,
                                 "device": conn.peer.name})
            self._start_tsync()
            return True
        try:
            self.audio_rx = A.AudioReceiver(self.audio_port, target_ms=target_ms,
                                            sink=sink)
        except OSError as exc:
            log(f"audio: cannot bind UDP {self.audio_port}: {exc}")
            self.audio_rx = None
            return False
        self.audio_rx.start()
        log(f"audio: listening on UDP port {self.audio_port}")
        return True

    def disable_audio(self) -> None:
        if self.audio_tx is not None:
            self.audio_tx.stop()
            self.audio_tx = None
            log("audio: stopped sharing speakers")

    def _start_tsync(self) -> None:
        """Periodically estimate the clock offset to each peer."""
        def loop():
            while not self._clip_stop.is_set():
                t1 = time.monotonic()
                for conn in list(self.peers.by_id.values()):
                    conn.send(CTRL, {"action": "tsync", "t1": t1})
                time.sleep(2.0)
        self._tsync_thread = threading.Thread(target=loop, name="ef-tsync", daemon=True)
        self._tsync_thread.start()

    def audio_stats(self) -> dict:
        out: dict = {"port": self.audio_port, "role": "sender" if self.audio_tx else
                     ("receiver" if self.audio_rx else "off")}
        if self.audio_tx is not None:
            out.update({"frames_sent": self.audio_tx.sent,
                        "targets": list(self.audio_tx.targets),
                        "rate": self.audio_tx.rate,
                        "channels": self.audio_tx.channels})
            out["clock_offset_ms"] = round(self.clock.offset * 1000, 2)
            out["clock_delay_ms"] = round(self.clock.delay * 1000, 2)
        if self.audio_rx is not None:
            out.update(self.audio_rx.stats())
        return out

    # ------------------------------------------------------------ clipboard
    def _start_clip_watch(self, broadcast) -> None:
        self._clip_stop.clear()
        self._clip_hash = self._hash(self.backend.clipboard_get())

        def loop():
            while not self._clip_stop.is_set():
                time.sleep(CLIP_POLL)
                try:
                    data = self.backend.clipboard_get()
                except Exception:
                    continue
                h = self._hash(data)
                if data and h != self._clip_hash:
                    self._clip_hash = h
                    broadcast(data)

        self._clip_thread = threading.Thread(target=loop, name="ef-clip", daemon=True)
        self._clip_thread.start()

    def _broadcast_clip(self, data: bytes) -> None:
        for conn in list(self.peers.by_id.values()):
            conn.send(P.CLIP, {}, data)

    def _apply_remote_clip(self, data: bytes) -> None:
        if not data:
            return
        h = self._hash(data)
        if h == self._clip_hash:
            return
        self._clip_hash = h
        try:
            self.backend.clipboard_set(data)
        except Exception as exc:
            log(f"clipboard write failed: {exc}")

    @staticmethod
    def _hash(data: bytes) -> str:
        return hashlib.sha1(data).hexdigest() if data else ""

    # ------------------------------------------------------------- license
    def share_license(self, conn: Connection | None = None) -> None:
        """Hand this PC's valid license key to a paired phone (or to all)."""
        key = pricing.current_key() if pricing.license_info() else ""
        if not key:
            return
        for c in ([conn] if conn is not None else list(self.peers.by_id.values())):
            c.send(CTRL, {"action": "license", "key": key})

    def _take_license(self, conn: Connection, key: str) -> None:
        if pricing.license_info() or not pricing.verify(key):
            return
        if pricing.set_license(key):
            log(f"premium license received from {conn.peer.name}")
            if self.on_status:
                self.on_status(self.status())

    def stop_phone_camera(self) -> None:
        for c in list(self.peers.by_id.values()):
            c.send(CTRL, {"action": "cam_stop"})

    # ------------------------------------------------------------- files
    def send_file(self, conn: Connection, path: str) -> None:
        if not pricing.has("files"):
            raise PermissionError(pricing.locked_note("files"))
        size = os.path.getsize(path)
        name = os.path.basename(path)
        self._file_seq += 1
        fid = self._file_seq
        conn.send(P.FILE_OFFER, {"i": fid, "name": name, "size": size})
        sent = 0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(CHUNK)
                if not chunk:
                    break
                conn.send(P.FILE_DATA, {"i": fid}, chunk)
                sent += len(chunk)
        conn.send(P.FILE_DONE, {"i": fid, "name": name, "size": sent})
        log(f"sent {name} ({sent} bytes) to {conn.peer.name}")

    def _file_start(self, msg: P.Msg) -> None:
        fid = int(msg.get("i", 0))
        name = os.path.basename(str(msg.get("name", "file")))
        os.makedirs(self.files_dir, exist_ok=True)
        if name in ("", ".", ".."):
            name = "file"
        target = os.path.join(self.files_dir, name)
        stem, ext = os.path.splitext(name)
        n = 1
        while os.path.exists(target):          # never overwrite: "a (1).jpg"
            target = os.path.join(self.files_dir, f"{stem} ({n}){ext}")
            n += 1
        self._incoming[fid] = {"fh": open(target, "wb"), "path": target,
                               "got": 0, "size": int(msg.get("size", 0))}
        log(f"receiving {name}")

    def _file_chunk(self, msg: P.Msg) -> None:
        entry = self._incoming.get(int(msg.get("i", 0)))
        if not entry:
            return
        entry["fh"].write(msg.payload)
        entry["got"] += len(msg.payload)

    def _file_end(self, msg: P.Msg) -> None:
        entry = self._incoming.pop(int(msg.get("i", 0)), None)
        if not entry:
            return
        entry["fh"].close()
        log(f"saved {entry['path']} ({entry['got']} bytes)")
        if self.on_file:
            self.on_file(entry["path"])

    # ------------------------------------------------------------- misc
    def status(self) -> dict:
        return {
            "name": self.me.name,
            "platform": self.me.platform,
            "screen": list(self.backend.screen_size()),
            "capabilities": list(self.backend.capabilities),
            "port": self.port,
            "fingerprint": self.server.fingerprint if self.server else "",
            "peers": [{"name": c.peer.name, "platform": c.peer.platform,
                       "w": c.peer.w, "h": c.peer.h}
                      for c in self.peers.by_id.values()],
            "remote": self.remote.peer.name if self.remote else None,
            "audio": self.audio_stats(),
            "layout": self.layout.to_dict() if self.layout else None,
            "screens": self.screen_viewers(),
            "internet": self.internet.info() if self.internet else None,
            "webcam": self.webcam.status(),
            "premium": bool(pricing.license_info()),
        }

    def peer_by_name(self, name: str) -> Connection | None:
        for c in self.peers.by_id.values():
            if c.peer.name == name or c.peer.id == name:
                return c
        return None

    def stop(self) -> None:
        if self.beacon is not None:
            self.beacon.stop()
            self.beacon = None
        self._clip_stop.set()
        if self.audio_tx is not None:
            self.audio_tx.stop()
        if self.audio_rx is not None:
            self.audio_rx.stop()
        self.stop_internet()
        self.webcam.stop()
        for sess in list(self.screens.values()):
            sess.stop()
            sess.conn.close("host stopped")
        self.screens.clear()
        self.backend.release_input()
        self.backend.stop_capture()
        for conn in list(self.peers.by_id.values()):
            conn.close()
        if self.server:
            self.server.stop()
        self.backend.close()
