"""Desktop window for edgeflow (Ubuntu, Windows, macOS).

Everything the command line does for everyday use, without a terminal:
share this PC's mouse and keyboard, show the address and pairing code a phone
needs, list connected devices, or let this PC be driven by another one.

Uses tkinter only, which ships with Python and is bundled by PyInstaller.
"""
from __future__ import annotations

import errno
import sys
import queue
import socket
import threading

from . import config, pricing, protocol
from .util import add_listener, remove_listener

PORT_IN_USE = {errno.EADDRINUSE, 10048}   # 10048 = WSAEADDRINUSE on Windows


def local_ip() -> str:
    """The address other devices on the Wi-Fi should type in. Connecting a UDP
    socket sends nothing; it only asks the OS which interface it would use."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        s.close()


WAYLAND_HELP = ("Ubuntu is using Wayland, which doesn't let apps follow the mouse "
                "to the screen edge - so it can't cross to your other devices "
                "(files and clipboard still work). Log out, click the gear on the "
                "login screen, choose \"Ubuntu on Xorg\" and log in again.")


SETUP_SCRIPT = "/usr/lib/edgeflow/edgeflow-setup"


def switch_to_xorg() -> tuple[bool, str]:
    """Run the packaged setup script as root (password prompt via pkexec)."""
    import os
    import shutil
    import subprocess
    from .util import system_env
    if not os.path.exists(SETUP_SCRIPT):
        return False, ("Install edgeflow from the .deb to switch automatically, or run:\n"
                       "sudo sed -i 's/^#\\?WaylandEnable=.*/WaylandEnable=false/' "
                       "/etc/gdm3/custom.conf")
    if not shutil.which("pkexec"):
        return False, f"Run in a terminal:  sudo {SETUP_SCRIPT} xorg"
    try:
        r = subprocess.run(["pkexec", SETUP_SCRIPT, "xorg"], env=system_env(),
                           capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "cancelled").strip()
    return True, (r.stdout.strip() or "Done.") + "\n\nRestart the computer to finish."


def on_wayland() -> bool:
    import os
    import sys
    return sys.platform.startswith("linux") and (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        or (bool(os.environ.get("WAYLAND_DISPLAY")) and
            os.environ.get("XDG_SESSION_TYPE", "").lower() != "x11"))


def friendly_error(exc: BaseException) -> str:
    """Turn the errors people actually hit into something they can act on."""
    if isinstance(exc, OSError) and exc.errno in PORT_IN_USE:
        return ("edgeflow is already running on this PC (another window or a "
                "terminal). Close it, then press Start again.")
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    if "wayland" in low or "display" in low and "x11" in low:
        return (text + "\n\nOn Ubuntu, log out, click the gear icon on the login "
                "screen, choose \"Ubuntu on Xorg\" and log in again.")
    if "refused" in low:
        return text + "\n\nIs edgeflow running on the other PC, and is the address right?"
    if "pairing" in low or "rejected" in low:
        return text + "\n\nCheck the pairing code shown on the other PC."
    return text


def qr_matrix(text: str):
    """QR modules as rows of booleans, or None if the qrcode package is missing
    (the window then just hides the QR; typing the code still works)."""
    try:
        import qrcode
    except ImportError:
        return None
    q = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(text)
    q.make(fit=True)
    return q.get_matrix()


def open_folder(path: str) -> None:
    import os
    import subprocess
    import sys
    os.makedirs(path, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        from .util import system_env
        subprocess.Popen(["xdg-open", path], env=system_env())


class Session:
    """Runs an Agent (host or join) off the UI thread."""

    def __init__(self) -> None:
        self.agent = None
        self.mode = None            # "host" | "join" | None
        # set by the window; called from network threads
        self.on_shortcut = None
        self.on_notify = None
        self.on_file = None

    def move_device(self, name: str, side: str) -> None:
        conn = self.agent.peer_by_name(name) if self.agent else None
        if conn is not None:
            self.agent.move_peer(conn, side)

    def start_host(self, cfg: dict) -> None:
        from .agent import Agent
        from .backends import get_backend
        from .cli import _me
        from .layout import Layout
        backend = get_backend("auto")
        me = _me(cfg["name"], backend)
        layout = Layout(*backend.screen_size(), cooldown=0.35)
        agent = Agent(me, backend, cfg["code"], port=cfg.get("port", 47821),
                      use_tls=True, preferred_edges=cfg.get("edges", {}))
        agent.shortcuts.update(cfg.get("shortcuts", {}))
        if cfg.get("files_dir"):
            agent.files_dir = cfg["files_dir"]
        agent.on_shortcut = self.on_shortcut
        agent.on_notify = self.on_notify
        agent.on_file = self.on_file
        agent.screen_mode = cfg.get("screen_access", "control")
        try:
            agent.start_host(layout)
        except BaseException:
            try:
                agent.stop()
            except Exception:
                pass
            raise
        self.agent, self.mode = agent, "host"
        if cfg.get("share_audio", True):
            self.set_audio(True)
        if cfg.get("internet") and cfg.get("internet_id"):
            err = self.set_internet(True, cfg)
            if err:
                from .util import emit
                emit(f"[edgeflow] internet: {err}")

    def set_audio(self, on: bool) -> None:
        """Speaker sync: send this PC's sound to connected devices."""
        if self.agent is None or self.mode != "host":
            return
        if on and self.agent.audio_tx is None:
            self.agent.enable_audio()
        elif not on:
            self.agent.disable_audio()

    def set_internet(self, on: bool, cfg: dict) -> str:
        """Internet access on/off. Returns an error message ('' if fine)."""
        if self.agent is None or self.mode != "host":
            return ""
        if not on:
            self.agent.stop_internet()
            return ""
        from .internet import InternetUnavailable, signal_from_url
        try:
            self.agent.start_internet(cfg, signal=signal_from_url(cfg.get("signal_url", "")))
        except InternetUnavailable as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001
            return f"Internet access failed: {exc}"
        return ""

    def internet_info(self) -> dict | None:
        if self.agent is None or self.mode != "host" or self.agent.internet is None:
            return None
        return self.agent.internet.info()

    def set_screen_mode(self, mode: str) -> None:
        """Remote screen: control | view | off."""
        if self.agent is not None and self.mode == "host":
            self.agent.set_screen_mode(mode)

    def screen_viewers(self) -> list[dict]:
        if self.agent is None or self.mode != "host":
            return []
        try:
            return self.agent.screen_viewers()
        except Exception:
            return []

    def stop_screens(self) -> None:
        if self.agent is not None and self.mode == "host":
            self.agent.stop_screens()

    def start_join(self, cfg: dict, host: str, code: str) -> None:
        from .agent import Agent
        from .backends import get_backend
        from .cli import _me
        backend = get_backend("auto")
        me = _me(cfg["name"], backend)
        port = cfg.get("port", 47821)
        agent = Agent(me, backend, code, port=port, use_tls=True)
        try:
            agent.join(host, port=port)
        except BaseException:
            try:
                agent.stop()
            except Exception:
                pass
            raise
        self.agent, self.mode = agent, "join"

    def stop(self) -> None:
        agent, self.agent, self.mode = self.agent, None, None
        if agent is not None:
            try:
                agent.stop()
            except Exception:
                pass

    def peer_names(self) -> list[str]:
        if self.agent is None or self.mode != "host":
            return []
        return [c.peer.name for c in self.agent.peers.by_id.values()]

    def send_files(self, paths: list[str], to: str) -> None:
        conn = self.agent.peer_by_name(to) if self.agent else None
        if conn is None:
            raise RuntimeError(f"{to} is not connected")
        for path in paths:
            self.agent.send_file(conn, path)

    def devices(self) -> list[dict]:
        """[{name, platform, side, active}] for the device list."""
        if self.agent is None:
            return []
        try:
            st = self.agent.status()
        except Exception:
            return []
        sides = {}
        for side, dev in ((st.get("layout") or {}).get("edges") or {}).items():
            if isinstance(dev, dict) and dev.get("name"):
                sides[dev["name"]] = side
        return [{"name": p["name"], "platform": p["platform"],
                 "side": sides.get(p["name"], ""), "active": st.get("remote") == p["name"]}
                for p in st.get("peers", [])]

    def peers(self) -> list[str]:
        if self.agent is None:
            return []
        try:
            st = self.agent.status()
        except Exception:
            return []
        out = []
        layout = (st.get("layout") or {})
        sides = {}
        for side, dev in (layout.get("devices") or layout.get("edges") or {}).items():
            if isinstance(dev, dict) and dev.get("name"):
                sides[dev["name"]] = side
        for p in st.get("peers", []):
            side = sides.get(p["name"])
            where = f"  (move the mouse off the {side} edge)" if side else ""
            out.append(f"{p['name']}  [{p['platform']}]{where}")
        if st.get("remote"):
            out.append(f"Mouse is now on: {st['remote']}")
        return out


# ---------------------------------------------------------------------------
# Look and feel. Plain tk (not ttk) so every colour is ours on every OS.
# ---------------------------------------------------------------------------
BG = "#F4F6FB"         # window
CARD = "#FFFFFF"
LINE = "#E4E7EF"       # card borders, dividers
TEXT = "#141822"
MUTED = "#6B7385"
ACCENT = "#2563EB"     # matches the blue app icon
ACCENT_HOVER = "#1D4FD7"
ACCENT_SOFT = "#E8EFFE"
GOOD = "#16A34A"
GOOD_SOFT = "#E7F6EC"
OFF_SOFT = "#EEF0F4"
DANGER = "#DC2626"
# the second flow, "Remote screen", has its own colour so it never looks like
# the mouse & keyboard one
REMOTE = "#7C3AED"
REMOTE_HOVER = "#6D28D9"
REMOTE_SOFT = "#F1EBFE"
REMOTE_TEXT = "#5B21B6"


def _pick_family(root) -> str:
    import tkinter.font as tkfont
    have = {f.lower(): f for f in tkfont.families(root)}
    for f in ("Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Ubuntu",
              "Cantarell", "Noto Sans", "DejaVu Sans", "Helvetica"):
        if f.lower() in have:
            return have[f.lower()]
    return "TkDefaultFont"


def _round_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=16, **kw)


def run() -> int:
    import os
    import tkinter as tk
    from tkinter import messagebox

    cfg = config.load()
    config.save(cfg)
    session = Session()
    logs: queue.Queue[str] = queue.Queue()
    results: queue.Queue = queue.Queue()
    add_listener(logs.put)

    try:                                   # drag and drop of files, if bundled
        from tkinterdnd2 import DND_FILES, TkinterDnD
        root = TkinterDnD.Tk()
    except Exception:                      # noqa: BLE001 - any failure: no DnD
        DND_FILES = None
        root = tk.Tk()
    root.title("edgeflow")
    root.configure(background=BG)
    root.minsize(640, 480)
    root.geometry("1040x700")

    fam = _pick_family(root)
    F = {
        "title": (fam, 15, "bold"),
        "h1": (fam, 26, "bold"),
        "h2": (fam, 12, "bold"),
        "body": (fam, 10),
        "small": (fam, 9),
        "btn": (fam, 10, "bold"),
        "mono": (fam, 9),
    }
    import tkinter.font as tkfont
    FONTS = {k: tkfont.Font(root, font=v) for k, v in F.items()}

    def tw(key: str, text: str) -> int:
        """Real pixel width of text in this system's font (Ubuntu, Segoe...)."""
        return FONTS[key].measure(text)

    def lh(key: str) -> int:
        return FONTS[key].metrics("linespace")

    wrapped: list = []

    def autowrap(lab, pad: int = 40):     # 40 = card padding left + right + slack
        """Re-wrap a label to its container's width whenever the window resizes."""
        wrapped.append((lab, pad))
        lab.master.bind("<Configure>", lambda e: [
            l.configure(wraplength=max(120, e.width - p_))
            for l, p_ in wrapped if l.master is e.widget and l.winfo_exists()], add="+")
        return lab

    # ---- small widget kit ----------------------------------------------------
    class Pill(tk.Canvas):
        """Rounded button. kind: primary | ghost | danger | soft."""

        def __init__(self, parent, text, command=None, kind="primary", width=None,
                     height=36, bg=CARD):
            self.kind, self.text_, self.command = kind, text, command
            self.enabled, self.hover = True, False
            w = max(width or 96, tw("btn", text) + 36)
            height = max(height, lh("btn") + 16)
            super().__init__(parent, width=w, height=height, background=bg,
                             highlightthickness=0, cursor="hand2")
            self.w, self.h = w, height
            self.bind("<Enter>", lambda e: self._set(hover=True))
            self.bind("<Leave>", lambda e: self._set(hover=False))
            self.bind("<ButtonRelease-1>", self._click)
            self.bind("<Configure>", lambda e: self._draw())
            self._draw()

        def _colors(self):
            if not self.enabled:
                return OFF_SOFT, "#A0A6B4", OFF_SOFT
            if self.kind == "primary":
                c = ACCENT_HOVER if self.hover else ACCENT
                return c, "white", c
            if self.kind == "danger":
                return ("#FBE9E9" if self.hover else "#FDF1F1"), DANGER, "#F6CFCF"
            if self.kind == "soft":
                return ("#DCE6FD" if self.hover else ACCENT_SOFT), ACCENT, ACCENT_SOFT
            if self.kind == "remote":
                c = REMOTE_HOVER if self.hover else REMOTE
                return c, "white", c
            if self.kind == "remotesoft":
                return ("#E6DCFD" if self.hover else REMOTE_SOFT), REMOTE_TEXT, REMOTE_SOFT
            return ("#F1F3F8" if self.hover else CARD), TEXT, LINE

        def _draw(self):
            self.delete("all")
            w, h = self.winfo_width() or self.w, self.winfo_height() or self.h
            fill, fg, border = self._colors()
            _round_rect(self, 1, 1, w - 1, h - 1, h // 2, fill=fill, outline=border)
            self.create_text(w / 2, h / 2, text=self.text_, fill=fg, font=F["btn"])

        def _set(self, hover=None):
            if hover is not None:
                self.hover = hover
            self._draw()

        def _click(self, _e):
            if self.enabled and self.command:
                self.command()

        def config_(self, text=None, kind=None, enabled=None):
            if text is not None:
                self.text_ = text
                need = max(self.w, tw("btn", text) + 36)
                if need != int(self["width"]):
                    self.configure(width=need)
            if kind is not None:
                self.kind = kind
            if enabled is not None:
                self.enabled = enabled
                self.configure(cursor="hand2" if enabled else "arrow")
            self._draw()

    def card(parent, **pack):
        outer = tk.Frame(parent, background=LINE, padx=1, pady=1)
        inner = tk.Frame(outer, background=CARD, padx=18, pady=16)
        inner.pack(fill="both", expand=True)
        if pack:
            outer.pack(**pack)
        return outer, inner

    def label(parent, text="", font="body", fg=TEXT, bg=CARD, **kw):
        kw.setdefault("anchor", "w")
        kw.setdefault("justify", "left")
        return tk.Label(parent, text=text, font=F[font], foreground=fg,
                        background=bg, **kw)

    def link(parent, text, command, bg=CARD):
        lab = label(parent, text, "small", ACCENT, bg, cursor="hand2")
        lab.bind("<Button-1>", lambda e: command())
        return lab

    def entry(parent, var, width=22):
        box = tk.Frame(parent, background=LINE, padx=1, pady=1)
        e = tk.Entry(box, textvariable=var, width=width, font=(fam, 13), relief="flat",
                     background="#FAFBFD", foreground=TEXT, insertbackground=TEXT,
                     highlightthickness=0)
        e.pack(ipady=7, ipadx=8, fill="x")
        e.bind("<FocusIn>", lambda ev: box.configure(background=ACCENT))
        e.bind("<FocusOut>", lambda ev: box.configure(background=LINE))
        return box

    # ---- header ----------------------------------------------------------------
    header = tk.Frame(root, background=CARD, padx=22, pady=14)
    header.pack(fill="x")
    tk.Frame(root, background=LINE, height=1).pack(fill="x")

    logo = tk.Canvas(header, width=36, height=36, background=CARD, highlightthickness=0)
    _round_rect(logo, 0, 0, 36, 36, 10, fill=ACCENT, outline=ACCENT)
    logo.create_polygon(12, 8, 12, 27, 17, 22, 21, 30, 24, 28.5, 20, 21, 27, 21,
                        fill="white", outline="white")
    logo.create_rectangle(27, 13, 32, 16, fill="white", width=0)
    logo.pack(side="left")
    title_box = tk.Frame(header, background=CARD)
    title_box.pack(side="left", padx=(12, 0))
    label(title_box, "edgeflow", "title").pack(anchor="w")
    title_sub = label(title_box, "Mouse & keyboard sharing and remote screen", "small",
                      MUTED)
    title_sub.pack(anchor="w")

    main_btn = Pill(header, "Start sharing", width=150, height=40)
    main_btn.pack(side="right")
    SH = lh("small") + 12
    status = tk.Canvas(header, width=150, height=SH, background=CARD,
                       highlightthickness=0)
    status.pack(side="right", padx=(0, 14))

    def draw_status(text: str, on: bool) -> None:
        status.delete("all")
        w = tw("small", text) + 40
        status.configure(width=w)
        _round_rect(status, 1, 1, w - 1, SH - 1, SH // 2,
                    fill=GOOD_SOFT if on else OFF_SOFT,
                    outline=GOOD_SOFT if on else OFF_SOFT)
        m = SH // 2
        status.create_oval(12, m - 4, 20, m + 4, fill=GOOD if on else "#9AA1B0", width=0)
        status.create_text(27, m, text=text, anchor="w", font=F["small"],
                           fill=GOOD if on else MUTED)

    # ---- side menu: the two flows + settings ---------------------------------------
    # edgeflow does two separate things and the window keeps them apart:
    # Mouse & keyboard (blue) and Remote screen (purple).
    outer = tk.Frame(root, background=BG)
    outer.pack(fill="both", expand=True)
    side = tk.Frame(outer, background=CARD, padx=12, pady=16, width=236)
    side.pack(side="left", fill="y")
    side.pack_propagate(False)
    tk.Frame(outer, background=LINE, width=1).pack(side="left", fill="y")
    body = tk.Frame(outer, background=BG, padx=22, pady=16)
    body.pack(side="left", fill="both", expand=True)

    mode = {"view": cfg.get("last_view") if cfg.get("last_view") in
            ("mouse", "remote", "settings") else "mouse"}
    SECTIONS = (("mouse", "Mouse & keyboard", ACCENT, ACCENT_SOFT),
                ("remote", "Remote screen", REMOTE, REMOTE_SOFT),
                ("settings", "Settings", TEXT, OFF_SOFT))
    side_items: dict = {}

    def draw_icon(cv, kind: str, color: str, bg: str) -> None:
        cv.delete("all")
        cv.configure(background=bg)
        w = 2
        if kind == "mouse":
            _round_rect(cv, 6, 3, 18, 21, 6, fill="", outline=color, width=w)
            cv.create_line(12, 7, 12, 11, fill=color, width=w)
        elif kind == "remote":
            _round_rect(cv, 2, 5, 15, 15, 2, fill="", outline=color, width=w)
            _round_rect(cv, 17, 8, 22, 20, 1, fill="", outline=color, width=w)
            cv.create_line(6, 19, 12, 19, fill=color, width=w)
        else:
            cv.create_oval(8, 8, 16, 16, outline=color, width=w)
            for x1, y1, x2, y2 in ((12, 2, 12, 6), (12, 18, 12, 22), (2, 12, 6, 12),
                                   (18, 12, 22, 12), (5, 5, 7.5, 7.5), (16.5, 16.5, 19, 19),
                                   (5, 19, 7.5, 16.5), (16.5, 7.5, 19, 5)):
                cv.create_line(x1, y1, x2, y2, fill=color, width=w)

    def draw_side() -> None:
        for key, (row, cv, lab, color, soft) in side_items.items():
            on = mode["view"] == key
            bg = soft if on else CARD
            row.configure(background=bg)
            lab.configure(background=bg, foreground=color if on else "#3A4150",
                          font=F["btn"] if on else F["body"])
            draw_icon(cv, key, color if on else MUTED, bg)

    def pick_view(key: str) -> None:
        mode["view"] = key
        cfg["last_view"] = key
        config.save(cfg)
        draw_side()
        show_view()
        scroller.yview_moveto(0)

    for key, text, color, soft in SECTIONS:
        row = tk.Frame(side, background=CARD, padx=12, pady=10, cursor="hand2")
        row.pack(fill="x", pady=2)
        cv = tk.Canvas(row, width=24, height=24, background=CARD, highlightthickness=0)
        cv.pack(side="left")
        lab = label(row, text, "body", bg=CARD)
        lab.pack(side="left", padx=(10, 0))
        for w in (row, cv, lab):
            w.bind("<Button-1>", lambda e, k=key: pick_view(k))
        side_items[key] = (row, cv, lab, color, soft)
    label(side, "Ctrl + Alt + Backspace brings the mouse back", "small", MUTED,
          wraplength=190).pack(side="bottom", anchor="w", padx=12)

    def section_head(parent, key: str, title: str, sub: str) -> None:
        _k, _t, color, soft = next(x for x in SECTIONS if x[0] == key)
        h = tk.Frame(parent, background=BG)
        h.pack(fill="x", pady=(0, 14))
        box = tk.Canvas(h, width=44, height=44, background=BG, highlightthickness=0)
        _round_rect(box, 0, 0, 44, 44, 12, fill=soft, outline=soft)
        ic = tk.Canvas(box, width=24, height=24, background=soft, highlightthickness=0)
        draw_icon(ic, key, color, soft)
        box.create_window(22, 22, window=ic)
        box.pack(side="left")
        tx = tk.Frame(h, background=BG)
        tx.pack(side="left", padx=(12, 0), fill="x", expand=True)
        label(tx, title, "title", bg=BG).pack(anchor="w")
        autowrap(label(tx, sub, "small", MUTED, bg=BG), 10).pack(anchor="w", fill="x")

    # Views scroll when the window is short, and stack into one column when narrow.
    scroll_box = tk.Frame(body, background=BG)
    scroll_box.pack(fill="both", expand=True)
    scroller = tk.Canvas(scroll_box, background=BG, highlightthickness=0)
    vbar = tk.Scrollbar(scroll_box, orient="vertical", command=scroller.yview, width=10,
                        relief="flat", borderwidth=0, troughcolor=BG, background=LINE,
                        activebackground="#C9CED9", elementborderwidth=0)
    scroller.configure(yscrollcommand=vbar.set)
    scroller.pack(side="left", fill="both", expand=True)
    views = tk.Frame(scroller, background=BG)
    views_id = scroller.create_window(0, 0, window=views, anchor="nw")
    layout_state = {"narrow": None}

    def fit_views(_e=None) -> None:
        cw, ch = scroller.winfo_width(), scroller.winfo_height()
        need = views.winfo_reqheight()
        scroller.itemconfigure(views_id, width=cw, height=max(ch, need))
        scroller.configure(scrollregion=(0, 0, cw, max(ch, need)))
        if need > ch + 2:
            if not vbar.winfo_ismapped():
                vbar.pack(side="right", fill="y")
        elif vbar.winfo_ismapped():
            vbar.pack_forget()
            scroller.yview_moveto(0)
        narrow = cw < 700
        if narrow != layout_state["narrow"]:
            layout_state["narrow"] = narrow
            relayout(narrow)

    scroller.bind("<Configure>", fit_views)
    views.bind("<Configure>", lambda e: root.after_idle(fit_views))

    def on_wheel(e) -> None:
        if not vbar.winfo_ismapped():
            return
        step = -1 if (getattr(e, "num", 0) == 4 or getattr(e, "delta", 0) > 0) else 1
        scroller.yview_scroll(step * 3, "units")

    root.bind_all("<MouseWheel>", on_wheel, add="+")
    root.bind_all("<Button-4>", on_wheel, add="+")
    root.bind_all("<Button-5>", on_wheel, add="+")

    # =============================================================== share view
    mouse_view = tk.Frame(views, background=BG)
    section_head(mouse_view, "mouse", "Mouse & keyboard",
                 "Use this PC's mouse and keyboard on your phones, tablets and other PCs "
                 "· same Wi-Fi. Clipboard, files and sound come along.")
    share = tk.Frame(mouse_view, background=BG)
    share.pack(fill="both", expand=True)
    share.columnconfigure(0, weight=5, uniform="c")
    share.columnconfigure(1, weight=4, uniform="c")
    share.rowconfigure(0, weight=1)

    if on_wayland():
        warn = tk.Frame(body, background="#FEF3E2", padx=16, pady=12,
                        highlightthickness=1, highlightbackground="#F5D9A8")
        warn.pack(fill="x", pady=(12, 0), before=scroll_box)
        label(warn, "The mouse can't cross on Wayland", "btn", "#92400E", "#FEF3E2").pack(
            anchor="w")
        autowrap(label(warn, WAYLAND_HELP + " Or click below: it asks for your password, "
                       "then restart the computer.", "small", "#92400E", "#FEF3E2"), 36).pack(
            anchor="w", fill="x", pady=(2, 0))

        def do_switch() -> None:
            def work() -> None:
                ok, msg = switch_to_xorg()
                results.put(("xorg", (ok, msg)))
            threading.Thread(target=work, name="ef-xorg", daemon=True).start()

        Pill(warn, "Switch to Xorg", do_switch, kind="primary", height=34,
             bg="#FEF3E2").pack(anchor="w", pady=(8, 0))

    # macOS: Accessibility + Input Monitoring, requested and checked live
    from . import macperm
    mac_st = macperm.status()
    if mac_st is not None and not all(mac_st.values()):
        macperm.request()                      # macOS shows its own prompts
        mwarn = tk.Frame(body, background="#FEF3E2", padx=16, pady=12,
                         highlightthickness=1, highlightbackground="#F5D9A8")
        mwarn.pack(fill="x", pady=(12, 0), before=scroll_box)
        mtitle = label(mwarn, "", "btn", "#92400E", "#FEF3E2")
        mtitle.pack(anchor="w")
        autowrap(label(mwarn, "macOS blocks edgeflow from using the mouse and keyboard "
                              "until you allow it. Turn edgeflow on in System Settings → "
                              "Privacy & Security, then come back.", "small", "#92400E",
                       "#FEF3E2"), 36).pack(anchor="w", fill="x", pady=(2, 0))
        mrow = tk.Frame(mwarn, background="#FEF3E2")
        mrow.pack(anchor="w", pady=(8, 0))
        Pill(mrow, "Open Accessibility", lambda: macperm.open_settings("accessibility"),
             height=34, bg="#FEF3E2").pack(side="left")
        Pill(mrow, "Open Input Monitoring", lambda: macperm.open_settings("input"),
             kind="ghost", height=34, bg="#FEF3E2").pack(side="left", padx=(8, 0))

        def recheck() -> None:
            st = macperm.status() or {}
            if all(st.values()):
                mwarn.destroy()
                append_log("macOS permissions granted - restart sharing if the mouse "
                           "doesn't cross yet")
                return
            mtitle.configure(text=f"Allow {macperm.missing_text(st)} for edgeflow")
            root.after(2000, recheck)
        root.after(100, recheck)

    # remote screen: always visible while someone sees this screen
    RED, RED_SOFT, RED_LINE = "#B91C1C", "#FDECEC", "#F5C2C2"
    sbanner = tk.Frame(body, background=RED_SOFT, padx=16, pady=10,
                       highlightthickness=1, highlightbackground=RED_LINE)
    sb_text = label(sbanner, "", "btn", RED, RED_SOFT)
    sb_text.pack(side="left", fill="x", expand=True, anchor="w")
    sb_stop = Pill(sbanner, "Stop", lambda: threading.Thread(
        target=session.stop_screens, daemon=True).start(), kind="danger", height=32,
        width=90, bg=RED_SOFT)
    sb_stop.pack(side="right")
    sb_state = {"key": None}

    def render_screen_banner() -> None:
        viewers = session.screen_viewers()
        key = repr([(v["viewer"], v["mode"]) for v in viewers])
        if key == sb_state["key"]:
            return
        sb_state["key"] = key
        if not viewers:
            sbanner.pack_forget()
            return
        names = ", ".join(v["viewer"] for v in viewers)
        verb = "controlling" if any(v["mode"] == "control" for v in viewers) else "viewing"
        sb_text.configure(text=f"●  {names} {'is' if len(viewers) == 1 else 'are'} "
                               f"{verb} this screen")
        sbanner.pack(fill="x", pady=(12, 0), before=scroll_box)

    c_out, conn = card(share)
    c_out.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
    label(conn, "Add a phone or tablet", "h2").pack(anchor="w")
    autowrap(label(conn, "On the phone: edgeflow → Mouse & keyboard. This PC shows up "
                         "there; tap it, scan the code, or type the address and code.",
                   "small", MUTED)
             ).pack(anchor="w", fill="x", pady=(4, 12))

    conn_row = tk.Frame(conn, background=CARD)
    conn_row.pack(fill="x")
    facts = tk.Frame(conn_row, background=CARD)
    facts.pack(side="left", fill="y", anchor="n")
    ip_var = tk.StringVar(value=local_ip())
    code_var = tk.StringVar(value=cfg["code"])
    label(facts, "ADDRESS", "small", MUTED).pack(anchor="w")
    label(facts, textvariable=ip_var, font="h1").pack(anchor="w")
    label(facts, "PAIRING CODE", "small", MUTED).pack(anchor="w", pady=(10, 0))
    label(facts, textvariable=code_var, font="h1", fg=ACCENT).pack(anchor="w")

    def new_code() -> None:
        if session.mode == "host":
            messagebox.showinfo("edgeflow", "Stop sharing first, then make a new code.")
            return
        cfg["code"] = protocol.make_code()
        config.save(cfg)
        code_var.set(cfg["code"])

    link(facts, "Make a new code", new_code).pack(anchor="w", pady=(4, 0))

    qr_box = tk.Frame(conn_row, background=CARD)
    qr_canvas = tk.Canvas(qr_box, width=148, height=148, background=CARD,
                          highlightthickness=0)
    qr_canvas.pack()
    label(qr_box, "Scan with edgeflow", "small", MUTED).pack()

    def draw_qr() -> None:
        from .discovery import pair_uri
        m = qr_matrix(pair_uri(ip_var.get(), cfg.get("port", 47821),
                               code_var.get(), cfg["name"]))
        if m is None:
            return
        qr_box.pack(side="right", anchor="n")
        qr_canvas.delete("all")
        _round_rect(qr_canvas, 0, 0, 148, 148, 14, fill="white", outline=LINE)
        if not pricing.has("qr_pair"):        # premium: show a lock in place of the code
            qr_canvas.create_text(74, 62, text="QR pairing", font=F["body"], fill=TEXT)
            qr_canvas.create_text(74, 88, text="Premium", font=F["small"], fill=MUTED)
            return
        n = len(m)
        cell = max(2, 124 // n)
        off = (148 - cell * n) // 2
        for y, row in enumerate(m):
            for x, on in enumerate(row):
                if on:
                    qr_canvas.create_rectangle(off + x * cell, off + y * cell,
                                               off + (x + 1) * cell, off + (y + 1) * cell,
                                               fill=TEXT, width=0)

    ip_var.trace_add("write", lambda *_: draw_qr())
    code_var.trace_add("write", lambda *_: draw_qr())
    draw_qr()

    tk.Frame(conn, background=LINE, height=1).pack(fill="x", pady=(16, 10))
    autowrap(label(conn, "Mouse stuck on another screen? Press Ctrl + Alt + Backspace "
                         "to bring it back.", "small", MUTED)).pack(anchor="w", fill="x")

    d_out, devbox = card(share)
    d_out.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
    dev_head = tk.Frame(devbox, background=CARD)
    dev_head.pack(fill="x")
    label(dev_head, "Devices", "h2").pack(side="left")
    dev_count = label(dev_head, "", "small", MUTED)
    dev_count.pack(side="right")
    dev_list = tk.Frame(devbox, background=CARD)
    dev_list.pack(fill="x", pady=(10, 0))
    selected = {"name": None}

    # ---- layout editor: drag a device to the edge where it sits --------------
    lay_head = tk.Frame(devbox, background=CARD)
    lay_head.pack(fill="x", pady=(14, 0))
    label(lay_head, "Screen layout", "h2").pack(side="left")
    label(lay_head, "drag a device to its side", "small", MUTED).pack(side="right")
    lay = tk.Canvas(devbox, width=300, height=150, background=CARD, highlightthickness=0)
    lay.pack(pady=(6, 0))
    LAY = {"cx": 150, "cy": 75, "mw": 110, "mh": 66}
    drag: dict = {}

    def chip_pos(side: str) -> tuple[float, float]:
        cx, cy, mw, mh = LAY["cx"], LAY["cy"], LAY["mw"], LAY["mh"]
        return {"left": (cx - mw / 2 - 42, cy), "right": (cx + mw / 2 + 42, cy),
                "top": (cx, cy - mh / 2 - 20), "bottom": (cx, cy + mh / 2 + 20)}[side]

    def draw_chip(name: str, x: float, y: float, tag: str, active: bool) -> None:
        short = name if len(name) <= 10 else name[:9] + "…"
        w = 18 + 7 * len(short)
        _round_rect(lay, x - w / 2, y - 12, x + w / 2, y + 12, 12,
                    fill=GOOD if active else ACCENT, outline="", tags=(tag, "chip"))
        lay.create_text(x, y, text=short, fill="white", font=F["small"], tags=(tag, "chip"))

    def draw_layout() -> None:
        lay.delete("all")
        cx, cy, mw, mh = LAY["cx"], LAY["cy"], LAY["mw"], LAY["mh"]
        for side in ("left", "right", "top", "bottom"):
            x, y = chip_pos(side)
            _round_rect(lay, x - 34, y - 13, x + 34, y + 13, 13, fill="", outline=LINE,
                        dash=(3, 3))
        _round_rect(lay, cx - mw / 2, cy - mh / 2, cx + mw / 2, cy + mh / 2, 8,
                    fill=OFF_SOFT, outline="#C9CED9", width=2)
        lay.create_rectangle(cx - 10, cy + mh / 2, cx + 10, cy + mh / 2 + 6,
                             fill="#C9CED9", width=0)
        lay.create_text(cx, cy, text="This PC", fill=MUTED, font=F["small"])
        for d in session.devices() if session.mode == "host" else []:
            if d["side"]:
                x, y = chip_pos(d["side"])
                draw_chip(d["name"], x, y, "dev:" + d["name"], d["active"])

    def lay_press(e) -> None:
        hit = [t for i in lay.find_overlapping(e.x - 1, e.y - 1, e.x + 1, e.y + 1)
               for t in lay.gettags(i) if t.startswith("dev:")]
        if hit:
            drag.update(tag=hit[0], x=e.x, y=e.y)
            lay.tag_raise(hit[0])

    def lay_motion(e) -> None:
        if drag.get("tag"):
            lay.move(drag["tag"], e.x - drag["x"], e.y - drag["y"])
            drag.update(x=e.x, y=e.y)

    def lay_release(e) -> None:
        tag = drag.pop("tag", None)
        if not tag:
            return
        dx, dy = e.x - LAY["cx"], (e.y - LAY["cy"]) * (LAY["mw"] / LAY["mh"])
        side = ("right" if dx > 0 else "left") if abs(dx) >= abs(dy) else \
            ("bottom" if dy > 0 else "top")
        session.move_device(tag[4:], side)
        root.after(150, lambda: (draw_layout(), render_devices(force=True)))

    lay.bind("<ButtonPress-1>", lay_press)
    lay.bind("<B1-Motion>", lay_motion)
    lay.bind("<ButtonRelease-1>", lay_release)

    def empty_state() -> None:
        label(dev_list, "No devices yet", "h2").pack(pady=(8, 0))
        label(dev_list, "Connected phones, tablets and PCs show up here.",
              "small", MUTED, wraplength=250, justify="center").pack()

    def device_row(d: dict) -> None:
        on = selected["name"] == d["name"]
        row = tk.Frame(dev_list, background=ACCENT_SOFT if on else CARD, padx=8, pady=8,
                       cursor="hand2")
        row.pack(fill="x", pady=2)
        av = tk.Canvas(row, width=34, height=34, background=row["background"],
                       highlightthickness=0)
        av.create_oval(1, 1, 33, 33, fill=GOOD_SOFT if d["active"] else ACCENT_SOFT,
                       width=0)
        ink = GOOD if d["active"] else ACCENT
        if d["platform"] == "android":          # phone / tablet outline
            _round_rect(av, 12, 8, 22, 26, 3, fill="", outline=ink, width=2)
            av.create_line(15.5, 23, 18.5, 23, fill=ink, width=2)
        else:                                   # monitor outline
            _round_rect(av, 8, 10, 26, 22, 2, fill="", outline=ink, width=2)
            av.create_line(14, 26, 20, 26, fill=ink, width=2)
        av.pack(side="left")
        txt = tk.Frame(row, background=row["background"])
        txt.pack(side="left", padx=(10, 0))
        label(txt, d["name"], "btn", bg=row["background"]).pack(anchor="w")
        where = ("Mouse is here now" if d["active"]
                 else f"{d['side'].capitalize()} edge of this screen" if d["side"]
                 else d["platform"])
        label(txt, where, "small", GOOD if d["active"] else MUTED,
              bg=row["background"]).pack(anchor="w")
        for w in (row, av, txt, *txt.winfo_children()):
            w.bind("<Button-1>", lambda e, n=d["name"]: (
                selected.update(name=n), render_devices(force=True)))

    last_devs: dict = {"key": None}

    def render_devices(force: bool = False) -> None:
        devs = session.devices() if session.mode == "host" else []
        key = repr(devs) + repr(selected["name"])
        if key == last_devs["key"] and not force:
            return
        last_devs["key"] = key
        names = [d["name"] for d in devs]
        if selected["name"] not in names:
            selected["name"] = names[0] if names else None
        for w in dev_list.winfo_children():
            w.destroy()
        if devs:
            for d in devs:
                device_row(d)
            dev_count.configure(text=f"{len(devs)} connected")
        else:
            empty_state()
            dev_count.configure(text="")
        drop_title.configure(text=f"Send files to {selected['name']}" if selected["name"]
                             else "Send files to a device")
        if not drag.get("tag"):
            draw_layout()

    # ---- Quick Drop ----------------------------------------------------------------
    q_out, quickc = card(share)
    q_out.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(16, 0))
    q_left = tk.Frame(quickc, background=CARD)
    q_left.pack(side="left", fill="x", expand=True)
    drop_title = label(q_left, "Send files to a device", "h2")
    drop_title.pack(anchor="w")
    autowrap(label(q_left, ("Drop files on this card" if DND_FILES else "Choose files") +
                   " - they land in the device's Downloads/edgeflow folder.", "small",
                   MUTED)).pack(anchor="w", fill="x", pady=(2, 0))
    q_links = tk.Frame(q_left, background=CARD)
    q_links.pack(anchor="w", pady=(6, 0))
    link(q_links, "Open received files",
         lambda: open_folder(session.agent.files_dir if session.agent
                             else os.path.expanduser("~/Downloads/edgeflow"))
         ).pack(side="left")
    float_var = tk.BooleanVar(value=bool(cfg.get("quick_drop", False)))
    if DND_FILES:
        float_lab = link(q_links, "", lambda: float_var.set(not float_var.get()))
        float_lab.pack(side="left", padx=(16, 0))
    send_btn = Pill(quickc, "Choose files", kind="soft", width=130)
    send_btn.pack(side="right")

    # =============================================================== join view
    j_out, jc = card(share)
    jc.columnconfigure(0, weight=1, uniform="j")
    jc.columnconfigure(1, weight=1, uniform="j")
    left = tk.Frame(jc, background=CARD)
    left.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
    right = tk.Frame(jc, background=CARD)
    right.grid(row=0, column=1, sticky="nsew")

    autowrap(label(left, "Use another PC's mouse and keyboard here", "h2"), 10).pack(
        anchor="w", fill="x")
    autowrap(label(left, "Start sharing on the other PC, then pick it on the right or type "
                         "what its window shows.", "small", MUTED)).pack(anchor="w", fill="x",
                                                                        pady=(4, 14))
    label(left, "ADDRESS", "small", MUTED).pack(anchor="w")
    host_var = tk.StringVar(value=cfg.get("last_host", ""))
    entry(left, host_var).pack(anchor="w", fill="x", pady=(2, 10))
    label(left, "PAIRING CODE", "small", MUTED).pack(anchor="w")
    jcode_var = tk.StringVar()
    entry(left, jcode_var).pack(anchor="w", fill="x", pady=(2, 14))
    join_btn = Pill(left, "Connect", width=140, height=40)
    join_btn.pack(anchor="w")

    def open_remote_viewer() -> None:
        # the viewer page that ships with the app works offline from disk; a
        # viewer_url in the config (e.g. the GitHub Pages copy) wins
        import pathlib
        import webbrowser
        from .internet import WEB_DIR
        url = cfg.get("viewer_url") or ""
        page = pathlib.Path(WEB_DIR, "index.html")
        if not url and page.exists():
            url = page.resolve().as_uri()
        webbrowser.open(url or "https://adhil-bit.github.io/one-tap/")


    fh = tk.Frame(right, background=CARD)
    fh.pack(fill="x")
    label(fh, "PCs on this Wi-Fi", "h2").pack(side="left")
    find_lab = link(fh, "Search again", lambda: on_find())
    find_lab.pack(side="right")
    found_list = tk.Frame(right, background=CARD)
    found_list.pack(fill="both", expand=True, pady=(10, 0))
    found: list[dict] = []

    def render_found(searching: bool = False) -> None:
        for w in found_list.winfo_children():
            w.destroy()
        if searching:
            label(found_list, "Searching...", "small", MUTED).pack(anchor="w")
            return
        if not found:
            label(found_list, "No PCs found yet. Is edgeflow sharing on the other PC, "
                              "on the same Wi-Fi?", "small", MUTED,
                  wraplength=300).pack(anchor="w")
            return
        for d in found:
            on = host_var.get() == d["address"]
            row = tk.Frame(found_list, background=ACCENT_SOFT if on else CARD,
                           padx=10, pady=8, cursor="hand2")
            row.pack(fill="x", pady=2)
            label(row, d["name"], "btn", bg=row["background"]).pack(anchor="w")
            label(row, f"{d['address']} - {d['platform']}", "small", MUTED,
                  bg=row["background"]).pack(anchor="w")
            for w in (row, *row.winfo_children()):
                w.bind("<Button-1>", lambda e, a=d["address"]: (host_var.set(a),
                                                                render_found()))

    # =========================================================== settings view
    settings_view = tk.Frame(views, background=BG)
    section_head(settings_view, "settings", "Settings",
                 f"This PC: {cfg.get('name') or 'this computer'}")
    settings = tk.Frame(settings_view, background=BG)
    settings.pack(fill="both", expand=True)
    settings.columnconfigure(0, weight=1, uniform="s")
    settings.columnconfigure(1, weight=1, uniform="s")
    s_out, sc_card = card(settings)
    s_out.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))
    label(sc_card, "Keyboard shortcuts", "h2").pack(anchor="w")
    label(sc_card, "Hold Ctrl + Alt and press the key.", "small", MUTED).pack(
        anchor="w", pady=(2, 10))
    sc_cfg = cfg.setdefault("shortcuts", {})

    class Switch(tk.Canvas):
        def __init__(self, parent, value: bool, on_change):
            super().__init__(parent, width=40, height=22, background=CARD,
                             highlightthickness=0, cursor="hand2")
            self.value, self.on_change = value, on_change
            self.bind("<Button-1>", self.flip)
            self.draw()

        def draw(self):
            self.delete("all")
            c = ACCENT if self.value else "#C9CED9"
            _round_rect(self, 1, 1, 39, 21, 10, fill=c, outline=c)
            x = 28 if self.value else 12
            self.create_oval(x - 8, 3, x + 8, 19, fill="white", width=0)

        def flip(self, _e=None):
            self.value = not self.value
            self.draw()
            self.on_change(self.value)

    SC_ROWS = (("return", "Backspace", "Bring the mouse back to this PC"),
               ("switch", "1 - 9", "Jump to device 1-9 (again: come back)"),
               ("quickdrop", "D", "Show or hide the floating drop zone"),
               ("capture", "S", "Phone screenshot, saved on this PC"),
               ("copycode", "V", "Copy the code from a phone notification"))

    def set_shortcut(key: str, val: bool) -> None:
        sc_cfg[key] = val
        config.save(cfg)
        if session.agent is not None:
            session.agent.shortcuts[key] = val

    KEYW = max(tw("small", c) for _k, c, _d in SC_ROWS) + 18
    sc_rows = tk.Frame(sc_card, background=CARD)
    sc_rows.pack(fill="x")
    sc_rows.columnconfigure(1, weight=1)
    for i, (key, combo, desc) in enumerate(SC_ROWS):
        # key | description (wraps) | switch - the switch can never be pushed out
        tk.Label(sc_rows, text=combo, font=F["small"], foreground=TEXT,
                 background="#EEF0F5", padx=6, pady=2).grid(
            row=i, column=0, sticky="w", pady=5, ipadx=max(0, (KEYW - tw("small", combo)) // 2 - 6))
        d = label(sc_rows, desc, "small", TEXT)
        d.grid(row=i, column=1, sticky="ew", padx=(10, 10))
        wrapped.append((d, KEYW + 80))
        Switch(sc_rows, bool(sc_cfg.get(key, True)),
               lambda v, k=key: set_shortcut(k, v)).grid(row=i, column=2, sticky="e")
    sc_rows.bind("<Configure>", lambda e: [
        l.configure(wraplength=max(100, e.width - p_))
        for l, p_ in wrapped if l.master is sc_rows], add="+")
    autowrap(label(sc_card, "Keys typed while the mouse is on a phone also control it: "
                            "Alt+Up/Down volume, Alt+Shift+Up/Down brightness, Alt+Tab "
                            "recent apps, PrintScreen screenshot, Esc back, Ctrl+A/C/X/V "
                            "editing. Hold the right button and draw for gestures.",
                   "small", MUTED)).pack(anchor="w", fill="x", pady=(12, 0))

    f_out, fc = card(settings)
    f_out.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
    label(fc, "Received files", "h2").pack(anchor="w")
    files_var = tk.StringVar(value=cfg.get("files_dir") or
                             os.path.expanduser("~/Downloads/edgeflow"))
    autowrap(label(fc, textvariable=files_var, font="small", fg=MUTED)).pack(
        anchor="w", pady=(4, 8))

    def change_folder() -> None:
        from tkinter import filedialog
        d = filedialog.askdirectory(initialdir=files_var.get(),
                                    title="Where should received files go?")
        if d:
            cfg["files_dir"] = d
            config.save(cfg)
            files_var.set(d)
            if session.agent is not None:
                session.agent.files_dir = d

    fr = tk.Frame(fc, background=CARD)
    fr.pack(anchor="w")
    Pill(fr, "Change folder", change_folder, kind="ghost", width=130, height=32).pack(
        side="left")
    Pill(fr, "Open", lambda: open_folder(files_var.get()), kind="ghost", width=80,
         height=32).pack(side="left", padx=(8, 0))

    g_out, gc = card(settings)
    g_out.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(16, 0))
    label(gc, "General", "h2").pack(anchor="w", pady=(0, 6))

    def pref_row(parent, key: str, text: str, default: bool, on_change=None) -> None:
        row = tk.Frame(parent, background=CARD)
        row.pack(fill="x", pady=5)
        label(row, text, "small").pack(side="left")

        def chg(v: bool) -> None:
            cfg[key] = v
            config.save(cfg)
            if on_change:
                on_change(v)
        Switch(row, bool(cfg.get(key, default)), chg).pack(side="right")

    pref_row(gc, "autostart_share", "Start sharing when edgeflow opens", True)
    pref_row(gc, "show_notifications", "Show phone notifications on this PC", True)
    pref_row(gc, "share_audio", "Speaker sync: play this PC's sound on devices", True,
             lambda v: threading.Thread(target=session.set_audio, args=(v,),
                                        daemon=True).start())

    settings.rowconfigure(0, weight=1)

    h_out, hc = card(settings)
    label(hc, "Connection help", "h2").pack(anchor="w", pady=(0, 6))

    def help_row(title: str, sub: str, action: str, fn) -> None:
        row = tk.Frame(hc, background=CARD)
        row.pack(fill="x", pady=5)
        t = tk.Frame(row, background=CARD)
        t.pack(side="left", fill="x", expand=True)
        label(t, title, "small").pack(anchor="w")
        autowrap(label(t, sub, "small", MUTED), 120).pack(anchor="w", fill="x")
        if fn is None:
            label(row, action, "small", GOOD).pack(side="right")
        else:
            link(row, action, fn).pack(side="right")

    if sys.platform.startswith("linux"):
        if on_wayland():
            help_row("Display server: Wayland", "The mouse can't cross on Wayland. "
                     "Switch to Xorg, then restart.", "Switch to Xorg",
                     lambda: threading.Thread(target=lambda: results.put(
                         ("xorg", switch_to_xorg())), daemon=True).start())
        else:
            help_row("Display server: Xorg", "Needed to share the mouse", "✓ Ready", None)
    help_row("Relay for mobile data", "Free TURN server for networks that block direct "
             "links (remote screen)", "Set up", lambda: relay_dialog())
    help_row("Activity log", "What happened, for troubleshooting", "Show",
             lambda: toggle_activity())

    # Paid plans: hidden until edgeflow.pricing.PRICING_ENABLED is switched on.
    plans = pricing.visible_plans()
    if plans:
        label(hc, "Plans", "h2").pack(anchor="w", pady=(14, 6))
        for plan in plans:
            help_row(plan.name, pricing.price_label(plan), "Coming soon", None)

    # ---- Premium: license key and the phone camera ------------------------------
    label(hc, "Premium", "h2").pack(anchor="w", pady=(14, 4))
    prem_status = autowrap(label(hc, "", "small", MUTED), 120)
    prem_status.pack(anchor="w", fill="x")
    key_row = tk.Frame(hc, background=CARD)
    key_var = tk.StringVar()
    entry(key_row, key_var, width=26).pack(side="left", fill="x", expand=True)

    def render_premium() -> None:
        info = pricing.license_info()
        names = ", ".join(pricing.FEATURE_NAMES.values())
        days = pricing.trial_days_left()
        basic = " and ".join(pricing.BASIC_NAMES.values())
        if pricing.TRIAL_DAYS <= 0 or not pricing.PAID_FEATURES_LOCKED:
            free_line = ""
        elif days > 0:
            free_line = f"{basic}: free for {days} more day{'s' if days != 1 else ''}. "
        else:
            free_line = f"{basic}: the free year has ended. "
        if not pricing.PAID_FEATURES_LOCKED:
            prem_status.configure(text=f"Included: {names}.", foreground=MUTED)
            key_row.pack_forget()
        elif info:
            prem_status.configure(text=f"License active on this PC. {free_line}", foreground=GOOD)
            key_row.pack_forget()
        else:
            prem_status.configure(text=f"{free_line}Premium, one-time purchase: {names}. "
                                       "Have a license key? Paste it here.", foreground=MUTED)
            key_row.pack(fill="x", pady=(6, 0), after=prem_status)
        draw_qr()

    def unlock() -> None:
        if pricing.set_license(key_var.get()):
            key_var.set("")
            if session.agent is not None:
                session.agent.share_license()
            append_log("premium license accepted")
        else:
            messagebox.showwarning("edgeflow", "That license key isn't valid. Check that you "
                                   "pasted all of it, starting with EF1-.")
        render_premium()

    Pill(key_row, "Unlock", unlock, kind="primary", width=96, height=38).pack(side="left", padx=(8, 0))

    cam_row = tk.Frame(hc, background=CARD)
    cam_row.pack(fill="x", pady=(10, 0))
    cam_text = tk.Frame(cam_row, background=CARD)
    cam_text.pack(side="left", fill="x", expand=True)
    label(cam_text, "Phone as webcam", "small").pack(anchor="w")
    cam_status = autowrap(label(cam_text, "Open edgeflow on the phone, then Webcam.", "small", MUTED), 140)
    cam_status.pack(anchor="w", fill="x")
    cam_links = tk.Frame(cam_row, background=CARD)
    cam_links.pack(side="right", anchor="n")
    cam_win: dict = {"top": None, "label": None, "photo": None}

    def open_camera_window() -> None:
        if not pricing.has("webcam"):
            messagebox.showinfo("edgeflow", pricing.locked_note("webcam"))
            return
        if cam_win["top"] is not None and cam_win["top"].winfo_exists():
            cam_win["top"].lift()
            return
        top = tk.Toplevel(root)
        top.title("edgeflow - Phone camera")
        top.configure(background="#000000")
        lab = tk.Label(top, background="#000000", foreground="#FFFFFF",
                       text="Waiting for the phone camera...", width=64, height=20)
        lab.pack(fill="both", expand=True)
        cam_win.update(top=top, label=lab)

    def toggle_virtual() -> None:
        if not pricing.has("webcam"):
            messagebox.showinfo("edgeflow", pricing.locked_note("webcam"))
            return
        if session.agent is None:
            messagebox.showinfo("edgeflow", "Start sharing first, then connect the phone.")
            return
        cam = session.agent.webcam
        if cam.status()["virtual"]:
            cam.stop_virtual()
            append_log("virtual camera off")
        else:
            ok, msg = cam.start_virtual()
            append_log(msg)
            if not ok:
                messagebox.showinfo("edgeflow", msg)

    link(cam_links, "Camera window", open_camera_window).pack(anchor="e")
    link(cam_links, "Virtual camera", toggle_virtual).pack(anchor="e")

    prem_seen = {"on": None}

    def render_camera() -> None:
        on = bool(pricing.license_info())
        if on != prem_seen["on"]:            # a key pasted here or shared by the phone
            prem_seen["on"] = on
            render_premium()
        cam = session.agent.webcam if session.agent is not None else None
        st = cam.status() if cam else {}
        if not pricing.has("webcam"):
            cam_status.configure(text="Premium: use the phone's camera in Zoom, Meet or OBS.")
        elif st.get("live"):
            extra = f" Virtual camera: {st['device']}." if st.get("virtual") else ""
            cam_status.configure(text=f"Live from {st.get('source') or 'your phone'}.{extra}")
        else:
            cam_status.configure(text="Open edgeflow on the phone, then Webcam.")
        top = cam_win["top"]
        if cam and top is not None and top.winfo_exists() and cam.latest and st.get("live"):
            try:
                import io
                from PIL import Image, ImageTk
                img = Image.open(io.BytesIO(cam.latest))
                img.thumbnail((max(320, top.winfo_width()), max(240, top.winfo_height())))
                cam_win["photo"] = ImageTk.PhotoImage(img)
                cam_win["label"].configure(image=cam_win["photo"], text="")
            except Exception:  # noqa: BLE001 - a bad frame just waits for the next
                pass
        root.after(80 if (top is not None and st.get("live")) else 700, render_camera)

    render_premium()
    root.after(700, render_camera)

    # ---- "Update available" popup ----------------------------------------------
    update_box: dict = {"info": None, "shown": False}

    def check_updates() -> None:
        from . import updates

        def work() -> None:
            update_box["info"] = updates.check(skip=cfg.get("skip_version", ""))
        threading.Thread(target=work, daemon=True, name="ef-update").start()
        root.after(8000, show_update)
        root.after(12 * 3600 * 1000, check_updates)     # long-running sessions check again

    def show_update() -> None:
        info = update_box["info"]
        if not info or update_box["shown"]:
            return
        update_box["shown"] = True
        top = tk.Toplevel(root)
        top.title("edgeflow update")
        top.configure(background=CARD)
        top.resizable(False, False)
        top.transient(root)
        box = tk.Frame(top, background=CARD, padx=26, pady=22)
        box.pack(fill="both", expand=True)
        label(box, f"Update available: edgeflow {info['version']}", "h2").pack(anchor="w")
        if info.get("title"):
            label(box, info["title"], "body", MUTED).pack(anchor="w", pady=(2, 10))
        if info.get("notes"):
            label(box, "What's fixed and new", "small").pack(anchor="w", pady=(4, 4))
            for note in info["notes"]:
                note_lab = label(box, "\u2022  " + note, "body")
                note_lab.configure(wraplength=440, justify="left")
                note_lab.pack(anchor="w", fill="x")
        row = tk.Frame(box, background=CARD)
        row.pack(fill="x", pady=(18, 0))

        def download() -> None:
            import webbrowser
            webbrowser.open(info.get("link") or "https://adhil-bit.github.io/one-tap/")
            top.destroy()

        def skip() -> None:
            cfg["skip_version"] = info["version"]
            config.save(cfg)
            top.destroy()

        Pill(row, "Download update", download, kind="primary", width=170, height=40).pack(side="left")
        link(row, "Later", top.destroy).pack(side="left", padx=(16, 0))
        link(row, "Skip this version", skip).pack(side="left", padx=(16, 0))
        append_log(f"update available: edgeflow {info['version']}")

    root.after(4000, check_updates)

    # ---- Internet access (Share tab) -----------------------------------------------
    from .internet import VIEWER_URL, new_id, pretty_id
    remote_view = tk.Frame(views, background=BG)
    section_head(remote_view, "remote", "Remote screen",
                 "See and control a device from anywhere, like AnyDesk, or let someone "
                 "see and control this PC. Works over the internet.")
    remote = tk.Frame(remote_view, background=BG)
    remote.pack(fill="both", expand=True)
    remote.columnconfigure(0, weight=1, uniform="r")
    remote.columnconfigure(1, weight=1, uniform="r")
    i_out, ic = card(remote)
    i_out.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(16, 0))
    i_top = tk.Frame(ic, background=CARD)
    i_top.pack(fill="x")
    i_text = tk.Frame(i_top, background=CARD)
    i_text.pack(side="left", fill="x", expand=True)
    label(i_text, "Let others control this PC", "h2").pack(anchor="w")
    viewer_url = cfg.get("viewer_url") or VIEWER_URL
    autowrap(label(i_text, "Anyone with the ID and code can see this screen from any "
                           "browser. Free, encrypted, no account. Needs Chrome, Edge or "
                           "Chromium on this PC.", "small", MUTED), 70
             ).pack(anchor="w", fill="x", pady=(2, 0))
    i_detail = tk.Frame(ic, background=CARD)
    i_ids = tk.Frame(i_detail, background=CARD)
    i_ids.pack(anchor="w", fill="x", pady=(8, 0))
    i_idcol = tk.Frame(i_ids, background=CARD)
    i_idcol.pack(anchor="w")
    label(i_idcol, "PC ID", "small", MUTED).pack(anchor="w")
    i_id = label(i_idcol, "", "h1", REMOTE_TEXT)
    i_id.pack(anchor="w")
    i_codecol = tk.Frame(i_ids, background=CARD)
    i_codecol.pack(anchor="w", pady=(8, 0))
    label(i_codecol, "PAIRING CODE", "small", MUTED).pack(anchor="w")
    label(i_codecol, textvariable=code_var, font="h1", fg=REMOTE_TEXT).pack(anchor="w")
    i_state = label(i_detail, "", "small", MUTED)
    i_state.pack(anchor="w")
    i_links = tk.Frame(i_detail, background=CARD)
    i_links.pack(anchor="w", pady=(6, 0))
    i_last = {"key": None}

    def internet_toggle(on: bool) -> None:
        cfg["internet"] = on
        if on and not cfg.get("internet_id"):
            cfg["internet_id"] = new_id()
        config.save(cfg)
        i_last["key"] = None

        def work() -> None:
            err = session.set_internet(on, cfg)
            if err:
                results.put(("inet_err", err))
        threading.Thread(target=work, name="ef-internet", daemon=True).start()

    def copy_link() -> None:
        root.clipboard_clear()
        root.clipboard_append(f"{viewer_url}#id={cfg.get('internet_id', '')}")
        append_log("viewer link copied - send it to your phone, tablet or laptop")

    def new_pc_id() -> None:
        if not messagebox.askyesno("edgeflow", "Make a new ID for this PC? Devices that "
                                   "saved the old ID will need the new one."):
            return
        cfg["internet_id"] = new_id()
        config.save(cfg)
        if cfg.get("internet"):
            internet_toggle(True)
        i_last["key"] = None

    def relay_dialog() -> None:
        win = tk.Toplevel(root)
        win.title("Relay for mobile data")
        win.configure(background=CARD, padx=18, pady=16)
        win.transient(root)
        autowrap(label(win, "Most networks connect directly. When both sides are on mobile "
                            "data (Jio, Airtel...) a relay may be needed. Make a free account "
                            "at metered.ca (Open Relay, 20 GB a month free) and paste its TURN "
                            "details here.", "small", MUTED), 36).pack(anchor="w", fill="x")
        vars_ = {}
        for k, title in (("turn_url", "TURN URL(s), comma separated"),
                         ("turn_user", "Username"), ("turn_pass", "Password")):
            label(win, title.upper(), "small", MUTED).pack(anchor="w", pady=(10, 0))
            v = tk.StringVar(value=cfg.get(k, ""))
            entry(win, v, width=40).pack(anchor="w", fill="x")
            vars_[k] = v

        def save() -> None:
            for k, v in vars_.items():
                cfg[k] = v.get().strip()
            config.save(cfg)
            win.destroy()
            if cfg.get("internet"):
                internet_toggle(True)
        Pill(win, "Save", save, height=34).pack(anchor="w", pady=(14, 0))

    link(i_links, "Copy link to send", copy_link).pack(side="left")
    link(i_links, "Relay (mobile data)", relay_dialog).pack(side="left", padx=(16, 0))
    link(i_links, "New ID", new_pc_id).pack(side="left", padx=(16, 0))
    Switch(i_top, bool(cfg.get("internet", False)), internet_toggle).pack(side="right",
                                                                         anchor="n")
    # remote screen access: Allow control / View only / Off
    srow = tk.Frame(ic, background=CARD)
    srow.pack(fill="x", pady=(12, 0))
    label(srow, "People who connect can", "small").pack(anchor="w")
    seg_row = tk.Frame(srow, background=CARD)
    seg_row.pack(anchor="w", pady=(6, 0))
    screen_choice = {"v": cfg.get("screen_access", "control")}
    screen_pills: dict = {}

    def pick_screen(choice: str) -> None:
        screen_choice["v"] = choice
        cfg["screen_access"] = choice
        config.save(cfg)
        for m, pill in screen_pills.items():
            pill.config_(kind="remote" if m == choice else "ghost")
        threading.Thread(target=session.set_screen_mode, args=(choice,),
                         daemon=True).start()

    for s_mode, s_text in (("control", "See and control"), ("view", "Only see"),
                           ("off", "Nobody")):
        s_pill = Pill(seg_row, s_text, lambda m=s_mode: pick_screen(m),
                      kind="remote" if screen_choice["v"] == s_mode else "ghost",
                      height=30)
        s_pill.pack(side="left", padx=(0, 6))
        screen_pills[s_mode] = s_pill

    # ---- control another device (opens the viewer in the browser) ----------------
    r_out, rc = card(remote)
    label(rc, "Control another device", "h2").pack(anchor="w")
    autowrap(label(rc, "PCs, laptops and Android phones running edgeflow. On the other "
                       "device: Remote screen → turn on access; it shows the ID and code.",
                   "small", MUTED)).pack(anchor="w", fill="x", pady=(2, 12))
    label(rc, "DEVICE ID", "small", MUTED).pack(anchor="w")
    rid_var = tk.StringVar(value=cfg.get("last_remote_id", ""))
    entry(rc, rid_var).pack(anchor="w", fill="x", pady=(2, 10))
    label(rc, "PAIRING CODE", "small", MUTED).pack(anchor="w")
    rcode_var = tk.StringVar()
    entry(rc, rcode_var).pack(anchor="w", fill="x", pady=(2, 14))

    def control_device() -> None:
        import webbrowser
        from urllib.parse import quote
        rid = "".join(ch for ch in rid_var.get() if ch.isdigit())
        code = rcode_var.get().strip()
        if len(rid) != 9 or len("".join(ch for ch in code if ch.isalnum())) < 6:
            messagebox.showwarning("edgeflow", "Type the 9-digit device ID and the "
                                               "6-digit pairing code from the other device.")
            return
        cfg["last_remote_id"] = pretty_id(rid)
        config.save(cfg)
        # the code stays in the page address after '#', which never leaves this PC
        webbrowser.open(f"{viewer_url}#id={rid}&code={quote(code)}&auto=1")

    Pill(rc, "Connect", control_device, kind="remote", width=140, height=40).pack(anchor="w")
    r_links = tk.Frame(rc, background=CARD)
    r_links.pack(anchor="w", pady=(12, 0))
    link(r_links, "Open the viewer", open_remote_viewer).pack(side="left")
    autowrap(label(rc, "No answer on mobile data? Add a free relay in Settings → "
                       "Connection help.", "small", MUTED)).pack(anchor="w", fill="x",
                                                                pady=(12, 0))

    def render_internet() -> None:
        info = session.internet_info()
        key = (cfg.get("internet"), cfg.get("internet_id"), repr(info), session.mode)
        if key == i_last["key"]:
            return
        i_last["key"] = key
        if not cfg.get("internet"):
            i_detail.pack_forget()
            return
        i_detail.pack(anchor="w", fill="x")
        i_id.configure(text=pretty_id(cfg.get("internet_id", "")))
        if session.mode != "host":
            text, color = "Starts when you share this PC", MUTED
        elif info is None:
            text, color = "Off", MUTED
        else:
            text, color = {
                "starting": ("Starting…", MUTED),
                "online": ("● Online" + (f" - {info['viewers']} connected" if info["viewers"]
                                         else " - waiting for a device"), GOOD),
                "offline": ("No internet - retrying", "#B45309"),
                "error": (info.get("message") or "Error", DANGER),
            }.get(info["state"], (info["state"], MUTED))
        i_state.configure(text=text, foreground=color)

    # ---- toasts (phone notifications, received screenshots) ------------------
    toasts: list = []

    def toast(title: str, text: str, actions=(), reply=None, timeout=9000) -> None:
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(background=LINE)
        inner = tk.Frame(win, background=CARD, padx=14, pady=12)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        top = tk.Frame(inner, background=CARD)
        top.pack(fill="x")
        label(top, title, "btn").pack(side="left")
        x = label(top, "×", "h2", MUTED, cursor="hand2")
        x.pack(side="right")
        label(inner, text, "small", MUTED, wraplength=300).pack(anchor="w", pady=(4, 0))
        row = tk.Frame(inner, background=CARD)
        row.pack(anchor="w", pady=(8, 0))
        state = {"hold": False}

        def close() -> None:
            if win in toasts:
                toasts.remove(win)
            win.destroy()
            place()

        x.bind("<Button-1>", lambda e: close())
        for text_, fn in actions:
            Pill(row, text_, lambda f=fn: (f(), close()), kind="soft", width=110,
                 height=30).pack(side="left", padx=(0, 8))
        if reply is not None:
            rv = tk.StringVar()
            box = entry(inner, rv, width=30)

            def send_reply() -> None:
                if rv.get().strip():
                    reply(rv.get().strip())
                close()

            def open_reply() -> None:
                state["hold"] = True
                box.pack(fill="x", pady=(8, 0))
                box.winfo_children()[0].focus_set()
                box.winfo_children()[0].bind("<Return>", lambda e: send_reply())
                win.attributes("-topmost", True)
                win.focus_force()
                place()

            Pill(row, "Reply", open_reply, kind="ghost", width=80, height=30).pack(
                side="left")
        toasts.append(win)
        place()
        root.after(timeout, lambda: (not state["hold"] and win.winfo_exists()) and close())

    def place() -> None:
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        y = sh - 60
        for w in reversed(toasts):
            w.update_idletasks()
            h = w.winfo_reqheight()
            y -= h + 10
            w.geometry(f"340x{h}+{sw - 360}+{max(10, y)}")

    def show_notification(name: str, info: dict) -> None:
        if not cfg.get("show_notifications", True):
            return
        acts = []
        if info.get("code"):
            code = info["code"]
            acts.append((f"Copy {code}", lambda: (root.clipboard_clear(),
                                                   root.clipboard_append(code))))
        rep_fn = None
        if info.get("reply") and session.agent is not None:
            rep_fn = lambda text: session.agent.reply_notification(  # noqa: E731
                info["peer_id"], info["key"], text)
        toast(f"{info.get('app') or name}: {info.get('title', '')}",
              info.get("text", ""), acts, rep_fn)

    def show_file(path: str) -> None:
        name = os.path.basename(path)
        kind = "Screenshot" if name.lower().startswith("screenshot") else "File"
        toast(f"{kind} received", name,
              [("Open", lambda: open_folder(os.path.dirname(path)))])

    session.on_notify = lambda name, info: results.put(("notify", (name, info)))
    session.on_file = lambda path: results.put(("file", path))
    session.on_shortcut = lambda name: results.put(("shortcut", name))

    # ---- one column on narrow windows ------------------------------------------------
    def relayout(narrow: bool) -> None:
        for w in (c_out, d_out, q_out, i_out, s_out, f_out, g_out, left, right, j_out,
                  r_out, h_out):
            w.grid_forget()
        if narrow:
            c_out.grid(row=0, column=0, columnspan=2, sticky="nsew")
            d_out.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(16, 0))
            q_out.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(16, 0))
            j_out.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(16, 0))
            i_out.grid(row=0, column=0, columnspan=2, sticky="ew")
            r_out.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(16, 0))
            s_out.grid(row=0, column=0, columnspan=2, sticky="nsew")
            f_out.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(16, 0))
            g_out.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(16, 0))
            h_out.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(16, 0))
            left.grid(row=0, column=0, columnspan=2, sticky="nsew")
            right.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(20, 0))
            share.rowconfigure(0, weight=0)
            settings.rowconfigure(0, weight=0)
        else:
            c_out.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
            d_out.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
            q_out.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(16, 0))
            j_out.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(16, 0))
            i_out.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
            r_out.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
            s_out.grid(row=0, column=0, rowspan=3, sticky="nsew", padx=(0, 8))
            f_out.grid(row=0, column=1, sticky="new", padx=(8, 0))
            g_out.grid(row=1, column=1, sticky="new", padx=(8, 0), pady=(16, 0))
            h_out.grid(row=2, column=1, sticky="new", padx=(8, 0), pady=(16, 0))
            left.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
            right.grid(row=0, column=1, sticky="nsew")
            share.rowconfigure(0, weight=1)
            settings.rowconfigure(0, weight=1)
        title_sub.pack_forget()
        if not narrow:
            title_sub.pack(anchor="w")

    # ---- activity --------------------------------------------------------------------
    foot = tk.Frame(body, background=BG)
    foot.pack(fill="x", pady=(12, 0))
    status_line = label(foot, "", "small", MUTED, bg=BG)
    status_line.pack(side="left")
    act_lab = link(foot, "Show activity", lambda: toggle_activity(), bg=BG)
    act_lab.pack(side="right")
    log_box = tk.Text(body, height=7, wrap="word", state="disabled", font=F["mono"],
                      relief="flat", background=CARD, foreground=MUTED, padx=10, pady=8,
                      highlightthickness=1, highlightbackground=LINE)

    def toggle_activity() -> None:
        if log_box.winfo_ismapped():
            log_box.pack_forget()
            act_lab.configure(text="Show activity")
        else:
            log_box.pack(fill="x", pady=(6, 0))
            act_lab.configure(text="Hide activity")

    def append_log(line: str) -> None:
        line = line.replace("[edgeflow] ", "")
        log_box.configure(state="normal")
        log_box.insert("end", line + "\n")
        log_box.see("end")
        log_box.configure(state="disabled")
        status_line.configure(text=line[:110])

    def show_view() -> None:
        for v in (mouse_view, remote_view, settings_view):
            v.pack_forget()
        {"mouse": mouse_view, "remote": remote_view,
         "settings": settings_view}[mode["view"]].pack(fill="both", expand=True)
        root.after_idle(fit_views)
        refresh_buttons()

    # ---- behaviour ---------------------------------------------------------------------
    busy = {"on": False}

    def refresh_buttons() -> None:
        b = busy["on"]
        if session.mode == "host":
            draw_status("Sharing", True)
            main_btn.config_(text="Stop sharing", kind="danger", enabled=not b)
        elif session.mode == "join":
            draw_status(f"Connected to {cfg.get('last_host', 'PC')}", True)
            main_btn.config_(text="Disconnect", kind="danger", enabled=not b)
        else:
            draw_status("Not sharing", False)
            main_btn.config_(text="Start sharing", kind="primary", enabled=not b)
        join_btn.config_(text="Disconnect" if session.mode == "join" else "Connect",
                         enabled=not b and session.mode != "host")
        send_btn.config_(enabled=not b and session.mode == "host")
        if DND_FILES:
            float_lab.configure(text=("Hide" if float_var.get() else "Show") +
                                " floating drop zone")

    def in_background(work, done_msg: str) -> None:
        busy["on"] = True
        refresh_buttons()

        def worker() -> None:
            try:
                work()
            except BaseException as exc:   # noqa: BLE001 - shown to the user
                results.put(("error", friendly_error(exc)))
                return
            results.put(("ok", done_msg))

        threading.Thread(target=worker, name="ef-gui-work", daemon=True).start()

    def start_share() -> None:
        ip_var.set(local_ip())
        in_background(lambda: session.start_host(cfg),
                      f"ready: on the phone pick this PC, or type {ip_var.get()} "
                      f"and {cfg['code']}")

    def on_main() -> None:
        if session.mode is not None:
            was = session.mode
            session.stop()
            append_log("stopped sharing" if was == "host" else "disconnected")
            refresh_buttons()
            render_devices(force=True)
            return
        start_share()

    def on_join() -> None:
        if session.mode == "join":
            on_main()
            return
        host = host_var.get().strip()
        code = jcode_var.get().strip()
        if not host or not code:
            messagebox.showwarning("edgeflow", "Pick a PC (or type its address) and "
                                               "type its pairing code first.")
            return
        cfg["last_host"] = host
        config.save(cfg)
        in_background(lambda: session.start_join(cfg, host, code), f"connected to {host}")

    def send_paths(paths: list[str]) -> None:
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            return
        to = selected["name"]
        if not pricing.has("files"):
            messagebox.showinfo("edgeflow", pricing.locked_note("files"))
            return
        if session.mode != "host" or not to:
            messagebox.showinfo("edgeflow", "Connect a phone or tablet first.")
            return
        append_log(f"sending {len(paths)} file(s) to {to}...")
        in_background(lambda: session.send_files(paths, to),
                      f"sent {len(paths)} file(s) to {to}")

    def choose_files() -> None:
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(title="Send files to your device")
        if paths:
            send_paths(list(paths))

    def on_drop(event) -> None:
        send_paths(list(root.tk.splitlist(event.data)))

    quick: dict = {}

    def toggle_quick_drop(*_a) -> None:
        cfg["quick_drop"] = bool(float_var.get())
        config.save(cfg)
        refresh_buttons()
        win = quick.pop("win", None)
        if win is not None:
            win.destroy()
        if not float_var.get() or not DND_FILES:
            return
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(background=ACCENT)
        sw = root.winfo_screenwidth()
        win.geometry(f"132x64+{sw - 160}+{int(root.winfo_screenheight() * 0.4)}")
        lab = tk.Label(win, text="Drop to send\n↓", background=ACCENT,
                       foreground="white", font=F["btn"])
        lab.pack(fill="both", expand=True)
        lab.drop_target_register(DND_FILES)
        lab.dnd_bind("<<Drop>>", on_drop)
        lab.bind("<ButtonPress-1>", lambda e: quick.update(dx=e.x, dy=e.y))
        lab.bind("<B1-Motion>", lambda e: win.geometry(
            f"+{e.x_root - quick.get('dx', 0)}+{e.y_root - quick.get('dy', 0)}"))
        quick["win"] = win

    def on_find() -> None:
        render_found(searching=True)

        def work() -> None:
            from .discovery import discover
            results.put(("found", discover(timeout=1.5)))

        threading.Thread(target=work, name="ef-find", daemon=True).start()

    main_btn.command = on_main
    join_btn.command = on_join
    send_btn.command = choose_files
    if DND_FILES:
        for w in (q_out, quickc, q_left):
            w.drop_target_register(DND_FILES)
            w.dnd_bind("<<Drop>>", on_drop)
        float_var.trace_add("write", toggle_quick_drop)
        root.after(600, toggle_quick_drop)

    def tick() -> None:
        try:
            while True:
                append_log(logs.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                kind, msg = results.get_nowait()
                if kind == "xorg":
                    ok, text = msg
                    (messagebox.showinfo if ok else messagebox.showwarning)(
                        "edgeflow", text)
                    continue
                if kind == "inet_err":
                    messagebox.showwarning("edgeflow", msg)
                    continue
                if kind == "notify":
                    show_notification(*msg)
                    continue
                if kind == "file":
                    show_file(msg)
                    continue
                if kind == "shortcut":
                    if msg == "quickdrop" and DND_FILES:
                        float_var.set(not float_var.get())
                    elif msg == "quickdrop":
                        append_log("drag and drop is not available in this build")
                    continue
                if kind == "found":
                    found[:] = [d for d in msg if d["address"] != ip_var.get()]
                    if len(found) == 1 and not host_var.get():
                        host_var.set(found[0]["address"])
                    render_found()
                    continue
                busy["on"] = False
                refresh_buttons()
                if kind == "ok":
                    append_log(msg)
                else:
                    messagebox.showerror("edgeflow", msg)
        except queue.Empty:
            pass
        render_devices()
        render_screen_banner()
        render_internet()
        # a section that grew (text wrapped, a card appeared) needs the scroll
        # area resized too, or Tk squeezes its rows
        req = (views.winfo_reqheight(), views.winfo_reqwidth())
        if req != layout_state.get("req"):
            layout_state["req"] = req
            fit_views()
        root.after(400, tick)

    def on_close() -> None:
        win = quick.pop("win", None)
        if win is not None:
            win.destroy()
        session.stop()
        remove_listener(logs.put)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    draw_side()
    show_view()
    render_devices(force=True)
    render_found()
    tick()
    # Opening the app means "I want to share": start straight away.
    if cfg.get("autostart_share", True):
        root.after(300, start_share)
    root.after(800, on_find)
    root.mainloop()
    return 0
