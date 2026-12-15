"""The Android app re-implements parts of the protocol in Kotlin. These checks
keep the two sides from drifting apart (speaker sync was silent for a while
because the Kotlin decoder read the little-endian header as big-endian)."""
import os
import re
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from edgeflow import audio as A  # noqa: E402
from edgeflow import discovery  # noqa: E402

KT = os.path.join(ROOT, "android", "app", "src", "main", "java", "dev", "edgeflow")


def kotlin(name: str) -> str:
    with open(os.path.join(KT, name), encoding="utf-8") as fh:
        return fh.read()


class TestAndroidContract(unittest.TestCase):
    def test_audio_header_size_and_byte_order(self):
        src = kotlin("AudioReceiver.kt")
        self.assertTrue(A.HDR.format.startswith("<"), "PC audio header must stay little-endian")
        self.assertIn("LITTLE_ENDIAN", src, "Android must decode the header little-endian")
        m = re.search(r"HEADER\s*=\s*(\d+)", src)
        self.assertEqual(int(m.group(1)), A.HDR.size)
        self.assertIn('"EFAU"', src)
        self.assertEqual(A.MAGIC, b"EFAU")

    def test_ports_match(self):
        self.assertIn(f"PORT = {discovery.DISCOVERY_PORT}", kotlin("Discovery.kt"))
        self.assertIn("AudioReceiver(47822)", kotlin("LinkService.kt"))
        self.assertIn("47821", kotlin("LinkService.kt"))

    def test_audio_player_survives_packet_loss(self):
        """A lost UDP packet must not stall playback forever (it did: 13/500
        packets played at 1% loss)."""
        src = kotlin("AudioReceiver.kt")
        self.assertIn("!pending.containsKey(nextSeq)", src)
        self.assertIn("nextSeq - 50", src)          # follows a restarted sender


if __name__ == "__main__":
    unittest.main(verbosity=2)
