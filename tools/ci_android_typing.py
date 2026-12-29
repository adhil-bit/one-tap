#!/usr/bin/env python3
"""Type on a real Android (emulator) from a real edgeflow PC.

    xvfb-run -a python3 tools/ci_android_typing.py edgeflow.apk typingtest.apk

This machine is the Ubuntu laptop: edgeflow's Agent with the X11 backend. The
keys are pressed on its X server, cross over with Ctrl+Alt+1 and arrive in the
edgeflow app on the emulator, which types into the typing test app. That app
reports the text its boxes really contain. Exits non-zero if a check fails.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from edgeflow.agent import Agent  # noqa: E402
from edgeflow.backends.x11 import X11Backend  # noqa: E402
from edgeflow.layout import Layout  # noqa: E402
from edgeflow.transport import PeerInfo  # noqa: E402

CODE = "482-913"
PKG, TEST = "dev.edgeflow.debug", "dev.edgeflow.typingtest"
SERVICE = f"{PKG}/dev.edgeflow.EdgeAccessibilityService"
LONG = "The quick brown fox jumps over the lazy dog 1234567890 times, OK? (yes!) "
RESULTS = []


def adb(*args, check=True):
    r = subprocess.run(["adb", *args], capture_output=True, text=True, timeout=180)
    if check and r.returncode:
        raise RuntimeError(f"adb {' '.join(args)}: {r.stdout}{r.stderr}")
    return r.stdout.strip()


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return bool(pred())


class Boxes:
    """What the typing test app says about its text boxes."""

    def __init__(self):
        self.text, self.at, self.focus, self.actions = {}, {}, "", []
        self.p = subprocess.Popen(["adb", "logcat", "-v", "raw", "-s", "EFTEST:I"],
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8")
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "box" in m:
                self.text[m["box"]] = m["text"]
            elif "at" in m:
                self.at[m["at"]] = (m["x"], m["y"])
            elif "focus" in m:
                self.focus = m["focus"]
            elif "action" in m:
                self.actions.append((m["action"], m["id"]))

    def center(self, name):
        x, y = self.at[name]
        if name.startswith("web_"):
            x, y = x + self.at["web"][0], y + self.at["web"][1]
        return x, y


SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))
SYMS = {" ": "space", "`": "grave", "-": "minus", "=": "equal", "[": "bracketleft",
        "]": "bracketright", "\\": "backslash", ";": "semicolon", "'": "apostrophe",
        ",": "comma", ".": "period", "/": "slash", "\n": "Return"}


class Keyboard:
    """The laptop's keyboard and mouse button: real X input from another client."""

    def __init__(self):
        self.d = X11Backend()

    def sym(self, name, down):
        x = self.d.xlib
        kc = x.XKeysymToKeycode(self.d.dpy, x.XStringToKeysym(name.encode()))
        assert kc, name
        self.d.xtst.XTestFakeKeyEvent(self.d.dpy, kc, down, 0)
        x.XFlush(self.d.dpy)

    def press(self, *names, gap=0.03):
        for n in names:
            self.sym(n, True)
            time.sleep(gap)
        for n in reversed(names):
            self.sym(n, False)
            time.sleep(gap)

    def type(self, text, gap=0.02):
        for ch in text:
            shift = ch.isupper() or ch in SHIFTED
            base = SHIFTED.get(ch, ch.lower())
            name = SYMS.get(base, base)
            if shift:
                self.sym("Shift_L", True)
            self.sym(name, True)
            time.sleep(gap / 2)
            self.sym(name, False)
            if shift:
                self.sym("Shift_L", False)
            time.sleep(gap / 2)

    def click(self):
        for down in (True, False):
            self.d.xtst.XTestFakeButtonEvent(self.d.dpy, 1, down, 0)
            self.d.xlib.XFlush(self.d.dpy)
            time.sleep(0.05)


def main(apk, test_apk):
    api = int(adb("shell", "getprop", "ro.build.version.sdk"))
    print(f"Android API {api}, {adb('shell', 'wm', 'size')}", flush=True)
    adb("logcat", "-c", check=False)
    adb("install", "-r", "-g", apk)
    adb("install", "-r", "-g", test_apk)
    adb("shell", "settings", "put", "secure", "enabled_accessibility_services", SERVICE)
    adb("shell", "settings", "put", "secure", "accessibility_enabled", "1")

    be = X11Backend()
    w, h = be.screen_size()
    host = Agent(PeerInfo("ci-pc", "CI laptop", "linux", w, h), be, CODE,
                 cert_dir=tempfile.mkdtemp())
    host._start_clip_watch = lambda broadcast: None
    host.start_host(Layout(w, h, cooldown=0.0))
    kb, box = Keyboard(), Boxes()

    adb("shell", f"am start -W -a android.intent.action.VIEW -d 'edgeflow://pair?h=10.0.2.2&c={CODE}&n=CI'")
    if not wait_for(lambda: host.ordered_peers(), 60):
        raise SystemExit("FAIL: the Android app never connected")
    if not wait_for(lambda: "Edge" in adb("shell", "dumpsys", "accessibility")
                    or "edgeflow" in adb("shell", "dumpsys", "accessibility"), 30):
        raise SystemExit("FAIL: the accessibility service didn't start")
    def open_test_app():
        box.focus, box.at = "", {}
        adb("shell", "am", "force-stop", TEST)
        box.text.clear()
        adb("shell", "am", "start", "-W", "-n", f"{TEST}/.MainActivity")
        ok = wait_for(lambda: "web_editor" in box.at and "multi" in box.at, 60)
        time.sleep(3)
        return ok

    if not open_test_app() and not wait_for(lambda: "web_editor" in box.at and "multi" in box.at, 60):
        raise SystemExit(f"FAIL: the typing test app didn't come up: {box.at}")

    # Ctrl+Alt+1 hands mouse and keyboard to the device
    kb.press("Control_L", "Alt_L", "1", gap=0.08)
    if not wait_for(lambda: host.remote is not None):
        raise SystemExit("FAIL: Ctrl+Alt+1 did not switch to the device")

    def check(name, ok, detail=""):
        RESULTS.append(ok)
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   {detail}"), flush=True)

    def tap(name):
        x, y = box.center(name)
        host.rpos = [float(x), float(y)]
        host._send_pos()
        time.sleep(0.25)
        kb.click()
        if not wait_for(lambda: box.focus == name, 5):
            check(f"{name}: tap focuses the box", False, f"focus is {box.focus!r}")
            return False
        time.sleep(1.2)              # the on-screen keyboard comes up
        return True

    def in_front():
        return TEST in adb("shell", "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")

    def expect(name, what, want, timeout=6.0):
        ok = wait_for(lambda: box.text.get(name, "") == want, timeout)
        time.sleep(0.4)              # and it must stay that way
        got = box.text.get(name, "")
        check(f"{name}: {what}", ok and got == want, f"want {want!r}, got {got!r}")

    def clear(name):
        kb.press("Control_L", "a")
        time.sleep(0.3)
        kb.press("BackSpace")
        ok = wait_for(lambda: box.text.get(name, "") in ("", "\n"), 4)
        for _ in range(0 if ok else len(box.text.get(name, "")) + 2):
            kb.press("BackSpace")
        time.sleep(0.8)
        if not in_front():
            check(f"{name}: select all + Backspace stays in the app", False,
                  adb("shell", "dumpsys window | grep mCurrentFocus"))
            open_test_app()
            tap(name)
        box.text[name] = ""

    modern = api >= 33
    for name in ("multi", "search", "password", "web_area", "web_password", "web_editor"):
        if name == "web_editor" and not modern:
            # rich-text page boxes (contenteditable) of the 2020 web view in this
            # image take no text from accessibility services; no other way in
            print("SKIP web_editor: not possible before Android 13 with an old web view")
            continue
        if not in_front():
            check(f"{name}: the app is still open", False)
            open_test_app()
        if not tap(name):
            continue
        web, secret = name.startswith("web_"), "password" in name
        kb.type("Hello, World! 123")
        expect(name, "letters, capitals and symbols", "Hello, World! 123")
        for _ in range(4):
            kb.press("BackSpace")
        expect(name, "Backspace", "Hello, World!")
        clear(name)
        kb.type(LONG, gap=0.004)     # far faster than anyone types
        expect(name, "fast typing loses nothing", LONG, 10)
        clear(name)
        kb.type("`-=[]\\;',./~!@#$%^&*()_+{}|:\"<>?")
        expect(name, "every symbol key", "`-=[]\\;',./~!@#$%^&*()_+{}|:\"<>?")
        clear(name)
        kb.press("Num_Lock")
        for k in ("KP_Home", "KP_Up", "KP_Prior", "KP_Add", "KP_Multiply", "KP_Subtract",
                  "KP_Divide", "KP_Delete", "KP_Insert"):
            kb.press(k)
        kb.press("Num_Lock")
        expect(name, "numpad", "789+*-/.0")
        clear(name)
        if modern or not (web or secret):
            kb.type("abcd")
            time.sleep(0.8)
            kb.press("Left")
            kb.press("Left")
            time.sleep(0.4)
            kb.type("X")
            expect(name, "arrow keys move the cursor", "abXcd")
            kb.press("Home")
            time.sleep(0.4)
            kb.type("1")
            time.sleep(0.8)
            kb.press("End")
            time.sleep(0.4)
            kb.type("2")
            expect(name, "Home and End", "1abXcd2")
            clear(name)
        if modern:
            kb.type("one two")
            time.sleep(0.5)
            for _ in range(3):
                kb.press("Shift_L", "Left")
            time.sleep(0.3)
            kb.type("six")
            expect(name, "Shift+arrows select, typing replaces", "one six")
            clear(name)
        if not secret and (modern or not web):
            kb.type("copy")
            time.sleep(0.8)
            kb.press("Control_L", "a")
            time.sleep(0.3)
            kb.press("Control_L", "c")
            time.sleep(0.5)
            kb.press("End")
            time.sleep(0.3)
            kb.press("Control_L", "v")
            expect(name, "Ctrl+A, Ctrl+C, Ctrl+V", "copycopy")
            clear(name)
        kb.press("Caps_Lock")
        kb.type("caps")
        kb.press("Caps_Lock")
        kb.type("off")
        expect(name, "Caps Lock", "CAPSoff")
        clear(name)
        if name in ("multi", "web_area"):
            kb.type("a\nb")
            expect(name, "Enter makes a new line", "a\nb")
        if name == "search":
            kb.type("find me")
            time.sleep(0.6)
            kb.press("Return")
            if api >= 30:
                check("search: Enter starts the search",
                      wait_for(lambda: ("search", 3 if modern else 0) in box.actions, 4), box.actions)
        if name == "multi" and modern:
            clear(name)
            kb.type("undo")
            time.sleep(1.0)
            kb.press("Control_L", "z")
            check("multi: Ctrl+Z undoes", wait_for(lambda: box.text.get(name) != "undo", 4),
                  box.text.get(name))

    out = os.environ.get("SHOT")
    if out:
        with open(out, "wb") as fh:
            subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=fh, timeout=60)
    # Esc and Win are what the viewer's Back and Home buttons send, too. With the
    # on-screen keyboard up the first Back only closes that.
    for key, what in (("Escape", "Back leaves the app"), ("Super_L", "Home leaves the app")):
        open_test_app()
        tap("multi")
        for _ in range(2 if key == "Escape" else 1):
            kb.press(key)
            time.sleep(1.5)
        check(what, wait_for(lambda: not in_front(), 5))

    kb.press("Control_L", "Alt_L", "BackSpace", gap=0.08)
    check("Ctrl+Alt+Backspace brings the keyboard back", wait_for(lambda: host.remote is None))
    crash = [l for l in adb("logcat", "-d", "-b", "crash", check=False).splitlines() if "edgeflow" in l]
    check("no crash in the app", not crash, crash[:4])
    host.stop()
    box.p.kill()
    bad = RESULTS.count(False)
    print(f"\n{len(RESULTS) - bad} of {len(RESULTS)} checks passed on Android API {api}")
    return 1 if bad else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main(*sys.argv[1:3])
    finally:
        sys.stdout.flush()
        os._exit(code)
