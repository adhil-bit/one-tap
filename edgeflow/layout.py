"""Screen layout and edge-crossing geometry.

The whole "one mouse" feel lives here: a device is bolted to one edge of the
host screen; when the pointer is pushed through that edge it "crosses over" and
the peer reports back where the pointer should appear on its own display.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

SIDES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


@dataclass
class Device:
    id: str
    name: str
    w: int
    h: int
    platform: str = "unknown"

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "w": self.w, "h": self.h,
                "platform": self.platform}


@dataclass
class Crossing:
    """Pointer left the host through `side`, heading onto `device`."""
    side: str
    device: Device
    norm: float          # 0..1 position ALONG the shared edge
    entry_pos: tuple[int, int]  # where the cursor appears on the device


class Layout:
    """A host screen size plus the devices attached to each of its edges."""

    def __init__(self, host_w: int, host_h: int, cooldown: float = 0.35) -> None:
        if host_w <= 0 or host_h <= 0:
            raise ValueError("host screen must have positive size")
        self.host_w = int(host_w)
        self.host_h = int(host_h)
        self.cooldown = cooldown
        self._placements: dict[str, Device] = {}
        self._last_cross = 0.0

    # -- configuration ----------------------------------------------------
    def place(self, side: str, device: Device) -> None:
        side = side.lower()
        if side not in SIDES:
            raise ValueError(f"side must be one of {SIDES}")
        self._placements[side] = device

    def unplace(self, side: str) -> None:
        self._placements.pop(side.lower(), None)

    def devices(self) -> dict[str, Device]:
        return dict(self._placements)

    def device_by_id(self, dev_id: str) -> tuple[str, Device] | None:
        for side, dev in self._placements.items():
            if dev.id == dev_id:
                return side, dev
        return None

    def to_dict(self) -> dict:
        return {"w": self.host_w, "h": self.host_h,
                "edges": {s: d.to_dict() for s, d in self._placements.items()}}

    @classmethod
    def from_dict(cls, d: dict) -> "Layout":
        lay = cls(d["w"], d["h"])
        for side, dev in (d.get("edges") or {}).items():
            lay.place(side, Device(dev["id"], dev.get("name", dev["id"]),
                                   dev["w"], dev["h"], dev.get("platform", "unknown")))
        return lay

    # -- geometry ---------------------------------------------------------
    def exit_edge(self, x: int, y: int, dx: int, dy: int) -> Crossing | None:
        """Given the local pointer position and its delta, did it push through
        a shared edge? Returns the crossing, or None to stay local."""
        if time.monotonic() - self._last_cross < self.cooldown:
            return None
        w, h = self.host_w, self.host_h
        side = None
        if dx > 0 and x >= w - 1 and "right" in self._placements:
            side = "right"
        elif dx < 0 and x <= 0 and "left" in self._placements:
            side = "left"
        elif dy > 0 and y >= h - 1 and "bottom" in self._placements:
            side = "bottom"
        elif dy < 0 and y <= 0 and "top" in self._placements:
            side = "top"
        if side is None:
            return None

        dev = self._placements[side]
        if side in ("left", "right"):
            norm = _clamp01(y / max(h - 1, 1))
        else:
            norm = _clamp01(x / max(w - 1, 1))
        self.mark_crossed()
        return Crossing(side, dev, norm, self.entry_pos(side, dev, norm))

    def entry_pos(self, host_side: str, dev: Device, norm: float) -> tuple[int, int]:
        """Cursor position on the *device* when entering from `host_side`."""
        dw, dh = max(dev.w, 1), max(dev.h, 1)
        if host_side == "right":          # device sits right of host -> enter at its left
            return 0, int(round(norm * (dh - 1)))
        if host_side == "left":           # device sits left of host -> enter at its right
            return dw - 1, int(round(norm * (dh - 1)))
        if host_side == "bottom":         # device below host -> enter at its top
            return int(round(norm * (dw - 1))), 0
        return int(round(norm * (dw - 1))), dh - 1

    def mark_crossed(self) -> None:
        self._last_cross = time.monotonic()

    def remains_remote(self, nx: float, ny: float, dx: float, dy: float) -> bool:
        """While the pointer lives on a peer, should it stay there?

        The pointer returns home when it is pushed out of the peer's screen on
        the side that faces us (hysteresis: it must reach the very edge).
        """
        side = _find_side(self.devices(), nx, ny, dx, dy)
        if side is None:
            return True
        self.mark_crossed()
        return False


def _clamp01(v: float) -> float:
    return 0.0 if v < 0 else (1.0 if v > 1 else v)


def _find_side(placements: dict[str, Device], nx: float, ny: float,
               dx: float, dy: float) -> str | None:
    """Which host edge does this normalised peer position correspond to?"""
    eps = 1e-3
    if nx >= 1 - eps and dx > 0:
        return "right"
    if nx <= eps and dx < 0:
        return "left"
    if ny >= 1 - eps and dy > 0:
        return "bottom"
    if ny <= eps and dy < 0:
        return "top"
    return None
