"""Window helpers that run without a display (the window itself needs tk)."""
import errno
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from edgeflow import gui  # noqa: E402  (imports no tkinter at module level)


class TestGuiHelpers(unittest.TestCase):
    def test_port_in_use_is_explained(self):
        for code in (errno.EADDRINUSE, 10048):
            msg = gui.friendly_error(OSError(code, "Address already in use"))
            self.assertIn("already running", msg)

    def test_wrong_code_hint(self):
        self.assertIn("pairing code",
                      gui.friendly_error(ConnectionError("pairing rejected")))

    def test_local_ip_is_ipv4(self):
        ip = gui.local_ip()
        self.assertEqual(len(ip.split(".")), 4, ip)

    def test_no_session_has_no_peers(self):
        self.assertEqual(gui.Session().peers(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
