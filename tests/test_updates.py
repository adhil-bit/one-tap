"""The "update available" popup: version compare and the version.json file."""
import http.server
import json
import pathlib
import threading

from edgeflow import __version__, updates

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_newer():
    assert updates.newer("0.2.0", "0.1.0")
    assert updates.newer("0.1.10", "0.1.9")
    assert not updates.newer("0.1.0", "0.1.0")
    assert not updates.newer("0.0.9", "0.1.0")


def test_published_file_matches_the_apps():
    info = json.loads((ROOT / "edgeflow/web/version.json").read_text())
    assert info["version"] == __version__
    assert 'version = "%s"' % __version__ in (ROOT / "pyproject.toml").read_text()
    gradle = next((ROOT / "android/app").glob("build.gradle*")).read_text()
    assert f'?: "{__version__}"' in gradle
    for url in info["downloads"].values():
        assert url.startswith("https://")
    assert "version.json" in (ROOT / ".github/workflows/pages.yml").read_text()


def _serve(body: bytes):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/version.json"


def test_check_finds_update_and_respects_skip():
    body = json.dumps({"version": "9.0.0", "title": "Big fix", "notes": ["Keyboard fixed"],
                       "downloads": {"linux": "https://x/edgeflow.deb", "windows": "https://x/s.exe",
                                     "macos": "https://x/m"}}).encode()
    srv, url = _serve(body)
    try:
        info = updates.check(url, current="0.1.0")
        assert info["version"] == "9.0.0" and info["notes"] == ["Keyboard fixed"]
        assert info["link"].startswith("https://x/")
        assert updates.check(url, current="0.1.0", skip="9.0.0") is None
        assert updates.check(url, current="9.0.0") is None
    finally:
        srv.shutdown()


def test_check_quiet_when_offline_or_bad():
    assert updates.check("http://127.0.0.1:9/none.json", timeout=1) is None
    srv, url = _serve(b"not json")
    try:
        assert updates.check(url) is None
    finally:
        srv.shutdown()


def test_android_update_popup_wired():
    kt = (ROOT / "android/app/src/main/java/dev/edgeflow/UpdateCheck.kt").read_text()
    assert "version.json" in kt and '"Skip this version"' in kt
    assert "UpdateCheck.maybeCheck(this)" in (ROOT / "android/app/src/main/java/dev/edgeflow/MainActivity.kt").read_text()
