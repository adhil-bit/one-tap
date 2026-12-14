"""Regression test for the CI abort:

    Fatal Python error: _enter_buffered_busy: could not acquire lock for
    <_io.BufferedWriter name='<stdout>'> at interpreter shutdown

A process that leaves edgeflow's daemon threads running must still exit 0.
"""
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = """
import sys
sys.path.insert(0, %r)
from edgeflow.agent import Agent
from edgeflow.backends.base import FakeBackend
from edgeflow.layout import Layout
from edgeflow.transport import PeerInfo

host = Agent(PeerInfo("h", "host", "linux", 1920, 1080), FakeBackend(1920, 1080),
             "482-913", port=0)
host.start_host(Layout(1920, 1080))
# deliberately never call host.stop(): daemon threads are still alive here
print("started")
""" % ROOT


class TestCleanExit(unittest.TestCase):
    def test_exiting_with_threads_alive_is_not_fatal(self):
        for _ in range(3):
            proc = subprocess.run([sys.executable, "-c", SCRIPT],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0,
                             f"exit {proc.returncode}\nstderr:\n{proc.stderr[-2000:]}")
            self.assertNotIn("Fatal Python error", proc.stderr)
            self.assertIn("started", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
