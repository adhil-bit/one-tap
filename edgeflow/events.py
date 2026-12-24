"""Device-agnostic input events.

Pointer motion is always normalised (0.0 .. 1.0) inside the target screen so a
phone, a 1080p PC and a 4K Mac agree on where the cursor is.

Keys are named with Linux evdev names ("KEY_A", "KEY_LEFTSHIFT", ...) because
that table is the richest; each backend maps them to its native codes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MOVE = "m"
BUTTON = "b"
KEY = "k"
SCROLL = "s"

# Pointer buttons: 1 left, 2 middle, 3 right, 4/5 wheel.
BTN_LEFT, BTN_MIDDLE, BTN_RIGHT = 1, 2, 3

# Minimum key table needed for normal typing + shortcuts. Extend per backend.
KEY_NAMES = [
    "KEY_A", "KEY_B", "KEY_C", "KEY_D", "KEY_E", "KEY_F", "KEY_G", "KEY_H",
    "KEY_I", "KEY_J", "KEY_K", "KEY_L", "KEY_M", "KEY_N", "KEY_O", "KEY_P",
    "KEY_Q", "KEY_R", "KEY_S", "KEY_T", "KEY_U", "KEY_V", "KEY_W", "KEY_X",
    "KEY_Y", "KEY_Z",
    "KEY_1", "KEY_2", "KEY_3", "KEY_4", "KEY_5", "KEY_6", "KEY_7", "KEY_8",
    "KEY_9", "KEY_0",
    "KEY_ENTER", "KEY_ESC", "KEY_BACKSPACE", "KEY_TAB", "KEY_SPACE",
    "KEY_MINUS", "KEY_EQUAL", "KEY_LEFTBRACE", "KEY_RIGHTBRACE",
    "KEY_BACKSLASH", "KEY_SEMICOLON", "KEY_APOSTROPHE", "KEY_GRAVE",
    "KEY_COMMA", "KEY_DOT", "KEY_SLASH", "KEY_CAPSLOCK",
    "KEY_LEFTSHIFT", "KEY_RIGHTSHIFT", "KEY_LEFTCTRL", "KEY_RIGHTCTRL",
    "KEY_LEFTALT", "KEY_RIGHTALT", "KEY_LEFTMETA", "KEY_RIGHTMETA",
    "KEY_UP", "KEY_DOWN", "KEY_LEFT", "KEY_RIGHT",
    "KEY_HOME", "KEY_END", "KEY_PAGEUP", "KEY_PAGEDOWN", "KEY_INSERT",
    "KEY_DELETE", "KEY_SYSRQ", "KEY_F1", "KEY_F2", "KEY_F3", "KEY_F4", "KEY_F5", "KEY_F6",
    "KEY_F7", "KEY_F8", "KEY_F9", "KEY_F10", "KEY_F11", "KEY_F12",
    "KEY_KPPLUS", "KEY_KPASTERISK",
]
KNOWN_KEYS = frozenset(KEY_NAMES)


@dataclass(frozen=True)
class InputEvent:
    kind: str
    # MOVE:   nx, ny
    # BUTTON: btn, down
    # KEY:    key, down
    # SCROLL: sx, sy
    nx: float = 0.0
    ny: float = 0.0
    btn: int = 0
    key: str = ""
    down: bool = False
    sx: float = 0.0
    sy: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        if self.kind == MOVE:
            return {"e": MOVE, "x": round(self.nx, 5), "y": round(self.ny, 5)}
        if self.kind == BUTTON:
            return {"e": BUTTON, "b": self.btn, "d": 1 if self.down else 0}
        if self.kind == KEY:
            return {"e": KEY, "k": self.key, "d": 1 if self.down else 0}
        if self.kind == SCROLL:
            return {"e": SCROLL, "x": self.sx, "y": self.sy}
        raise ValueError(f"unknown event kind {self.kind!r}")

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "InputEvent":
        k = d.get("e")
        if k == MOVE:
            return InputEvent(MOVE, nx=float(d["x"]), ny=float(d["y"]))
        if k == BUTTON:
            return InputEvent(BUTTON, btn=int(d["b"]), down=bool(d["d"]))
        if k == KEY:
            return InputEvent(KEY, key=str(d["k"]), down=bool(d["d"]))
        if k == SCROLL:
            return InputEvent(SCROLL, sx=float(d["x"]), sy=float(d["y"]))
        raise ValueError(f"unknown event kind {k!r}")


def move(nx: float, ny: float) -> InputEvent:
    return InputEvent(MOVE, nx=min(max(nx, 0.0), 1.0), ny=min(max(ny, 0.0), 1.0))


def button(btn: int, down: bool) -> InputEvent:
    return InputEvent(BUTTON, btn=btn, down=down)


def key(name: str, down: bool) -> InputEvent:
    return InputEvent(KEY, key=name, down=down)


def scroll(sx: float, sy: float) -> InputEvent:
    return InputEvent(SCROLL, sx=sx, sy=sy)
