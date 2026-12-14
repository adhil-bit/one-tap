"""Clipboard access per platform, stdlib only.

Linux/X11 is implemented directly against the X selection protocol, so no
xclip/xsel/wl-clipboard needs to be installed.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import queue
import subprocess
import sys
import threading
from ctypes import (POINTER, byref, c_bool, c_char_p, c_int, c_long, c_ubyte,
                    c_uint, c_ulong, c_void_p)

AnyPropertyType = 0
XA_STRING = 31
CurrentTime = 0
PropertyChangeMask = 1 << 22
StructureNotifyMask = 1 << 17
SelectionNotify = 31
SelectionRequest = 30
SelectionClear = 29
PropModeReplace = 0


class _SelRequest(ctypes.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int),
                ("display", c_void_p), ("owner", c_ulong), ("requestor", c_ulong),
                ("selection", c_ulong), ("target", c_ulong),
                ("property", c_ulong), ("time", c_ulong)]


class _SelNotify(ctypes.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int),
                ("display", c_void_p), ("requestor", c_ulong),
                ("selection", c_ulong), ("target", c_ulong),
                ("property", c_ulong), ("time", c_ulong)]


class _SelClear(ctypes.Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int),
                ("display", c_void_p), ("window", c_ulong),
                ("selection", c_ulong), ("time", c_ulong)]


class _XEvent(ctypes.Union):
    _fields_ = [("type", c_int), ("selreq", _SelRequest),
                ("selnotify", _SelNotify), ("selclear", _SelClear),
                ("pad", c_long * 24)]


class ClipboardX11:
    """Owns a hidden window that serves the CLIPBOARD selection.

    Every Xlib call for this connection happens on one worker thread. Xlib is
    only thread-safe after XInitThreads and only for well-behaved callers;
    keeping a single owner removes the whole class of crashes (a real SIGSEGV
    was seen when a request thread and the selection-serving thread shared the
    same Display).
    """

    def __init__(self) -> None:
        lib = ctypes.util.find_library("X11") or "libX11.so.6"
        x = ctypes.CDLL(lib)
        self.x = x
        x.XOpenDisplay.restype = c_void_p
        x.XOpenDisplay.argtypes = [c_char_p]
        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("no X display for clipboard")
        # Window is a 64-bit unsigned long: without an explicit restype ctypes
        # returns a truncated int, which then crashes somewhere inside the next
        # Xlib call (SIGSEGV, seen on the CI runners).
        x.XDefaultRootWindow.restype = c_ulong
        x.XDefaultRootWindow.argtypes = [c_void_p]
        self.root = x.XDefaultRootWindow(self.dpy)
        x.XCreateSimpleWindow.restype = c_ulong
        x.XCreateSimpleWindow.argtypes = [c_void_p, c_ulong, c_int, c_int, c_int,
                                          c_int, c_uint, c_ulong, c_ulong]
        self.win = x.XCreateSimpleWindow(self.dpy, self.root, -10, -10, 1, 1, 0, 0, 0)
        x.XSelectInput.restype = c_int
        x.XSelectInput.argtypes = [c_void_p, c_ulong, c_long]
        x.XSelectInput(self.dpy, self.win, PropertyChangeMask | StructureNotifyMask)
        x.XInternAtom.restype = c_ulong
        x.XInternAtom.argtypes = [c_void_p, c_char_p, c_bool]
        self.A_CLIPBOARD = self._atom("CLIPBOARD")
        self.A_UTF8 = self._atom("UTF8_STRING")
        self.A_TARGETS = self._atom("TARGETS")
        self.A_TEXT = self._atom("TEXT")
        self.A_DATA = self._atom("EDGEFLOW_DATA")
        x.XSetSelectionOwner.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong]
        x.XGetSelectionOwner.restype = c_ulong
        x.XGetSelectionOwner.argtypes = [c_void_p, c_ulong]
        x.XChangeProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong, c_int,
                                      c_int, c_void_p, c_int]
        x.XGetWindowProperty.argtypes = [
            c_void_p, c_ulong, c_ulong, c_long, c_long, c_bool, c_ulong,
            POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong),
            POINTER(c_ulong), POINTER(POINTER(c_ubyte))]
        x.XDeleteProperty.argtypes = [c_void_p, c_ulong, c_ulong]
        x.XConvertSelection.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong,
                                        c_ulong, c_ulong]
        x.XNextEvent.argtypes = [c_void_p, POINTER(_XEvent)]
        x.XPending.argtypes = [c_void_p]
        x.XSendEvent.argtypes = [c_void_p, c_ulong, c_bool, c_long, POINTER(_XEvent)]
        x.XFlush.argtypes = [c_void_p]
        x.XSync.argtypes = [c_void_p, c_bool]
        x.XFree.argtypes = [c_void_p]
        self._data = b""
        self._lock = threading.Lock()
        self._running = True
        self._jobs: "queue.Queue" = queue.Queue()
        self._pending: dict | None = None
        self._worker = threading.Thread(target=self._loop, name="ef-clip",
                                        daemon=True)
        self._worker.start()

    def _atom(self, name: str) -> int:
        return int(self.x.XInternAtom(self.dpy, name.encode(), False))

    # -- public API: jobs are executed by the worker thread ----------------
    def set(self, data: bytes) -> None:
        done = threading.Event()
        self._jobs.put(("set", data, done, {}))
        done.wait(2.0)

    def get(self, timeout: float = 2.0) -> bytes:
        done = threading.Event()
        box: dict = {}
        self._jobs.put(("get", None, done, box))
        done.wait(timeout)
        return box.get("data", b"")

    def close(self) -> None:
        self._running = False
        self._jobs.put(("stop", None, threading.Event(), {}))
        if self._worker.is_alive():
            self._worker.join(timeout=1.0)
        try:
            self.x.XCloseDisplay(self.dpy)
        except (OSError, AttributeError):
            pass

    # -- worker ------------------------------------------------------------
    def _loop(self) -> None:
        while self._running:
            self._pump()
            self._expire_pending()
            try:
                job = self._jobs.get(timeout=0.01)
            except queue.Empty:
                continue
            kind, data, done, box = job
            try:
                if kind == "set":
                    self._do_set(data)
                    done.set()
                elif kind == "get":
                    self._do_get(done, box)
                else:
                    return
            finally:
                if kind == "set":
                    done.set()

    def _do_set(self, data: bytes) -> None:
        with self._lock:
            self._data = data
        self.x.XSetSelectionOwner(self.dpy, self.A_CLIPBOARD, self.win, CurrentTime)
        self.x.XSync(self.dpy, False)

    def _do_get(self, done, box) -> None:
        owner = self.x.XGetSelectionOwner(self.dpy, self.A_CLIPBOARD)
        if not owner:
            box["data"] = b""
            done.set()
            return
        self.x.XConvertSelection(self.dpy, self.A_CLIPBOARD, self.A_UTF8,
                                 self.A_DATA, self.win, CurrentTime)
        self.x.XFlush(self.dpy)
        self._pending = {"done": done, "box": box, "deadline": _now() + 2.0}

    def _expire_pending(self) -> None:
        p = self._pending
        if p and _now() > p["deadline"]:
            p["box"]["data"] = b""
            p["done"].set()
            self._pending = None

    def _pump(self) -> None:
        ev = _XEvent()
        while self.x.XPending(self.dpy):
            self.x.XNextEvent(self.dpy, byref(ev))
            if ev.type == SelectionRequest:
                self._answer(ev.selreq)
            elif ev.type == SelectionNotify:
                p = self._pending
                if p and ev.selnotify.selection == self.A_CLIPBOARD:
                    p["box"]["data"] = (self._read_prop(self.win, self.A_DATA)
                                        if ev.selnotify.property else b"")
                    self._pending = None
                    p["done"].set()
            elif ev.type == SelectionClear:
                with self._lock:
                    self._data = b""

    def _answer(self, req: _SelRequest) -> None:
        reply = _XEvent()
        n = reply.selnotify
        n.type = SelectionNotify
        n.serial = req.serial
        n.send_event = True
        n.display = self.dpy
        n.requestor = req.requestor
        n.selection = req.selection
        n.target = req.target
        n.time = req.time
        prop = req.property or req.target
        n.property = prop
        with self._lock:
            data = self._data
        if req.target == self.A_TARGETS:
            atoms = (c_ulong * 3)(self.A_UTF8, self.A_TEXT, XA_STRING)
            self.x.XChangeProperty(self.dpy, req.requestor, prop, 4, 32,
                                   PropModeReplace, ctypes.cast(atoms, c_void_p), 3)
        elif req.target in (self.A_UTF8, self.A_TEXT, XA_STRING):
            self.x.XChangeProperty(self.dpy, req.requestor, prop, req.target, 8,
                                   PropModeReplace, data, len(data))
        else:
            n.property = 0
        self.x.XSendEvent(self.dpy, req.requestor, True, 0, byref(reply))
        self.x.XFlush(self.dpy)

    def _read_prop(self, win: int, prop: int) -> bytes:
        atype, aformat = c_ulong(), c_int()
        nitems, after = c_ulong(), c_ulong()
        ptr = POINTER(c_ubyte)()
        out = b""
        offset = 0
        while True:
            rc = self.x.XGetWindowProperty(
                self.dpy, win, prop, offset, 0x1FFFFF, False, AnyPropertyType,
                byref(atype), byref(aformat), byref(nitems), byref(after), byref(ptr))
            if rc != 0 or not ptr:
                break
            width = 4 if aformat.value == 32 else max(aformat.value // 8, 1)
            out += ctypes.string_at(ptr, nitems.value * width)
            self.x.XFree(ptr)
            if not after.value:
                break
            offset += nitems.value
        self.x.XDeleteProperty(self.dpy, win, prop)
        self.x.XFlush(self.dpy)
        return out


def _now() -> float:
    import time
    return time.monotonic()


# ---- platform dispatch ---------------------------------------------------
_windows_clip = None


class ClipboardWindows:
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self) -> None:
        from ctypes import wintypes
        self.wintypes = wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.u.OpenClipboard.argtypes = [wintypes.HWND]
        self.u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        self.u.SetClipboardData.restype = wintypes.HANDLE
        self.u.GetClipboardData.argtypes = [wintypes.UINT]
        self.u.GetClipboardData.restype = wintypes.HANDLE
        self.k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.k.GlobalAlloc.restype = wintypes.HANDLE
        self.k.GlobalLock.argtypes = [wintypes.HANDLE]
        self.k.GlobalLock.restype = wintypes.LPVOID
        self.k.GlobalUnlock.argtypes = [wintypes.HANDLE]

    def get(self, timeout: float = 2.0) -> bytes:
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.u.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return b""
        try:
            if not self.u.IsClipboardFormatAvailable(self.CF_UNICODETEXT):
                return b""
            h = self.u.GetClipboardData(self.CF_UNICODETEXT)
            if not h:
                return b""
            p = self.k.GlobalLock(h)
            if not p:
                return b""
            try:
                text = ctypes.wstring_at(p)
            finally:
                self.k.GlobalUnlock(h)
            return text.encode("utf-8")
        finally:
            self.u.CloseClipboard()

    def set(self, data: bytes) -> None:
        import time
        text = data.decode("utf-8", "replace")
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            if self.u.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return
        try:
            self.u.EmptyClipboard()
            size = (len(text) + 1) * ctypes.sizeof(ctypes.c_wchar)
            h = self.k.GlobalAlloc(self.GMEM_MOVEABLE, size)
            p = self.k.GlobalLock(h)
            ctypes.memmove(p, ctypes.create_unicode_buffer(text), size)
            self.k.GlobalUnlock(h)
            self.u.SetClipboardData(self.CF_UNICODETEXT, h)
        finally:
            self.u.CloseClipboard()

    def close(self) -> None:
        pass


class ClipboardMac:
    def get(self, timeout: float = 2.0) -> bytes:
        try:
            return subprocess.run(["pbpaste"], capture_output=True, timeout=timeout).stdout
        except (OSError, subprocess.SubprocessError):
            return b""

    def set(self, data: bytes) -> None:
        try:
            subprocess.run(["pbcopy"], input=data, timeout=2.0, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    def close(self) -> None:
        pass


class ClipboardNull:
    def get(self, timeout: float = 2.0) -> bytes:
        return b""

    def set(self, data: bytes) -> None:
        pass

    def close(self) -> None:
        pass


def make_clipboard():
    global _windows_clip
    if sys.platform == "darwin":
        return ClipboardMac()
    if sys.platform == "win32":
        return ClipboardWindows()
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        # Wayland without XWayland: try wl-clipboard if present.
        if _which("wl-paste"):
            class _Wl(ClipboardNull):
                def get(self, timeout: float = 2.0) -> bytes:
                    return subprocess.run(["wl-paste", "--no-newline"],
                                          capture_output=True, timeout=timeout).stdout

                def set(self, data: bytes) -> None:
                    subprocess.run(["wl-copy"], input=data, timeout=2.0, check=False)
            return _Wl()
    try:
        return ClipboardX11()
    except (OSError, RuntimeError):
        return ClipboardNull()


def _which(name: str) -> str | None:
    from shutil import which
    return which(name)
