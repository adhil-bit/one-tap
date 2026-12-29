"""Pricing stays hidden; premium features need a signed license key."""
import base64
import pathlib
import re

import pytest

from edgeflow import pricing

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def keypair(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    priv = ec.generate_private_key(ec.SECP256R1())
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = base64.b64encode(priv.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    monkeypatch.setattr(pricing, "PUBLIC_KEY_B64", pub)
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "license.txt"))
    monkeypatch.setattr(pricing, "TRIAL_PATH", str(tmp_path / "trial.json"))
    monkeypatch.setattr(pricing, "TRIAL_DAYS", 0)          # these tests are about keys
    pricing._cache.update(key=None, data=None)
    return pem


def test_hidden_by_default(monkeypatch):
    monkeypatch.delenv("EDGEFLOW_SHOW_PRICING", raising=False)
    assert pricing.PRICING_ENABLED is False
    assert pricing.visible_plans() == ()


def test_preview_switch(monkeypatch):
    monkeypatch.setenv("EDGEFLOW_SHOW_PRICING", "1")
    assert [p.key for p in pricing.visible_plans()] == ["screen", "mouse", "premium"]


def test_prices():
    by = {p.key: p for p in pricing.PLANS}
    assert (by["screen"].price_usd, by["mouse"].price_usd, by["premium"].price_usd) == (6, 7, 9)
    assert pricing.price_label(by["screen"]) == "$6 one-time"


def test_premium_locked_without_key(keypair):
    assert pricing.PAID_FEATURES_LOCKED is True
    for f in ("files", "reply", "qr_pair", "webcam"):
        assert not pricing.has(f)
    assert pricing.has("anything-free")


def test_shipped_build_accepts_no_key_until_genkey():
    # no public key in the repo yet: nobody can unlock until the owner runs genkey
    assert pricing.verify("EF1-abc.def") is None


def test_valid_key_unlocks(keypair):
    key = pricing.sign({"v": 1, "p": "premium", "id": "abc"}, keypair)
    assert pricing.verify(key)["p"] == "premium"
    assert pricing.set_license(key)
    assert all(pricing.has(f) for f in pricing.FEATURES)


def test_lower_plan_does_not_unlock_premium(keypair):
    assert pricing.set_license(pricing.sign({"v": 1, "p": "screen", "id": "x"}, keypair))
    assert not pricing.has("webcam")


def test_forged_and_tampered_keys_rejected(keypair):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    assert not pricing.set_license(pricing.sign({"v": 1, "p": "premium", "id": "x"}, other))
    good = pricing.sign({"v": 1, "p": "screen", "id": "x"}, keypair)
    body, sig = good[4:].split(".")
    fake_body = pricing._b64e(b'{"id":"x","p":"premium","v":1}')
    assert pricing.verify(f"EF1-{fake_body}.{sig}") is None
    assert not pricing.has("files")


def test_unlock_switch(monkeypatch, keypair):
    monkeypatch.setattr(pricing, "PAID_FEATURES_LOCKED", False)
    assert pricing.has("webcam")


def test_license_tool_issue(tmp_path, monkeypatch, keypair):
    import importlib.util
    spec = importlib.util.spec_from_file_location("license_tool", ROOT / "tools/license_tool.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    priv = tmp_path / "private.pem"
    priv.write_bytes(keypair)
    monkeypatch.setattr(tool, "PRIVATE", priv)
    import contextlib, io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert tool.issue("premium", "order 1") == 0
    assert pricing.verify(buf.getvalue().strip())["n"] == "order 1"


def test_android_matches_and_is_locked():
    kt = (ROOT / "android/app/src/main/java/dev/edgeflow/Pricing.kt").read_text()
    assert "const val ENABLED = false" in kt
    assert "const val PAID_FEATURES_LOCKED = true" in kt
    assert 'Signature.getInstance("SHA256withECDSA")' in kt
    prices = [int(n) for n in re.findall(r'Plan\("\w+", "[^"]+", (\d+), "one-time"', kt)]
    assert prices == [6, 7, 9]
    for f in pricing.FEATURES:
        assert f'"{f}" to "{pricing.FEATURES[f]}"' in kt
    main = (ROOT / "android/app/src/main/java/dev/edgeflow/MainActivity.kt").read_text()
    assert "Pricing.visiblePlans()" in main and "open source" not in main
    assert 'Pricing.has(this, "qr_pair")' in main and 'Pricing.has(this, "files")' in main
    link = (ROOT / "android/app/src/main/java/dev/edgeflow/LinkService.kt").read_text()
    assert 'Pricing.has(this, "files")' in link and '"license" ->' in link
    notify = (ROOT / "android/app/src/main/java/dev/edgeflow/NotifyListener.kt").read_text()
    assert 'Pricing.has(ctx, "reply")' in notify
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text()
    assert ".WebcamActivity" in manifest


def test_free_year_covers_normal_features_not_premium(tmp_path, monkeypatch):
    import json, time
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "none.txt"))
    monkeypatch.setattr(pricing, "TRIAL_PATH", str(tmp_path / "trial.json"))
    pricing._cache.update(key=None, data=None)
    assert pricing.TRIAL_DAYS == 365
    assert pricing.trial_days_left() == 365          # first run starts the free year
    assert pricing.has("mouse_share") and pricing.has("remote_screen")
    for f in ("files", "reply", "qr_pair", "webcam"):  # premium: one-time purchase only
        assert not pricing.has(f)
    started = json.loads((tmp_path / "trial.json").read_text())["start"]
    assert abs(started - time.time()) < 5
    (tmp_path / "trial.json").write_text(json.dumps({"start": time.time() - 300 * 86400}))
    assert pricing.trial_days_left() == 65 and pricing.has("mouse_share")
    (tmp_path / "trial.json").write_text(json.dumps({"start": time.time() - 366 * 86400}))
    assert pricing.trial_days_left() == 0
    assert not pricing.has("mouse_share") and not pricing.has("remote_screen")
    assert "free year" in pricing.locked_note("mouse_share")


def test_plans_unlock_normal_features_after_the_year(tmp_path, monkeypatch, keypair):
    for plan, ok in (("screen", {"remote_screen"}), ("mouse", {"mouse_share"}),
                     ("premium", {"remote_screen", "mouse_share", "files", "webcam"})):
        assert pricing.set_license(pricing.sign({"v": 1, "p": plan, "id": plan}, keypair))
        for f in ("remote_screen", "mouse_share", "files", "webcam"):
            assert pricing.has(f) == (f in ok), (plan, f)


def test_trial_file_in_the_future_restarts(tmp_path, monkeypatch):
    import json, time
    monkeypatch.setattr(pricing, "TRIAL_PATH", str(tmp_path / "trial.json"))
    (tmp_path / "trial.json").write_text(json.dumps({"start": time.time() + 400 * 86400}))
    assert pricing.trial_days_left() == 365


def test_android_trial_matches():
    kt = (ROOT / "android/app/src/main/java/dev/edgeflow/Pricing.kt").read_text()
    assert "const val TRIAL_DAYS = 365" in kt
    assert "if (feature in TRIAL_FEATURES && trialActive(ctx)) return true" in kt
    assert 'Pricing.has(this, "remote_screen")' in (ROOT / "android/app/src/main/java/dev/edgeflow/MainActivity.kt").read_text()
    main = (ROOT / "android/app/src/main/java/dev/edgeflow/MainActivity.kt").read_text()
    assert "Pricing.trialStart(this)" in main
