"""Host on a real X server (Xvfb in CI) with a plain-TCP 'phone', driven by
real X input. Catches what fake backends can't: the park warp being reported as
motion (pointer bounced home right after crossing), hotkeys while the pointer
is on this PC, and coming home from inside the grab loop (used to crash and
leave the mouse grabbed).

Run under a display:  xvfb-run -a python3 -m unittest tests.test_x11_e2e
"""
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from edgeflow import events as E  # noqa: E402

try:
    from edgeflow.backends.x11 import X11Backend
    HAVE_X = bool(os.environ.get("DISPLAY"))
except Exception:  # noqa: BLE001
    HAVE_X = False


def wait_for(pred, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.03)
    return False


@unittest.skipUnless(HAVE_X, "needs an X display (xvfb-run)")
class TestX11EndToEnd(unittest.TestCase):
    def setUp(self):
        from edgeflow import transport
        from edgeflow.agent import Agent
        from edgeflow.layout import Layout
        from edgeflow.transport import PeerInfo
        self.tmp = tempfile.mkdtemp(prefix="edgeflow-x11e2e-")
        self.be = X11Backend()
        self.w, self.h = self.be.screen_size()
        self.host = Agent(PeerInfo("h1", "desk", "linux", self.w, self.h), self.be,
                          "482-913", port=0, cert_dir=self.tmp)
        self.host._start_clip_watch = lambda broadcast: None
        self.host._start_beacon = lambda port: None
        port = self.host.start_host(Layout(self.w, self.h, cooldown=0.0))
        self.frames = []
        self.phone = transport.connect("127.0.0.1", port, "482-913",
                                       PeerInfo("t1", "tab", "android", 2136, 3200, "left"),
                                       use_tls=False)
        self.phone.on_msg = lambda c, m: self.frames.append(m)
        self.phone.start()
        self.assertTrue(wait_for(lambda: "left" in self.host.layout.devices()))
        self.drv = X11Backend()          # a separate client injecting input

    def tearDown(self):
        self.phone.close()
        self.host.stop()

    def actions(self, name):
        return [m for m in self.frames if m.type == "ctl" and m.get("action") == name]

    def cross_left(self):
        for x in (40, 20, 5, 0):
            self.drv.warp(x, self.h // 2)
            time.sleep(0.06)
        self.assertTrue(wait_for(lambda: self.host.remote is not None), "never crossed")

    def keys(self, *names):
        for k in names:
            self.drv.inject(E.key(k, True)); time.sleep(0.04)
        for k in reversed(names):
            self.drv.inject(E.key(k, False)); time.sleep(0.04)

    def got_key(self, name):
        return any(m.type == "in" and m.get("k") == name for m in self.frames)

    def tap_sym(self, sym):
        """Press a real key by its X name (the driver's own table may lack it)."""
        x = self.drv.xlib
        kc = x.XKeysymToKeycode(self.drv.dpy, x.XStringToKeysym(sym.encode()))
        self.assertTrue(kc, sym)
        for down in (True, False):
            self.drv.xtst.XTestFakeKeyEvent(self.drv.dpy, kc, down, 0)
            x.XFlush(self.drv.dpy)
            time.sleep(0.04)

    def test_keyboard_follows_after_the_switch_shortcut(self):
        """Ctrl+Alt+1 moved the mouse to the tablet but not the keyboard: the
        shortcut's own key grab was still active, so XGrabKeyboard was refused
        and never tried again."""
        self.keys("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_1")
        self.assertTrue(wait_for(lambda: self.host.remote is not None))
        # Without a window manager keys reach the root window even when the grab
        # was refused, so look at the grab itself and not only at the keys.
        self.assertTrue(wait_for(lambda: self.be._grabbing, 2),
                        "the keyboard was never grabbed: keys stay on the PC")
        self.keys("KEY_A")
        self.assertTrue(wait_for(lambda: self.got_key("KEY_A"), 2), "keyboard stayed on the PC")

    def test_numpad_and_right_alt_reach_the_device(self):
        self.cross_left()
        time.sleep(0.3)
        for sym, want in (("KP_Enter", "KEY_ENTER"), ("KP_Add", "KEY_KPPLUS"),
                          ("KP_Multiply", "KEY_KPASTERISK"), ("KP_Subtract", "KEY_MINUS"),
                          ("KP_Divide", "KEY_SLASH"), ("KP_Home", "KEY_HOME"),
                          ("Alt_R", "KEY_RIGHTALT")):
            self.tap_sym(sym)
            self.assertTrue(wait_for(lambda: self.got_key(want), 2), f"{sym} was dropped")
        self.tap_sym("Num_Lock")
        try:
            self.tap_sym("KP_Home")          # the 7 key
            self.assertTrue(wait_for(lambda: self.got_key("KEY_7"), 2), "numpad 7 was dropped")
        finally:
            self.tap_sym("Num_Lock")

    def test_crossing_sticks_and_input_flows(self):
        self.cross_left()
        time.sleep(0.4)
        self.assertIsNotNone(self.host.remote, "pointer bounced home after crossing")
        self.assertEqual(len(self.actions("leave")), 0)
        for i in range(5):
            self.drv.warp(self.w // 2 - 8 * (i + 1), self.h // 2)
            time.sleep(0.03)
        self.keys("KEY_A")
        self.assertTrue(wait_for(lambda: any(
            m.type == "in" and m.get("k") == "KEY_A" for m in self.frames)))
        # the laptop's own pointer stays frozen in the middle while on the tablet
        time.sleep(0.2)
        cx, cy = self.w // 2, self.h // 2
        px, py = self.drv.pointer()
        self.assertLessEqual(abs(px - cx) + abs(py - cy), 2,
                             f"laptop cursor wandered to {(px, py)}")
        self.assertTrue(self.be._cursor_hidden or self.be._xfixes is False,
                        "laptop cursor not hidden")

    def test_hotkeys_and_coming_home(self):
        self.cross_left()
        self.keys("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_BACKSPACE")
        self.assertTrue(wait_for(lambda: self.host.remote is None), "Ctrl+Alt+Backspace")
        time.sleep(0.3)
        # hotkey while the pointer is on this PC
        self.keys("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_1")
        self.assertTrue(wait_for(lambda: self.host.remote is not None), "Ctrl+Alt+1")
        # push back right across the tablet: home again
        for _ in range(120):
            px, py = self.drv.pointer()
            self.drv.warp(px + 25, py)
            time.sleep(0.015)
            if self.host.remote is None:
                break
        self.assertTrue(wait_for(lambda: self.host.remote is None), "push back")
        # nothing left grabbed: another client can take the pointer
        probe = X11Backend()
        self.assertTrue(probe.grab_input(lambda *a: None), "mouse/keyboard still grabbed")
        probe.release_input()


if __name__ == "__main__":
    unittest.main(verbosity=2)
