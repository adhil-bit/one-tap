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
from edgeflow import events as E  # noqa: E402
from edgeflow import screen as S  # noqa: E402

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

    def test_remote_screen_messages_match(self):
        wire = kotlin("Wire.kt")
        for const, value in (("SFRAME", S.FRAME), ("SCUR", S.CURSOR),
                             ("SACK", S.ACK), ("SIN", S.SIN)):
            self.assertIn(f'const val {const} = "{value}"', wire)
        self.assertIn('auth.put("role", role)', wire)
        rs = kotlin("RemoteScreenActivity.kt")
        self.assertIn(f'role = "{S.ROLE}"', rs)
        self.assertIn('"screen_error"', rs)
        self.assertIn('contains("\\"screen\\"")', rs)   # checks the PC supports it

    def test_remote_screen_keys_are_known_to_the_pc(self):
        rs = kotlin("RemoteScreenActivity.kt")
        names = set(re.findall(r'"(KEY_[A-Z0-9]+)"', rs))
        names |= {f"KEY_{c}" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}
        names |= {f"KEY_F{i}" for i in range(1, 13)}
        unknown = sorted(n for n in names if n not in E.KNOWN_KEYS)
        self.assertEqual(unknown, [], "Android sends keys the PC would drop")

    def test_remote_screen_activity_is_declared(self):
        with open(os.path.join(ROOT, "android", "app", "src", "main",
                               "AndroidManifest.xml"), encoding="utf-8") as fh:
            manifest = fh.read()
        self.assertIn('android:name=".RemoteScreenActivity"', manifest)
        self.assertIn("RemoteScreenActivity.open(this)", kotlin("MainActivity.kt"))

    def test_internet_viewer_is_bundled(self):
        with open(os.path.join(ROOT, "android", "app", "build.gradle.kts"), encoding="utf-8") as fh:
            gradle = fh.read()
        self.assertIn('assets.srcDir("../../edgeflow/web")', gradle)
        self.assertTrue(os.path.exists(os.path.join(ROOT, "edgeflow", "web", "index.html")))
        ia = kotlin("InternetActivity.kt")
        self.assertIn("file:///android_asset/index.html", ia)
        self.assertIn("InternetActivity.open(this, id,", kotlin("MainActivity.kt"))
        self.assertIn('"&id=" + Uri.encode(id) + "&auto=1"', ia)
        with open(os.path.join(ROOT, "android", "app", "src", "main",
                               "AndroidManifest.xml"), encoding="utf-8") as fh:
            self.assertIn('android:name=".InternetActivity"', fh.read())

    def test_web_viewer_keys_are_known_to_the_pc(self):
        with open(os.path.join(ROOT, "edgeflow", "web", "common.js"), encoding="utf-8") as fh:
            js = fh.read()
        with open(os.path.join(ROOT, "edgeflow", "web", "index.html"), encoding="utf-8") as fh:
            js += fh.read()
        names = set(re.findall(r'"(KEY_[A-Z0-9]+)"', js))
        names |= {f"KEY_{c}" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}
        names |= {f"KEY_F{i}" for i in range(1, 13)}
        self.assertEqual(sorted(n for n in names if n not in E.KNOWN_KEYS), [])


    def test_android_types_every_symbol_key_the_pc_sends(self):
        src = kotlin("EdgeAccessibilityService.kt")
        for k in ("MINUS", "EQUAL", "LEFTBRACE", "RIGHTBRACE", "BACKSLASH", "SEMICOLON",
                  "APOSTROPHE", "GRAVE", "COMMA", "DOT", "SLASH", "SPACE", "KPPLUS", "KPASTERISK"):
            self.assertIn(f"KEY_{k}", E.KNOWN_KEYS)
            self.assertIn(f'"KEY_{k}" to ("', src)
        with open(os.path.join(ROOT, "android", "app", "src", "main", "res", "xml",
                               "accessibility_service_config.xml"), encoding="utf-8") as fh:
            self.assertIn("flagInputMethodEditor", fh.read())   # typing on Android 13+

    def test_app_keeps_the_two_flows_apart(self):
        """Mouse & keyboard and Remote screen are separate tabs, each with its
        own colour; the welcome page explains both."""
        main = kotlin("MainActivity.kt")
        for t in ('Triple("mouse", "Mouse & keyboard"', 'Triple("remote", "Remote screen"',
                  'Triple("settings", "Settings"', '"edgeflow does two things"',
                  '"Control a device"', '"Let others in"', '"Keyboard shortcuts"'):
            self.assertIn(t, main)
        ui = kotlin("Ui.kt")
        self.assertIn("val remote =", ui)

    def test_tablet_host_bridge_matches_the_page(self):
        """The Kotlin LocalBridge must serve what web/host.html asks for in
        ?bridge=http mode (tools/android_bridge_mock.py is the tested stand-in)."""
        with open(os.path.join(ROOT, "edgeflow", "web", "host.html"), encoding="utf-8") as fh:
            page = fh.read()
        with open(os.path.join(ROOT, "tools", "android_bridge_mock.py"), encoding="utf-8") as fh:
            mock = fh.read()
        bridge = kotlin("LocalBridge.kt")
        for path in ("/poll", "/event", "/frame", "/host.html", "/common.js"):
            self.assertIn(f'"{path}"', bridge, path)
            self.assertIn(path, mock, path)
        for path in ("/poll", "/event", "/frame"):
            self.assertIn(path, page, path)
        self.assertIn("X-Seq", bridge)
        self.assertIn("X-Seq", page)
        self.assertIn('"next"', bridge)
        self.assertIn('"msgs"', bridge)
        self.assertIn("bridge=http", bridge)
        self.assertIn('Q.get("bridge") === "http"', page)
        self.assertIn('"127.0.0.1"', bridge)        # never reachable from the network

        svc = kotlin("HostScreenService.kt")
        for t in ("hello", "status", "viewer", "in", "text", "log"):
            self.assertIn(f'"{t}" ->', svc, t)
            self.assertIn(f't: "{t}"', page, t)
        for t in ("config", "kick", "cursor", "code"):
            self.assertIn(f'm.t === "{t}"', page, t)
        self.assertIn('.put("source", "frames")', svc)
        self.assertIn("FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION", svc)

    def test_tablet_host_is_declared(self):
        with open(os.path.join(KT, "..", "..", "..", "AndroidManifest.xml"), encoding="utf-8") as fh:
            man = fh.read()
        self.assertIn('android:name=".HostScreenService"', man)
        self.assertIn('android:foregroundServiceType="mediaProjection"', man)
        self.assertIn("FOREGROUND_SERVICE_MEDIA_PROJECTION", man)
        self.assertIn('@xml/network_security_config', man)
        with open(os.path.join(KT, "..", "..", "..", "res", "xml", "network_security_config.xml"),
                  encoding="utf-8") as fh:
            nsc = fh.read()
        self.assertIn("127.0.0.1", nsc)
        self.assertIn('base-config cleartextTrafficPermitted="false"', nsc)
        acc = kotlin("EdgeAccessibilityService.kt")
        for fn in ("fun typeText(", "fun cursorNorm(", "fun openHostWeb(", "fun closeHostWeb("):
            self.assertIn(fn, acc)


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_phone_screen_low_delay():
    """Phone remote screen: no extra buffering, frame rate kept, scroll without fling."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    viewer = (root / "edgeflow/web/index.html").read_text()
    assert "jitterBufferTarget = 0" in viewer
    svc = (root / "android/app/src/main/java/dev/edgeflow/EdgeAccessibilityService.kt").read_text()
    assert "scrollBusy" in svc and "continueStroke" in svc


def test_phone_typing_ignores_hint_and_hides_phone_keyboard():
    """Typing from the PC: a hint shown as text isn't kept, and the phone's own
    keyboard steps aside so its suggestions don't double the words."""
    import pathlib
    svc = (pathlib.Path(__file__).resolve().parents[1]
           / "android/app/src/main/java/dev/edgeflow/EdgeAccessibilityService.kt").read_text()
    assert "n.hintText" in svc and "t == hint" in svc
    assert "SHOW_MODE_HIDDEN" in svc and "SHOW_MODE_AUTO" in svc
    assert "pcTyping()" in svc
