"""Remote screen: a tablet sees this PC's screen and controls it.

The viewer here talks exactly like the Android app: plain TCP, a PING first,
then the pairing handshake with role "screen".
"""
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import events as E  # noqa: E402
from edgeflow import protocol as P  # noqa: E402
from edgeflow import screen as S  # noqa: E402
from edgeflow.agent import Agent  # noqa: E402
from edgeflow.backends.base import FakeBackend  # noqa: E402
from edgeflow.layout import Layout  # noqa: E402
from edgeflow.transport import PeerInfo, _client_handshake  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

CODE = "482-913"


def wait_for(pred, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class FakeGrabber:
    """A 'screen' whose colour changes when told to."""

    def __init__(self, w=1920, h=1080):
        self.w, self.h = w, h
        self.colour = (10, 120, 200)
        self.grabs = 0

    def grab(self):
        self.grabs += 1
        return Image.new("RGB", (self.w, self.h), self.colour)


class Viewer:
    """Python twin of the Android RemoteScreenActivity network code."""

    def __init__(self, port, code=CODE, name="NDL-W09", w=2136, h=3200, role="screen"):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.sendall(P.pack(P.PING))
        self.reader = P.FrameReader()
        me = PeerInfo("tab-1", name, "android", w, h, role=role)
        self.host = _client_handshake(self.sock, self.reader, P.pairing_key(code), me)
        self.msgs = []
        self.closed = threading.Event()
        self.auto_ack = True
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.sock.settimeout(0.5)
        chunk = b""          # first pass: frames that came with WELCOME
        while not self.closed.is_set():
            for m in self.reader.feed(chunk):
                with self.lock:
                    self.msgs.append(m)
                if m.type == S.FRAME and self.auto_ack:
                    self.send(S.ACK, {"seq": m["seq"]})
                if m.type == P.PING:
                    self.send(P.PONG)
            try:
                chunk = self.sock.recv(1 << 20)
            except socket.timeout:
                chunk = b""
                continue
            except OSError:
                break
            if not chunk:
                break
        self.closed.set()

    def send(self, t, h=None, payload=b""):
        with self.lock:
            try:
                self.sock.sendall(P.pack(t, h or {}, payload))
            except OSError:
                pass

    def of(self, t):
        with self.lock:
            return [m for m in self.msgs if m.type == t]

    def ctl(self, action):
        return [m for m in self.of("ctl") if m.get("action") == action]

    def close(self):
        self.closed.set()
        try:
            self.sock.close()
        except OSError:
            pass


class TestHelpers(unittest.TestCase):
    def test_fit_never_upscales(self):
        self.assertEqual(S.fit(1920, 1080, 3200, 3200), (1920, 1080))
        self.assertEqual(S.fit(3840, 2160, 1920, 1920), (1920, 1080))
        self.assertEqual(S.fit(2560, 1600, 1280, 1280), (1280, 800))

    def test_viewer_limit_uses_long_side_and_cap(self):
        self.assertEqual(S.viewer_limit(1080, 2400), (1920, 1920))
        self.assertEqual(S.viewer_limit(720, 1280), (1280, 1280))
        self.assertEqual(S.viewer_limit(0, 0), (1920, 1920))

    def test_key_for(self):
        self.assertEqual(S.key_for("a"), ("KEY_A", False))
        self.assertEqual(S.key_for("Q"), ("KEY_Q", True))
        self.assertEqual(S.key_for("7"), ("KEY_7", False))
        self.assertEqual(S.key_for("@"), ("KEY_2", True))
        self.assertEqual(S.key_for("\n"), ("KEY_ENTER", False))
        self.assertIsNone(S.key_for("é"))
        for ch in "abcXYZ019 !@#$%^&*()-_=+[]{}\\|;:'\",.<>/?`~\t\n":
            name, _ = S.key_for(ch)
            self.assertIn(name, E.KNOWN_KEYS, ch)

    def test_type_text_shift_and_paste(self):
        be = FakeBackend()
        S.type_text(be, "Hi!")
        downs = [(e.key) for e in be.injected if e.kind == "k" and e.down]
        self.assertEqual(downs, ["KEY_LEFTSHIFT", "KEY_H", "KEY_I", "KEY_LEFTSHIFT", "KEY_1"])
        # every key that went down came back up
        ups = [e.key for e in be.injected if e.kind == "k" and not e.down]
        self.assertEqual(sorted(downs), sorted(ups))
        be2 = FakeBackend()
        S.type_text(be2, "ok 😀")
        self.assertEqual(be2.clip, "😀".encode())
        self.assertIn("KEY_V", be2.injected_text())


@unittest.skipIf(Image is None, "Pillow not installed")
class TestRemoteScreen(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeflow-screen-")
        self.be = FakeBackend(1920, 1080)
        self.host = Agent(PeerInfo("h1", "laptop", "linux", 1920, 1080), self.be, CODE,
                          port=0, cert_dir=self.tmp)
        self.host._start_clip_watch = lambda broadcast: None
        self.host._start_beacon = lambda port: None
        self.grab = FakeGrabber()
        self.host.screen_grabber = self.grab
        self.port = self.host.start_host(Layout(1920, 1080, cooldown=0.0))
        self.viewers = []

    def tearDown(self):
        for v in self.viewers:
            v.close()
        self.host.stop()

    def viewer(self, **kw):
        v = Viewer(self.port, **kw)
        self.viewers.append(v)
        return v

    def test_host_announces_screen_support(self):
        v = self.viewer()
        self.assertIn("screen", v.host.caps)

    def test_frames_arrive_as_jpeg_and_viewer_is_not_an_edge_device(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)), "no frame")
        info = v.ctl("screen")[0]
        self.assertEqual(info["mode"], "control")
        f = v.of(S.FRAME)[0]
        self.assertEqual((f["sw"], f["sh"]), (1920, 1080))
        img = Image.open(io.BytesIO(f.payload))
        self.assertEqual(img.format, "JPEG")
        self.assertEqual(img.size, (f["w"], f["h"]))
        r, g, b = img.getpixel((10, 10))
        self.assertLess(abs(b - 200), 12)
        self.assertIn("cx", f.header)
        # not placed on an edge, not in the device list
        self.assertEqual(self.host.layout.devices(), {})
        self.assertEqual(self.host.peers.by_id, {})
        self.assertEqual(self.host.status()["screens"][0]["viewer"], "NDL-W09")

    def test_unchanged_screen_is_not_resent_but_changes_are(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        time.sleep(0.5)
        n = len(v.of(S.FRAME))
        self.assertLessEqual(n, 2, "a still screen kept streaming")
        self.grab.colour = (200, 30, 30)
        self.assertTrue(wait_for(lambda: len(v.of(S.FRAME)) > n))
        img = Image.open(io.BytesIO(v.of(S.FRAME)[-1].payload))
        self.assertGreater(img.getpixel((5, 5))[0], 180)

    def test_flow_control_without_acks(self):
        v = self.viewer()
        v.auto_ack = False
        # a screen that changes every grab
        orig = self.grab.grab

        def busy():
            self.grab.colour = ((self.grab.grabs * 37) % 256, 0, 0)
            return orig()
        self.grab.grab = busy
        time.sleep(1.2)
        self.assertLessEqual(len(v.of(S.FRAME)), S.IN_FLIGHT,
                             "host ran ahead of a viewer that never drew")
        last = v.of(S.FRAME)[-1]["seq"]
        v.send(S.ACK, {"seq": last})
        self.assertTrue(wait_for(lambda: len(v.of(S.FRAME)) > S.IN_FLIGHT))

    def test_touch_controls_this_pc(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        for ev in (E.move(0.25, 0.5), E.button(1, True), E.button(1, False),
                   E.scroll(0, -2), E.key("KEY_ESC", True), E.key("KEY_ESC", False)):
            v.send(S.SIN, {"ev": ev.to_dict()})
        v.send(S.SIN, {"text": "hi"})
        self.assertTrue(wait_for(lambda: "KEY_I" in self.be.injected_text()))
        self.assertEqual(self.be.pointer(), (480, 540))
        kinds = [e.kind for e in self.be.injected]
        for k in ("m", "b", "s", "k"):
            self.assertIn(k, kinds)
        # unknown keys and junk are ignored, not crashes
        v.send(S.SIN, {"ev": {"e": "k", "k": "KEY_EVIL", "d": 1}})
        v.send(S.SIN, {"ev": "nonsense"})
        time.sleep(0.2)
        self.assertNotIn("KEY_EVIL", self.be.injected_text())
        self.assertFalse(v.closed.is_set())

    def test_cursor_follows_between_frames(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        self.be.x, self.be.y = 960, 270
        self.assertTrue(wait_for(lambda: any(
            (m["x"], m["y"]) == (0.5, 0.25) for m in v.of(S.CURSOR))))

    def test_viewer_leaving_mid_drag_releases_the_button(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        v.send(S.SIN, {"ev": E.button(1, True).to_dict()})
        self.assertTrue(wait_for(lambda: any(e.kind == "b" for e in self.be.injected)))
        v.close()
        self.assertTrue(wait_for(lambda: any(
            e.kind == "b" and not e.down for e in self.be.injected)))
        self.assertTrue(wait_for(lambda: not self.host.screens))

    def test_view_only_ignores_touches(self):
        self.host.set_screen_mode("view")
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        self.assertEqual(v.ctl("screen")[0]["mode"], "view")
        v.send(S.SIN, {"ev": E.move(0.1, 0.1).to_dict()})
        time.sleep(0.3)
        self.assertEqual(self.be.injected, [])

    def test_off_turns_viewer_away_with_reason(self):
        self.host.set_screen_mode("off")
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.closed.is_set()))
        self.assertIn("turned off", v.ctl("screen_error")[0]["why"])
        self.assertEqual(v.of(S.FRAME), [])

    def test_stop_on_pc_ends_session(self):
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        self.host.stop_screens()
        self.assertTrue(wait_for(lambda: v.closed.is_set()))
        self.assertTrue(v.ctl("screen_error"))
        self.assertTrue(wait_for(lambda: not self.host.screens))

    def test_viewer_taps_at_an_edge_dont_throw_pointer_onto_a_device(self):
        # the same tablet is also on the right edge as a normal device
        dev = Viewer(self.port, role="")
        self.viewers.append(dev)
        self.assertTrue(wait_for(lambda: self.host.layout.devices()))
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.of(S.FRAME)))
        self.assertEqual(len(self.host.layout.devices()), 1, "viewer took an edge")
        v.send(S.SIN, {"ev": E.move(1.0, 0.5).to_dict()})
        self.assertTrue(wait_for(lambda: self.be.x == 1919))
        # the backend reports the injected motion as local movement at the edge
        self.be.feed(E.move(1.0, 0.5), x=1919, y=540, dx=30, dy=0)
        self.assertIsNone(self.host.remote, "pointer jumped onto the tablet")
        # without a viewer touching, the edge works as before
        time.sleep(1.1)
        self.be.feed(E.move(1.0, 0.5), x=1919, y=540, dx=30, dy=0)
        self.assertIsNotNone(self.host.remote)

    def test_capture_error_is_reported_to_the_viewer(self):
        class Broken:
            def grab(self):
                raise S.ScreenUnavailable("Remote screen needs the Xorg desktop")
        self.host.screen_grabber = Broken()
        v = self.viewer()
        self.assertTrue(wait_for(lambda: v.closed.is_set()))
        self.assertIn("Xorg", v.ctl("screen_error")[0]["why"])

    def test_wrong_code_is_rejected(self):
        with self.assertRaises(ConnectionError):
            Viewer(self.port, code="000-000")
        self.assertEqual(self.host.screens, {})


@unittest.skipIf(Image is None or not os.environ.get("DISPLAY")
                 or sys.platform != "linux", "needs an X display")
class TestRealX11Grab(unittest.TestCase):
    def test_grab_the_real_screen(self):
        g = S.Grabber()
        img = g.grab()
        self.assertGreater(img.size[0], 100)
        self.assertEqual(img.mode, "RGB")


if __name__ == "__main__":
    unittest.main()
