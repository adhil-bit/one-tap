"""Remote screen: a phone, tablet (or another PC) sees this PC's screen and
controls it with touch, like AnyDesk on the same Wi-Fi.

The viewer opens a normal edgeflow link (same port, same pairing code) with
``role: "screen"`` in its auth message. It is not placed on a screen edge;
instead the host streams the screen to it:

    host   -> viewer  sframe {seq, w, h, sw, sh, cx, cy}  + JPEG payload
    host   -> viewer  scur   {x, y}            cursor (0..1), between frames
    host   -> viewer  ctl    {action: "screen_error", why}
    viewer -> host    sack   {seq}             "I have drawn frame seq"
    viewer -> host    sin    {ev: {...}}       an InputEvent dict (events.py)
    viewer -> host    sin    {text: "..."}     typed text

Flow control: at most ``IN_FLIGHT`` frames are unacknowledged, so a slow
Wi-Fi link gets fewer frames instead of a growing delay. Unchanged screens are
not resent. The cursor is sent separately (screen grabs don't include it).
"""
from __future__ import annotations

import io
import os
import sys
import threading
import time
import zlib

from . import events as E
from .util import emit

FRAME = "sframe"
CURSOR = "scur"
ACK = "sack"
SIN = "sin"
ROLE = "screen"
CTRL = "ctl"

IN_FLIGHT = 2          # frames sent but not yet drawn by the viewer
MAX_SIDE = 1920        # longest side of a sent frame
ACK_TIMEOUT = 3.0      # a lost ack must not freeze the stream
MODES = ("control", "view", "off")


class ScreenUnavailable(RuntimeError):
    """This desktop can't be captured (message is shown to the user)."""


def log(msg: str) -> None:
    emit(f"[edgeflow] {msg}")


# ---------------------------------------------------------------- capture
def _need_pil():
    try:
        from PIL import Image, ImageGrab  # noqa: F401
    except ImportError as exc:  # pragma: no cover - packaged builds bundle it
        raise ScreenUnavailable("Remote screen needs Pillow (pip install pillow)") from exc


class Grabber:
    """Takes screenshots of the main screen as PIL images."""

    def __init__(self) -> None:
        _need_pil()
        self._mac = None
        if sys.platform == "darwin":
            from . import macperm
            if macperm.screen_capture_allowed(ask=True) is False \
                    and not os.environ.get("EDGEFLOW_TEST_ACCEPT_INJECTED"):
                macperm.open_settings("screen")
                raise ScreenUnavailable(
                    "Allow Screen Recording for edgeflow on the Mac (System Settings → "
                    "Privacy & Security → Screen Recording), then open the screen again.")
            try:
                self._mac = _MacGrab()
            except Exception:  # noqa: BLE001 - fall back to Pillow
                self._mac = None
        elif not sys.platform.startswith("win"):
            if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" \
                    or (os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY")):
                raise ScreenUnavailable(
                    "Remote screen needs the Xorg desktop (this one is Wayland). "
                    "Use 'Switch to Xorg' in the edgeflow window, then log in again.")
            if not os.environ.get("DISPLAY"):
                raise ScreenUnavailable("No desktop to capture (DISPLAY is not set)")

    def grab(self):
        from PIL import ImageGrab
        if self._mac is not None:
            img = self._mac.grab()
            if img is not None:
                return img
        try:
            if sys.platform.startswith("win") or sys.platform == "darwin":
                return ImageGrab.grab()
            return ImageGrab.grab(xdisplay=os.environ.get("DISPLAY"))
        except OSError as exc:
            raise ScreenUnavailable(f"Can't capture the screen: {exc}") from exc


class _MacGrab:
    """CoreGraphics screenshot (fast; Pillow on macOS shells out to
    `screencapture`, which manages only a few frames a second)."""

    def __init__(self) -> None:
        import ctypes
        import ctypes.util
        cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
        cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
        vp, sz = ctypes.c_void_p, ctypes.c_size_t
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayCreateImage.argtypes = [ctypes.c_uint32]
        cg.CGDisplayCreateImage.restype = vp
        for fn in ("CGImageGetWidth", "CGImageGetHeight", "CGImageGetBytesPerRow",
                   "CGImageGetBitsPerPixel"):
            getattr(cg, fn).argtypes = [vp]
            getattr(cg, fn).restype = sz
        cg.CGImageGetDataProvider.argtypes = [vp]
        cg.CGImageGetDataProvider.restype = vp
        cg.CGDataProviderCopyData.argtypes = [vp]
        cg.CGDataProviderCopyData.restype = vp
        cf.CFDataGetBytePtr.argtypes = [vp]
        cf.CFDataGetBytePtr.restype = vp
        cf.CFDataGetLength.argtypes = [vp]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFRelease.argtypes = [vp]
        self.cg, self.cf, self.ct = cg, cf, ctypes

    def grab(self):
        from PIL import Image
        cg, cf, ct = self.cg, self.cf, self.ct
        img = cg.CGDisplayCreateImage(cg.CGMainDisplayID())
        if not img:
            return None
        try:
            w, h = cg.CGImageGetWidth(img), cg.CGImageGetHeight(img)
            stride = cg.CGImageGetBytesPerRow(img)
            if cg.CGImageGetBitsPerPixel(img) != 32:
                return None
            data = cg.CGDataProviderCopyData(cg.CGImageGetDataProvider(img))
            if not data:
                return None
            try:
                n = cf.CFDataGetLength(data)
                raw = ct.string_at(cf.CFDataGetBytePtr(data), n)
            finally:
                cf.CFRelease(data)
        finally:
            cf.CFRelease(img)
        return Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", stride, 1)


def fit(w: int, h: int, max_w: int, max_h: int) -> tuple[int, int]:
    """Size of a w x h frame scaled down to fit max_w x max_h (never up)."""
    if w <= 0 or h <= 0:
        return w, h
    scale = min(1.0, max_w / w, max_h / h)
    return max(1, int(w * scale + 0.5)), max(1, int(h * scale + 0.5))


def viewer_limit(peer_w: int, peer_h: int) -> tuple[int, int]:
    """Largest frame worth sending to a viewer of peer_w x peer_h pixels.

    The viewer may be held either way round, so its long side bounds both
    sides; MAX_SIDE keeps encoding fast on big PC screens."""
    side = max(peer_w, peer_h) or MAX_SIDE
    side = min(side, MAX_SIDE)
    return side, side


# ------------------------------------------------------------------ typing
_SHIFTED = {
    "!": "KEY_1", "@": "KEY_2", "#": "KEY_3", "$": "KEY_4", "%": "KEY_5",
    "^": "KEY_6", "&": "KEY_7", "*": "KEY_8", "(": "KEY_9", ")": "KEY_0",
    "_": "KEY_MINUS", "+": "KEY_EQUAL", "{": "KEY_LEFTBRACE", "}": "KEY_RIGHTBRACE",
    "|": "KEY_BACKSLASH", ":": "KEY_SEMICOLON", '"': "KEY_APOSTROPHE",
    "~": "KEY_GRAVE", "<": "KEY_COMMA", ">": "KEY_DOT", "?": "KEY_SLASH",
}
_PLAIN = {
    " ": "KEY_SPACE", "\n": "KEY_ENTER", "\t": "KEY_TAB",
    "-": "KEY_MINUS", "=": "KEY_EQUAL", "[": "KEY_LEFTBRACE", "]": "KEY_RIGHTBRACE",
    "\\": "KEY_BACKSLASH", ";": "KEY_SEMICOLON", "'": "KEY_APOSTROPHE",
    "`": "KEY_GRAVE", ",": "KEY_COMMA", ".": "KEY_DOT", "/": "KEY_SLASH",
}


def key_for(ch: str) -> tuple[str, bool] | None:
    """(evdev key name, needs shift) for a character on a US keyboard."""
    if "a" <= ch <= "z":
        return f"KEY_{ch.upper()}", False
    if "A" <= ch <= "Z":
        return f"KEY_{ch}", True
    if "0" <= ch <= "9":
        return f"KEY_{ch}", False
    if ch in _PLAIN:
        return _PLAIN[ch], False
    if ch in _SHIFTED:
        return _SHIFTED[ch], True
    return None


def type_text(backend, text: str) -> None:
    """Type text with key presses; anything a US keyboard can't type
    (emoji, other scripts) goes through the clipboard and Ctrl+V."""
    run = []

    def flush_paste():
        if not run:
            return
        try:
            backend.clipboard_set("".join(run).encode("utf-8"))
        except Exception:  # noqa: BLE001
            run.clear()
            return
        paste = "KEY_LEFTMETA" if sys.platform == "darwin" else "KEY_LEFTCTRL"
        for ev in (E.key(paste, True), E.key("KEY_V", True),
                   E.key("KEY_V", False), E.key(paste, False)):
            backend.inject(ev)
        run.clear()
        time.sleep(0.05)

    for ch in text.replace("\r\n", "\n"):
        k = key_for(ch)
        if k is None:
            run.append(ch)
            continue
        flush_paste()
        name, shift = k
        if shift:
            backend.inject(E.key("KEY_LEFTSHIFT", True))
        backend.inject(E.key(name, True))
        backend.inject(E.key(name, False))
        if shift:
            backend.inject(E.key("KEY_LEFTSHIFT", False))
    flush_paste()


# ------------------------------------------------------------------- input
class InputSink:
    """Applies a viewer's touches and keys to this PC, and lets go of any
    button or key still held when the viewer goes away."""

    def __init__(self, backend) -> None:
        self.backend = backend
        self.last_input = 0.0
        self._buttons: set[int] = set()
        self._keys: set[str] = set()
        self._lock = threading.Lock()

    def apply(self, header: dict) -> None:
        """header: {"ev": InputEvent dict} or {"text": "..."}."""
        self.last_input = time.monotonic()
        text = header.get("text")
        if isinstance(text, str) and text:
            with self._lock:
                type_text(self.backend, text[:2000])
            return
        ev_d = header.get("ev")
        if not isinstance(ev_d, dict):
            return
        try:
            ev = E.InputEvent.from_dict(ev_d)
        except (KeyError, TypeError, ValueError):
            return
        if ev.kind == E.KEY and ev.key not in E.KNOWN_KEYS:
            return
        if ev.kind == E.BUTTON and ev.btn not in (1, 2, 3):
            return
        with self._lock:
            if ev.kind == E.BUTTON:
                (self._buttons.add if ev.down else self._buttons.discard)(ev.btn)
            elif ev.kind == E.KEY:
                (self._keys.add if ev.down else self._keys.discard)(ev.key)
            self.backend.inject(ev)

    def release_all(self) -> None:
        """A viewer that vanishes mid-drag must not leave a button held."""
        with self._lock:
            held = [E.button(b, False) for b in self._buttons] + \
                   [E.key(k, False) for k in self._keys]
            self._buttons.clear()
            self._keys.clear()
        for ev in held:
            try:
                self.backend.inject(ev)
            except Exception:  # noqa: BLE001
                pass


# ----------------------------------------------------------------- session
class ScreenSession:
    """Streams this screen to one viewer and applies its touches."""

    def __init__(self, conn, backend, mode: str = "control", fps: float = 15.0,
                 quality: int = 60, grabber=None) -> None:
        self.conn = conn
        self.backend = backend
        self.mode = mode if mode in MODES else "control"
        self.fps = max(1.0, float(fps))
        self.quality = int(quality)
        self.grabber = grabber
        self.seq = 0
        self.acked = 0
        self.sent = 0
        self.skipped = 0
        self.input = InputSink(backend)
        self.error = ""
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- lifecycle
    def start(self) -> "ScreenSession":
        self._thread = threading.Thread(target=self._run, name="ef-screen", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        self._release_all()

    @property
    def last_input(self) -> float:
        return self.input.last_input

    @property
    def controlling(self) -> bool:
        return self.mode == "control"

    @property
    def active(self) -> bool:
        return not self._stop.is_set() and not self.conn.closed

    # -- streaming
    def _run(self) -> None:
        try:
            if self.grabber is None:
                self.grabber = Grabber()
            self._stream()
        except ScreenUnavailable as exc:
            self.error = str(exc)
            log(f"remote screen: {exc}")
            self.conn.send(CTRL, {"action": "screen_error", "why": str(exc)})
            time.sleep(0.3)
            self.conn.close(str(exc))
        except Exception as exc:  # noqa: BLE001 - never kill the host
            self.error = f"remote screen stopped: {exc}"
            log(self.error)
            self.conn.close("screen capture failed")

    def _stream(self) -> None:
        from PIL import Image
        period = 1.0 / self.fps
        last_crc = None
        last_cur = None
        last_sent = 0.0
        limit = viewer_limit(self.conn.peer.w, self.conn.peer.h)
        while self.active:
            t0 = time.monotonic()
            # wait for the viewer to catch up (flow control)
            with self._cv:
                deadline = t0 + ACK_TIMEOUT
                while (self.seq - self.acked >= IN_FLIGHT and self.active
                       and time.monotonic() < deadline):
                    self._cv.wait(0.1)
                if self.seq - self.acked >= IN_FLIGHT:
                    self.acked = self.seq - IN_FLIGHT + 1   # assume one was lost
            if not self.active:
                break
            img = self.grabber.grab()
            sw, sh = img.size
            cur = self._cursor(sw, sh)
            raw = img.tobytes()
            crc = zlib.crc32(raw)
            # unchanged screen: only resend once a second so a viewer that
            # just (re)drew still gets something
            if crc != last_crc or t0 - last_sent > 1.0:
                w, h = fit(sw, sh, *limit)
                if (w, h) != (sw, sh):
                    img = img.resize((w, h), Image.BILINEAR)
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=self.quality)
                with self._cv:
                    self.seq += 1
                    seq = self.seq
                hdr = {"seq": seq, "w": w, "h": h, "sw": sw, "sh": sh}
                if cur:
                    hdr["cx"], hdr["cy"] = cur
                if not self.conn.send(FRAME, hdr, buf.getvalue()):
                    break
                self.sent += 1
                last_crc, last_sent, last_cur = crc, t0, cur
            else:
                self.skipped += 1
                if cur and cur != last_cur:
                    self.conn.send(CURSOR, {"x": cur[0], "y": cur[1]})
                    last_cur = cur
            spare = period - (time.monotonic() - t0)
            if spare > 0:
                self._stop.wait(spare)

    def _cursor(self, sw: int, sh: int):
        try:
            x, y = self.backend.pointer()
            w, h = self.backend.screen_size()
        except Exception:  # noqa: BLE001
            return None
        if w <= 0 or h <= 0:
            return None
        return (round(min(max(x / w, 0.0), 1.0), 4), round(min(max(y / h, 0.0), 1.0), 4))

    # -- viewer messages
    def handle(self, msg) -> None:
        if msg.type == ACK:
            with self._cv:
                try:
                    seq = int(msg.get("seq", 0))
                except (TypeError, ValueError):
                    return
                if seq > self.acked:
                    self.acked = min(seq, self.seq)
                self._cv.notify_all()
            return
        if msg.type != SIN or not self.controlling:
            return
        self.input.apply(msg.header)

    def _release_all(self) -> None:
        self.input.release_all()

    def stats(self) -> dict:
        return {"viewer": self.conn.peer.name, "mode": self.mode, "sent": self.sent,
                "skipped": self.skipped, "error": self.error}
