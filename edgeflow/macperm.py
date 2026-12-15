"""macOS privacy permissions edgeflow needs, checked and requested from code.

* Accessibility     - post (inject) mouse/keyboard events
* Input Monitoring  - read the mouse/keyboard with an event tap
* Screen Recording  - only for remote screen (asked when a device opens it)

Without them macOS silently drops the events and nothing crosses. Safe to
import on any OS: everything returns None/False off macOS.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys

PANES = {
    "accessibility":
        "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "input": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
}


def _libs():
    ax = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/"
                     "ApplicationServices")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    return ax, cf, cg


def status() -> dict | None:
    """{"accessibility": bool, "input": bool}, or None when not on macOS."""
    if sys.platform != "darwin":
        return None
    try:
        ax, _cf, cg = _libs()
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        acc = bool(ax.AXIsProcessTrusted())
        try:                                   # macOS 10.15+
            cg.CGPreflightListenEventAccess.restype = ctypes.c_bool
            inp = bool(cg.CGPreflightListenEventAccess())
        except AttributeError:
            inp = True
        return {"accessibility": acc, "input": inp}
    except OSError:
        return None


class _CFDictCallBacks(ctypes.Structure):          # CFDictionary{Key,Value}CallBacks
    _fields_ = [("f%d" % i, ctypes.c_void_p) for i in range(6)]


def request() -> None:
    """Show macOS's own permission prompts (each appears once per app)."""
    if sys.platform != "darwin":
        return
    try:
        ax, cf, cg = _libs()
        key = ctypes.c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
        true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        kcb = _CFDictCallBacks.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        vcb = _CFDictCallBacks.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        keys = (ctypes.c_void_p * 1)(key.value)
        vals = (ctypes.c_void_p * 1)(true.value)
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
        opts = cf.CFDictionaryCreate(None, keys, vals, 1, ctypes.addressof(kcb),
                                     ctypes.addressof(vcb))
        ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        ax.AXIsProcessTrustedWithOptions(opts)
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease(opts)
        try:
            cg.CGRequestListenEventAccess()
        except AttributeError:
            pass
    except (OSError, ValueError):
        pass


def screen_capture_allowed(ask: bool = False) -> bool | None:
    """Screen Recording permission (macOS 10.15+), None off macOS.

    With ask=True macOS shows its prompt (once per app) when it's missing."""
    if sys.platform != "darwin":
        return None
    try:
        _ax, _cf, cg = _libs()
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        if cg.CGPreflightScreenCaptureAccess():
            return True
        if ask:
            cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
            return bool(cg.CGRequestScreenCaptureAccess())
        return False
    except (OSError, AttributeError):
        return True        # older macOS: no such permission


def open_settings(which: str = "accessibility") -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", PANES.get(which, PANES["accessibility"])])


def missing_text(st: dict) -> str:
    need = [n for k, n in (("accessibility", "Accessibility"), ("input", "Input Monitoring"))
            if not st.get(k)]
    return " and ".join(need)
