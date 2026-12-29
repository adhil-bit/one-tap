"""Paid plans and license keys.

Two switches live here:

* PRICING_ENABLED (False): shows the plan list and prices in Settings. Hidden
  for now (preview on one machine with EDGEFLOW_SHOW_PRICING=1).
* PAID_FEATURES_LOCKED (True): the premium features below need a license key.
  Set it to False to give every user everything for free.
* TRIAL_DAYS (365): the normal features (mouse & keyboard sharing, remote
  screen) are free for this many days from the first time the app runs on a
  device; after that they need a key for their plan. The premium features are a
  one-time purchase from day one: no trial.

License keys need no server and no login. The owner signs each key with a
private key that never leaves their machine (tools/license_tool.py); the app
checks the signature against PUBLIC_KEY_B64 below. A key looks like
``EF1-<payload>.<signature>`` and can be pasted on the PC or the phone; once
two devices are paired, a valid key on one is shared with the other.

There is no payment code: the owner sells keys however they like (UPI,
Razorpay link, Gumroad...) and sends the buyer the key.
"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

# Shows the plan list in the app. Keep False until pricing is announced.
PRICING_ENABLED = False

# The premium features below need a valid license key while this is True.
PAID_FEATURES_LOCKED = True

# Free year: the normal features work this many days from the first time the
# app runs on a device. 0 turns the free period off.
TRIAL_DAYS = 365

# The owner's public key (SubjectPublicKeyInfo DER, base64), written here by
# `python tools/license_tool.py genkey`. Empty: no key is valid yet.
PUBLIC_KEY_B64 = ""

KEY_PREFIX = "EF1-"
LICENSE_PATH = os.path.expanduser("~/.config/edgeflow/license.txt")
TRIAL_PATH = os.path.expanduser("~/.config/edgeflow/trial.json")


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    price_usd: int
    billing: str          # "one-time"
    covers: tuple[str, ...]


PLANS: tuple[Plan, ...] = (
    Plan("screen", "Remote screen", 6, "one-time", ("remote_screen",)),
    Plan("mouse", "Mouse & keyboard sharing", 7, "one-time", ("mouse_share",)),
    Plan("premium", "All premium features", 9, "one-time",
         ("remote_screen", "mouse_share", "premium")),
)

# Paid features, each with the plan scope that unlocks it.
FEATURES: dict[str, str] = {
    # normal features: free for the first TRIAL_DAYS, then their plan
    "mouse_share": "mouse_share",      # mouse & keyboard (and clipboard) to another device
    "remote_screen": "remote_screen",  # let others see / control this screen
    # premium features: one-time purchase only
    "files": "premium",      # file transfer, both ways
    "reply": "premium",      # reply to phone notifications from the PC
    "qr_pair": "premium",    # pair by scanning a QR code
    "webcam": "premium",     # phone camera as the PC's webcam
}
TRIAL_FEATURES = ("mouse_share", "remote_screen")
# The premium features, by name, for Settings.
FEATURE_NAMES = {
    "files": "File transfer",
    "reply": "Reply from PC",
    "qr_pair": "QR pairing",
    "webcam": "Phone as webcam",
}
BASIC_NAMES = {"mouse_share": "Mouse & keyboard", "remote_screen": "Remote screen"}


def enabled() -> bool:
    return PRICING_ENABLED or os.environ.get("EDGEFLOW_SHOW_PRICING") == "1"


def visible_plans() -> tuple[Plan, ...]:
    """The plans the app may show: none while pricing is hidden."""
    return PLANS if enabled() else ()


def price_label(plan: Plan) -> str:
    return f"${plan.price_usd} {plan.billing}"


# ------------------------------------------------------------------ license keys
def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def verify(key: str, public_key_b64: str | None = None) -> dict | None:
    """The key's payload if its signature is good, else None."""
    pub_b64 = PUBLIC_KEY_B64 if public_key_b64 is None else public_key_b64
    key = (key or "").strip()
    if not pub_b64 or not key.startswith(KEY_PREFIX) or "." not in key:
        return None
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        body, sig = key[len(KEY_PREFIX):].split(".", 1)
        payload = _b64d(body)
        pub = serialization.load_der_public_key(base64.b64decode(pub_b64))
        pub.verify(_b64d(sig), payload, ec.ECDSA(hashes.SHA256()))
        data = json.loads(payload)
    except (InvalidSignature, ValueError, TypeError, ImportError):
        return None
    if not isinstance(data, dict) or data.get("v") != 1 or data.get("p") not in {p.key for p in PLANS}:
        return None
    return data


def sign(payload: dict, private_pem: bytes) -> str:
    """Owner side (tools/license_tool.py): make a key from a payload."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    priv = serialization.load_pem_private_key(private_pem, password=None)
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    sig = priv.sign(raw, ec.ECDSA(hashes.SHA256()))
    return KEY_PREFIX + _b64e(raw) + "." + _b64e(sig)


_cache: dict = {"key": None, "data": None}


def current_key() -> str:
    try:
        with open(LICENSE_PATH, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def license_info() -> dict | None:
    key = current_key()
    if _cache["key"] != key:
        _cache.update(key=key, data=verify(key) if key else None)
    return _cache["data"]


def set_license(key: str) -> bool:
    """Save a key if it is valid. Returns whether it was accepted."""
    key = (key or "").strip()
    if verify(key) is None:
        return False
    os.makedirs(os.path.dirname(LICENSE_PATH), mode=0o700, exist_ok=True)
    fd = os.open(LICENSE_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key + "\n")
    _cache.update(key=None, data=None)
    return True


def clear_license() -> None:
    try:
        os.remove(LICENSE_PATH)
    except OSError:
        pass
    _cache.update(key=None, data=None)


# ------------------------------------------------------------------ free trial
def trial_start() -> float:
    """When the trial began (Unix time): the first time the app asked, saved then."""
    import time
    try:
        with open(TRIAL_PATH, "r", encoding="utf-8") as fh:
            start = float(json.load(fh)["start"])
        if 0 < start <= time.time() + 86400:
            return start
    except (OSError, ValueError, KeyError, TypeError):
        pass
    start = time.time()
    try:
        os.makedirs(os.path.dirname(TRIAL_PATH), mode=0o700, exist_ok=True)
        with open(TRIAL_PATH, "w", encoding="utf-8") as fh:
            json.dump({"start": start}, fh)
    except OSError:
        pass
    return start


def trial_days_left() -> int:
    """Whole days of free trial left on this device (0 when over or off)."""
    import math
    import time
    if TRIAL_DAYS <= 0:
        return 0
    left = trial_start() + TRIAL_DAYS * 86400 - time.time()
    return max(0, math.ceil(left / 86400))


def trial_active() -> bool:
    return trial_days_left() > 0


def has(feature: str) -> bool:
    """Whether this device may use a paid feature right now."""
    if not PAID_FEATURES_LOCKED or feature not in FEATURES:
        return True
    if feature in TRIAL_FEATURES and trial_active():
        return True
    data = license_info()
    if not data:
        return False
    plan = next((p for p in PLANS if p.key == data.get("p")), None)
    return plan is not None and FEATURES[feature] in plan.covers


def locked_note(feature: str) -> str:
    if feature in TRIAL_FEATURES:
        return (f"The free year of {BASIC_NAMES[feature]} has ended on this device: "
                "it needs a license key now (Settings > Premium).")
    return f"{FEATURE_NAMES.get(feature, feature)} needs a premium license key (Settings)."
