import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from edgeflow import discovery  # noqa: E402


class TestDiscovery(unittest.TestCase):
    def test_beacon_answers_query(self):
        b = discovery.Beacon("test-pc", 47999, "linux", udp_port=47998, announce=False)
        self.assertTrue(b.start())
        try:
            found = discovery.discover(timeout=1.0, targets=["127.0.0.1"], udp_port=47998)
        finally:
            b.stop()
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["name"], "test-pc")
        self.assertEqual(found[0]["port"], 47999)
        self.assertEqual(found[0]["address"], "127.0.0.1")

    def test_reply_never_contains_code(self):
        b = discovery.Beacon("pc", 47821, "windows")
        self.assertNotIn(b"code", b.reply)

    def test_garbage_is_ignored(self):
        self.assertIsNone(discovery.parse(b"\xff\x00"))
        self.assertIsNone(discovery.parse(b'{"other": "find"}'))
        self.assertEqual(discovery.parse(b'{"edgeflow": "find"}'), {"edgeflow": "find"})

    def test_pair_uri(self):
        uri = discovery.pair_uri("192.168.1.36", 47821, "003-083", "My PC")
        self.assertEqual(uri, "edgeflow://pair?h=192.168.1.36&p=47821&c=003083&n=My%20PC")

    def test_busy_port_does_not_crash(self):
        a = discovery.Beacon("a", 1, "x", udp_port=47997, announce=False)
        self.assertTrue(a.start())
        try:
            b = discovery.Beacon("b", 1, "x", udp_port=47997, announce=False)
            # SO_REUSEADDR may let both bind on Linux; either way no exception
            ok = b.start()
            if ok:
                b.stop()
        finally:
            a.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
