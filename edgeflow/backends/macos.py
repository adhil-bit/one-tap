"""macOS backend.

Injection: CGEventPost(kCGHIDEventTap) for mouse and keyboard.
Capture: a CGEventTap on the HID tap; requires Accessibility permission
(System Settings -> Privacy & Security -> Accessibility), otherwise
CGEventTapCreate returns NULL and the app falls back to pointer polling only.

Injected events carry a magic in kCGEventSourceUserData so the tap ignores
them instead of forwarding them back to the peer.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading
import time

from .. import events as E
from ..clipboard import make_clipboard
from ..util import emit
from .base import CAP_KEYS, CAP_MOUSE, BackendError, CaptureCb, InputBackend

MAGIC = 0x45444745  # "EDGE"

kCGEventLeftMouseDown, kCGEventLeftMouseUp = 1, 2
kCGEventRightMouseDown, kCGEventRightMouseUp = 3, 4
kCGEventMouseMoved, kCGEventLeftMouseDragged = 5, 6
kCGEventKeyDown, kCGEventKeyUp = 10, 11
kCGEventFlagsChanged = 12          # Ctrl/Option/Shift/Cmd: never a key down/up
# which flag bit says a modifier key is down
MOD_FLAG = {"KEY_LEFTCTRL": 0x40000, "KEY_RIGHTCTRL": 0x40000,
            "KEY_LEFTALT": 0x80000, "KEY_RIGHTALT": 0x80000,
            "KEY_LEFTSHIFT": 0x20000, "KEY_RIGHTSHIFT": 0x20000,
            "KEY_LEFTMETA": 0x100000, "KEY_RIGHTMETA": 0x100000,
            "KEY_CAPSLOCK": 0x10000}
kCGEventOtherMouseDown, kCGEventOtherMouseUp = 25, 26
kCGEventScrollWheel = 22
kCGHIDEventTap = 0
kCGSessionEventTap = 1
kCGEventFlagMaskAlternate = 0x80000
kCGEventFlagMaskShift = 0x20000
kCGEventFlagMaskControl = 0x40000
kCGEventFlagMaskCommand = 0x100000
kCGEventSourceUserData = 44
kCGMouseButtonLeft, kCGMouseButtonRight, kCGMouseButtonCenter = 0, 1, 2
kCGScrollEventUnitLine = 1
kCGEventTapOptionDefault = 0
CGEventMask = ctypes.c_uint64

# evdev name -> macOS virtual key code
VK = {
    "KEY_A": 0, "KEY_S": 1, "KEY_D": 2, "KEY_F": 3, "KEY_H": 4, "KEY_G": 5,
    "KEY_Z": 6, "KEY_X": 7, "KEY_C": 8, "KEY_V": 9, "KEY_B": 11, "KEY_Q": 12,
    "KEY_W": 13, "KEY_E": 14, "KEY_R": 15, "KEY_Y": 16, "KEY_T": 17,
    "KEY_1": 18, "KEY_2": 19, "KEY_3": 20, "KEY_4": 21, "KEY_6": 22, "KEY_5": 23,
    "KEY_EQUAL": 24, "KEY_9": 25, "KEY_7": 26, "KEY_MINUS": 27, "KEY_8": 28,
    "KEY_0": 29, "KEY_RIGHTBRACE": 30, "KEY_O": 31, "KEY_U": 32,
    "KEY_LEFTBRACE": 33, "KEY_I": 34, "KEY_P": 35, "KEY_ENTER": 36, "KEY_L": 37,
    "KEY_J": 38, "KEY_APOSTROPHE": 39, "KEY_K": 40, "KEY_SEMICOLON": 41,
    "KEY_BACKSLASH": 42, "KEY_COMMA": 43, "KEY_SLASH": 44, "KEY_N": 45,
    "KEY_M": 46, "KEY_DOT": 47, "KEY_TAB": 48, "KEY_SPACE": 49, "KEY_GRAVE": 50,
    "KEY_BACKSPACE": 51, "KEY_ESC": 53, "KEY_LEFTMETA": 55, "KEY_LEFTSHIFT": 56,
    "KEY_CAPSLOCK": 57, "KEY_LEFTALT": 58, "KEY_LEFTCTRL": 59, "KEY_RIGHTSHIFT": 60,
    "KEY_RIGHTALT": 61, "KEY_RIGHTCTRL": 62, "KEY_F1": 122, "KEY_F2": 120,
    "KEY_F3": 99, "KEY_F4": 118, "KEY_F5": 96, "KEY_F6": 97, "KEY_F7": 98,
    "KEY_F8": 100, "KEY_F9": 101, "KEY_F10": 109, "KEY_F11": 103, "KEY_F12": 111,
    "KEY_LEFT": 123, "KEY_RIGHT": 124, "KEY_DOWN": 125, "KEY_UP": 126,
    "KEY_DELETE": 117, "KEY_HOME": 115, "KEY_END": 119, "KEY_PAGEUP": 116,
    "KEY_PAGEDOWN": 121, "KEY_KPASTERISK": 67, "KEY_KPPLUS": 69,
}
VK_TO_KEY = {v: k for k, v in VK.items()}
VK_TO_KEY.update({82: "KEY_0", 83: "KEY_1", 84: "KEY_2", 85: "KEY_3", 86: "KEY_4",
                  87: "KEY_5", 88: "KEY_6", 89: "KEY_7", 91: "KEY_8", 92: "KEY_9",
                  65: "KEY_DOT", 75: "KEY_SLASH", 76: "KEY_ENTER", 78: "KEY_MINUS"})

CFUNCTYPE_TAP = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_void_p)


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class MacBackend(InputBackend):
    name = "macos"
    capabilities = (CAP_MOUSE, CAP_KEYS)

    def __init__(self) -> None:
        try:
            self.cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics")
                                  or "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            self.cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation")
                                  or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError as exc:
            raise BackendError(f"CoreGraphics unavailable: {exc}") from exc
        self._bind()
        self._cb: CaptureCb | None = None
        self._swallow = False
        self._tap = None
        self._runloop = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last = (0, 0)
        self._mods_down: set[str] = set()
        self._clip = make_clipboard()
        self._pressed_flags = 0

    def _bind(self) -> None:
        cg = self.cg
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = CGPoint
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                               CGPoint, ctypes.c_uint32]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16,
                                                  ctypes.c_bool]
        cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
        cg.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                     ctypes.c_uint32]
        cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                   ctypes.c_int64]
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]
        cg.CGEventTapCreate.restype = ctypes.c_void_p
        cg.CGEventTapCreate.argtypes = [ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_uint32, CGEventMask,
                                        CFUNCTYPE_TAP, ctypes.c_void_p]
        cg.CGEventTapEnable.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        cg.CGEventGetIntegerValueField.restype = ctypes.c_int64
        cg.CGEventGetFlags.restype = ctypes.c_uint64
        cg.CGEventGetFlags.argtypes = [ctypes.c_void_p]
        cg.CGAssociateMouseAndMouseCursorPosition.argtypes = [ctypes.c_bool]
        cg.CGDisplayHideCursor.argtypes = [ctypes.c_uint32]
        cg.CGDisplayShowCursor.argtypes = [ctypes.c_uint32]
        cg.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        cg.CGEventGetFlags.restype = ctypes.c_uint64
        cg.CGEventGetFlags.argtypes = [ctypes.c_void_p]
        self.cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        self.cf.CFRunLoopRun.argtypes = []
        self.cf.CFRunLoopStop.argtypes = [ctypes.c_void_p]
        self.cf.CFMachPortCreateRunLoopSource.restype = ctypes.c_void_p
        self.cf.CFMachPortCreateRunLoopSource.argtypes = [ctypes.c_void_p,
                                                         ctypes.c_void_p,
                                                         ctypes.c_long]
        self.cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_void_p]
        self.cf.CFRunLoopGetMain.restype = ctypes.c_void_p

    # -- state ------------------------------------------------------------
    def screen_size(self):
        ev = self.cg.CGEventCreate(None)
        try:
            from ctypes import c_int32
            dpy = ctypes.c_void_p(self.cg.CGMainDisplayID())
            idx = ctypes.c_uint32(0)
            w = self.cg.CGDisplayPixelsWide(dpy)
            h = self.cg.CGDisplayPixelsHigh(dpy)
            if w and h:
                return int(w), int(h)
        except (AttributeError, ValueError):
            pass
        finally:
            self.cg.CFRelease(ctypes.c_void_p(ev)) if ev else None
        return 1920, 1080

    def pointer(self):
        ev = self.cg.CGEventCreate(None)
        if not ev:
            return 0, 0
        try:
            p = self.cg.CGEventGetLocation(ctypes.c_void_p(ev))
            return int(p.x), int(p.y)
        finally:
            self.cg.CFRelease(ctypes.c_void_p(ev))

    def warp(self, x, y):
        self.cg.CGWarpMouseCursorPosition(CGPoint(float(x), float(y)))
        self._last = (int(x), int(y))     # a warp is not a user movement

    def _post(self, ev) -> None:
        if not ev:
            return
        self.cg.CGEventSetIntegerValueField(ctypes.c_void_p(ev),
                                           kCGEventSourceUserData, ctypes.c_int64(MAGIC))
        self.cg.CGEventPost(kCGHIDEventTap, ctypes.c_void_p(ev))
        self.cg.CFRelease(ctypes.c_void_p(ev))

    # -- injection --------------------------------------------------------
    def inject(self, ev: E.InputEvent) -> None:
        if ev.kind == E.MOVE:
            w, h = self.screen_size()
            pt = CGPoint(ev.nx * (w - 1), ev.ny * (h - 1))
            etype = (kCGEventLeftMouseDragged if self._pressed_flags & 1
                     else kCGEventMouseMoved)
            self._post(self.cg.CGEventCreateMouseEvent(None, etype, pt,
                                                       kCGMouseButtonLeft))
        elif ev.kind == E.BUTTON:
            pt = CGPoint(*[float(v) for v in self.pointer()])
            table = {
                (1, True): (kCGEventLeftMouseDown, kCGMouseButtonLeft),
                (1, False): (kCGEventLeftMouseUp, kCGMouseButtonLeft),
                (3, True): (kCGEventRightMouseDown, kCGMouseButtonRight),
                (3, False): (kCGEventRightMouseUp, kCGMouseButtonRight),
                (2, True): (kCGEventOtherMouseDown, kCGMouseButtonCenter),
                (2, False): (kCGEventOtherMouseUp, kCGMouseButtonCenter),
            }
            item = table.get((ev.btn, ev.down))
            if not item:
                return
            etype, btn = item
            if ev.btn == 1:
                self._pressed_flags = 1 if ev.down else 0
            self._post(self.cg.CGEventCreateMouseEvent(None, etype, pt, btn))
        elif ev.kind == E.SCROLL:
            e = self.cg.CGEventCreateScrollWheelEvent(None, kCGScrollEventUnitLine,
                                                     2, int(-ev.sy), int(ev.sx))
            self._post(e)
        elif ev.kind == E.KEY:
            code = VK.get(ev.key)
            if code is None:
                return
            self._post(self.cg.CGEventCreateKeyboardEvent(None, code, ev.down))

    # -- capture ----------------------------------------------------------
    def start_capture(self, cb: CaptureCb) -> None:
        self._cb = cb
        self._stop.clear()
        self._thread = threading.Thread(target=self._tap_loop, name="ef-mac-tap",
                                        daemon=True)
        self._thread.start()

    def grab_input(self, cb: CaptureCb | None = None) -> bool:
        if cb is not None:
            self._cb = cb
        self._swallow = True
        # Dropping events in the tap does not stop the cursor on macOS: detach
        # it from the mouse (deltas keep coming) and hide it while on a device.
        try:
            self.cg.CGAssociateMouseAndMouseCursorPosition(False)
            self.cg.CGDisplayHideCursor(0)
        except (OSError, AttributeError):
            pass
        return True

    def release_input(self) -> None:
        self._swallow = False
        try:
            self.cg.CGAssociateMouseAndMouseCursorPosition(True)
            self.cg.CGDisplayShowCursor(0)
        except (OSError, AttributeError):
            pass

    def grab_keys(self) -> bool:
        self._swallow = True
        return True

    def release_keys(self) -> None:
        self._swallow = False

    def _tap_loop(self) -> None:
        mask = 0
        for t in (kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp,
                  kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventOtherMouseDown,
                  kCGEventOtherMouseUp, kCGEventScrollWheel, kCGEventKeyDown,
                  kCGEventKeyUp, kCGEventFlagsChanged, kCGEventLeftMouseDragged):
            mask |= 1 << t

        def on_event(proxy, etype, event, refcon):
            # macOS switches a tap off when it is slow or on some user input
            # (kCGEventTapDisabledByTimeout / ByUserInput) and never back on:
            # the mouse would silently stop crossing. Turn it back on.
            if etype in (0xFFFFFFFE, 0xFFFFFFFF):
                if self._tap:
                    self.cg.CGEventTapEnable(ctypes.c_void_p(self._tap), True)
                    emit("[edgeflow] macOS paused the input tap - re-enabled")
                return event
            if not event or not self._cb:
                return event
            if self.cg.CGEventGetIntegerValueField(
                    ctypes.c_void_p(event), kCGEventSourceUserData) == MAGIC:
                return event  # our own injection
            try:
                self._handle(event, etype)
            except Exception:
                pass
            return None if self._swallow else event

        self._tap_cb = CFUNCTYPE_TAP(on_event)
        tap = self.cg.CGEventTapCreate(kCGSessionEventTap, kCGHIDEventTap,
                                       kCGEventTapOptionDefault, CGEventMask(mask),
                                       self._tap_cb, None)
        if not tap:
            emit("[edgeflow] macOS event tap refused: grant Accessibility "
                  "permission (System Settings -> Privacy & Security -> "
                  "Accessibility). Pointer sharing still works via polling.")
            self._poll_loop()
            return
        self._tap = tap
        source = self.cf.CFMachPortCreateRunLoopSource(None, ctypes.c_void_p(tap), 0)
        self._runloop = self.cf.CFRunLoopGetCurrent()
        self.cf.CFRunLoopAddSource(self._runloop, ctypes.c_void_p(source),
                                   self._cfstr("kCFRunLoopCommonModes"))
        self.cg.CGEventTapEnable(ctypes.c_void_p(tap), True)
        # Without argtypes ctypes can't pass the 0.1 s timeout: this raised on
        # the first call and killed the capture thread (the mouse never crossed).
        self.cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
        self.cf.CFRunLoopRunInMode.restype = ctypes.c_int32
        mode = self._cfstr("kCFRunLoopDefaultMode")
        while not self._stop.is_set():
            self.cf.CFRunLoopRunInMode(mode, 0.1, True)

    def _cfstr(self, name: str):
        self.cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self.cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                                      ctypes.c_uint32]
        return ctypes.c_void_p(self.cf.CFStringCreateWithCString(None,
                                                                 name.encode(), 0x08000100))

    def _handle(self, event, etype: int) -> None:
        p = self.cg.CGEventGetLocation(ctypes.c_void_p(event))
        x, y = int(p.x), int(p.y)
        dx, dy = x - self._last[0], y - self._last[1]
        self._last = (x, y)
        w, h = self.screen_size()
        if etype in (kCGEventMouseMoved, kCGEventLeftMouseDragged):
            # the raw device delta: correct even while the cursor is parked or
            # right after a warp (location differences are not)
            dx = int(self.cg.CGEventGetIntegerValueField(ctypes.c_void_p(event), 4))
            dy = int(self.cg.CGEventGetIntegerValueField(ctypes.c_void_p(event), 5))
            self._cb(E.move(x / max(w - 1, 1), y / max(h - 1, 1)), x, y, dx, dy)
        elif etype in (kCGEventLeftMouseDown, kCGEventRightMouseDown,
                       kCGEventOtherMouseDown):
            btn = {kCGEventLeftMouseDown: 1, kCGEventRightMouseDown: 3,
                   kCGEventOtherMouseDown: 2}[etype]
            self._cb(E.button(btn, True), x, y, dx, dy)
        elif etype in (kCGEventLeftMouseUp, kCGEventRightMouseUp, kCGEventOtherMouseUp):
            btn = {kCGEventLeftMouseUp: 1, kCGEventRightMouseUp: 3,
                   kCGEventOtherMouseUp: 2}[etype]
            self._cb(E.button(btn, False), x, y, dx, dy)
        elif etype == kCGEventScrollWheel:
            dy_wheel = self.cg.CGEventGetIntegerValueField(
                ctypes.c_void_p(event), 11)  # kCGScrollWheelEventDeltaAxis1
            self._cb(E.scroll(0, dy_wheel), x, y, dx, dy)
        elif etype in (kCGEventKeyDown, kCGEventKeyUp):
            code = self.cg.CGEventGetIntegerValueField(ctypes.c_void_p(event), 9)
            name = VK_TO_KEY.get(code)
            if name:
                self._cb(E.key(name, etype == kCGEventKeyDown), x, y, dx, dy)
        elif etype == kCGEventFlagsChanged:
            code = self.cg.CGEventGetIntegerValueField(ctypes.c_void_p(event), 9)
            name = VK_TO_KEY.get(code)
            bit = MOD_FLAG.get(name or "")
            if bit:
                flags = int(self.cg.CGEventGetFlags(ctypes.c_void_p(event)))
                down = bool(flags & bit)
                if (name in self._mods_down) != down:
                    (self._mods_down.add if down else self._mods_down.discard)(name)
                    self._cb(E.key(name, down), x, y, dx, dy)

    def _poll_loop(self) -> None:
        last = self.pointer()
        while not self._stop.is_set():
            time.sleep(0.005)
            x, y = self.pointer()
            if (x, y) == last:
                continue
            dx, dy = x - last[0], y - last[1]
            last = (x, y)
            w, h = self.screen_size()
            if self._cb:
                self._cb(E.move(x / max(w - 1, 1), y / max(h - 1, 1)), x, y, dx, dy)

    def stop_capture(self) -> None:
        self._stop.set()
        self.release_input()
        if self._runloop:
            self.cf.CFRunLoopStop(ctypes.c_void_p(self._runloop))
        if self._thread:
            self._thread.join(timeout=1.0)

    # -- clipboard --------------------------------------------------------
    def clipboard_get(self) -> bytes:
        return self._clip.get()

    def clipboard_set(self, data: bytes) -> None:
        self._clip.set(data)

    def close(self) -> None:
        self.stop_capture()
        self._clip.close()
