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


if __name__ == "__main__":
    unittest.main(verbosity=2)
