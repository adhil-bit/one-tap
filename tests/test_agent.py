"""End-to-end agent test: two Agents over a real TLS/TCP link, fake backends."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import events as E  # noqa: E402
from edgeflow.agent import CTRL, Agent  # noqa: E402
from edgeflow.backends.base import FakeBackend  # noqa: E402
from edgeflow.layout import Layout  # noqa: E402
from edgeflow.transport import PeerInfo  # noqa: E402


def wait_for(pred, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class TestAgentLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeflow-test-")
        self.host_be = FakeBackend(1920, 1080)
        self.phone_be = FakeBackend(1080, 2400)
        self.host = Agent(PeerInfo("h1", "desk", "linux", 1920, 1080), self.host_be,
                          "482-913", port=0, cert_dir=self.tmp)
        self.phone = Agent(PeerInfo("p1", "phone", "android", 1080, 2400), self.phone_be,
                           "482-913", port=0, cert_dir=self.tmp)
        # keep clipboard watchers quiet and deterministic
        self.host._start_clip_watch = lambda broadcast: setattr(self.host, "_bc", broadcast)
        self.phone._start_clip_watch = lambda broadcast: setattr(self.phone, "_bc", broadcast)
        self.host._start_beacon = lambda port: None
        self.port = self.host.start_host(Layout(1920, 1080, cooldown=0.0))
        self.conn = self.phone.join("127.0.0.1", port=self.port)
        self.assertTrue(wait_for(lambda: len(self.host.peers.by_id) == 1))

    def tearDown(self):
        try:
            self.phone.stop()
        finally:
            self.host.stop()

    # -- the headline behaviour -------------------------------------------
    def test_push_cursor_off_right_edge_and_type_on_phone(self):
        # save what the phone would see
        seen = []
        orig_inject = self.phone_be.inject

        def spy(ev):
            seen.append(ev)
            orig_inject(ev)
        self.phone_be.inject = spy

        # push the pointer through the right edge
        self.host_be.feed(E.move(0.999, 0.5), 1919, 540, 5, 0)
        self.assertTrue(wait_for(lambda: any(e.kind == E.MOVE for e in seen)),
                        "phone never received a pointer move")
        self.assertIsNotNone(self.host.remote)
        self.assertEqual(self.host.remote_dev.name, "phone")

        # entry point: phone's left edge, vertically centred
        first = seen[0]
        self.assertLess(first.nx, 0.05)
        self.assertAlmostEqual(first.ny, 0.5, delta=0.02)

        # keep moving right: the phone cursor must move right too
        self.host_be.feed(E.move(0.5, 0.5), 960, 540, 60, 0)
        self.assertTrue(wait_for(lambda: len(seen) >= 2))
        self.assertGreater(seen[-1].nx, first.nx)

        # a keystroke while away goes to the phone, not the host
        self.host_be.feed(E.key("KEY_A", True), 960, 540)
        self.assertTrue(wait_for(lambda: any(
            e.kind == E.KEY and e.key == "KEY_A" for e in seen)))
        self.assertFalse([e for e in self.host_be.injected if e.kind == E.KEY])

        # wheel scroll is forwarded
        self.host_be.feed(E.scroll(0, -1), 960, 540)
        self.assertTrue(wait_for(lambda: any(e.kind == E.SCROLL for e in seen)))

    def test_return_home_on_pushing_back(self):
        self.host_be.feed(E.move(0.999, 0.5), 1919, 540, 5, 0)
        self.assertTrue(wait_for(lambda: self.host.remote is not None))
        # move left until the phone cursor reaches its left edge
        for _ in range(40):
            self.host_be.feed(E.move(0.5, 0.5), 960, 540, -60, 0)
            if self.host.remote is None:
                break
        self.assertTrue(wait_for(lambda: self.host.remote is None), "did not come home")
        self.assertFalse(self.host_be.grabbed)

    def test_local_input_stays_local(self):
        self.host_be.feed(E.move(0.5, 0.5), 960, 540, 3, 0)
        self.host_be.feed(E.key("KEY_B", True), 960, 540)
        time.sleep(0.2)
        self.assertIsNone(self.host.remote)
        self.assertEqual(self.phone_be.injected, [])

    def test_clipboard_host_to_phone(self):
        self.host_be.clip = b"copied on the desktop"
        self.host._bc(b"copied on the desktop")
        self.assertTrue(wait_for(lambda: self.phone_be.clip == b"copied on the desktop"))

    def test_file_transfer(self):
        from unittest import mock
        from edgeflow import pricing
        unlock = mock.patch.object(pricing, "PAID_FEATURES_LOCKED", False)   # premium feature
        unlock.start()
        self.addCleanup(unlock.stop)
        path = os.path.join(self.tmp, "note.txt")
        payload = b"hello from the host\n" * 5000
        with open(path, "wb") as fh:
            fh.write(payload)
        self.phone.files_dir = os.path.join(self.tmp, "inbox")
        self.host.files_dir = os.path.join(self.tmp, "host-inbox")
        host_side = list(self.host.peers.by_id.values())[0]
        self.assertIsNotNone(host_side)
        self.host.send_file(host_side, path)
        target = os.path.join(self.phone.files_dir, "note.txt")
        self.assertTrue(wait_for(lambda: os.path.exists(target) and
                                 os.path.getsize(target) == len(payload), timeout=8),
                        "file did not arrive intact")
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), payload)

    def test_peer_driving_host_backwards(self):
        # the phone can also inject input into the host (phone -> PC direction)
        self.conn.send(CTRL, {"action": "input", "ev": E.key("KEY_C", True).to_dict()})
        self.assertTrue(wait_for(lambda: any(
            e.kind == E.KEY and e.key == "KEY_C" for e in self.host_be.injected)))


    # -- OneMouse-style features ------------------------------------------
    def test_recovery_shortcut_brings_cursor_home(self):
        self.host_be.feed(E.move(0.999, 0.5), 1919, 540, 5, 0)
        self.assertTrue(wait_for(lambda: self.host.remote is not None))
        seen = []
        orig = self.phone_be.inject
        self.phone_be.inject = lambda ev: (seen.append(ev), orig(ev))
        self.host_be.feed(E.key("KEY_LEFTCTRL", True), 960, 540)
        self.host_be.feed(E.key("KEY_LEFTALT", True), 960, 540)
        self.host_be.feed(E.key("KEY_H", True), 960, 540)
        self.assertTrue(wait_for(lambda: self.host.remote is None),
                        "Ctrl+Alt+H did not bring the cursor home")
        # the phone gets the modifiers released, never the H
        self.assertTrue(wait_for(lambda: any(
            e.kind == E.KEY and e.key == "KEY_LEFTCTRL" and not e.down for e in seen)))
        self.assertFalse([e for e in seen if e.kind == E.KEY and e.key == "KEY_H"])

    def test_phone_asks_to_return_cursor(self):
        self.host_be.feed(E.move(0.999, 0.5), 1919, 540, 5, 0)
        self.assertTrue(wait_for(lambda: self.host.remote is not None))
        self.conn.send(CTRL, {"action": "release"})
        self.assertTrue(wait_for(lambda: self.host.remote is None))

    def test_phone_moves_itself_to_left_edge(self):
        self.conn.send(CTRL, {"action": "set_edge", "side": "left"})
        self.assertTrue(wait_for(lambda: "left" in self.host.layout.devices()))
        self.assertNotIn("right", self.host.layout.devices())
        # now the left edge leads to the phone
        self.host_be.feed(E.move(0.0, 0.5), 0, 540, -5, 0)
        self.assertTrue(wait_for(lambda: self.host.remote is not None))

    def test_phone_text_reaches_host_clipboard(self):
        self.conn.send("clip", {}, "from the phone".encode())
        self.assertTrue(wait_for(
            lambda: self.host_be.clipboard_get() == b"from the phone"))

    def _press(self, *keys):
        for k in keys:
            self.host_be.feed(E.key(k, True), 960, 540)
        for k in reversed(keys):
            self.host_be.feed(E.key(k, False), 960, 540)

    def test_ctrl_alt_backspace_returns(self):
        self.host_be.feed(E.move(0.999, 0.5), 1919, 540, 5, 0)
        self.assertTrue(wait_for(lambda: self.host.remote is not None))
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_BACKSPACE")
        self.assertTrue(wait_for(lambda: self.host.remote is None))

    def test_ctrl_alt_1_jumps_to_device_and_back(self):
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_1")
        self.assertTrue(wait_for(lambda: self.host.remote is not None),
                        "Ctrl+Alt+1 did not hand the pointer to device 1")
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_1")
        self.assertTrue(wait_for(lambda: self.host.remote is None))

    def test_notification_code_and_ctrl_alt_v(self):
        got = []
        self.host.on_notify = lambda name, info: got.append(info)
        self.conn.send(CTRL, {"action": "notify", "app": "Messages",
                              "title": "Bank", "text": "Your OTP is 482913. Do not share",
                              "key": "k1", "reply": True})
        self.assertTrue(wait_for(lambda: got))
        self.assertEqual(got[0]["code"], "482913")
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_V")
        self.assertTrue(wait_for(lambda: self.host_be.clipboard_get() == b"482913"))

    def test_ctrl_alt_s_asks_phone_for_screenshot(self):
        seen = []
        orig = self.phone._peer_msg

        def spy(conn, msg):
            if msg.type == CTRL:
                seen.append(msg.get("action"))
            orig(conn, msg)
        self.conn.on_msg = spy
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_S")
        self.assertTrue(wait_for(lambda: "screenshot" in seen))

    def test_quickdrop_shortcut_calls_window(self):
        hits = []
        self.host.on_shortcut = hits.append
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_D")
        self.assertEqual(hits, ["quickdrop"])

    def test_disabled_shortcut_is_ignored(self):
        self.host.shortcuts["switch"] = False
        self._press("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_1")
        time.sleep(0.2)
        self.assertIsNone(self.host.remote)


class TestEdgeAtJoin(unittest.TestCase):
    def test_edge_requested_in_auth_is_used(self):
        tmp = tempfile.mkdtemp(prefix="edgeflow-test-")
        host = Agent(PeerInfo("h1", "desk", "linux", 1920, 1080), FakeBackend(1920, 1080),
                     "482-913", port=0, cert_dir=tmp)
        host._start_clip_watch = lambda broadcast: None
        host._start_beacon = lambda port: None
        port = host.start_host(Layout(1920, 1080, cooldown=0.0))
        tab = Agent(PeerInfo("t1", "tab", "android", 2136, 3200, "top"),
                    FakeBackend(2136, 3200), "482-913", port=0, cert_dir=tmp)
        tab._start_clip_watch = lambda broadcast: None
        try:
            tab.join("127.0.0.1", port=port)
            self.assertTrue(wait_for(lambda: "top" in host.layout.devices()))
        finally:
            tab.stop()
            host.stop()


class WarpReportingBackend(FakeBackend):
    """Like the real X11 poller: moving the cursor shows up as motion."""

    def warp(self, x, y):
        old = getattr(self, "_pos", (0, 0))
        super().warp(x, y)
        self._pos = (x, y)
        if getattr(self, "_cb", None):
            self.feed(E.move(x / 1919, y / 1079), x, y, x - old[0], y - old[1])


class TestParkWarpIsNotMotion(unittest.TestCase):
    def test_crossing_does_not_bounce_back(self):
        """Regression: the park warp after crossing used to send the pointer
        straight home (seen on the released Linux build)."""
        tmp = tempfile.mkdtemp(prefix="edgeflow-test-")
        be = WarpReportingBackend(1920, 1080)
        host = Agent(PeerInfo("h1", "desk", "linux", 1920, 1080), be, "482-913",
                     port=0, cert_dir=tmp)
        host._start_clip_watch = lambda broadcast: None
        host._start_beacon = lambda port: None
        port = host.start_host(Layout(1920, 1080, cooldown=0.0))
        be._cb = host._on_local
        tab = Agent(PeerInfo("t1", "tab", "android", 2136, 3200, "left"),
                    FakeBackend(2136, 3200), "482-913", port=0, cert_dir=tmp)
        tab._start_clip_watch = lambda broadcast: None
        try:
            tab.join("127.0.0.1", port=port)
            self.assertTrue(wait_for(lambda: "left" in host.layout.devices()))
            be._pos = (0, 540)
            be.feed(E.move(0.0, 0.5), 0, 540, -5, 0)
            self.assertTrue(wait_for(lambda: host.remote is not None))
            time.sleep(0.2)
            self.assertIsNotNone(host.remote, "pointer bounced back right after crossing")
            # a real small move left keeps it on the tablet
            be.feed(E.move(0.49, 0.5), 950, 540, -10, 0)
            time.sleep(0.1)
            self.assertIsNotNone(host.remote)
        finally:
            tab.stop()
            host.stop()


class TestSpeakerSync(unittest.TestCase):
    def test_audio_reaches_a_device_that_joined_first(self):
        import socket as _s
        from edgeflow import audio as A
        tmp = tempfile.mkdtemp(prefix="edgeflow-test-")
        host = Agent(PeerInfo("h1", "desk", "linux", 1920, 1080), FakeBackend(1920, 1080),
                     "482-913", port=0, cert_dir=tmp)
        host._start_clip_watch = lambda broadcast: None
        host._start_beacon = lambda port: None
        port = host.start_host(Layout(1920, 1080, cooldown=0.0))
        tab = Agent(PeerInfo("t1", "tab", "android", 2136, 3200), FakeBackend(2136, 3200),
                    "482-913", port=0, cert_dir=tmp)
        tab._start_clip_watch = lambda broadcast: None
        seen = []
        orig = tab._peer_msg
        udp = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(5)
        try:
            conn = tab.join("127.0.0.1", port=port)
            conn.on_msg = lambda c, m: (seen.append(m), orig(c, m))
            self.assertTrue(wait_for(lambda: len(host.peers.by_id) == 1))
            # speaker sync switched on AFTER the tablet joined (window toggle)
            tone = [sys.executable, "-c",
                    "import sys,time\nwhile True:\n sys.stdout.buffer.write(b'\\x01\\x00'*1920)"
                    "\n sys.stdout.flush(); time.sleep(0.02)"]
            self.assertTrue(host.enable_audio(port=udp.getsockname()[1], capture_cmd=tone))
            self.assertTrue(wait_for(lambda: any(
                m.type == CTRL and m.get("action") == "audio" for m in seen)),
                "tablet was never told audio is on")
            data, _ = udp.recvfrom(65536)
            self.assertIsNotNone(A.Packet.unpack(data), "no audio packet reached the tablet")
            host.disable_audio()
            self.assertIsNone(host.audio_tx)
        finally:
            udp.close()
            tab.stop()
            host.stop()

    def test_linux_capture_records_the_speakers_not_the_mic(self):
        from unittest import mock
        from edgeflow import audio as A
        with mock.patch.object(A.sys, "platform", "linux"):
            with mock.patch.object(A.shutil, "which", lambda n: n == "pw-record"):
                cmd = " ".join(A.capture_command())
                self.assertIn("stream.capture.sink", cmd)
            with mock.patch.object(A.shutil, "which", lambda n: n == "parec"):
                self.assertIn("--device=@DEFAULT_MONITOR@", A.capture_command())
            # Ubuntu 24.04: no parec, pw-record 1.0 can't stream raw -> ffmpeg first
            with mock.patch.object(A.shutil, "which", lambda n: n in ("ffmpeg", "pw-record")):
                cmd = A.capture_command()
                self.assertEqual(cmd[0], "ffmpeg")
                self.assertIn("@DEFAULT_MONITOR@", cmd)

    def test_system_programs_get_the_original_library_path(self):
        from unittest import mock
        from edgeflow import util
        with mock.patch.object(util.sys, "frozen", True, create=True), \
                mock.patch.dict(util.os.environ if hasattr(util, "os") else __import__("os").environ,
                                {"LD_LIBRARY_PATH": "/tmp/_MEI123",
                                 "LD_LIBRARY_PATH_ORIG": "/usr/lib/custom"}):
            env = util.system_env()
            self.assertEqual(env["LD_LIBRARY_PATH"], "/usr/lib/custom")
            self.assertNotIn("LD_LIBRARY_PATH_ORIG", env)


class TestFourDevices(unittest.TestCase):
    def test_four_devices_one_per_edge_fifth_turned_away(self):
        from edgeflow import transport
        tmp = tempfile.mkdtemp(prefix="edgeflow-test-")
        host = Agent(PeerInfo("h1", "desk", "linux", 1920, 1080), FakeBackend(1920, 1080),
                     "482-913", port=0, cert_dir=tmp)
        host._start_clip_watch = lambda broadcast: None
        host._start_beacon = lambda port: None
        port = host.start_host(Layout(1920, 1080, cooldown=0.0))
        conns = []
        try:
            for i, side in enumerate(["left", "right", "top", "bottom"], 1):
                c = transport.connect("127.0.0.1", port, "482-913",
                                      PeerInfo(f"t{i}", f"tab{i}", "android", 1920, 1200, side),
                                      use_tls=False)
                c.start(); conns.append(c)
            self.assertTrue(wait_for(lambda: len(host.layout.devices()) == 4))
            closed = []
            fifth = transport.connect("127.0.0.1", port, "482-913",
                                      PeerInfo("t5", "tab5", "android", 1920, 1200),
                                      use_tls=False)
            fifth.on_close = lambda c, why: closed.append(why)
            fifth.start()
            self.assertTrue(wait_for(lambda: closed), "fifth device was left hanging")
            self.assertIn("four sides", closed[0])
            self.assertEqual(len(host.layout.devices()), 4)
        finally:
            for c in conns:
                c.close()
            host.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
