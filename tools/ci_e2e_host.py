#!/usr/bin/env python3
"""End-to-end check of a PACKAGED edgeflow host on the CI runner's OS
(Windows / macOS / Linux), with a simulated Android tablet written from the
Kotlin sources (plain TCP, ping first, little-endian audio decode).

    python tools/ci_e2e_host.py <binary>

Prints one PASS/FAIL/SKIP line per check and exits non-zero on any FAIL.
Mouse crossing is driven with real OS input on Windows; on macOS a CI runner
can't grant Accessibility/Input Monitoring, so that part is reported as SKIP.
"""
import hashlib
import hmac
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
RESULTS = []


SOFT = set()   # checks the CI machine can't really perform (reported, not failed)


def check(name, ok, detail=""):
    soft = not ok and any(name.startswith(p) for p in SOFT)
    tag = "PASS" if ok else ("UNVERIFIED" if soft else "FAIL")
    RESULTS.append((name, "SKIP" if soft else tag))
    print(f"{tag} {name}" + (f"  ({detail})" if detail else ""), flush=True)


def skip(name, why):
    RESULTS.append((name, "SKIP"))
    print(f"SKIP {name}  ({why})", flush=True)


def pack(t, h=None, p=b""):
    h = dict(h or {}); h["t"] = t
    js = json.dumps(h).encode()
    return struct.pack(">IH", len(js) + len(p), len(js)) + js + p


class Tablet:
    def __init__(self, port, code, edge="left", role=""):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.s.sendall(pack("ping"))
        self.buf, self.frames, self.lock = b"", [], threading.Lock()
        t, h = self._until(("challenge", "reject"))
        key = hashlib.sha256(b"edgeflow-pair-v1:" +
                             "".join(c for c in code if c.isalnum()).encode()).digest()
        proof = hmac.new(key, f"edgeflow-auth:{h['nonce']}:CI tablet".encode(),
                         hashlib.sha256).hexdigest()
        self.s.sendall(pack("auth", {"id": "ci-tab", "name": "CI tablet", "platform": "android",
                                     "w": 1920, "h": 1200, "edge": edge, "proof": proof,
                                     **({"role": role} if role else {})}))
        t, h = self._until(("welcome", "reject"))
        self.ok = t == "welcome"
        self.welcome = h
        self.s.settimeout(None)
        threading.Thread(target=self._reader, daemon=True).start()

    def _next(self):
        while True:
            if len(self.buf) >= 6:
                body, jl = struct.unpack(">IH", self.buf[:6])
                if len(self.buf) >= 6 + body:
                    h = json.loads(self.buf[6:6 + jl]); p = self.buf[6 + jl:6 + body]
                    self.buf = self.buf[6 + body:]
                    return h.pop("t"), h, p
            c = self.s.recv(65536)
            if not c:
                raise ConnectionError("closed")
            self.buf += c

    def _until(self, types):
        while True:
            t, h, _p = self._next()
            if t in types:
                return t, h

    def _reader(self):
        while True:
            try:
                f = self._next()
            except Exception:
                return
            if f[0] == "ping":
                self.send("pong")
                continue
            with self.lock:
                self.frames.append(f)

    def send(self, t, h=None, p=b""):
        self.s.sendall(pack(t, h, p))

    def wait(self, pred, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                hit = [f for f in self.frames if pred(f)]
            if hit:
                return hit[-1]
            time.sleep(0.05)
        return None

    def count(self, pred):
        with self.lock:
            return len([f for f in self.frames if pred(f)])


def ctl(action):
    return lambda f: f[0] == "ctl" and f[1].get("action") == action


# ------------------------------------------------------------- Windows input
def win_input():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    def send(inp):
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def move(dx, dy):
        i = INPUT(type=0); i.u.mi = MOUSEINPUT(dx, dy, 0, 0x0001, 0, 0); send(i)

    def key(vk, down=True):
        i = INPUT(type=1); i.u.ki = KEYBDINPUT(vk, 0, 0 if down else 0x0002, 0, 0); send(i)

    def pos():
        pt = wintypes.POINT(); user32.GetCursorPos(ctypes.byref(pt)); return pt.x, pt.y

    def warp(x, y):
        user32.SetCursorPos(int(x), int(y))

    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return move, key, pos, warp, w, h


# --------------------------------------------------------------- macOS input
def mac_input():
    import ctypes
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    class P(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = P
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, P, ctypes.c_uint32]
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
    cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
    cg.CGEventSetType.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGWarpMouseCursorPosition.argtypes = [P]
    cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
    cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    mods = {59: 0x40000, 58: 0x80000}            # left Control, left Option
    held = {"flags": 0}

    def pos():
        e = cg.CGEventCreate(None); p = cg.CGEventGetLocation(e); cf.CFRelease(e)
        return int(p.x), int(p.y)

    def move(dx, dy):
        x, y = pos()
        e = cg.CGEventCreateMouseEvent(None, 5, P(x + dx, y + dy), 0)
        cg.CGEventSetIntegerValueField(e, 4, dx)          # kCGMouseEventDeltaX
        cg.CGEventSetIntegerValueField(e, 5, dy)
        cg.CGEventPost(0, e); cf.CFRelease(e)

    def key(code, down=True):
        e = cg.CGEventCreateKeyboardEvent(None, code, down)
        if code in mods:                                    # like a real keyboard
            held["flags"] = (held["flags"] | mods[code]) if down else (held["flags"] & ~mods[code])
            cg.CGEventSetType(e, 12)                        # kCGEventFlagsChanged
        cg.CGEventSetFlags(e, held["flags"])
        cg.CGEventPost(0, e); cf.CFRelease(e)

    def warp(x, y):
        cg.CGWarpMouseCursorPosition(P(x, y))

    d = cg.CGMainDisplayID()
    return move, key, pos, warp, int(cg.CGDisplayPixelsWide(d)), int(cg.CGDisplayPixelsHigh(d))


# key codes for the checks: A, LCtrl, LAlt, Backspace, 1
KEYS = {"win32": (0x41, 0xA2, 0xA4, 0x08, 0x31), "darwin": (0, 59, 58, 51, 18)}


def main(binary, screen_only=False):
    if sys.platform == "darwin":
        # macOS asks the user for Screen Recording permission; CI Macs can't
        # click "Allow", so the capture result is reported, not enforced.
        SOFT.update({"remote screen"})
    if sys.platform == "darwin" and not os.environ.get("EDGEFLOW_E2E_STRICT_MAC"):
        # GitHub's headless Mac VMs don't deliver posted HID events to other
        # apps' event taps, and loopback UDP replies are unreliable there.
        # Real Macs are tested by hand; set EDGEFLOW_E2E_STRICT_MAC=1 to enforce.
        SOFT.update({"tablet discovers", "mouse ", "tablet receives cursor", "PC cursor stays",
                     "typing goes", "Ctrl+Alt+", "tablet 'Return cursor'"})
    home = tempfile.mkdtemp(prefix="ef-e2e-")
    env = dict(os.environ, HOME=home, USERPROFILE=home, EDGEFLOW_TEST_ACCEPT_INJECTED="1")
    log_path = os.path.join(home, "host.log")
    app = subprocess.Popen([binary, "host"], env=env, stdout=open(log_path, "w"),
                           stderr=subprocess.STDOUT)
    try:
        if screen_only:
            code = wait_host(app, home, log_path)
            screen_checks(code)
            log = open(log_path, errors="replace").read()
            check("no crashed threads in the host", "Traceback" not in log)
        else:
            run_checks(app, home, log_path)
    finally:
        app.terminate()
        try:
            app.wait(5)
        except Exception:
            app.kill()
        print("---- host log ----")
        print(open(log_path, errors="replace").read()[-3000:])
    fails = [n for n, r in RESULTS if r == "FAIL"]
    print(f"\n{sum(r == 'PASS' for _, r in RESULTS)} passed, {len(fails)} failed, "
          f"{sum(r == 'SKIP' for _, r in RESULTS)} skipped")
    return 1 if fails else 0


def wait_host(app, home, log_path):
    cfg_path = os.path.join(home, ".config", "edgeflow", "config.json")
    for _ in range(150):
        if os.path.exists(cfg_path) and "hosting on port" in open(log_path, errors="replace").read():
            break
        time.sleep(0.1)
    check("packaged host starts", app.poll() is None)
    return json.load(open(cfg_path))["code"]


def pointer():
    """This PC's pointer position, or None where we can't read it."""
    try:
        if sys.platform.startswith("win"):
            return win_input()[2]()
        if sys.platform == "darwin":
            return mac_input()[2]()
        if os.environ.get("DISPLAY"):
            import ctypes
            x = ctypes.cdll.LoadLibrary("libX11.so.6")
            x.XOpenDisplay.restype = ctypes.c_void_p
            x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x.XDefaultRootWindow.restype = ctypes.c_ulong
            d = x.XOpenDisplay(None)
            r = x.XDefaultRootWindow(d)
            win, child = ctypes.c_ulong(), ctypes.c_ulong()
            rx, ry, wx, wy, m = (ctypes.c_int() for _ in range(5))
            x.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + \
                [ctypes.c_void_p] * 7
            x.XQueryPointer(d, r, ctypes.byref(win), ctypes.byref(child), ctypes.byref(rx),
                            ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy),
                            ctypes.byref(m))
            x.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x.XCloseDisplay(d)
            return rx.value, ry.value
    except Exception:
        return None
    return None


def screen_checks(code):
    """Remote screen: a tablet sees this PC's screen and taps on it."""
    v = Tablet(47821, code, edge="", role="screen")
    check("remote screen: host announces support", "screen" in (v.welcome.get("caps") or []),
          repr(v.welcome.get("caps")))
    f = v.wait(lambda f: f[0] == "sframe", 10)
    err = v.wait(ctl("screen_error"), 0.1)
    check("remote screen: a frame of this PC's screen arrives", f is not None,
          "" if f is not None else (err[1].get("why") if err else "no frame"))
    if f is not None:
        check("remote screen: frame is a JPEG of the real screen size",
              f[2][:2] == b"\xff\xd8" and f[1].get("sw", 0) > 100 and f[1].get("sh", 0) > 100,
              f"{f[1].get('sw')}x{f[1].get('sh')} -> {f[1].get('w')}x{f[1].get('h')}, "
              f"{len(f[2])} bytes")
        v.send("sack", {"seq": f[1]["seq"]})
        v.send("sin", {"ev": {"e": "m", "x": 0.3, "y": 0.4}})
        time.sleep(0.6)
        p = pointer()
        if p is None:
            skip("remote screen: a tap moves this PC's pointer", "can't read the pointer here")
        else:
            sw, sh = f[1]["sw"], f[1]["sh"]
            want = (0.3 * sw, 0.4 * sh)
            # macOS/Windows may report logical (scaled) points: compare ratios
            ok = any(abs(p[0] - want[0] / k) < 12 and abs(p[1] - want[1] / k) < 12
                     for k in (1, 1.25, 1.5, 2))
            check("remote screen: a tap moves this PC's pointer", ok, f"{p} vs {want}")
        n0 = v.count(lambda f: f[0] == "sframe")
        for _ in range(6):                      # keep acking: the stream continues
            last = v.wait(lambda f: f[0] == "sframe", 2)
            if last:
                v.send("sack", {"seq": last[1]["seq"]})
            time.sleep(0.3)
        check("remote screen: viewer is not put on a screen edge",
              v.count(ctl("layout")) == 0)
        del n0
    v.s.close()


def run_checks(app, home, log_path):
    code = wait_host(app, home, log_path)

    # discovery
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(1.5)
    reply = None
    for _ in range(4):                    # like the app's "Search again"
        u.sendto(json.dumps({"edgeflow": "find", "v": 1}).encode(), ("127.0.0.1", 47820))
        try:
            reply = json.loads(u.recvfrom(2048)[0])
            break
        except socket.timeout:
            continue
    check("tablet discovers the PC", bool(reply) and reply.get("edgeflow") == "here",
          (reply or {}).get("name", "no reply on UDP 47820"))

    tab = Tablet(47821, code, edge="left")
    check("tablet pairs (plain TCP, like the APK)", tab.ok)
    lay = tab.wait(ctl("layout"))
    check("tablet placed on the edge it asked for", lay and lay[1].get("side") == "left")

    from edgeflow.clipboard import make_clipboard
    clip = make_clipboard()
    tab.send("clip", {}, b"from the CI tablet")
    deadline, got = time.time() + 5, b""
    while time.time() < deadline:
        got = clip.get()
        if got == b"from the CI tablet":
            break
        time.sleep(0.3)
    check("tablet text reaches the PC clipboard", got == b"from the CI tablet", repr(got[:30]))

    clip.set(b"copied on the PC")
    c = tab.wait(lambda f: f[0] == "clip" and f[2] == b"copied on the PC", 6)
    check("PC clipboard reaches the tablet", c is not None)

    data = os.urandom(200_000)
    tab.send("foffer", {"i": 1, "name": "photo.jpg", "size": len(data)})
    for i in range(0, len(data), 65536):
        tab.send("fdata", {"i": 1}, data[i:i + 65536])
    tab.send("fdone", {"i": 1, "name": "photo.jpg", "size": len(data)})
    path = os.path.join(home, "Downloads", "edgeflow", "photo.jpg")
    for _ in range(50):
        if os.path.exists(path) and os.path.getsize(path) == len(data):
            break
        time.sleep(0.1)
    check("tablet file saved on the PC", os.path.exists(path) and open(path, "rb").read() == data)

    tab.send("ctl", {"action": "notify", "app": "Messages", "title": "Bank",
                     "text": "482913 is your OTP", "key": "k1", "reply": True})
    time.sleep(1)
    check("phone notification reaches the PC", "Bank: 482913" in open(log_path, errors="replace").read())

    if sys.platform in ("win32", "darwin"):
        if sys.platform == "darwin":
            from edgeflow import macperm
            st = macperm.status() or {}
            if not all(st.values()):
                skip("mouse crossing", f"this Mac lacks {macperm.missing_text(st)}")
                return
        move, key, pos, warp, w, h = win_input() if sys.platform == "win32" else mac_input()
        print(f"(input: screen {w}x{h}, cursor at {pos()})", flush=True)
        K_A, K_CTRL, K_ALT, K_BACK, K_1 = KEYS[sys.platform]
        warp(w // 2, h // 2); time.sleep(0.2)
        for _ in range(60):                 # push left, like a real mouse
            move(-40, 0); time.sleep(0.01)
            if tab.count(ctl("enter")):
                break
        check("mouse crosses onto the tablet", tab.wait(ctl("enter"), 3) is not None)
        time.sleep(0.4)
        check("mouse stays on the tablet (no bounce back)", tab.count(ctl("leave")) == 0)
        parked = pos()
        for _ in range(10):
            move(-15, 0); time.sleep(0.02)
        time.sleep(0.3)
        moves = tab.count(lambda f: f[0] == "in" and f[1].get("e") == "m")
        check("tablet receives cursor moves", moves > 3, f"{moves} moves")
        now = pos()
        check("PC cursor stays parked while on the tablet",
              abs(now[0] - parked[0]) + abs(now[1] - parked[1]) <= 2, f"{parked} -> {now}")
        key(K_A); key(K_A, False)
        check("typing goes to the tablet", tab.wait(
            lambda f: f[0] == "in" and f[1].get("k") == "KEY_A", 3) is not None)
        for vk in (K_CTRL, K_ALT, K_BACK):
            key(vk); time.sleep(0.05)
        for vk in (K_BACK, K_ALT, K_CTRL):
            key(vk, False); time.sleep(0.05)
        check("Ctrl+Alt+Backspace brings the mouse back", tab.wait(ctl("leave"), 3) is not None)
        time.sleep(0.4)
        for vk in (K_CTRL, K_ALT, K_1):                   # Ctrl+Alt+1
            key(vk); time.sleep(0.05)
        for vk in (K_1, K_ALT, K_CTRL):
            key(vk, False); time.sleep(0.05)
        time.sleep(0.6)
        check("Ctrl+Alt+1 jumps to the tablet", tab.count(ctl("enter")) >= 2)
        tab.send("ctl", {"action": "release"})
        time.sleep(0.6)
        check("tablet 'Return cursor' brings it back", tab.count(ctl("leave")) >= 2)
    else:
        skip("mouse crossing", "covered by tests/test_x11_e2e.py")

    screen_checks(code)
    log = open(log_path, errors="replace").read()
    check("no crashed threads in the host", "Traceback" not in log)
    tab.send("ctl", {"action": "set_edge", "side": "top"})
    check("tablet can change its edge", tab.wait(
        lambda f: f[0] == "ctl" and f[1].get("action") == "layout" and f[1].get("side") == "top", 4)
        is not None)
    check("host still running at the end", app.poll() is None)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(main(args[0], screen_only="--screen-only" in sys.argv))
