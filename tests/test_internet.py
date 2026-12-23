"""Internet access (internet.py + web/*): see and control the PC from a browser.

Unit checks run everywhere. The end-to-end checks need Chrome/Chromium, an X
display and Playwright: the PC side is a real edgeflow Agent whose browser
captures the screen, the signaling server is tools/peerjs_mock.py, and the
viewer is web/index.html in a second (headless) Chrome.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from edgeflow import events as E  # noqa: E402
from edgeflow import internet as I  # noqa: E402
from edgeflow import protocol as P  # noqa: E402
from edgeflow import wsock  # noqa: E402
from edgeflow.agent import Agent  # noqa: E402
from edgeflow.backends.base import FakeBackend  # noqa: E402
from edgeflow.layout import Layout  # noqa: E402
from edgeflow.transport import PeerInfo  # noqa: E402
from peerjs_mock import MockMqtt, MockNtfy, MockPeerServer  # noqa: E402
from android_bridge_mock import MockAndroidBridge  # noqa: E402

CHROME = os.environ.get("EDGEFLOW_BROWSER") or I.find_browser()
try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None
CODE = "482-913"
PC_ID = "482913117"


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


class TestHelpers(unittest.TestCase):
    def test_ids(self):
        for _ in range(50):
            i = I.new_id()
            self.assertEqual(len(i), 9)
            self.assertNotEqual(i[0], "0")
        self.assertEqual(I.pretty_id("482913117"), "482 913 117")

    def test_ice_servers(self):
        self.assertTrue(all("turn" not in json.dumps(s) for s in I.ice_servers({})))
        ice = I.ice_servers({"turn_url": "turn:a:80, turns:a:443?transport=tcp",
                             "turn_user": "u", "turn_pass": "p"})
        self.assertEqual(ice[-1], {"urls": ["turn:a:80", "turns:a:443?transport=tcp"],
                                   "username": "u", "credential": "p"})
        self.assertEqual(I.ice_servers({"internet_stun": False}), [])

    def test_browser_args(self):
        args = I.browser_args("/usr/bin/google-chrome", "http://127.0.0.1:1/host.html?t=x",
                              "Entire screen", (1920, 1080))
        self.assertIn("--auto-select-desktop-capture-source=Entire screen", args)
        self.assertIn("--app=http://127.0.0.1:1/host.html?t=x", args)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in args))
        self.assertIn("--password-store=basic", args)   # no keyring prompt on Ubuntu
        snap = I.browser_args("/snap/bin/chromium", "u", "Entire screen")
        self.assertIn("snap/chromium/common", [a for a in snap if "user-data-dir" in a][0])

    def test_browser_override(self):
        old = os.environ.get("EDGEFLOW_BROWSER")
        os.environ["EDGEFLOW_BROWSER"] = "/no/such/browser"
        try:
            self.assertIsNone(I.find_browser())
        finally:
            if old is None:
                del os.environ["EDGEFLOW_BROWSER"]
            else:
                os.environ["EDGEFLOW_BROWSER"] = old

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_js_crypto_matches_python(self):
        js = ("const EF=require(%r);const k=EF.pairingKey('482-913');"
              "console.log(Buffer.from(k).toString('hex'));"
              "console.log(EF.proof(k,'edgeflow-web-offer:','v=0\\r\\nö'));"
              % os.path.join(ROOT, "edgeflow", "web", "common.js"))
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                             timeout=20).stdout.split()
        import hashlib
        import hmac
        k = P.pairing_key("482-913")
        self.assertEqual(out[0], k.hex())
        self.assertEqual(out[1], hmac.new(k, "edgeflow-web-offer:v=0\r\nö".encode(),
                                          hashlib.sha256).hexdigest())

    def test_web_files_are_packaged(self):
        for f in ("index.html", "host.html", "common.js"):
            self.assertTrue(os.path.exists(os.path.join(I.WEB_DIR, f)), f)


class TestMockSignaling(unittest.TestCase):
    """The stand-in behaves like peerjs-server (relay, src, ID-TAKEN, EXPIRE)."""

    def setUp(self):
        self.srv = MockPeerServer().start()

    def tearDown(self):
        self.srv.stop()

    def ws(self, pid, token="t1"):
        w = wsock.connect("127.0.0.1", self.srv.port, f"/peerjs?key=peerjs&id={pid}&token={token}")
        return w, json.loads(w.recv())

    def test_relay_and_errors(self):
        a, first = self.ws("a")
        self.assertEqual(first["type"], "OPEN")
        b, _ = self.ws("b")
        a.send(json.dumps({"type": "OFFER", "dst": "b", "src": "spoofed", "payload": {"x": 1}}))
        got = json.loads(b.recv())
        self.assertEqual((got["type"], got["src"], got["payload"]), ("OFFER", "a", {"x": 1}))
        _dup, taken = self.ws("a", token="other")
        self.assertEqual(taken["type"], "ID-TAKEN")
        a.send(json.dumps({"type": "OFFER", "dst": "nobody", "payload": {}}))
        a.sock.settimeout(9)
        exp = json.loads(a.recv())
        self.assertEqual((exp["type"], exp["src"]), ("EXPIRE", "nobody"))


class TestBridgeSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.be = FakeBackend()
        self.agent = Agent(PeerInfo("h", "pc", "linux", 1920, 1080), self.be, CODE, port=0,
                           cert_dir=self.tmp)
        self.host = I.InternetHost(self.agent, {"internet_id": PC_ID})
        # bridge only: no browser
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        self.host._srv = srv
        self.host.port = srv.getsockname()[1]
        import threading
        threading.Thread(target=self.host._accept, daemon=True).start()

    def tearDown(self):
        self.host._stop.set()
        self.host._srv.close()

    def raw(self, path, origin):
        s = socket.create_connection(("127.0.0.1", self.host.port), timeout=3)
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Origin: {origin}\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = s.recv(200)
        s.close()
        return head.split(b"\r\n")[0]

    def test_bridge_needs_token_and_local_origin(self):
        good = f"http://127.0.0.1:{self.host.port}"
        self.assertIn(b"403", self.raw("/ws?t=wrong", good))
        self.assertIn(b"403", self.raw(f"/ws?t={self.host.token}", "https://evil.example"))
        self.assertIn(b"101", self.raw(f"/ws?t={self.host.token}", good))

    def test_only_web_files_are_served(self):
        s = socket.create_connection(("127.0.0.1", self.host.port), timeout=3)
        s.sendall(b"GET /../../etc/passwd HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertIn(b"404", s.recv(100))
        s.close()
        s = socket.create_connection(("127.0.0.1", self.host.port), timeout=3)
        s.sendall(b"GET /common.js HTTP/1.1\r\nHost: x\r\n\r\n")
        data = b""
        while True:
            c = s.recv(65536)
            if not c:
                break
            data += c
        self.assertIn(b"200 OK", data[:20])
        self.assertIn(b"pairingKey", data)


@unittest.skipUnless(CHROME and sync_playwright and os.environ.get("DISPLAY")
                     and sys.platform.startswith("linux"), "needs Chrome, Playwright and X")
class TestInternetEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["EDGEFLOW_BROWSER"] = CHROME
        cls.tmp = tempfile.mkdtemp(prefix="ef-inet-")
        os.environ["HOME"] = cls.tmp                     # own browser profile
        cls.sig = MockPeerServer().start()
        cls.ntfy = MockNtfy().start()
        cls.mqtt = MockMqtt().start()
        cls.be = FakeBackend(1920, 1080)
        cls.agent = Agent(PeerInfo("h", "ubuntu-laptop", "linux", 1920, 1080), cls.be, CODE,
                          port=0, cert_dir=cls.tmp)
        cls.agent._start_beacon = lambda p: None
        cls.agent._start_clip_watch = lambda broadcast: None
        cls.agent.start_host(Layout(1920, 1080))
        cls.host = cls.agent.start_internet(
            {"internet_id": PC_ID, "internet_stun": False,
             "ntfy_url": f"http://127.0.0.1:{cls.ntfy.port}", "mqtt_urls": [cls.mqtt.url]},
            signal={"host": "127.0.0.1", "port": cls.sig.port, "path": "/", "secure": False,
                    "key": "peerjs"})
        assert wait_for(lambda: cls.host.state == "online", 30), (cls.host.state, cls.host.message)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, headless=True,
                                             args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.agent.stop()
        cls.sig.stop()
        cls.ntfy.stop()
        cls.mqtt.stop()

    def setUp(self):
        self.agent.set_screen_mode("control")
        self.be.injected.clear()

    def open(self, code=CODE, pc_id=PC_ID, touch=False, via="peerjs,ntfy,mqtt"):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 720}, has_touch=touch,
                                       is_mobile=touch)
        pg = ctx.new_page()
        self.addCleanup(ctx.close)
        pg.goto(f"file://{I.WEB_DIR}/index.html#id={pc_id}&code={code}"
                f"&signal=ws://127.0.0.1:{self.sig.port}&ntfy=http://127.0.0.1:{self.ntfy.port}"
                f"&mqtt={self.mqtt.url}&via={via}&ice=none&auto=1")
        return pg

    def live(self, pg):
        pg.wait_for_function("window.__ef && window.__ef.live", timeout=25000)
        pg.wait_for_function("document.getElementById('video').videoWidth > 0", timeout=15000)

    def test_screen_arrives_and_mouse_keys_text_control_the_pc(self):
        pg = self.open()
        self.live(pg)
        self.assertEqual(pg.evaluate("[video.videoWidth > 100, video.videoHeight > 100]"),
                         [True, True])
        self.assertIn("ubuntu-laptop", pg.inner_text("#pill"))
        self.assertTrue(wait_for(lambda: self.agent.screen_viewers(), 5))
        self.assertEqual(self.agent.screen_viewers()[0]["via"], "internet")
        # real mouse events on the page (the video fills the 1280x720 viewport)
        pg.mouse.move(320, 540)
        pg.mouse.down()
        pg.mouse.up()
        pg.mouse.wheel(0, 300)
        pg.keyboard.press("Escape")
        pg.evaluate("window.__ef.sendText('Hi!')")
        self.assertTrue(wait_for(lambda: "KEY_1" in self.be.injected_text(), 5))
        kinds = {e.kind for e in self.be.injected}
        self.assertTrue({"m", "b", "s", "k"} <= kinds, kinds)
        # 320/1280 of the width -> a quarter of the PC screen
        self.assertTrue(abs(self.be.x - 480) < 8 and abs(self.be.y - 810) < 8,
                        (self.be.x, self.be.y))
        self.assertIn("KEY_ESC", self.be.injected_text())
        scrolls = [e for e in self.be.injected if e.kind == "s"]
        self.assertTrue(scrolls and scrolls[0].sy > 0)

    def test_touch_tap_clicks_and_hold_right_clicks(self):
        pg = self.open(touch=True)
        self.live(pg)
        pg.touchscreen.tap(640, 360)
        self.assertTrue(wait_for(lambda: any(e.kind == "b" and e.btn == 1 for e in self.be.injected)))
        self.assertTrue(abs(self.be.x - 960) < 8 and abs(self.be.y - 540) < 8)
        self.be.injected.clear()
        pg.evaluate("""() => {
            const el = document.getElementById('session');
            const t = new Touch({identifier: 1, target: el, clientX: 200, clientY: 200});
            el.dispatchEvent(new TouchEvent('touchstart', {touches: [t], changedTouches: [t],
                                                           bubbles: true, cancelable: true}));
            setTimeout(() => el.dispatchEvent(new TouchEvent('touchend', {touches: [],
                changedTouches: [t], bubbles: true, cancelable: true})), 800);
        }""")
        self.assertTrue(wait_for(lambda: any(e.kind == "b" and e.btn == 3 for e in self.be.injected), 4))

    def test_each_introduction_service_works_alone(self):
        """PeerJS, ntfy.sh or the MQTT brokers can be down: any one is enough."""
        for via in ("peerjs", "ntfy", "mqtt"):
            pg = self.open(via=via)
            self.live(pg)
            log = pg.evaluate("window.__ef.sigLog")
            self.assertTrue(all(l.startswith(via) for l in log), log)
            pg.close()          # leaving the page frees the PC's slot at once
            self.assertTrue(wait_for(lambda: not self.agent.screen_viewers(), 8),
                            self.agent.screen_viewers())
        # the ntfy messages fit its 4 kB limit
        sizes = [len(b) for _t, b in self.ntfy.published]
        self.assertTrue(sizes and max(sizes) < 4096, sizes)

    def test_offer_sent_every_way_is_answered_once_on_every_way(self):
        """The PC handles the first copy of the offer only, but answers on all
        three routes: on mobile data one route can work in one direction only."""
        n0 = len([m for m in self.sig.log if m["type"] == "ANSWER"])
        k0, q0 = len(self.ntfy.published), len(self.mqtt.published)
        pg = self.open()
        self.live(pg)
        answers = len([m for m in self.sig.log if m["type"] == "ANSWER"]) - n0
        ntfy_answers = len([t for t, _b in self.ntfy.published[k0:] if t.startswith("edgeflow-v-")])
        mqtt_answers = len([t for t, _b in self.mqtt.published[q0:] if t.startswith("edgeflow/v1/edgeflow-v-")])
        self.assertEqual((answers, ntfy_answers, mqtt_answers), (1, 1, 1))
        self.assertTrue(wait_for(lambda: len(self.agent.screen_viewers()) == 1, 5))

    def test_offer_one_way_answer_another(self):
        """The offer gets through only by ntfy and the answer only by MQTT (as
        when a mobile network blocks a service one way): it still connects."""
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 720})
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        pg.goto(f"file://{I.WEB_DIR}/index.html#id={PC_ID}&code={CODE}"
                f"&ntfy=http://127.0.0.1:{self.ntfy.port}&mqtt={self.mqtt.url}"
                "&via=ntfy,mqtt&ice=none")
        pg.evaluate("""() => {
            const pub = EF.Mqtt.prototype.publish;          // no offer by MQTT
            EF.Mqtt.prototype.publish = function (t, o) {
                return o && o.type === 'OFFER' ? Promise.resolve(false) : pub.call(this, t, o); };
            const conn = EF.Ntfy.prototype.connect;         // no answer by ntfy
            EF.Ntfy.prototype.connect = function () {
                const on = this.h.onmessage;
                this.h.onmessage = (m) => { if (m.type !== 'ANSWER') on && on(m); };
                this.connect = conn; return conn.call(this); };
        }""")
        pg.click("#go")
        self.live(pg)
        log = " ".join(pg.evaluate("window.__ef.sigLog"))
        self.assertIn("mqtt: ANSWER", log)
        self.assertNotIn("ntfy: ANSWER", log)

    def test_no_answer_says_which_routes_this_device_reached(self):
        pg = self.open(pc_id="123123123", via="mqtt")
        pg.wait_for_function("document.getElementById('msg').className === 'err'", timeout=25000)
        self.assertIn("mqtt ok", pg.inner_text("#msg"))

    def test_dead_link_reconnects_by_itself(self):
        """The phone's link dies mid-session (network change, NAT timeout): the
        viewer notices the PC stopped answering its pings and reconnects."""
        pg = self.open()
        self.live(pg)
        pg.wait_for_function("window.__ef.sigLog.length > 0")
        time.sleep(3)                                   # a pong or two first
        pg.evaluate("window.__ef.pc.close()")           # dies without any event
        pg.wait_for_function("window.__ef.sigLog.some(l => l.startsWith('reconnect:'))",
                             timeout=20000)
        pg.wait_for_function("window.__ef.live && !window.__ef.healing", timeout=30000)
        pg.wait_for_function("document.getElementById('video').videoWidth > 0", timeout=15000)
        # the dead viewer is cleared from the PC, the new one stays
        self.assertTrue(wait_for(lambda: len(self.agent.screen_viewers()) == 1, 30),
                        self.agent.screen_viewers())
        self.be.injected.clear()
        pg.mouse.click(640, 360)
        self.assertTrue(wait_for(lambda: any(e.kind == "b" for e in self.be.injected), 5))

    def test_reconnect_button(self):
        pg = self.open()
        self.live(pg)
        pg.click("#bRe")
        pg.wait_for_function("window.__ef.sigLog.some(l => l === 'reconnect: you asked')", timeout=5000)
        pg.wait_for_function("window.__ef.live && !window.__ef.healing", timeout=25000)
        pg.wait_for_function("document.getElementById('video').videoWidth > 0", timeout=15000)
        self.assertFalse(pg.evaluate("document.getElementById('bRe').classList.contains('spin')"))
        self.assertTrue(wait_for(lambda: len(self.agent.screen_viewers()) == 1, 30),
                        self.agent.screen_viewers())

    def test_view_only_ignores_input(self):
        self.agent.set_screen_mode("view")
        pg = self.open()
        self.live(pg)
        pg.wait_for_function("window.__ef.viewOnly", timeout=5000)
        pg.mouse.click(100, 100)
        time.sleep(0.6)
        self.assertEqual([e for e in self.be.injected if e.kind == "b"], [])

    def test_wrong_code_and_unknown_pc(self):
        pg = self.open(code="000-000")
        pg.wait_for_function("document.getElementById('msg').className === 'err'", timeout=20000)
        self.assertIn("Wrong pairing code", pg.inner_text("#msg"))
        pg2 = self.open(pc_id="999999999")
        pg2.wait_for_function("document.getElementById('msg').className === 'err'", timeout=20000)
        self.assertIn("No PC with that ID", pg2.inner_text("#msg"))

    def test_stop_on_the_pc_ends_the_session(self):
        pg = self.open()
        self.live(pg)
        self.assertTrue(wait_for(lambda: self.agent.screen_viewers(), 5))
        self.agent.stop_screens()
        pg.wait_for_selector("#banner", state="visible", timeout=8000)
        self.assertIn("ended", pg.inner_text("#bText"))
        self.assertTrue(wait_for(lambda: not self.agent.screen_viewers(), 5))


@unittest.skipUnless(CHROME and sync_playwright, "needs Chrome and Playwright")
class TestTabletHost(unittest.TestCase):
    """Laptop -> tablet: the tablet runs web/host.html with its screen as JPEG
    frames (LocalBridge.kt, here tools/android_bridge_mock.py); the laptop
    opens the viewer in its browser."""

    @classmethod
    def setUpClass(cls):
        cls.sig = MockPeerServer().start()
        cls.ntfy = MockNtfy().start()
        cls.tab = MockAndroidBridge({
            "id": "555666777", "code": "123-456", "name": "Xiaomi Pad 7", "mode": "control",
            "ice": [], "signal": {"host": "127.0.0.1", "port": cls.sig.port, "path": "/",
                                  "secure": False, "key": "peerjs"},
            "ntfy": f"http://127.0.0.1:{cls.ntfy.port}", "w": 1280, "h": 800}).start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, headless=True,
                                             args=["--no-sandbox"])
        cls.host_page = cls.browser.new_page()
        cls.host_page.goto(cls.tab.url())
        assert wait_for(lambda: any(e.get("state") == "online" for e in cls.tab.of("status")), 20)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        for x in (cls.tab, cls.sig, cls.ntfy):
            x.stop()

    def viewer(self, code="123-456"):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        pg.goto(f"file://{I.WEB_DIR}/index.html#id=555666777&code={code}"
                f"&signal=ws://127.0.0.1:{self.sig.port}&ntfy=http://127.0.0.1:{self.ntfy.port}"
                "&ice=none&auto=1&name=ubuntu-laptop")
        return pg

    def _live(self, pg):
        pg.wait_for_function("window.__ef && window.__ef.live", timeout=25000)
        pg.wait_for_function("video.videoWidth > 0", timeout=15000)

    def test_frozen_picture_is_restarted_without_reconnecting(self):
        """The sending side quietly stops sending video (what a viewer on mobile
        data saw: taps worked, picture stuck). The viewer notices after a tap
        and gets a fresh picture from the same connection."""
        pg = self.viewer()
        self._live(pg)
        time.sleep(1)
        self.host_page.evaluate("""async () => {
            for (const v of viewers.values()) for (const s of v.pc.getSenders()) await s.replaceTrack(null); }""")
        time.sleep(1)
        f0 = pg.evaluate("video.getVideoPlaybackQuality().totalVideoFrames")
        pg.mouse.click(400, 300)                       # the user taps: the screen should change
        pg.wait_for_function("window.__ef.sigLog.some(l => l.includes('fresh'))", timeout=12000)
        pg.wait_for_function(f"video.getVideoPlaybackQuality().totalVideoFrames > {f0 + 10}", timeout=10000)
        log = pg.evaluate("window.__ef.sigLog")
        self.assertFalse(any(l.startswith("reconnect") for l in log), log)
        self.assertTrue(any("fresh picture" in str(e.get("msg", "")) for e in self.tab.of("log")))

    def test_video_that_stops_drawing_is_reattached(self):
        pg = self.viewer()
        self._live(pg)
        # the element reports no new painted frames although frames are decoded
        pg.evaluate("""() => { const q = video.getVideoPlaybackQuality.bind(video); let n = null;
            video.getVideoPlaybackQuality = () => { const r = q(); if (n === null) n = r.totalVideoFrames;
                return window.__stuck ? { totalVideoFrames: n } : r; }; window.__stuck = true; }""")
        pg.wait_for_function("window.__ef.sigLog.some(l => l.includes('re-attaching'))", timeout=12000)
        pg.evaluate("window.__stuck = false")
        time.sleep(4)
        log = pg.evaluate("window.__ef.sigLog")
        self.assertFalse(any(l.startswith("reconnect") for l in log), log)

    def test_laptop_sees_and_controls_the_tablet(self):
        pg = self.viewer()
        pg.wait_for_function("window.__ef && window.__ef.live", timeout=25000)
        pg.wait_for_function("video.videoWidth > 0", timeout=15000)
        # the tablet's own screen size arrives, not a PC's
        self.assertEqual(pg.evaluate("[video.videoWidth, video.videoHeight]"), [1280, 800])
        self.assertIn("Xiaomi Pad 7", pg.inner_text("#pill"))
        # frames keep coming (the tablet's screen changes every 100 ms)
        f1 = pg.evaluate("video.getVideoPlaybackQuality().totalVideoFrames")
        time.sleep(1.5)
        self.assertGreater(pg.evaluate("video.getVideoPlaybackQuality().totalVideoFrames") - f1, 5)
        self.assertTrue(wait_for(lambda: any(e.get("state") == "connected"
                                             for e in self.tab.of("viewer"))))
        pg.mouse.click(640, 400)
        pg.keyboard.press("Enter")
        pg.evaluate("window.__ef.sendText('hello')")
        self.assertTrue(wait_for(lambda: self.tab.of("text"), 5))
        evs = [e["ev"] for e in self.tab.of("in")]
        self.assertTrue(any(e["e"] == "b" and e["b"] == 1 for e in evs), evs)
        self.assertTrue(any(e["e"] == "k" and e["k"] == "KEY_ENTER" for e in evs))
        m = [e for e in evs if e["e"] == "m"][-1]
        self.assertAlmostEqual(m["x"], 0.5, delta=0.02)
        self.assertEqual(self.tab.of("text")[-1]["text"], "hello")
        # the tablet ends the session
        self.tab.push({"t": "kick", "why": "The tablet ended the session."})
        pg.wait_for_selector("#banner", state="visible", timeout=8000)

    def test_input_reaches_the_phone_in_order_and_batched(self):
        """Mouse moves were one request each and could overtake each other:
        now they go in order, merged, with the click's down before its up."""
        pg = self.viewer()
        self._live(pg)
        self.tab.events.clear()
        for i in range(60):
            pg.mouse.move(200 + i * 10, 300)
        pg.mouse.down()
        pg.mouse.up()
        self.assertTrue(wait_for(lambda: sum(1 for e in self.tab.of("in") if e["ev"]["e"] == "b") >= 2, 5))
        evs = [e["ev"] for e in self.tab.of("in")]
        moves = [e for e in evs if e["e"] == "m"]
        xs = [e["x"] for e in moves]
        self.assertEqual(xs, sorted(xs), "moves arrived out of order")
        btn = [e["d"] for e in evs if e["e"] == "b"]
        self.assertEqual(btn, [1, 0])
        self.assertAlmostEqual(moves[-1]["x"], (200 + 59 * 10) / 1280, delta=0.02)

    def test_typing_to_a_phone_goes_as_text(self):
        """Letters go to a phone as text (any keyboard layout, in bursts);
        editing keys still go as keys."""
        pg = self.viewer()
        self._live(pg)
        self.tab.events.clear()
        self.assertTrue(pg.evaluate("window.__ef.peerPhone"), "the viewer didn't learn it's a phone")
        pg.mouse.click(640, 400)
        pg.keyboard.type("Hello, world!", delay=15)
        pg.keyboard.press("Backspace")
        self.assertTrue(wait_for(lambda: "".join(e["text"] for e in self.tab.of("text")) == "Hello, world!", 5),
                        self.tab.of("text"))
        self.assertLess(len(self.tab.of("text")), 13, "one message per letter")
        self.assertTrue(wait_for(lambda: any(e["ev"].get("k") == "KEY_BACKSPACE"
                                             for e in self.tab.of("in")), 5))
        keys = [e["ev"].get("k") for e in self.tab.of("in") if e["ev"]["e"] == "k"]
        self.assertNotIn("KEY_H", keys)

    def test_phone_navigation_buttons(self):
        """Back / Home / Recents in the bar, for a phone only."""
        pg = self.viewer()
        self._live(pg)
        self.assertTrue(pg.is_visible("#bNavBack"))
        self.tab.events.clear()
        pg.click("#bNavBack"); pg.click("#bNavHome"); pg.click("#bNavRecent")
        self.assertTrue(wait_for(lambda: sum(1 for e in self.tab.of("in") if e["ev"]["e"] == "k") >= 8, 5))
        downs = [e["ev"]["k"] for e in self.tab.of("in") if e["ev"]["e"] == "k" and e["ev"].get("d")]
        self.assertEqual(downs, ["KEY_ESC", "KEY_LEFTMETA", "KEY_LEFTALT", "KEY_TAB"])

    def test_wrong_code_for_the_tablet(self):
        pg = self.viewer(code="999-999")
        pg.wait_for_function("document.getElementById('msg').className === 'err'", timeout=20000)
        self.assertIn("Wrong pairing code", pg.inner_text("#msg"))


@unittest.skipUnless(os.environ.get("EDGEFLOW_TEST_PUBLIC") and CHROME and sync_playwright
                     and os.environ.get("DISPLAY"), "set EDGEFLOW_TEST_PUBLIC=1 (needs internet)")
class TestPublicSignaling(unittest.TestCase):
    """The real thing: free PeerJS cloud server + public STUN (CI only)."""

    def test_connects_through_the_public_server(self):
        os.environ["EDGEFLOW_BROWSER"] = CHROME
        tmp = tempfile.mkdtemp(prefix="ef-pub-")
        os.environ["HOME"] = tmp
        be = FakeBackend(1920, 1080)
        agent = Agent(PeerInfo("h", "ci-pc", "linux", 1920, 1080), be, CODE, port=0,
                      cert_dir=tmp)
        agent._start_beacon = lambda p: None
        agent._start_clip_watch = lambda broadcast: None
        agent.start_host(Layout(1920, 1080))
        pc_id = I.new_id()
        from edgeflow import util
        lines = []
        util.add_listener(lines.append)
        self.addCleanup(util.remove_listener, lines.append)
        host = agent.start_internet({"internet_id": pc_id})
        try:
            self.assertTrue(wait_for(lambda: host.state == "online", 40),
                            (host.state, host.message))
            with sync_playwright() as pw:
                b = pw.chromium.launch(executable_path=CHROME, headless=True,
                                       args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1280, "height": 720})
                pg.goto(f"file://{I.WEB_DIR}/index.html#id={pc_id}&code={CODE}&auto=1")
                try:
                    pg.wait_for_function("window.__ef && window.__ef.live", timeout=45000)
                except Exception:
                    print("EFDEBUG viewer: " + pg.inner_text("#msg") + " signal: "
                          + repr(pg.evaluate("window.__ef.sigLog")), file=sys.stderr)
                    print("EFDEBUG PC: " + " / ".join(l for l in lines if "internet" in l)[-2500:],
                          file=sys.stderr)
                    sig = " ".join(pg.evaluate("window.__ef.sigLog"))
                    if re.search(r"offer sent false \((429|5\d\d)\)", sig):
                        # the free public service refused this runner (rate limit or
                        # outage): an outside condition, not a bug in edgeflow
                        self.skipTest("public ntfy.sh refused the runner: " + sig)
                    self.fail("not connected: " + pg.inner_text("#msg"))
                pg.wait_for_function("video.videoWidth > 0", timeout=20000)
                pg.mouse.click(640, 360)
                self.assertTrue(wait_for(lambda: any(e.kind == "b" for e in be.injected), 8))
                b.close()
        finally:
            agent.stop()


if __name__ == "__main__":
    unittest.main()
