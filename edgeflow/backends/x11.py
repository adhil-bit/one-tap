"""Linux / X11 backend (also covers XWayland).

Uses libX11 + libXtst through ctypes, so there is nothing to pip-install:

* pointer: XQueryPointer polling (200 Hz) - no root, no evdev, no ydotool
* injection: XTEST (works in X11 apps; Wayland-native windows ignore it)
* keys/buttons capture: XRecord extension
* clipboard: our own X11 CLIPBOARD selection owner + request path
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading
import time
from ctypes import (POINTER, byref, c_bool, c_char_p, c_int, c_long, c_ubyte,
                    c_uint, c_ulong, c_void_p, CFUNCTYPE)

from .. import events as E
from ..util import emit
from .base import CAP_KEYS, CAP_MOUSE, BackendError, CaptureCb, InputBackend

# ---- key tables ----------------------------------------------------------
KEYSYM_OF_KEY = {
    "KEY_A": "a", "KEY_B": "b", "KEY_C": "c", "KEY_D": "d", "KEY_E": "e",
    "KEY_F": "f", "KEY_G": "g", "KEY_H": "h", "KEY_I": "i", "KEY_J": "j",
    "KEY_K": "k", "KEY_L": "l", "KEY_M": "m", "KEY_N": "n", "KEY_O": "o",
    "KEY_P": "p", "KEY_Q": "q", "KEY_R": "r", "KEY_S": "s", "KEY_T": "t",
    "KEY_U": "u", "KEY_V": "v", "KEY_W": "w", "KEY_X": "x", "KEY_Y": "y",
    "KEY_Z": "z",
    "KEY_1": "1", "KEY_2": "2", "KEY_3": "3", "KEY_4": "4", "KEY_5": "5",
    "KEY_6": "6", "KEY_7": "7", "KEY_8": "8", "KEY_9": "9", "KEY_0": "0",
    "KEY_ENTER": "Return", "KEY_ESC": "Escape", "KEY_BACKSPACE": "BackSpace",
    "KEY_TAB": "Tab", "KEY_SPACE": "space",
    "KEY_MINUS": "minus", "KEY_EQUAL": "equal",
    "KEY_LEFTBRACE": "bracketleft", "KEY_RIGHTBRACE": "bracketright",
    "KEY_BACKSLASH": "backslash", "KEY_SEMICOLON": "semicolon",
    "KEY_APOSTROPHE": "apostrophe", "KEY_GRAVE": "grave",
    "KEY_COMMA": "comma", "KEY_DOT": "period", "KEY_SLASH": "slash",
    "KEY_CAPSLOCK": "Caps_Lock",
    "KEY_LEFTSHIFT": "Shift_L", "KEY_RIGHTSHIFT": "Shift_R",
    "KEY_LEFTCTRL": "Control_L", "KEY_RIGHTCTRL": "Control_R",
    "KEY_LEFTALT": "Alt_L", "KEY_RIGHTALT": "ISO_Level3_Shift",
    "KEY_LEFTMETA": "Super_L", "KEY_RIGHTMETA": "Super_R",
    "KEY_UP": "Up", "KEY_DOWN": "Down", "KEY_LEFT": "Left", "KEY_RIGHT": "Right",
    "KEY_HOME": "Home", "KEY_END": "End", "KEY_PAGEUP": "Prior",
    "KEY_PAGEDOWN": "Next", "KEY_INSERT": "Insert", "KEY_DELETE": "Delete",
    "KEY_SYSRQ": "Print",
    "KEY_KPPLUS": "KP_Add", "KEY_KPASTERISK": "KP_Multiply",
}
for _i in range(1, 13):
    KEYSYM_OF_KEY[f"KEY_F{_i}"] = f"F{_i}"
KEY_OF_KEYSYM = {v: k for k, v in KEYSYM_OF_KEY.items()}
# Keys that are only read, never injected: the numpad (digits with Num Lock on,
# arrows and friends with it off) and Right Alt, which is Alt_R on layouts
# without a third level such as plain US.
KEY_OF_KEYSYM.update({f"KP_{_i}": f"KEY_{_i}" for _i in range(10)})
KEY_OF_KEYSYM.update({
    "KP_Enter": "KEY_ENTER", "KP_Decimal": "KEY_DOT", "KP_Separator": "KEY_COMMA",
    "KP_Subtract": "KEY_MINUS", "KP_Divide": "KEY_SLASH", "KP_Equal": "KEY_EQUAL",
    "KP_Home": "KEY_HOME", "KP_End": "KEY_END", "KP_Prior": "KEY_PAGEUP",
    "KP_Next": "KEY_PAGEDOWN", "KP_Page_Up": "KEY_PAGEUP", "KP_Page_Down": "KEY_PAGEDOWN",
    "KP_Up": "KEY_UP", "KP_Down": "KEY_DOWN", "KP_Left": "KEY_LEFT",
    "KP_Right": "KEY_RIGHT", "KP_Insert": "KEY_INSERT", "KP_Delete": "KEY_DELETE",
    "Alt_R": "KEY_RIGHTALT",
})


class _XKeyEvent(ctypes.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int),
                ("display", c_void_p), ("window", c_ulong), ("root", c_ulong),
                ("subwindow", c_ulong), ("time", c_ulong), ("x", c_int),
                ("y", c_int), ("x_root", c_int), ("y_root", c_int),
                ("state", c_uint), ("keycode", c_uint), ("same_screen", c_int)]


class _XMotionEvent(ctypes.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int),
                ("display", c_void_p), ("window", c_ulong), ("root", c_ulong),
                ("subwindow", c_ulong), ("time", c_ulong), ("x", c_int),
                ("y", c_int), ("x_root", c_int), ("y_root", c_int),
                ("state", c_uint), ("is_hint", ctypes.c_char),
                ("same_screen", c_int)]


class _XEvent(ctypes.Union):
    _fields_ = [("type", c_int), ("key", _XKeyEvent), ("motion", _XMotionEvent),
                ("pad", c_long * 24)]

KeyPress, KeyRelease = 2, 3
ShiftMask, LockMask, ControlMask, Mod1Mask, Mod2Mask = 1, 2, 4, 8, 16
# Ctrl+Alt+<key> shortcuts the agent understands. X only reports keys to the
# client that has the keyboard, so while the pointer is on this PC we register
# passive grabs for exactly these combos (Windows/macOS hooks see all keys).
HOTKEYS = tuple(f"KEY_{n}" for n in range(1, 10)) + (
    "KEY_D", "KEY_S", "KEY_V", "KEY_H", "KEY_BACKSPACE")
KeyPressMask, KeyReleaseMask = 1, 2
ButtonPressMask, ButtonReleaseMask = 4, 8
PointerMotionMask = 64
MotionNotify = 6
ButtonPress, ButtonRelease = 4, 5
XRecordFromServer = 0
CurrentTime = 0
PropModeReplace = 0

_QUERY_POINTER_ARGS = [c_void_p, c_ulong, POINTER(c_ulong), POINTER(c_ulong),
                       POINTER(c_int), POINTER(c_int), POINTER(c_int),
                       POINTER(c_int), POINTER(c_uint)]


class _XRecordRange(ctypes.Structure):  # kept for the optional Xorg XRecord path
    _fields_ = [("core_requests", c_ubyte * 2), ("core_replies", c_ubyte * 2),
                ("ext_requests", c_ubyte * 4), ("ext_replies", c_ubyte * 4),
                ("delivered_events", c_ubyte * 2), ("device_events", c_ubyte * 2),
                ("errors", c_ubyte * 2), ("client_started", c_int),
                ("client_died", c_int)]


class _XRecordInterceptData(ctypes.Structure):
    _fields_ = [("id_base", c_ulong), ("server_time", c_ulong),
                ("client_seq", c_ulong), ("category", c_int),
                ("client_swapped", c_int), ("data", POINTER(c_ubyte)),
                ("data_len", ctypes.c_size_t)]


class X11Backend(InputBackend):
    name = "x11"

    def __init__(self, display: str | None = None) -> None:
        try:
            self.xlib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            self.xtst = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
        except OSError as exc:
            raise BackendError(f"libX11/libXtst missing: {exc}") from exc
        self._bind()
        try:  # Xlib is safe across threads only after XInitThreads()
            self.xlib.XInitThreads()
        except AttributeError:
            pass
        self.dpy = self.xlib.XOpenDisplay(display.encode() if display else None)
        if not self.dpy:
            raise BackendError("cannot open X display (is DISPLAY set?)")
        self.root = self.xlib.XDefaultRootWindow(self.dpy)
        scr = self.xlib.XDefaultScreen(self.dpy)
        self._w = self.xlib.XDisplayWidth(self.dpy, scr)
        self._h = self.xlib.XDisplayHeight(self.dpy, scr)
        self.capabilities = (CAP_MOUSE,)
        self._cb: CaptureCb | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._suppress_until = 0.0
        self._down_keys: set[str] = set()
        self._grab_win: int | None = None
        self._grabbing = False
        self._grab_stop = threading.Event()
        self._grab_thread: threading.Thread | None = None
        self._input_grabbed = False
        self._poll_last = (0, 0)
        self._xfixes = None
        self._cursor_hidden = False
        self._clip = None  # lazy ClipboardX11

    # -- bindings ---------------------------------------------------------
    def _bind(self) -> None:
        x, t = self.xlib, self.xtst
        x.XOpenDisplay.restype = c_void_p
        x.XOpenDisplay.argtypes = [c_char_p]
        x.XDefaultRootWindow.restype = c_ulong
        x.XDefaultRootWindow.argtypes = [c_void_p]
        x.XDefaultScreen.restype = c_int
        x.XDefaultScreen.argtypes = [c_void_p]
        x.XDisplayWidth.argtypes = [c_void_p, c_int]
        x.XDisplayHeight.argtypes = [c_void_p, c_int]
        x.XQueryPointer.argtypes = _QUERY_POINTER_ARGS
        x.XQueryPointer.restype = c_bool
        x.XFlush.argtypes = [c_void_p]
        x.XSync.argtypes = [c_void_p, c_bool]
        x.XStringToKeysym.restype = c_ulong
        x.XStringToKeysym.argtypes = [c_char_p]
        x.XKeysymToKeycode.restype = c_ubyte
        x.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
        x.XFree.argtypes = [c_void_p]
        # Every call that takes the Display* must be typed up front. An untyped
        # call passes the 64-bit pointer as a 32-bit C int and Xlib segfaults;
        # XGrabKeyboard used to be typed only inside grab_keys(), so calling
        # grab_input() first crashed (CI: test_keyboard_grab_captures_keys).
        x.XGrabKeyboard.argtypes = [c_void_p, c_ulong, c_bool, c_int, c_int, c_ulong]
        x.XGrabKeyboard.restype = c_int
        x.XUngrabKeyboard.argtypes = [c_void_p, c_ulong]
        x.XGrabPointer.argtypes = [c_void_p, c_ulong, c_bool, c_uint, c_int, c_int,
                                   c_ulong, c_ulong, c_ulong]
        x.XGrabPointer.restype = c_int
        x.XUngrabPointer.argtypes = [c_void_p, c_ulong]
        x.XSelectInput.argtypes = [c_void_p, c_ulong, c_long]
        x.XPending.argtypes = [c_void_p]
        x.XPending.restype = c_int
        x.XNextEvent.argtypes = [c_void_p, c_void_p]
        x.XCloseDisplay.argtypes = [c_void_p]
        # Swallow non-fatal X protocol errors instead of letting Xlib exit(1).
        self._errcb = CFUNCTYPE(c_int, c_void_p, c_void_p)(self._on_x_error)
        x.XSetErrorHandler.argtypes = [CFUNCTYPE(c_int, c_void_p, c_void_p)]
        x.XSetErrorHandler(self._errcb)
        t.XTestFakeMotionEvent.argtypes = [c_void_p, c_int, c_int, c_int, c_ulong]
        t.XTestFakeRelativeMotionEvent.argtypes = [c_void_p, c_int, c_int, c_ulong]
        t.XTestFakeButtonEvent.argtypes = [c_void_p, c_uint, c_bool, c_ulong]
        t.XTestFakeKeyEvent.argtypes = [c_void_p, c_uint, c_bool, c_ulong]
        if hasattr(x, "XkbKeycodeToKeysym"):
            x.XkbKeycodeToKeysym.restype = c_ulong
            x.XkbKeycodeToKeysym.argtypes = [c_void_p, c_ubyte, c_int, c_int]

    def _on_x_error(self, dpy, err_ptr) -> int:
        self.last_x_error = "X protocol error"
        return 0

    # -- state ------------------------------------------------------------
    def screen_size(self):
        return self._w, self._h

    def refresh_size(self):
        scr = self.xlib.XDefaultScreen(self.dpy)
        self._w = self.xlib.XDisplayWidth(self.dpy, scr)
        self._h = self.xlib.XDisplayHeight(self.dpy, scr)
        return self._w, self._h

    def pointer(self):
        rr, cr = c_ulong(), c_ulong()
        rx, ry, wx, wy = c_int(), c_int(), c_int(), c_int()
        mask = c_uint()
        ok = self.xlib.XQueryPointer(self.dpy, self.root, byref(rr), byref(cr),
                                     byref(rx), byref(ry), byref(wx), byref(wy),
                                     byref(mask))
        if not ok:
            return 0, 0
        return rx.value, ry.value

    def _flush(self, suppress: bool = False) -> None:
        if suppress:
            self._suppress_until = time.monotonic() + 0.04
        self.xlib.XFlush(self.dpy)

    # -- injection --------------------------------------------------------
    def warp(self, x: int, y: int) -> None:
        # A warp is not the user moving the mouse: make the poller start from
        # here, or it reports the jump as a huge movement (that bounced the
        # pointer straight back home right after crossing to a device).
        self._poll_last = (int(x), int(y))
        self.xtst.XTestFakeMotionEvent(self.dpy, 0, int(x), int(y), 0)
        self._flush()

    def inject(self, ev: E.InputEvent) -> None:
        if ev.kind == E.MOVE:
            self.warp(*self._to_px(ev.nx, ev.ny))
        elif ev.kind == E.BUTTON:
            self.xtst.XTestFakeButtonEvent(self.dpy, int(ev.btn), ev.down, 0)
            self._flush(suppress=True)
        elif ev.kind == E.SCROLL:
            self._scroll(ev.sx, ev.sy)
        elif ev.kind == E.KEY:
            self._key(ev.key, ev.down)

    def _scroll(self, sx: float, sy: float) -> None:
        for _ in range(int(abs(sy))):
            btn = 4 if sy < 0 else 5
            self.xtst.XTestFakeButtonEvent(self.dpy, btn, True, 0)
            self.xtst.XTestFakeButtonEvent(self.dpy, btn, False, 0)
        for _ in range(int(abs(sx))):
            btn = 6 if sx < 0 else 7
            self.xtst.XTestFakeButtonEvent(self.dpy, btn, True, 0)
            self.xtst.XTestFakeButtonEvent(self.dpy, btn, False, 0)
        self._flush(suppress=True)

    def _keycode(self, name: str) -> int:
        sym_name = KEYSYM_OF_KEY.get(name)
        if not sym_name:
            return 0
        ks = self.xlib.XStringToKeysym(sym_name.encode())
        return int(self.xlib.XKeysymToKeycode(self.dpy, ks)) if ks else 0

    def _key(self, name: str, down: bool) -> None:
        kc = self._keycode(name)
        if not kc:
            return
        if down:
            self._down_keys.add(name)
        else:
            self._down_keys.discard(name)
        self.xtst.XTestFakeKeyEvent(self.dpy, kc, down, 0)
        self._flush(suppress=True)

    def release_all_keys(self) -> None:
        for name in list(self._down_keys):
            self._key(name, False)

    # -- capture ----------------------------------------------------------
    def start_capture(self, cb: CaptureCb) -> None:
        self._cb = cb
        self._stop.clear()
        t = threading.Thread(target=self._poll_pointer, name="ef-x11-ptr", daemon=True)
        t.start()
        self._threads.append(t)
        t = threading.Thread(target=self._hotkey_loop, name="ef-x11-hotkeys", daemon=True)
        t.start()
        self._threads.append(t)
        self.capabilities = (CAP_MOUSE, CAP_KEYS)

    def _hotkey_loop(self) -> None:
        """Deliver Ctrl+Alt shortcuts while the pointer is on this PC. Uses its
        own X connection so it never races the input-grab loop."""
        x = self.xlib
        x.XGrabKey.argtypes = [c_void_p, c_int, c_uint, c_ulong, c_bool, c_int, c_int]
        x.XUngrabKey.argtypes = [c_void_p, c_int, c_uint, c_ulong]
        dpy = x.XOpenDisplay(None)
        if not dpy:
            return
        root = x.XDefaultRootWindow(dpy)
        codes: dict[int, str] = {}
        base = ControlMask | Mod1Mask
        extras = (0, LockMask, Mod2Mask, LockMask | Mod2Mask)   # Caps/NumLock on
        try:
            for name in HOTKEYS:
                kc = self._keycode(name)
                if not kc:
                    continue
                codes[kc] = name
                for extra in extras:
                    x.XGrabKey(dpy, kc, base | extra, root, False,
                               self.GrabModeAsync, self.GrabModeAsync)
            x.XSync(dpy, False)
            ev = _XEvent()
            while not self._stop.is_set():
                if not x.XPending(dpy):
                    time.sleep(0.01)
                    continue
                x.XNextEvent(dpy, ctypes.byref(ev))
                if ev.type != KeyPress or ev.key.keycode not in codes:
                    continue
                cb = self._cb
                if cb is None or self._input_grabbed:
                    continue      # on a peer: the input loop already sees keys
                name = codes[ev.key.keycode]
                pos = self.pointer()
                for k, down in (("KEY_LEFTCTRL", True), ("KEY_LEFTALT", True),
                                (name, True), (name, False),
                                ("KEY_LEFTALT", False), ("KEY_LEFTCTRL", False)):
                    cb(E.key(k, down), pos[0], pos[1], 0, 0)
        except OSError:
            pass
        finally:
            try:
                for kc in codes:
                    for extra in extras:
                        x.XUngrabKey(dpy, kc, base | extra, root)
                x.XCloseDisplay(dpy)
            except OSError:
                pass

    def _poll_pointer(self) -> None:
        self._poll_last = self.pointer()
        while not self._stop.is_set():
            time.sleep(0.005)
            if self._input_grabbed:
                # on a device: the grab loop reports motion; keep in sync
                self._poll_last = self.pointer()
                continue
            x, y = self.pointer()
            last = self._poll_last
            if (x, y) == last:
                continue
            dx, dy = x - last[0], y - last[1]
            self._poll_last = (x, y)
            if self._cb:
                self._cb(E.move(x / max(self._w - 1, 1), y / max(self._h - 1, 1)),
                         x, y, dx, dy)

    # -- keyboard grab ----------------------------------------------------
    # While the pointer lives on a peer, the host keyboard is grabbed so every
    # keystroke can be forwarded. Released the moment the pointer comes home.
    GrabModeAsync = 1

    def _ensure_grab_window(self) -> int:
        """The grab window is the root window.

        XWayland will not map our own helper windows, but grabbing on the root
        window works and delivers the keys to us directly.
        """
        x = self.xlib
        x.XSelectInput.argtypes = [c_void_p, c_ulong, c_long]
        x.XSelectInput(self.dpy, self.root, KeyPressMask | KeyReleaseMask)
        x.XSync(self.dpy, False)
        self._grab_win = self.root
        return self.root

    def grab_keys(self) -> bool:
        if self._grabbing:
            return True
        x = self.xlib
        win = self._ensure_grab_window()
        x.XGrabKeyboard.argtypes = [c_void_p, c_ulong, c_bool, c_int, c_int, c_ulong]
        x.XGrabKeyboard.restype = c_int
        rc = x.XGrabKeyboard(self.dpy, win, False, self.GrabModeAsync,
                             self.GrabModeAsync, 0)
        if rc != 0:  # 0 ok, 1 already grabbed, 2 invalid time, 3 not viewable
            return False
        self._grabbing = True
        self._grab_stop = threading.Event()   # one per grab: old loops stay stopped
        self._grab_thread = threading.Thread(target=self._key_loop, name="ef-x11-keys",
                                             daemon=True)
        self._grab_thread.start()
        return True

    def release_keys(self) -> None:
        if not self._grabbing:
            return
        self._grab_stop.set()
        # Coming home is often triggered from inside the grab loop itself
        # (pushing back across the edge, Ctrl+Alt+Backspace): never join the
        # current thread - that raised and left mouse and keyboard grabbed.
        if self._grab_thread and self._grab_thread is not threading.current_thread():
            self._grab_thread.join(timeout=0.5)
        self.release_all_keys()
        x = self.xlib
        x.XUngrabKeyboard.argtypes = [c_void_p, c_ulong]
        try:
            x.XUngrabKeyboard(self.dpy, 0)
            x.XFlush(self.dpy)
        except OSError:
            pass
        self._grabbing = False

    # -- full input grab (used while the pointer lives on a peer) ---------
    def grab_input(self, cb: CaptureCb | None = None) -> bool:
        """Grab keyboard + pointer so clicks and keys can be forwarded."""
        if cb is not None:
            self._cb = cb
        if self._input_grabbed:
            return True
        x = self.xlib
        x.XSelectInput.argtypes = [c_void_p, c_ulong, c_long]
        x.XSelectInput(self.dpy, self.root, KeyPressMask | KeyReleaseMask |
                       ButtonPressMask | ButtonReleaseMask | PointerMotionMask)
        x.XGrabPointer.argtypes = [c_void_p, c_ulong, c_bool, c_uint, c_int, c_int,
                                   c_ulong, c_ulong, c_ulong]
        x.XGrabPointer.restype = c_int
        prc = x.XGrabPointer(self.dpy, self.root, False,
                             ButtonPressMask | ButtonReleaseMask | PointerMotionMask,
                             self.GrabModeAsync, self.GrabModeAsync, 0, 0, 0)
        krc = x.XGrabKeyboard(self.dpy, self.root, False, self.GrabModeAsync,
                              self.GrabModeAsync, 0)
        if krc != 0 and prc != 0:
            return False
        x.XSync(self.dpy, False)
        self._input_grabbed = True
        self._grabbing = krc == 0
        self._cursor(False)              # no laptop cursor while on a device
        self._grab_stop = threading.Event()   # one per grab: old loops stay stopped
        self._grab_thread = threading.Thread(target=self._input_loop,
                                             name="ef-x11-input", daemon=True)
        self._grab_thread.start()
        return True

    def release_input(self) -> None:
        if not self._input_grabbed:
            self.release_keys()
            return
        self._grab_stop.set()
        # Coming home is often triggered from inside the grab loop itself
        # (pushing back across the edge, Ctrl+Alt+Backspace): never join the
        # current thread - that raised and left mouse and keyboard grabbed.
        if self._grab_thread and self._grab_thread is not threading.current_thread():
            self._grab_thread.join(timeout=0.5)
        self.release_all_keys()
        x = self.xlib
        x.XUngrabPointer.argtypes = [c_void_p, c_ulong]
        x.XUngrabKeyboard.argtypes = [c_void_p, c_ulong]
        try:
            x.XUngrabPointer(self.dpy, 0)
            x.XUngrabKeyboard(self.dpy, 0)
            x.XFlush(self.dpy)
        except OSError:
            pass
        self._input_grabbed = False
        self._grabbing = False
        self._cursor(True)

    def _cursor(self, show: bool) -> None:
        """Hide/show the pointer on this screen (XFixes; skipped if missing)."""
        try:
            if self._xfixes is None:
                self._xfixes = ctypes.CDLL(ctypes.util.find_library("Xfixes")
                                           or "libXfixes.so.3")
                for fn in (self._xfixes.XFixesHideCursor, self._xfixes.XFixesShowCursor):
                    fn.argtypes = [c_void_p, c_ulong]
            if show and self._cursor_hidden:
                self._xfixes.XFixesShowCursor(self.dpy, self.root)
                self._cursor_hidden = False
            elif not show and not self._cursor_hidden:
                self._xfixes.XFixesHideCursor(self.dpy, self.root)
                self._cursor_hidden = True
            self.xlib.XFlush(self.dpy)
        except (OSError, AttributeError):
            self._xfixes = False

    def _input_loop(self) -> None:
        ev = _XEvent()
        stop = self._grab_stop
        w, h = self._w, self._h
        cx, cy = w // 2, h // 2
        last = self.pointer()
        syncing = False          # dropping motion queued before our last re-centre
        next_try = 0.0
        while not stop.is_set():
            if not self._grabbing and time.monotonic() >= next_try:
                # Refused while another grab is active - our own Ctrl+Alt+1
                # shortcut until its keys are let go, or a desktop menu. Without
                # another try the mouse is on the device but typing stays here.
                next_try = time.monotonic() + 0.03
                self._grabbing = self.xlib.XGrabKeyboard(
                    self.dpy, self.root, False, self.GrabModeAsync,
                    self.GrabModeAsync, 0) == 0
            try:
                if not self.xlib.XPending(self.dpy):
                    time.sleep(0.002)
                    continue
                self.xlib.XNextEvent(self.dpy, ctypes.byref(ev))
            except OSError:
                return
            t = ev.type
            if t == MotionNotify:
                x, y = ev.motion.x_root, ev.motion.y_root
                if syncing:
                    # events queued before the re-centre are relative to the
                    # old spot; the re-centre's own event (at the centre) ends it
                    if (x, y) == (cx, cy):
                        syncing = False
                        last = (cx, cy)
                    continue
                if (x, y) == last:
                    continue
                dx, dy = x - last[0], y - last[1]
                last = (x, y)
                if (dx or dy) and self._cb:
                    self._cb(E.move(x / max(w - 1, 1), y / max(h - 1, 1)),
                             x, y, dx, dy)
                # Put the (hidden) pointer back in the middle after every move:
                # it stays frozen on this screen while the mouse is on a device.
                if (x, y) != (cx, cy):
                    self.xtst.XTestFakeMotionEvent(self.dpy, 0, cx, cy, 0)
                    self.xlib.XFlush(self.dpy)
                    syncing = True
            elif t in (ButtonPress, ButtonRelease):
                code = ev.key.keycode
                if not self._cb:
                    continue
                if code in (4, 5, 6, 7):
                    sx = -1 if code == 6 else (1 if code == 7 else 0)
                    sy = -1 if code == 4 else (1 if code == 5 else 0)
                    if t == ButtonPress:
                        self._cb(E.scroll(sx, sy), last[0], last[1], 0, 0)
                else:
                    self._cb(E.button(code, t == ButtonPress), last[0], last[1], 0, 0)
            elif t in (KeyPress, KeyRelease):
                name = self._key_name(ev.key.keycode, ev.key.state)
                if name and self._cb:
                    self._cb(E.key(name, t == KeyPress), last[0], last[1], 0, 0)

    def _key_loop(self) -> None:
        ev = _XEvent()
        stop = self._grab_stop
        while not stop.is_set():
            try:
                if not self.xlib.XPending(self.dpy):
                    time.sleep(0.004)
                    continue
                self.xlib.XNextEvent(self.dpy, ctypes.byref(ev))
            except OSError:
                return
            if ev.type not in (KeyPress, KeyRelease):
                continue
            if time.monotonic() < self._suppress_until:
                continue
            name = self._key_name(ev.key.keycode, ev.key.state)
            if not name or not self._cb:
                continue
            x, y = self.pointer()
            self._cb(E.key(name, ev.type == KeyPress), x, y, 0, 0)

    def _key_name(self, keycode: int, state: int = 0) -> str | None:
        if not hasattr(self.xlib, "XkbKeycodeToKeysym"):
            return None
        if state & Mod2Mask:             # Num Lock: the numpad's digits
            name = self._keysym_key(keycode, 1)
            if name and name[1].startswith("KP_"):
                return name[0]
        name = self._keysym_key(keycode, 0)
        return name[0] if name else None

    def _keysym_key(self, keycode: int, level: int) -> tuple[str, str] | None:
        """(our key name, X keysym name) of a key at a shift level."""
        ks = self.xlib.XkbKeycodeToKeysym(self.dpy, keycode, 0, level)
        if not ks:
            return None
        self.xlib.XKeysymToString.restype = c_char_p
        self.xlib.XKeysymToString.argtypes = [c_ulong]
        s = self.xlib.XKeysymToString(ks)
        if not s:
            return None
        sym = s.decode()
        key = KEY_OF_KEYSYM.get(sym)
        return (key, sym) if key else None

    def stop_capture(self) -> None:
        self._stop.set()
        self.release_keys()
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads.clear()

    # -- clipboard --------------------------------------------------------
    def clipboard_get(self) -> bytes:
        return self._clipboard().get()

    def clipboard_set(self, data: bytes) -> None:
        self._clipboard().set(data)

    def _clipboard(self):
        if self._clip is None:
            from ..clipboard import ClipboardX11
            self._clip = ClipboardX11()
        return self._clip

    def close(self) -> None:
        self.stop_capture()
        try:
            self.xlib.XCloseDisplay(self.dpy)
        except (OSError, AttributeError):
            pass
