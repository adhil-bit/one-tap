"""Input backend interface.

One implementation per OS. A backend must be able to:

* report its screen size and current pointer position,
* inject normalised pointer moves, buttons, scroll and key events,
* capture local input and hand it to a callback,
* read and write the system clipboard.
"""
from __future__ import annotations

from typing import Callable

from ..events import InputEvent


class BackendError(RuntimeError):
    pass


# capture callback: (event, local_x, local_y, dx, dy)
CaptureCb = Callable[[InputEvent, int, int, int, int], None]

CAP_MOUSE = "mouse"
CAP_KEYS = "keys"


class InputBackend:
    name = "base"
    capabilities: tuple[str, ...] = ()

    def screen_size(self) -> tuple[int, int]:
        raise NotImplementedError

    def pointer(self) -> tuple[int, int]:
        raise NotImplementedError

    def inject(self, ev: InputEvent) -> None:
        raise NotImplementedError

    def start_capture(self, cb: CaptureCb) -> None:
        raise NotImplementedError

    def stop_capture(self) -> None:
        raise NotImplementedError

    def warp(self, x: int, y: int) -> None:
        raise NotImplementedError

    def grab_input(self, cb: CaptureCb | None = None) -> bool:
        """Grab keyboard (and pointer where possible) for remote control."""
        return self.grab_keys()

    def release_input(self) -> None:
        self.release_keys()

    def grab_keys(self) -> bool:
        """Take the system keyboard so keystrokes can be forwarded.

        Called only while the pointer lives on a peer. Returns False when the
        platform gives no reliable way to do it.
        """
        return False

    def release_keys(self) -> None:
        pass

    def clipboard_get(self) -> bytes:
        raise NotImplementedError

    def clipboard_set(self, data: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    # helper shared by backends: normalised -> pixel
    def _to_px(self, nx: float, ny: float) -> tuple[int, int]:
        w, h = self.screen_size()
        return (int(round(nx * max(w - 1, 1))), int(round(ny * max(h - 1, 1))))


class FakeBackend(InputBackend):
    """In-memory backend used by tests and dry runs."""

    name = "fake"
    capabilities = (CAP_MOUSE, CAP_KEYS)

    def __init__(self, w: int = 1920, h: int = 1080) -> None:
        self.w, self.h = w, h
        self.x, self.y = w // 2, h // 2
        self.injected: list[InputEvent] = []
        self.clip = b""
        self._cb: CaptureCb | None = None
        self._running = False
        self.grabbed = False

    def screen_size(self):
        return self.w, self.h

    def pointer(self):
        return self.x, self.y

    def inject(self, ev):
        self.injected.append(ev)
        if ev.kind == "m":
            self.x, self.y = self._to_px(ev.nx, ev.ny)

    def start_capture(self, cb):
        self._cb = cb
        self._running = True

    def stop_capture(self):
        self._running = False

    def feed(self, ev, x=None, y=None, dx=0, dy=0):
        """Test hook: pretend a local event happened."""
        if self._cb and self._running:
            self._cb(ev, self.x if x is None else x, self.y if y is None else y, dx, dy)

    def warp(self, x, y):
        self.x, self.y = x, y

    def grab_input(self, cb=None):
        if cb is not None:
            self._cb = cb
        self.grabbed = True
        return True

    def release_input(self):
        self.grabbed = False

    def grab_keys(self):
        self.grabbed = True
        return True

    def release_keys(self):
        self.grabbed = False

    def clipboard_get(self):
        return self.clip

    def clipboard_set(self, data):
        self.clip = data

    def injected_text(self) -> str:
        return "".join(e.key for e in self.injected if e.kind == "k")
