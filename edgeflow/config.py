"""Per-user configuration: ~/.config/edgeflow/config.json"""
from __future__ import annotations

import json
import os
import socket

from . import protocol as P

CONFIG_DIR = os.path.expanduser("~/.config/edgeflow")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULTS = {
    "name": "",
    "code": "",
    "port": 47821,
    "tls": True,
    "edges": {},          # {"right": "peer-name", ...}
    "known_hosts": {},    # {"host-name": "cert-fingerprint"}
    "internet": False,    # access from anywhere (internet.py)
    "internet_id": "",    # 9 digits, made when internet access is first turned on
}


def default_name() -> str:
    return socket.gethostname().split(".")[0][:24] or "edgeflow"


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    except (OSError, json.JSONDecodeError):
        pass
    if not cfg.get("name"):
        cfg["name"] = default_name()
    if not cfg.get("code"):
        cfg["code"] = P.make_code()
    return cfg


def save(cfg: dict) -> None:
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, sort_keys=True)
    os.replace(tmp, CONFIG_PATH)


def remember_host(cfg: dict, name: str, fingerprint: str) -> None:
    if not fingerprint:
        return
    cfg.setdefault("known_hosts", {})[name] = fingerprint
    save(cfg)


def known_fingerprint(cfg: dict, name: str) -> str | None:
    return cfg.get("known_hosts", {}).get(name)
