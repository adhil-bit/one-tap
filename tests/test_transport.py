import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import protocol as P  # noqa: E402
from edgeflow import tlsutil, transport  # noqa: E402


def me(name="host", w=1920, h=1080, plat="linux"):
    return transport.PeerInfo(name.lower(), name, plat, w, h)


class TestPairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tlsutil.TempCert()
        self.cert, self.key = self.tmp.__enter__()
        self.dir = os.path.dirname(self.cert)
        self.srv = transport.Server("482-913", me("host"), port=0,
                                    cert_dir=self.dir, use_tls=True)
        self.port = self.srv.start()
        self.got = []
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.srv.on_msg = lambda c, m: self.got.append(m)
        self.peers = []

        self.conns = []

        def _on_peer(c):
            self.peers.append(c.peer)
            self.conns.append(c)
            self.connected.set()

        self.srv.on_peer = _on_peer
        self.srv.on_close = lambda c, why: self.closed.set()

    def tearDown(self):
        self.srv.stop()
        self.tmp.__exit__(None, None, None)

    def test_good_code_connects(self):
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=True)
        try:
            self.assertTrue(self.connected.wait(3))
            # client learns the host's identity, host learns the client's
            self.assertEqual(c.peer.name, "host")
            self.assertEqual(self.peers[0].name, "phone")
            self.assertEqual(self.peers[0].w, 1920)
        finally:
            c.close()

    def test_wrong_code_rejected(self):
        with self.assertRaises(Exception):
            transport.connect("127.0.0.1", self.port, "999-999", me("phone"), use_tls=True)

    def test_fingerprint_pinning(self):
        good = self.srv.fingerprint
        with self.assertRaises(Exception):
            transport.connect("127.0.0.1", self.port, "482-913", me("phone"),
                              expected_fp="0000-0000-0000-0000", use_tls=True)
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"),
                              expected_fp=good, use_tls=True)
        self.assertEqual(c.fingerprint, good)
        c.close()

    def test_bidirectional_messages_and_big_payload(self):
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=True)
        back = []
        c.on_msg = lambda conn, m: back.append(m)
        c.start()
        try:
            c.send(P.INPUT, {"e": "m", "x": 0.5, "y": 0.5})
            blob = os.urandom(500_000)
            c.send(P.FILE_DATA, {"i": 1}, blob)
            # 500 KB over TLS can take a few seconds on a busy Windows runner
            for _ in range(300):
                if len(self.got) >= 2:
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.got), 2, "big payload never arrived")
            self.assertEqual(self.got[0].type, P.INPUT)
            self.assertEqual(len(self.got[1].payload), len(blob))
            self.assertEqual(self.got[1].payload, blob)

            # server -> client direction on the same link
            server_side = self.conns[0]
            self.assertTrue(server_side.send(P.CLIP, {"n": 5}, b"hello"))
            for _ in range(300):
                if back:
                    break
                time.sleep(0.05)
            self.assertEqual(back[0].type, P.CLIP)
            self.assertEqual(back[0].payload, b"hello")
        finally:
            c.close()

    def test_close_detected(self):
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=True)
        c.start()
        c.close()
        self.assertTrue(self.closed.wait(3), "server did not notice the disconnect")

    def test_no_tls_mode(self):
        srv = transport.Server("777-777", me("host2"), port=0, use_tls=False)
        port = srv.start()
        try:
            c = transport.connect("127.0.0.1", port, "777-777", me("tab"), use_tls=False)
            self.assertEqual(c.peer.name, "host2")
            self.assertEqual(c.fingerprint, "")
            c.close()
        finally:
            srv.stop()

    def test_plain_client_on_tls_host(self):
        """The Android app speaks plain TCP; a default (TLS) host must take it."""
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=False)
        try:
            self.assertEqual(c.peer.name, "host")
            self.assertTrue(self.connected.wait(5), "host never saw the plain client")
        finally:
            c.close()

    def test_big_upload_while_input_flows_both_ways(self):
        """A file transfer must not drop or stall input events (and vice versa)."""
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=True)
        back = []
        c.on_msg = lambda conn, m: back.append(m)
        c.start()
        try:
            for _ in range(100):
                if self.conns:
                    break
                time.sleep(0.02)
            server_side = self.conns[0]
            blob = os.urandom(4_000_000)
            t = threading.Thread(target=lambda: server_side.send(P.FILE_DATA, {"i": 9}, blob))
            t.start()
            for i in range(300):
                c.send(P.INPUT, {"e": "m", "x": i / 300, "y": 0.5})
            t.join(30)
            for _ in range(600):
                if len([m for m in self.got if m.type == P.INPUT]) >= 300 and \
                        any(m.type == P.FILE_DATA for m in back):
                    break
                time.sleep(0.05)
            self.assertEqual(len([m for m in self.got if m.type == P.INPUT]), 300)
            files = [m for m in back if m.type == P.FILE_DATA]
            self.assertEqual(len(files), 1, "4 MB payload lost")
            self.assertEqual(files[0].payload, blob)
        finally:
            c.close()

    def test_send_survives_a_receiver_that_pauses(self):
        """A busy receiver (here: 2 s pause) must slow a big send down, not
        make it fail. The old reader set a 1 s socket timeout that also applied
        to sendall, so the file was silently dropped."""
        c = transport.connect("127.0.0.1", self.port, "482-913", me("phone"), use_tls=True)
        c.start()
        try:
            for _ in range(100):
                if self.conns:
                    break
                time.sleep(0.02)
            server_side = self.conns[0]
            orig = server_side.on_msg
            paused = []

            def slow(conn, m):
                if not paused:
                    paused.append(1)
                    time.sleep(2.0)          # receiver stops reading for 2 s
                orig(conn, m)
            server_side.on_msg = slow
            c.send(P.INPUT, {"e": "m", "x": 0.1, "y": 0.1})
            time.sleep(0.1)
            blob = os.urandom(8_000_000)
            self.assertTrue(c.send(P.FILE_DATA, {"i": 3}, blob), "send reported failure")
            for _ in range(600):
                if any(m.type == P.FILE_DATA for m in self.got):
                    break
                time.sleep(0.05)
            files = [m for m in self.got if m.type == P.FILE_DATA]
            self.assertEqual(len(files), 1, "8 MB payload lost behind a paused receiver")
            self.assertEqual(files[0].payload, blob)
        finally:
            c.close()

    def test_plain_client_that_pings_first_is_not_delayed(self):
        """The Android app sends PING first so a TLS host needn't wait."""
        import socket as _s
        from edgeflow import protocol as P
        t0 = time.monotonic()
        raw = _s.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            raw.sendall(P.pack(P.PING))
            peer = transport._client_handshake(raw, P.FrameReader(),
                                               P.pairing_key("482-913"), me("phone"))
            self.assertEqual(peer.name, "host")
            self.assertLess(time.monotonic() - t0, 1.5)
        finally:
            raw.close()

    def test_plain_client_wrong_code_still_rejected(self):
        with self.assertRaises(Exception):
            transport.connect("127.0.0.1", self.port, "000-000", me("phone"), use_tls=False)

    def test_tls_required_when_plain_disallowed(self):
        srv = transport.Server("482-913", me("strict"), port=0, cert_dir=self.dir,
                               use_tls=True, allow_plain=False)
        port = srv.start()
        try:
            with self.assertRaises(Exception):
                transport.connect("127.0.0.1", port, "482-913", me("phone"), use_tls=False)
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
