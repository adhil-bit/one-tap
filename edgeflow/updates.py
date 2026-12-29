"""Update check: is a newer edgeflow out, and what does it fix?

The apps read one small public file, version.json, published with the web
viewer (edgeflow/web/version.json). It is a plain GET with no ID, account or
device data, so "no data shared" still holds. To announce an update, bump the
version and notes in that file (and the apps' version), then publish.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.request

from . import __version__

UPDATE_URL = "https://adhil-bit.github.io/one-tap/version.json"


def parse(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", v or "")[:4]) or (0,)


def newer(remote: str, local: str = __version__) -> bool:
    return parse(remote) > parse(local)


def platform_key() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def check(url: str = UPDATE_URL, current: str = __version__, skip: str = "",
          timeout: float = 6.0) -> dict | None:
    """The update info if a newer version is out (and not skipped), else None."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "edgeflow"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            info = json.loads(resp.read(64 * 1024).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict):
        return None
    version = str(info.get("version", ""))
    if not newer(version, current) or (skip and version == skip):
        return None
    notes = [str(n)[:200] for n in info.get("notes", []) if isinstance(n, str)][:8]
    downloads = info.get("downloads") if isinstance(info.get("downloads"), dict) else {}
    link = str(downloads.get(platform_key()) or info.get("page") or "")
    if not link.startswith("https://"):
        link = ""
    return {"version": version, "title": str(info.get("title", ""))[:80], "notes": notes,
            "date": str(info.get("date", ""))[:20], "link": link}
