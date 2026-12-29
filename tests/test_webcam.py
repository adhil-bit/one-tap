"""Phone as webcam: frames reach the sink only with a premium license."""
import base64
import types

import pytest

from edgeflow import pricing, protocol as P
from edgeflow.webcam import WebcamSink, find_loopback


def test_sink_keeps_latest_frame():
    sink = WebcamSink()
    got = []
    sink.on_frame = lambda: got.append(1)
    sink.feed(b"\xff\xd8jpeg", 1280, 720, "Pixel")
    st = sink.status()
    assert st["live"] and st["source"] == "Pixel" and st["size"] == [1280, 720]
    assert sink.latest == b"\xff\xd8jpeg" and got == [1]
    sink.source_stopped()
    assert not sink.status()["live"]


def test_virtual_camera_explains_setup(monkeypatch):
    import edgeflow.webcam as W
    monkeypatch.setattr(W.sys, "platform", "linux")
    monkeypatch.setattr(W, "find_loopback", lambda: None)
    ok, msg = WebcamSink().start_virtual()
    assert not ok and "v4l2loopback" in msg


def test_find_loopback_no_devices(monkeypatch):
    import edgeflow.webcam as W
    monkeypatch.setattr(W.glob, "glob", lambda pat: [])
    assert find_loopback() is None


def _agent():
    from edgeflow.agent import Agent
    a = Agent.__new__(Agent)
    a.webcam = WebcamSink()
    a.on_status = None
    a.peers = types.SimpleNamespace(by_id={})
    a.notifications = []
    a.on_notify = None
    a.last_code = ""
    return a


def _conn(name="Pixel"):
    sent = []
    return types.SimpleNamespace(peer=types.SimpleNamespace(role="peer", name=name, id="p1"),
                                 send=lambda t, h=None, p=b"": sent.append((t, h))), sent


def test_frames_ignored_without_license(monkeypatch, tmp_path):
    monkeypatch.setattr(pricing, "TRIAL_DAYS", 0)
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "none.txt"))
    pricing._cache.update(key=None, data=None)
    a = _agent()
    conn, _ = _conn()
    a._host_msg(conn, P.Msg(P.CAM, {"w": 640, "h": 480}, b"jpeg"))
    assert a.webcam.latest is None


def test_frames_used_when_unlocked(monkeypatch):
    monkeypatch.setattr(pricing, "PAID_FEATURES_LOCKED", False)
    a = _agent()
    conn, _ = _conn()
    a._host_msg(conn, P.Msg(P.CAM, {"w": 640, "h": 480}, b"jpeg"))
    assert a.webcam.latest == b"jpeg" and a.webcam.source == "Pixel"


def test_reply_and_files_gated(monkeypatch, tmp_path):
    monkeypatch.setattr(pricing, "TRIAL_DAYS", 0)
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "none.txt"))
    pricing._cache.update(key=None, data=None)
    a = _agent()
    assert a.reply_notification("p1", "k", "hi") is False
    conn, _ = _conn()
    with pytest.raises(PermissionError):
        a.send_file(conn, __file__)
    from edgeflow.agent import CTRL
    a._host_msg(conn, P.Msg(CTRL, {"action": "notify", "title": "Ana", "text": "hi",
                                   "key": "k", "reply": True}))
    assert a.notifications[-1]["reply"] is False


def test_license_shared_from_phone(monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    priv = ec.generate_private_key(ec.SECP256R1())
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    monkeypatch.setattr(pricing, "PUBLIC_KEY_B64", base64.b64encode(priv.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode())
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "license.txt"))
    monkeypatch.setattr(pricing, "TRIAL_DAYS", 0)
    pricing._cache.update(key=None, data=None)
    key = pricing.sign({"v": 1, "p": "premium", "id": "q"}, pem)
    a = _agent()
    conn, sent = _conn()
    from edgeflow.agent import CTRL
    a._host_msg(conn, P.Msg(CTRL, {"action": "license", "key": "EF1-bad.key"}))
    assert not pricing.has("webcam")
    a._host_msg(conn, P.Msg(CTRL, {"action": "license", "key": key}))
    assert pricing.has("webcam")
    a.share_license(conn)
    assert sent[-1] == (CTRL, {"action": "license", "key": key})


def test_mouse_and_screen_locked_after_free_year(monkeypatch, tmp_path):
    import json, time
    from edgeflow.internet import InternetUnavailable
    monkeypatch.setattr(pricing, "LICENSE_PATH", str(tmp_path / "none.txt"))
    monkeypatch.setattr(pricing, "TRIAL_PATH", str(tmp_path / "trial.json"))
    (tmp_path / "trial.json").write_text(json.dumps({"start": time.time() - 400 * 86400}))
    pricing._cache.update(key=None, data=None)
    a = _agent()
    a.remote = None
    a.peers = types.SimpleNamespace(by_id={}, get=lambda i: types.SimpleNamespace(closed=False))
    crossing = types.SimpleNamespace(device=types.SimpleNamespace(id="p1"), entry_pos=(0, 0))
    a._cross_to(crossing, 0, 0)
    assert a.remote is None                       # the pointer stays home
    with pytest.raises(InternetUnavailable):
        a.start_internet({})
    conn, sent = _conn()
    closed = []
    conn.close = lambda why="": closed.append(why)
    a._screen_joined(conn)
    assert closed and sent[-1][1]["action"] == "screen_error"
