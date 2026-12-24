"""Windows backend: SendInput for injection, low-level hooks for capture.

Low-level hooks (WH_MOUSE_LL / WH_KEYBOARD_LL) run inside our own process, so
there is no DLL to install. Events we inject come back tagged with
LLMHF_INJECTED / LLKHF_INJECTED and are ignored, which stops feedback loops.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes

from .. import events as E
from ..clipboard import make_clipboard
from .base import CAP_KEYS, CAP_MOUSE, BackendError, CaptureCb, InputBackend

user32 = ctypes.WinDLL("user32", use_last_error=True)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0002, 0x0008
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE = 0x0001, 0x8000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
LLMHF_INJECTED, LLKHF_INJECTED = 0x00000001, 0x00000010
# CI only: the end-to-end test drives a Windows runner with SendInput, which is
# flagged as injected. Never set in normal use.
ACCEPT_INJECTED = os.environ.get("EDGEFLOW_TEST_ACCEPT_INJECTED") == "1"

# evdev key name -> (virtual-key code, scan code)
VK = {
    "KEY_ESC": 0x1B, "KEY_1": 0x31, "KEY_2": 0x32, "KEY_3": 0x33, "KEY_4": 0x34,
    "KEY_5": 0x35, "KEY_6": 0x36, "KEY_7": 0x37, "KEY_8": 0x38, "KEY_9": 0x39,
    "KEY_0": 0x30, "KEY_MINUS": 0xBD, "KEY_EQUAL": 0xBB, "KEY_BACKSPACE": 0x08,
    "KEY_TAB": 0x09, "KEY_Q": 0x51, "KEY_W": 0x57, "KEY_E": 0x45, "KEY_R": 0x52,
    "KEY_T": 0x54, "KEY_Y": 0x59, "KEY_U": 0x55, "KEY_I": 0x49, "KEY_O": 0x4F,
    "KEY_P": 0x50, "KEY_LEFTBRACE": 0xDB, "KEY_RIGHTBRACE": 0xDD,
    "KEY_ENTER": 0x0D, "KEY_LEFTCTRL": 0xA2, "KEY_A": 0x41, "KEY_S": 0x53,
    "KEY_D": 0x44, "KEY_F": 0x46, "KEY_G": 0x47, "KEY_H": 0x48, "KEY_J": 0x4A,
    "KEY_K": 0x4B, "KEY_L": 0x4C, "KEY_SEMICOLON": 0xBA, "KEY_APOSTROPHE": 0xDE,
    "KEY_GRAVE": 0xC0, "KEY_LEFTSHIFT": 0xA0, "KEY_BACKSLASH": 0xDC, "KEY_Z": 0x5A,
    "KEY_X": 0x58, "KEY_C": 0x43, "KEY_V": 0x56, "KEY_B": 0x42, "KEY_N": 0x4E,
    "KEY_M": 0x4D, "KEY_COMMA": 0xBC, "KEY_DOT": 0xBE, "KEY_SLASH": 0xBF,
    "KEY_RIGHTSHIFT": 0xA1, "KEY_LEFTALT": 0xA4, "KEY_SPACE": 0x20,
    "KEY_CAPSLOCK": 0x14, "KEY_F1": 0x70, "KEY_F2": 0x71, "KEY_F3": 0x72,
    "KEY_F4": 0x73, "KEY_F5": 0x74, "KEY_F6": 0x75, "KEY_F7": 0x76,
    "KEY_F8": 0x77, "KEY_F9": 0x78, "KEY_F10": 0x79, "KEY_F11": 0x7A,
    "KEY_F12": 0x7B, "KEY_RIGHTCTRL": 0xA3, "KEY_RIGHTALT": 0xA5,
    "KEY_LEFTMETA": 0x5B, "KEY_RIGHTMETA": 0x5C, "KEY_INSERT": 0x2D,
    "KEY_DELETE": 0x2E, "KEY_HOME": 0x24, "KEY_END": 0x23, "KEY_PAGEUP": 0x21,
    "KEY_PAGEDOWN": 0x22, "KEY_UP": 0x26, "KEY_DOWN": 0x28, "KEY_LEFT": 0x25,
    "KEY_RIGHT": 0x27, "KEY_SYSRQ": 0x2C,
    "KEY_KPASTERISK": 0x6A, "KEY_KPPLUS": 0x6B,
}
VK_TO_KEY = {v: k for k, v in VK.items()}
# numpad with Num Lock on (with it off Windows reports the arrow keys itself)
VK_TO_KEY.update({0x60 + n: f"KEY_{n}" for n in range(10)})
VK_TO_KEY.update({0x6D: "KEY_MINUS", 0x6E: "KEY_DOT", 0x6F: "KEY_SLASH"})


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class WindowsBackend(InputBackend):
    name = "windows"
    capabilities = (CAP_MOUSE, CAP_KEYS)

    def __init__(self) -> None:
        user32.GetSystemMetrics.restype = ctypes.c_int
        self._cb: CaptureCb | None = None
        self._swallow = False
        self._clip = make_clipboard()
        self._hooks: list = []
        self._procs: list = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last = (0, 0)
        self._w = user32.GetSystemMetrics(0)
        self._h = user32.GetSystemMetrics(1)

    # -- state ------------------------------------------------------------
    def screen_size(self):
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    def pointer(self):
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def warp(self, x, y):
        user32.SetCursorPos(int(x), int(y))
        self._last = (int(x), int(y))     # a warp is not a user movement

    # -- injection --------------------------------------------------------
    def _send(self, inp: INPUT) -> None:
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _mouse(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
        inp = INPUT(type=INPUT_MOUSE)
        inp.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, None)
        self._send(inp)

    def inject(self, ev: E.InputEvent) -> None:
        if ev.kind == E.MOVE:
            w, h = self.screen_size()
            ax = int(ev.nx * 65535)
            ay = int(ev.ny * 65535)
            self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay)
        elif ev.kind == E.BUTTON:
            flag = {(1, True): MOUSEEVENTF_LEFTDOWN, (1, False): MOUSEEVENTF_LEFTUP,
                    (3, True): MOUSEEVENTF_RIGHTDOWN, (3, False): MOUSEEVENTF_RIGHTUP,
                    (2, True): MOUSEEVENTF_MIDDLEDOWN, (2, False): MOUSEEVENTF_MIDDLEUP,
                    }.get((ev.btn, ev.down))
            if flag:
                self._mouse(flag)
        elif ev.kind == E.SCROLL:
            if ev.sy:
                self._mouse(MOUSEEVENTF_WHEEL, data=int(-ev.sy * 120))
            if ev.sx:
                self._mouse(MOUSEEVENTF_HWHEEL, data=int(ev.sx * 120))
        elif ev.kind == E.KEY:
            vk = VK.get(ev.key)
            if not vk:
                return
            scan = user32.MapVirtualKeyW(vk, 0)
            flags = KEYEVENTF_SCANCODE | (0 if ev.down else KEYEVENTF_KEYUP)
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.u.ki = KEYBDINPUT(0, scan, flags, 0, None)
            self._send(inp)

    # -- capture ----------------------------------------------------------
    def start_capture(self, cb: CaptureCb) -> None:
        self._cb = cb
        self._stop.clear()
        self._thread = threading.Thread(target=self._hook_loop, name="ef-win-hooks",
                                        daemon=True)
        self._thread.start()

    def grab_input(self, cb: CaptureCb | None = None) -> bool:
        if cb is not None:
            self._cb = cb
        self._swallow = True
        return True

    def release_input(self) -> None:
        self._swallow = False

    def grab_keys(self) -> bool:
        self._swallow = True
        return True

    def release_keys(self) -> None:
        self._swallow = False

    def _hook_loop(self) -> None:
        def mouse_proc(n_code, w_param, l_param):
            if n_code >= 0 and self._cb:
                info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if ACCEPT_INJECTED or not (info.flags & LLMHF_INJECTED):
                    msg = w_param & 0xFFFF
                    x, y = info.pt.x, info.pt.y
                    if self._swallow and msg == WM_MOUSEMOVE:
                        # Swallowed moves never reach the cursor, which stays
                        # parked: the movement is relative to where it is.
                        cx, cy = self.pointer()
                        dx, dy = x - cx, y - cy
                    else:
                        dx, dy = x - self._last[0], y - self._last[1]
                        self._last = (x, y)
                    w, h = self.screen_size()
                    if msg == WM_MOUSEMOVE:
                        self._cb(E.move(x / max(w - 1, 1), y / max(h - 1, 1)),
                                 x, y, dx, dy)
                    elif msg in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN,
                                 WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP):
                        btn = {WM_LBUTTONDOWN: 1, WM_LBUTTONUP: 1, WM_RBUTTONDOWN: 3,
                               WM_RBUTTONUP: 3, WM_MBUTTONDOWN: 2,
                               WM_MBUTTONUP: 2}[msg]
                        down = msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN,
                                       WM_MBUTTONDOWN)
                        self._cb(E.button(btn, down), x, y, dx, dy)
                    elif msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                        delta = ctypes.c_short(info.mouseData >> 16).value / 120.0
                        ev = (E.scroll(0, -delta) if msg == WM_MOUSEWHEEL
                              else E.scroll(delta, 0))
                        self._cb(ev, x, y, dx, dy)
                    return 1 if self._swallow else 0
            return user32.CallNextHookEx(0, n_code, w_param, l_param)

        here: set[int] = set()      # keys whose press this PC has seen

        def key_proc(n_code, w_param, l_param):
            if n_code >= 0 and self._cb:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if ACCEPT_INJECTED or not (info.flags & LLKHF_INJECTED):
                    msg = w_param & 0xFFFF
                    if msg in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                        name = VK_TO_KEY.get(info.vkCode)
                        if name:
                            x, y = self.pointer()
                            self._cb(E.key(name, msg in (WM_KEYDOWN, WM_SYSKEYDOWN)),
                                     x, y, 0, 0)
                    if msg in (WM_KEYUP, WM_SYSKEYUP):
                        # Pressed here, let go on the device (Ctrl+Alt+1): this
                        # PC must see the release or Ctrl/Alt stays stuck.
                        if info.vkCode in here:
                            here.discard(info.vkCode)
                            return 0
                    elif not self._swallow:
                        here.add(info.vkCode)
                    return 1 if self._swallow else 0
            return user32.CallNextHookEx(0, n_code, w_param, l_param)

        self._mouse_proc = HOOKPROC(mouse_proc)
        self._key_proc = HOOKPROC(key_proc)
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._key_proc, None, 0)
        self._hooks = [h for h in (hm, hk) if h]
        msg = wintypes.MSG()
        while not self._stop.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                time.sleep(0.003)
        for h in self._hooks:
            user32.UnhookWindowsHookEx(ctypes.c_void_p(h))
        self._hooks = []

    def stop_capture(self) -> None:
        self._stop.set()
        self.release_input()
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
