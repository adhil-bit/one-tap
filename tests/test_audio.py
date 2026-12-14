"""Audio path tests: no sound card needed.

The sink is a fake that records what would have been played, and the clock is
driven by the test, so packet loss / reordering / pacing are all deterministic.
"""
import os
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import audio  # noqa: E402


class FakeSink:
    def __init__(self):
        self.data = bytearray()
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True
        return True

    def write(self, pcm):
        self.data += pcm

    def stop(self):
        self.stopped = True


class TestPacket(unittest.TestCase):
    def test_roundtrip(self):
        pkt = audio.Packet(7, 123456, 48000, 2, b"\x01\x02" * 480)
        back = audio.Packet.unpack(pkt.pack())
        self.assertEqual(back, pkt)

    def test_rejects_garbage(self):
        self.assertIsNone(audio.Packet.unpack(b"nope"))
        self.assertIsNone(audio.Packet.unpack(b"EFAU" + b"\x00" * 4))
        bad = audio.HDR.pack(b"EFAU", 1, 0, 48000, 2) + b"\x00" * 10
        self.assertIsNotNone(audio.Packet.unpack(bad))
        wrong_magic = audio.HDR.pack(b"XXXX", 1, 0, 48000, 2) + b"\x00" * 10
        self.assertIsNone(audio.Packet.unpack(wrong_magic))

    def test_frame_size(self):
        # 20 ms of 48 kHz stereo s16 = 3840 bytes
        self.assertEqual(audio.frame_bytes(48000, 2, 20), 3840)
        self.assertEqual(audio.frame_bytes(16000, 1, 20), 640)


class TestClockSync(unittest.TestCase):
    def test_exact_offset(self):
        cs = audio.ClockSync()
        # peer clock is 5 s ahead, 1 ms each way
        t1 = 100.0
        t2 = t1 + 5.0 + 0.001      # arrives 1 ms later on the peer clock
        t3 = t2 + 0.009            # peer thinks for 9 ms
        t4 = t3 - 5.0 + 0.001      # and 1 ms back to us
        offset, delay = cs.add(t1, t2, t3, t4)
        self.assertAlmostEqual(offset, 5.0, places=4)
        self.assertAlmostEqual(delay, 0.002, places=4)
        self.assertAlmostEqual(cs.offset, 5.0, places=4)

    def test_negative_offset(self):
        cs = audio.ClockSync()
        cs.add(50.0, 47.0, 47.5, 50.5)
        self.assertAlmostEqual(cs.offset, -3.0, places=6)

    def test_noisy_samples_prefer_low_delay(self):
        cs = audio.ClockSync()
        cs.add(1.0, 6.05, 6.10, 1.10)       # offset ~5 but 100 ms of spread
        cs.add(2.0, 7.001, 7.002, 2.001)    # offset ~5, tight
        cs.add(3.0, 7.900, 7.901, 4.001)    # outlier with a 1 s round trip
        self.assertAlmostEqual(cs.offset, 5.0, places=2)
        self.assertLess(cs.delay, 0.01)

    def test_empty(self):
        self.assertEqual(audio.ClockSync().offset, 0.0)


class TestJitterBuffer(unittest.TestCase):
    def setUp(self):
        self.jb = audio.JitterBuffer(target_ms=40)
        self.pkts = audio.sine_frames(frames=10)

    def test_holds_until_target_then_plays_in_order(self):
        self.jb.push(self.pkts[0], now=0.0)
        self.assertIsNone(self.jb.pull(now=0.01))   # still buffering
        self.jb.push(self.pkts[1], now=0.02)
        out = self.jb.pull(now=0.05)                 # target reached
        self.assertEqual(out, self.pkts[0].pcm)
        self.assertEqual(self.jb.pull(now=0.07), self.pkts[1].pcm)
        self.assertEqual(self.jb.stats()["played"], 2)

    def test_reordering_is_fixed(self):
        for i in (0, 2, 1, 3):
            self.jb.push(self.pkts[i], now=0.0)
        self.jb.pull(now=0.10)
        order = [self.jb.pull(now=0.10 + 0.02 * n) for n in range(3)]
        self.assertEqual([len(o) for o in order if o],
                         [len(self.pkts[0].pcm)] * 3)
        self.assertEqual(self.jb.stats()["lost"], 0)

    def test_duplicate_dropped(self):
        self.jb.push(self.pkts[0], now=0.0)
        self.jb.push(self.pkts[0], now=0.001)
        self.assertEqual(self.jb.stats()["duplicates"], 1)

    def test_late_packet_dropped(self):
        self.jb.push(self.pkts[0], now=0.0)
        self.jb.pull(now=0.05)
        self.jb.push(self.pkts[0], now=0.06)
        self.assertEqual(self.jb.stats()["duplicates"], 1)

    def test_gap_is_concealed_after_waiting(self):
        self.jb.push(self.pkts[0], now=0.0)
        self.jb.push(self.pkts[2], now=0.0)        # seq 1 never arrives
        self.assertIsNotNone(self.jb.pull(now=0.05))       # frame 0
        self.assertIsNone(self.jb.pull(now=0.06))          # 1 is missing
        self.assertIsNone(self.jb.pull(now=0.30))          # give up on it
        self.assertEqual(self.jb.stats()["lost"], 1)
        self.assertIsNotNone(self.jb.pull(now=0.31))       # frame 2 plays

    def test_resync_skips_ahead(self):
        for i in range(5):
            self.jb.push(self.pkts[i], now=0.0)
        self.jb.resync(4)
        self.jb.pull(now=0.10)
        self.assertEqual(self.jb.stats()["buffered"], 0)


class TestLoopback(unittest.TestCase):
    """Sender framing -> UDP -> receiver pacing, without any speaker."""

    def test_stream_arrives_contiguously(self):
        sink = FakeSink()
        port = _free_udp_port()
        rx = audio.AudioReceiver(port, target_ms=20, sink=sink)
        self.assertTrue(rx.start())
        try:
            # five 20 ms frames, sent 5 ms apart (faster than real time is fine)
            packets = audio.sine_frames(frames=5)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for pkt in packets:
                sock.sendto(pkt.pack(), ("127.0.0.1", port))
                time.sleep(0.005)
            sock.close()
            # playback is real time (one 20 ms frame per tick), so wait for the
            # frames to actually be consumed rather than for bytes on the wire
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and rx.stats()["played"] < 5:
                time.sleep(0.02)
            stats = rx.stats()
            self.assertEqual(stats["lost"], 0)
            self.assertGreaterEqual(stats["played"], 5)
            self.assertGreaterEqual(len(sink.data), 5 * 3840)
        finally:
            rx.stop()

    def test_one_lost_packet_does_not_stop_playback(self):
        sink = FakeSink()
        port = _free_udp_port()
        rx = audio.AudioReceiver(port, target_ms=20, sink=sink)
        rx.start()
        try:
            packets = audio.sine_frames(frames=6, gap_at=2)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for pkt in packets:
                sock.sendto(pkt.pack(), ("127.0.0.1", port))
                time.sleep(0.004)
            sock.close()
            time.sleep(0.6)
            stats = rx.stats()
            self.assertGreaterEqual(stats["played"], 4)
            self.assertLessEqual(stats["lost"], 2)
        finally:
            rx.stop()

    def test_receiver_ignores_junk(self):
        sink = FakeSink()
        port = _free_udp_port()
        rx = audio.AudioReceiver(port, target_ms=20, sink=sink)
        rx.start()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.sendto(b"hello not audio", ("127.0.0.1", port))
            sock.sendto(struct.pack("<4sIQIH", b"EFAU", 0, 0, 1, 0), ("127.0.0.1", port))
            sock.close()
            time.sleep(0.2)
            self.assertEqual(rx.stats()["received"], 0)
        finally:
            rx.stop()


class TestCaptureCommands(unittest.TestCase):
    def test_command_lookup_is_optional_not_fatal(self):
        cmd = audio.capture_command()
        if cmd is None:
            self.skipTest("no capture tool installed (pw-record/parec/ffmpeg)")
        self.assertTrue(all(isinstance(part, str) for part in cmd))

    def test_play_command_lookup(self):
        cmd = audio.play_command()
        if cmd is None:
            self.skipTest("no player installed")
        self.assertTrue(isinstance(cmd, list))


def _free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


if __name__ == "__main__":
    unittest.main(verbosity=2)
