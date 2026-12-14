"""X11 backend tests. Skipped automatically when there is no X display."""
import ctypes
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edgeflow import events as E  # noqa: E402

HAVE_X = bool(os.environ.get("DISPLAY")) and sys.platform.startswith("linux")


@unittest.skipUnless(HAVE_X, "needs an X display")
class TestX11(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from edgeflow.backends.x11 import X11Backend
        try:
            cls.b = X11Backend()
        except Exception as exc:  # pragma: no cover - environment dependent
            raise unittest.SkipTest(f"X11 backend unavailable: {exc}")
        cls.orig = cls.b.pointer()

    @classmethod
    def tearDownClass(cls):
        cls.b.warp(*cls.orig)
        cls.b.close()

    def _inject_from_other_client(self, fn):
        """Inject input the way real hardware would: from another client."""
        lib = ctypes.CDLL("libX11.so.6")
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        d = lib.XOpenDisplay(None)
        self.assertIsNotNone(d)
        lib.XFlush.argtypes = [ctypes.c_void_p]
        try:
            fn(lib, d)
            lib.XFlush(d)
        finally:
            lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
            lib.XCloseDisplay(d)

    def test_screen_and_pointer(self):
        w, h = self.b.screen_size()
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)
        x, y = self.b.pointer()
        self.assertTrue(0 <= x < w and 0 <= y < h)

    def test_inject_move_moves_the_pointer(self):
        self.b.inject(E.move(0.3, 0.3))
        time.sleep(0.1)
        w, h = self.b.screen_size()
        x, y = self.b.pointer()
        self.assertAlmostEqual(x, int(0.3 * (w - 1)), delta=3)
        self.assertAlmostEqual(y, int(0.3 * (h - 1)), delta=3)

    def test_pointer_capture_reports_motion(self):
        seen = []
        self.b.start_capture(lambda ev, x, y, dx, dy: seen.append((ev.kind, dx, dy)))
        try:
            time.sleep(0.05)
            self._inject_from_other_client(
                lambda lib, d: self.b.xtst.XTestFakeMotionEvent(d, 0, 400, 300, 0))
            time.sleep(0.35)
            self.assertTrue([s for s in seen if s[0] == "m"], "no motion captured")
        finally:
            self.b.stop_capture()

    def test_keyboard_grab_captures_keys(self):
        seen = []
        self.b.start_capture(lambda ev, x, y, dx, dy: seen.append(ev))
        try:
            self.assertTrue(self.b.grab_input(), "could not grab input")
            self._inject_from_other_client(lambda lib, d: self._send_key(d, "Shift_L"))
            time.sleep(0.35)
            self.assertTrue([e for e in seen if getattr(e, "key", "") == "KEY_LEFTSHIFT"],
                            "grabbed keyboard saw no keys")
        finally:
            self.b.release_input()
            self.b.stop_capture()

    def _send_key(self, d, keysym_name):
        lib = ctypes.CDLL("libX11.so.6")
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XStringToKeysym.restype = ctypes.c_ulong
        lib.XStringToKeysym.argtypes = [ctypes.c_char_p]
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kc = lib.XKeysymToKeycode(d, lib.XStringToKeysym(keysym_name.encode()))
        self.b.xtst.XTestFakeKeyEvent(d, kc, True, 0)
        self.b.xtst.XTestFakeKeyEvent(d, kc, False, 0)

    def test_clipboard_root_window_is_not_truncated(self):
        """Guards the ctypes restype bug: 64-bit Window ids must stay 64-bit."""
        clip = self.b._clipboard()
        self.assertEqual(clip.root, self.b.root)
        self.assertGreater(clip.root, 0)
        self.assertGreater(clip.win, 0)

    def test_clipboard_stress_two_threads(self):
        """Guards the SIGSEGV seen when two threads shared one X connection."""
        import threading
        stop = threading.Event()
        errors = []

        def reader():
            try:
                while not stop.is_set():
                    self.b.clipboard_get()
                    time.sleep(0.002)
            except Exception as exc:      # pragma: no cover
                errors.append(exc)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        try:
            for i in range(40):
                payload = f"edgeflow stress {i}".encode()
                self.b.clipboard_set(payload)
                got = self.b.clipboard_get()
                if got and got != payload:
                    errors.append(AssertionError((i, got)))
                    break
        finally:
            stop.set()
            t.join(timeout=2.0)
        self.assertEqual(errors, [])

    def test_clipboard_roundtrip(self):
        payload = "edgeflow clipboard ✓".encode()
        self.b.clipboard_set(payload)
        time.sleep(0.05)
        self.assertEqual(self.b.clipboard_get(), payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
