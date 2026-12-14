import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import events, layout, protocol  # noqa: E402


class TestFraming(unittest.TestCase):
    def test_roundtrip(self):
        data = protocol.pack(protocol.INPUT, {"e": "m", "x": 0.5})
        msgs = list(protocol.FrameReader().feed(data))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].type, protocol.INPUT)
        self.assertEqual(msgs[0]["x"], 0.5)

    def test_payload_roundtrip(self):
        blob = os.urandom(3000)
        data = protocol.pack(protocol.FILE_DATA, {"i": 7}, blob)
        m = list(protocol.FrameReader().feed(data))
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0].payload, blob)
        self.assertEqual(m[0]["i"], 7)

    def test_trickle_feed(self):
        data = protocol.pack(protocol.PING) + protocol.pack(protocol.PONG)
        rd = protocol.FrameReader()
        got = []
        for i in range(len(data)):
            got.extend(rd.feed(data[i:i + 1]))
        self.assertEqual([m.type for m in got], [protocol.PING, protocol.PONG])

    def test_multiple_in_one_read(self):
        data = b"".join(protocol.pack(protocol.CLIP, {"n": i}) for i in range(5))
        self.assertEqual(len(list(protocol.FrameReader().feed(data))), 5)

    def test_corrupt_length(self):
        rd = protocol.FrameReader()
        with self.assertRaises(protocol.ProtocolError):
            list(rd.feed(b"\xff\xff\xff\xff\x00\x00"))

    def test_oversize_header_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.pack(protocol.CLIP, {"big": "x" * 70000})


class TestAuth(unittest.TestCase):
    def test_proof_accepts_right_code(self):
        key = protocol.pairing_key("482-913")
        nonce = protocol.new_nonce()
        self.assertTrue(protocol.verify_proof(key, nonce, "phone",
                                              protocol.make_proof(key, nonce, "phone")))

    def test_proof_rejects_wrong_code_or_device(self):
        key = protocol.pairing_key("482-913")
        other = protocol.pairing_key("482-914")
        nonce = protocol.new_nonce()
        proof = protocol.make_proof(key, nonce, "phone")
        self.assertFalse(protocol.verify_proof(other, nonce, "phone", proof))
        self.assertFalse(protocol.verify_proof(key, nonce, "tablet", proof))
        self.assertFalse(protocol.verify_proof(key, protocol.new_nonce(), "phone", proof))

    def test_code_normalisation(self):
        self.assertEqual(protocol.pairing_key("482913"), protocol.pairing_key("482 913"))

    def test_known_answer_vector_matches_android(self):
        """Shared with android/README.md: the Kotlin client must match this."""
        key = protocol.pairing_key("482-913")
        self.assertEqual(
            key.hex(),
            "4a8a3ba747fafabcbc03c468c0653cc9f6952149c9a8cd6504055d5d42f36d07")
        proof = protocol.make_proof(key, "00112233445566778899aabbccddeeff", "phone")
        self.assertEqual(
            proof,
            "8b2db773932b06e5f3952d19cafbefe54a554f045ec4134c72e883829c6118b8")

    def test_short_code_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.pairing_key("123")


class TestEvents(unittest.TestCase):
    def test_all_kinds_roundtrip(self):
        cases = [events.move(0.25, 0.75), events.button(1, True),
                 events.key("KEY_LEFTSHIFT", False), events.scroll(0, -3)]
        for ev in cases:
            self.assertEqual(events.InputEvent.from_dict(ev.to_dict()), ev)

    def test_move_is_clamped(self):
        self.assertEqual(events.move(-5, 7).nx, 0.0)
        self.assertEqual(events.move(-5, 7).ny, 1.0)


class TestLayout(unittest.TestCase):
    def setUp(self):
        self.lay = layout.Layout(1920, 1080, cooldown=0.0)
        self.phone = layout.Device("phone", "Pixel", 1080, 2400, "android")
        self.mac = layout.Device("mac", "MacBook", 2560, 1600, "macos")
        self.lay.place("right", self.phone)
        self.lay.place("left", self.mac)

    def test_no_cross_in_middle(self):
        self.assertIsNone(self.lay.exit_edge(960, 540, 3, 0))

    def test_no_cross_when_edge_unused(self):
        self.assertIsNone(self.lay.exit_edge(960, 1079, 0, 5))  # bottom unused

    def test_cross_right(self):
        c = self.lay.exit_edge(1919, 540, 2, 0)
        self.assertIsNotNone(c)
        self.assertEqual(c.device.id, "phone")
        self.assertEqual(c.side, "right")
        self.assertEqual(c.entry_pos[0], 0)                     # appears at its left edge
        self.assertAlmostEqual(c.entry_pos[1], 1200, delta=2)   # vertically centred

    def test_cross_left(self):
        c = self.lay.exit_edge(0, 0, -2, 0)
        self.assertEqual(c.device.id, "mac")
        self.assertEqual(c.entry_pos[0], 2559)                  # enters on its right edge
        self.assertEqual(c.entry_pos[1], 0)

    def test_vertical_device(self):
        tab = layout.Device("tab", "Tab", 1600, 2560, "android")
        self.lay.place("bottom", tab)
        c = self.lay.exit_edge(960, 1079, 0, 4)
        self.assertEqual(c.device.id, "tab")
        self.assertEqual(c.entry_pos[1], 0)

    def test_cooldown_blocks_bounce(self):
        lay = layout.Layout(800, 600, cooldown=10.0)
        lay.place("right", self.phone)
        self.assertIsNotNone(lay.exit_edge(799, 300, 1, 0))
        self.assertIsNone(lay.exit_edge(799, 300, 1, 0))

    def test_serialisation(self):
        d = self.lay.to_dict()
        back = layout.Layout.from_dict(d)
        self.assertEqual(back.devices()["right"].w, 1080)
        self.assertEqual(back.host_w, 1920)

    def test_remains_remote_hysteresis(self):
        self.assertTrue(self.lay.remains_remote(0.5, 0.5, 1, 0))
        self.assertFalse(self.lay.remains_remote(0.0, 0.5, -1, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
