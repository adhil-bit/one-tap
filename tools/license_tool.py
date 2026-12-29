#!/usr/bin/env python3
"""Make and check edgeflow license keys (owner only).

    python tools/license_tool.py genkey            # once: make your signing key
    python tools/license_tool.py issue             # a premium key for one buyer
    python tools/license_tool.py issue --plan screen --label "order 1042"
    python tools/license_tool.py check EF1-...     # is this key valid?

`genkey` writes the PRIVATE key to ~/.edgeflow-license/private.pem (outside
the repo; back it up somewhere safe and never commit or share it) and writes
the matching PUBLIC key into edgeflow/pricing.py and Android's Pricing.kt.
Rebuild and release the apps after that: keys only work in builds that carry
the public key. Running genkey again makes a new pair and voids old keys.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from edgeflow import pricing  # noqa: E402

KEY_DIR = Path(os.path.expanduser("~/.edgeflow-license"))
PRIVATE = KEY_DIR / "private.pem"
PY_FILE = ROOT / "edgeflow" / "pricing.py"
KT_FILE = ROOT / "android/app/src/main/java/dev/edgeflow/Pricing.kt"


def write_public(pub_b64: str) -> None:
    py = PY_FILE.read_text()
    py = re.sub(r'^PUBLIC_KEY_B64 = ".*"$', f'PUBLIC_KEY_B64 = "{pub_b64}"', py, count=1, flags=re.M)
    PY_FILE.write_text(py)
    kt = KT_FILE.read_text()
    kt = re.sub(r'const val PUBLIC_KEY_B64 = ".*"', f'const val PUBLIC_KEY_B64 = "{pub_b64}"', kt, count=1)
    KT_FILE.write_text(kt)


def genkey(force: bool) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    if PRIVATE.exists() and not force:
        print(f"{PRIVATE} already exists. Use --force to replace it (old keys stop working).")
        return 1
    priv = ec.generate_private_key(ec.SECP256R1())
    KEY_DIR.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(PRIVATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    pub = priv.public_key().public_bytes(serialization.Encoding.DER,
                                         serialization.PublicFormat.SubjectPublicKeyInfo)
    write_public(base64.b64encode(pub).decode())
    print(f"Private key: {PRIVATE}  (back it up, never share or commit it)")
    print("Public key written to edgeflow/pricing.py and Pricing.kt. Rebuild the apps.")
    return 0


def issue(plan: str, label: str) -> int:
    if not PRIVATE.exists():
        print("No signing key yet: run `genkey` first.")
        return 1
    payload = {"v": 1, "p": plan, "id": secrets.token_hex(6),
               "d": dt.date.today().isoformat()}
    if label:
        payload["n"] = label[:60]
    print(pricing.sign(payload, PRIVATE.read_bytes()))
    return 0


def check(key: str) -> int:
    data = pricing.verify(key)
    print(f"valid: {data}" if data else "NOT valid for this build's public key")
    return 0 if data else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("genkey")
    g.add_argument("--force", action="store_true")
    i = sub.add_parser("issue")
    i.add_argument("--plan", default="premium", choices=[pl.key for pl in pricing.PLANS])
    i.add_argument("--label", default="", help="your own note, e.g. an order number (no personal data needed)")
    c = sub.add_parser("check")
    c.add_argument("key")
    a = p.parse_args(argv)
    if a.cmd == "genkey":
        return genkey(a.force)
    if a.cmd == "issue":
        return issue(a.plan, a.label)
    return check(a.key)


if __name__ == "__main__":
    sys.exit(main())
