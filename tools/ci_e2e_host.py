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


def check(name, ok, detail=""):
    RESULTS.append((name, "PASS" if ok else "FAIL"))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)


def skip(name, why):
    RESULTS.append((name, "SKIP"))
    print(f"SKIP {name}  ({why})", flush=True)


def pack(t, h=None, p=b""):
    h = dict(h or {}); h["t"] = t
    js = json.dumps(h).encode()
    return struct.pack(">IH", len(js) + len(p), len(js)) + js + p


class Tablet:
    def __init__(self, port, code, edge="left"):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.s.sendall(pack("ping"))
        self.buf, self.frames, self.lock = b"", [], threading.Lock()
        t, h = self._until(("challenge", "reject"))
        key = hashlib.sha256(b"edgeflow-pair-v1:" +
                             "".join(c for c in code if c.isalnum()).encode()).digest()
        proof = hmac.new(key, f"edgeflow-auth:{h['nonce']}:CI tablet".encode(),
                         hashlib.sha256).hexdigest()
        self.s.sendall(pack("auth", {"id": "ci-tab", "name": "CI tablet", "platform": "android",
                                     "w": 1920, "h": 1200, "edge": edge, "proof": proof}))
        t, h = self._until(("welcome", "reject"))
        self.ok = t == "welcome"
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


def main(binary):
    home = tempfile.mkdtemp(prefix="ef-e2e-")
    env = dict(os.environ, HOME=home, USERPROFILE=home, EDGEFLOW_TEST_ACCEPT_INJECTED="1")
    log_path = os.path.join(home, "host.log")
    app = subprocess.Popen([binary, "host"], env=env, stdout=open(log_path, "w"),
                           stderr=subprocess.STDOUT)
    try:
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


def run_checks(app, home, log_path):
    cfg_path = os.path.join(home, ".config", "edgeflow", "config.json")
    for _ in range(150):
        if os.path.exists(cfg_path) and "hosting on port" in open(log_path, errors="replace").read():
            break
        time.sleep(0.1)
    check("packaged host starts", app.poll() is None)
    code = json.load(open(cfg_path))["code"]

    # discovery
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(2)
    u.sendto(json.dumps({"edgeflow": "find", "v": 1}).encode(), ("127.0.0.1", 47820))
    try:
        reply = json.loads(u.recvfrom(2048)[0])
        check("tablet discovers the PC", reply.get("edgeflow") == "here", reply.get("name", ""))
    except socket.timeout:
        check("tablet discovers the PC", False, "no reply on UDP 47820")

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

    if sys.platform == "win32":
        move, key, pos, warp, w, h = win_input()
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
        key(0x41); key(0x41, False)                       # 'A'
        check("typing goes to the tablet", tab.wait(
            lambda f: f[0] == "in" and f[1].get("k") == "KEY_A", 3) is not None)
        for vk in (0xA2, 0xA4, 0x08):                     # LCtrl, LAlt, Backspace
            key(vk)
        for vk in (0x08, 0xA4, 0xA2):
            key(vk, False)
        check("Ctrl+Alt+Backspace brings the mouse back", tab.wait(ctl("leave"), 3) is not None)
        time.sleep(0.4)
        for vk in (0xA2, 0xA4, 0x31):                     # Ctrl+Alt+1
            key(vk)
        for vk in (0x31, 0xA4, 0xA2):
            key(vk, False)
        time.sleep(0.6)
        check("Ctrl+Alt+1 jumps to the tablet", tab.count(ctl("enter")) >= 2)
        tab.send("ctl", {"action": "release"})
        time.sleep(0.6)
        check("tablet 'Return cursor' brings it back", tab.count(ctl("leave")) >= 2)
    elif sys.platform == "darwin":
        log = open(log_path, errors="replace").read()
        skip("mouse crossing", "a CI Mac can't grant Accessibility/Input Monitoring")
        check("host asks for the macOS permissions it needs",
              "Accessibility" in log or "Input Monitoring" in log or "-> " in log)
    else:
        skip("mouse crossing", "covered by tests/test_x11_e2e.py")

    tab.send("ctl", {"action": "set_edge", "side": "top"})
    check("tablet can change its edge", tab.wait(
        lambda f: f[0] == "ctl" and f[1].get("action") == "layout" and f[1].get("side") == "top", 4)
        is not None)
    check("host still running at the end", app.poll() is None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
