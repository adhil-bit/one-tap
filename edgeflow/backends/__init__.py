"""Backend selection: one per operating system."""
from __future__ import annotations

import os
import sys

from .base import CAP_KEYS, CAP_MOUSE, BackendError, FakeBackend, InputBackend


def available() -> list[str]:
    names = ["fake"]
    if sys.platform.startswith("linux"):
        names.append("x11")
    elif sys.platform == "win32":
        names.append("windows")
    elif sys.platform == "darwin":
        names.append("macos")
    return names


def get_backend(name: str | None = None, **kwargs) -> InputBackend:
    """Return the native backend for this OS, or the one asked for."""
    name = (name or "auto").lower()
    if name in ("auto", ""):
        if sys.platform.startswith("linux"):
            name = "x11"
        elif sys.platform == "win32":
            name = "windows"
        elif sys.platform == "darwin":
            name = "macos"
        else:
            raise BackendError(f"unsupported platform {sys.platform}")
    if name == "fake":
        return FakeBackend(**kwargs)
    if name == "x11":
        from .x11 import X11Backend
        if not (os.environ.get("DISPLAY") or kwargs.get("display")):
            raise BackendError("no X display: set DISPLAY (X11 or XWayland required)")
        return X11Backend(**kwargs)
    if name == "windows":
        from .windows import WindowsBackend
        return WindowsBackend(**kwargs)
    if name == "macos":
        from .macos import MacBackend
        return MacBackend(**kwargs)
    raise BackendError(f"unknown backend {name!r}")


__all__ = ["get_backend", "available", "InputBackend", "FakeBackend",
           "BackendError", "CAP_MOUSE", "CAP_KEYS"]
