"""Internet access: see and control this PC from any browser, anywhere.

How it works (all free services, no account):

* This PC gets an ID like ``482 913 117``. A small window of Chrome/Edge/
  Chromium (``web/host.html``) captures the screen and registers the ID with
  the free PeerJS signaling server.
* A viewer opens the edgeflow web page (GitHub Pages, or inside the Android
  app), types the ID and the pairing code. The two browsers exchange a
  WebRTC offer/answer through PeerJS; each side proves it knows the pairing
  code (HMAC, the code itself is never sent).
* The screen then flows directly between the two devices (or through a TURN
  relay when both networks block that), always encrypted by WebRTC.
* Taps and keys come back over a WebRTC data channel to the host page, which
  hands them to this process over a local WebSocket (127.0.0.1 + a random
  token); edgeflow injects them like any other remote input.
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

from . import screen as S
from . import wsock
from .util import emit, system_env

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
VIEWER_URL = "https://adhil-bit.github.io/one-tap/"
SOURCES = ("Entire screen", "Screen 1")     # --auto-select-desktop-capture-source
STATIC = {"/host.html", "/common.js", "/index.html"}


class InternetUnavailable(RuntimeError):
    """Shown to the user as is."""


def log(msg: str) -> None:
    emit(f"[edgeflow] internet: {msg}")


def new_id() -> str:
    """9 digits, never starting with 0 (reads well: 482 913 117)."""
    return str(secrets.randbelow(900_000_000) + 100_000_000)


def pretty_id(pc_id: str) -> str:
    d = "".join(c for c in str(pc_id) if c.isdigit())
    return " ".join(d[i:i + 3] for i in range(0, len(d), 3))


def ice_servers(cfg: dict) -> list[dict]:
    """STUN always; a TURN relay when the user added one (free: Metered
    Open Relay, 20 GB a month)."""
    if cfg.get("internet_stun") is False:          # tests / LAN-only
        ice = []
    else:
        ice = [{"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]},
               {"urls": "stun:stun.cloudflare.com:3478"}]
    url = str(cfg.get("turn_url", "")).strip()
    if url:
        urls = [u.strip() for u in url.replace(";", ",").split(",") if u.strip()]
        ice.append({"urls": urls, "username": str(cfg.get("turn_user", "")),
                    "credential": str(cfg.get("turn_pass", ""))})
    return ice


def signal_from_url(url: str) -> dict:
    """'wss://host:port/path?key=k' -> PeerJS server settings ({} = the free
    public server). For self-hosting a PeerServer, and for tests."""
    url = (url or "").strip()
    if not url:
        return {}
    u = urlparse(url)
    if u.scheme not in ("ws", "wss") or not u.hostname:
        return {}
    key = parse_qs(u.query).get("key", ["peerjs"])[0]
    return {"host": u.hostname, "port": u.port or (443 if u.scheme == "wss" else 80),
            "path": u.path or "/", "secure": u.scheme == "wss", "key": key}


# ------------------------------------------------------------ the browser
def find_browser() -> str | None:
    env = os.environ.get("EDGEFLOW_BROWSER")
    if env:
        return env if os.path.exists(env) or shutil.which(env) else None
    if sys.platform.startswith("win"):
        roots = [os.environ.get(k, "") for k in ("PROGRAMFILES(X86)", "PROGRAMFILES",
                                                  "LOCALAPPDATA")]
        rels = [r"Microsoft\Edge\Application\msedge.exe",
                r"Google\Chrome\Application\chrome.exe",
                r"Chromium\Application\chrome.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        for rel in rels:
            for root in roots:
                if root and os.path.exists(os.path.join(root, rel)):
                    return os.path.join(root, rel)
        return None
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser"):
            p = f"/Applications/{app}.app/Contents/MacOS/{app}"
            if os.path.exists(p):
                return p
        return None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "microsoft-edge-stable", "brave-browser"):
        p = shutil.which(name)
        if p:
            return p
    if os.path.exists("/snap/bin/chromium"):
        return "/snap/bin/chromium"
    return None


def profile_dir(browser: str) -> str:
    """A separate browser profile (it never touches the user's own).
    Snap Chromium can't write to hidden folders in home, so it gets its own."""
    if "/snap/" in browser or browser.startswith("/snap"):
        return os.path.expanduser("~/snap/chromium/common/edgeflow-host")
    base = os.path.expanduser("~/.config/edgeflow") if not sys.platform.startswith("win") \
        else os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "edgeflow")
    return os.path.join(base, "browser-host")


def browser_args(browser: str, url: str, source: str, screen_wh=(1920, 1080)) -> list[str]:
    w, h = screen_wh
    args = [browser, f"--user-data-dir={profile_dir(browser)}",
            "--no-first-run", "--no-default-browser-check", "--disable-default-apps",
            "--disable-background-networking", "--disable-component-update",
            "--disable-sync", "--password-store=basic",
            "--disable-features=Translate,MediaRouter,DialMediaRouteProvider",
            f"--auto-select-desktop-capture-source={source}",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--window-size=420,380", f"--window-position={max(0, w - 440)},{max(0, h - 460)}",
            f"--app={url}"]
    if sys.platform == "darwin":
        args.insert(1, "--use-mock-keychain")      # no keychain prompt for the profile
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    return args


# -------------------------------------------------------- viewer sessions
class _ViewerConn:
    """Looks enough like a transport.Connection for Agent's screen code."""

    class _Peer:
        def __init__(self, name):
            self.name = name

    def __init__(self, host: "InternetHost", vid: str, name: str) -> None:
        self.host = host
        self.vid = vid
        self.peer = self._Peer(name)
        self.closed = False
        self._why = ""

    def send(self, mtype, header=None, payload=b"") -> bool:
        header = header or {}
        if mtype == S.CTRL and header.get("action") == "screen":
            self.host.bridge_send({"t": "mode", "mode": header.get("mode", "control")})
        elif mtype == S.CTRL and header.get("action") == "screen_error":
            self._why = str(header.get("why", ""))     # the viewer is told this
        return True

    def close(self, why: str = "closed") -> None:
        if self.closed:
            return
        self.closed = True
        self.host.bridge_send({"t": "kick", "vid": self.vid, "why": self._why or why})


class WebViewer:
    """One browser viewing this PC over the internet (sits in Agent.screens)."""

    def __init__(self, host: "InternetHost", vid: str, name: str, route: str) -> None:
        self.conn = _ViewerConn(host, vid, name)
        self.mode = host.mode
        self.route = route
        self.input = S.InputSink(host.backend)
        self.error = ""

    @property
    def controlling(self) -> bool:
        return self.mode == "control"

    @property
    def last_input(self) -> float:
        return self.input.last_input

    @property
    def active(self) -> bool:
        return not self.conn.closed

    def stop(self) -> None:
        self.input.release_all()

    def stats(self) -> dict:
        return {"viewer": self.conn.peer.name, "mode": self.mode, "via": "internet",
                "route": self.route, "error": self.error}


# ------------------------------------------------------------------ host
class InternetHost:
    """Runs the local bridge and the capture browser while internet access is on."""

    def __init__(self, agent, cfg: dict, signal: dict | None = None) -> None:
        self.agent = agent
        self.backend = agent.backend
        self.cfg = cfg
        self.pc_id = str(cfg.get("internet_id") or "")
        self.signal = signal or {}
        self.state = "off"          # off | starting | online | offline | error
        self.message = ""
        self.viewers: dict[str, WebViewer] = {}
        self.on_change = None       # window app: fn() when state/viewers change
        self.token = secrets.token_urlsafe(24)
        self.browser = None
        self.proc: subprocess.Popen | None = None
        self._srv: socket.socket | None = None
        self.port = 0
        self._ws: wsock.WebSocket | None = None
        self._ws_lock = threading.Lock()
        self._stop = threading.Event()
        self._source_i = 0
        self._captured = threading.Event()
        self._restarts = 0

    @property
    def mode(self) -> str:
        return getattr(self.agent, "screen_mode", "control")

    # -- lifecycle
    def start(self) -> None:
        if not self.pc_id:
            raise InternetUnavailable("no internet ID configured")
        self.browser = find_browser()
        if not self.browser:
            raise InternetUnavailable(
                "Internet access needs Google Chrome, Chromium or Microsoft Edge on this PC. "
                "Install one, then turn internet access on again.")
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        self._srv = srv
        self.port = srv.getsockname()[1]
        threading.Thread(target=self._accept, name="ef-inet-http", daemon=True).start()
        threading.Thread(target=self._cursor_loop, name="ef-inet-cursor", daemon=True).start()
        self._set("starting", "")
        self._launch()
        threading.Thread(target=self._watch, name="ef-inet-watch", daemon=True).start()
        log(f"starting (ID {pretty_id(self.pc_id)}, browser {os.path.basename(self.browser)})")

    def stop(self) -> None:
        self._stop.set()
        for vid in list(self.viewers):
            self._viewer_gone(vid)
        with self._ws_lock:
            ws, self._ws = self._ws, None
        if ws is not None:
            ws.close()
        self._kill_browser()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        self._set("off", "")

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/host.html?t={self.token}"

    def _launch(self) -> None:
        source = SOURCES[self._source_i % len(SOURCES)]
        try:
            wh = self.backend.screen_size()
        except Exception:  # noqa: BLE001
            wh = (1920, 1080)
        args = browser_args(self.browser, self.url(), source, wh)
        os.makedirs(profile_dir(self.browser), exist_ok=True)
        self._captured.clear()
        self.proc = subprocess.Popen(args, env=system_env(), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    def _kill_browser(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.terminate()
            p.wait(5)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

    def _watch(self) -> None:
        """Restart the browser if someone closes it; try another capture
        source name if the first doesn't match (multi-monitor PCs)."""
        while not self._stop.wait(1.0):
            p = self.proc
            if p is not None and p.poll() is not None:
                if self._restarts >= 5:
                    self._set("error", "The browser window keeps closing. Internet access is off.")
                    return
                self._restarts += 1
                log("the browser window closed - opening it again")
                time.sleep(1.0)
                if not self._stop.is_set():
                    self._launch()

    def _set(self, state: str, message: str) -> None:
        self.state, self.message = state, message
        if self.on_change:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    # -- local HTTP + WebSocket bridge
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock) -> None:
        try:
            sock.settimeout(10)
            data = wsock.read_http_head(sock)
            head, rest = data.split(b"\r\n\r\n", 1)
            method, target, headers = wsock.parse_head(head + b"\r\n\r\n")
            url = urlparse(target)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/ws":
                origin = headers.get("origin", "")
                if q.get("t") != self.token or origin not in (
                        f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
                    sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    sock.close()
                    return
                sock.settimeout(None)
                ws = wsock.server_handshake(sock, headers, rest)
                self._bridge(ws)
                return
            if method != "GET" or url.path not in STATIC:
                sock.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                sock.close()
                return
            with open(os.path.join(WEB_DIR, url.path.lstrip("/")), "rb") as fh:
                body = fh.read()
            ctype = mimetypes.guess_type(url.path)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            sock.sendall((f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\n"
                          f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                          "Connection: close\r\n\r\n").encode() + body)
            sock.close()
        except (OSError, wsock.Closed):
            try:
                sock.close()
            except OSError:
                pass

    def bridge_send(self, obj: dict) -> None:
        with self._ws_lock:
            ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps(obj))
        except (OSError, wsock.Closed):
            pass

    def _config(self) -> dict:
        try:
            w, h = self.backend.screen_size()
        except Exception:  # noqa: BLE001
            w, h = 0, 0
        return {"t": "config", "id": self.pc_id, "code": self.agent.code,
                "name": self.agent.me.name, "mode": self.mode, "ice": ice_servers(self.cfg),
                "signal": self.signal or None, "w": w, "h": h, "probe": True,
                "ntfy": self.cfg.get("ntfy_url") or None,
                "mqtt": self.cfg.get("mqtt_urls") or None,
                "transports": self.cfg.get("internet_transports") or ["peerjs", "ntfy", "mqtt"],
                "bitrate": int(self.cfg.get("internet_bitrate", 3_000_000))}

    def _bridge(self, ws: wsock.WebSocket) -> None:
        with self._ws_lock:
            old, self._ws = self._ws, ws
        if old is not None:
            old.close()
        try:
            while True:
                try:
                    m = json.loads(ws.recv())
                except ValueError:
                    continue
                if isinstance(m, dict):
                    self._on_bridge(m)
        except (OSError, wsock.Closed):
            pass
        finally:
            with self._ws_lock:
                if self._ws is ws:
                    self._ws = None
            for vid in list(self.viewers):
                self._viewer_gone(vid)

    def _on_bridge(self, m: dict) -> None:
        t = m.get("t")
        if t == "hello":
            self.bridge_send(self._config())
        elif t == "captured":
            if m.get("ok"):
                self._captured.set()
                log("screen capture works")
            else:
                why = str(m.get("msg", ""))
                log(f"screen capture failed: {why}")
                self._source_i += 1
                if self._source_i < len(SOURCES):
                    self._kill_browser()          # _watch opens it again
                    self._restarts -= 1
                else:
                    hint = (" Allow Screen Recording for the browser in System Settings → "
                            "Privacy & Security." if sys.platform == "darwin" else
                            " On Ubuntu use the Xorg desktop." if sys.platform.startswith("linux")
                            else "")
                    self._set("error", "The browser couldn't capture this screen." + hint)
        elif t == "status":
            state = str(m.get("state", ""))
            if state == "online":
                if self.state != "online":
                    log(f"online - ID {pretty_id(self.pc_id)}")
                self._set("online", "")
            elif state == "offline":
                self._set("offline", "No internet - retrying")
            elif state == "error":
                msg = str(m.get("msg", ""))
                if m.get("code") == "id-taken":
                    msg = "This ID is in use by another edgeflow. Make a new ID in Settings."
                self._set("error", msg)
                log(msg)
        elif t == "viewer":
            vid, name = str(m.get("vid", "")), str(m.get("name", "Browser"))[:60]
            if m.get("state") == "connected":
                self._viewer_joined(vid, name, str(m.get("route", "")))
            else:
                self._viewer_gone(vid)
        elif t in ("in", "text"):
            v = self.viewers.get(str(m.get("vid", "")))
            if v is not None and v.controlling:
                v.input.apply({"ev": m.get("ev")} if t == "in" else {"text": m.get("text")})
        elif t == "log":
            log(str(m.get("msg", ""))[:300])

    # -- viewers
    def _viewer_joined(self, vid: str, name: str, route: str) -> None:
        if self.mode == "off":
            self.bridge_send({"t": "kick", "vid": vid, "why": "Remote screen is off on this PC."})
            return
        agent = self.agent
        if getattr(agent, "remote", None) is not None:
            agent._return_home(silent=True)
        v = WebViewer(self, vid, name, route)
        self.viewers[vid] = v
        agent.screens[f"web:{vid}"] = v
        verb = "controlling" if v.controlling else "viewing"
        log(f"{name} is {verb} this screen over the internet"
            + (" (via relay)" if route == "relay" else ""))
        agent._screen_changed()
        if self.on_change:
            self.on_change()

    def _viewer_gone(self, vid: str) -> None:
        v = self.viewers.pop(vid, None)
        if v is None:
            return
        v.conn.closed = True
        v.stop()
        self.agent.screens.pop(f"web:{vid}", None)
        log(f"{v.conn.peer.name} left")
        self.agent._screen_changed()
        if self.on_change:
            self.on_change()

    def _cursor_loop(self) -> None:
        """Touchpad mode on the viewer needs to know where the pointer is."""
        last = None
        while not self._stop.wait(0.05):
            if not self.viewers:
                last = None
                continue
            try:
                x, y = self.backend.pointer()
                w, h = self.backend.screen_size()
                cur = (round(x / max(w, 1), 4), round(y / max(h, 1), 4))
            except Exception:  # noqa: BLE001
                continue
            if cur != last:
                self.bridge_send({"t": "cursor", "x": cur[0], "y": cur[1]})
                last = cur

    def info(self) -> dict:
        return {"state": self.state, "message": self.message, "id": self.pc_id,
                "pretty": pretty_id(self.pc_id), "viewers": len(self.viewers),
                "browser": os.path.basename(self.browser or "")}
