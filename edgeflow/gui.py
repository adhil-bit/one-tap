"""Desktop window for edgeflow (Ubuntu, Windows, macOS).

Everything the command line does for everyday use, without a terminal:
share this PC's mouse and keyboard, show the address and pairing code a phone
needs, list connected devices, or let this PC be driven by another one.

Uses tkinter only, which ships with Python and is bundled by PyInstaller.
"""
from __future__ import annotations

import errno
import queue
import socket
import threading

from . import config, protocol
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


class Session:
    """Runs an Agent (host or join) off the UI thread."""

    def __init__(self) -> None:
        self.agent = None
        self.mode = None            # "host" | "join" | None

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
        try:
            agent.start_host(layout)
        except BaseException:
            try:
                agent.stop()
            except Exception:
                pass
            raise
        self.agent, self.mode = agent, "host"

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


def run() -> int:
    import tkinter as tk
    from tkinter import ttk, messagebox

    cfg = config.load()
    config.save(cfg)
    session = Session()
    logs: queue.Queue[str] = queue.Queue()
    add_listener(logs.put)

    root = tk.Tk()
    root.title("edgeflow")
    root.minsize(460, 560)
    try:
        root.tk.call("tk", "scaling", max(1.0, root.winfo_fpixels("1i") / 72.0))
    except tk.TclError:
        pass
    style = ttk.Style(root)
    for theme in ("vista", "clam"):
        if theme in style.theme_names():
            style.theme_use(theme)
            break
    import tkinter.font as tkfont
    base = tkfont.nametofont("TkDefaultFont")
    base.configure(size=max(10, abs(int(base.cget("size")))))
    big = base.copy()
    big.configure(size=24, weight="bold")
    head = base.copy()
    head.configure(size=base.cget("size") + 1, weight="bold")
    style.configure("Big.TLabel", font=big)
    style.configure("Head.TLabel", font=head)
    style.configure("Muted.TLabel", foreground="#666666")

    outer = ttk.Frame(root, padding=16)
    outer.pack(fill="both", expand=True)

    ttk.Label(outer, text="edgeflow", style="Big.TLabel").pack(anchor="w")
    ttk.Label(outer, text="One mouse and keyboard for this PC and your phone, tablet "
                          "or other computers.", style="Muted.TLabel",
              wraplength=420).pack(anchor="w", pady=(0, 12))

    nb = ttk.Notebook(outer)
    nb.pack(fill="x")

    # ---- tab 1: share this PC --------------------------------------------
    share = ttk.Frame(nb, padding=12)
    nb.add(share, text="Share this PC's mouse")

    ttk.Label(share, text="On your phone or tablet, open edgeflow and type:",
              wraplength=400).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(share, text="Address", style="Head.TLabel").grid(row=1, column=0,
                                                               sticky="w", pady=(10, 0))
    ip_var = tk.StringVar(value=local_ip())
    ttk.Label(share, textvariable=ip_var, style="Big.TLabel").grid(row=2, column=0,
                                                                   columnspan=2, sticky="w")
    ttk.Label(share, text="Pairing code", style="Head.TLabel").grid(row=3, column=0,
                                                                    sticky="w", pady=(10, 0))
    code_var = tk.StringVar(value=cfg["code"])
    ttk.Label(share, textvariable=code_var, style="Big.TLabel").grid(row=4, column=0,
                                                                     columnspan=2, sticky="w")

    def new_code() -> None:
        if session.mode == "host":
            messagebox.showinfo("edgeflow", "Stop sharing first, then make a new code.")
            return
        cfg["code"] = protocol.make_code()
        config.save(cfg)
        code_var.set(cfg["code"])

    new_btn = ttk.Button(share, text="New code", command=new_code)
    new_btn.grid(row=4, column=2, sticky="e")

    share_btn = ttk.Button(share, text="Start sharing")
    share_btn.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(14, 0))
    share.columnconfigure(1, weight=1)

    # ---- tab 2: be driven by another PC -----------------------------------
    join = ttk.Frame(nb, padding=12)
    nb.add(join, text="Use another PC's mouse")
    ttk.Label(join, text="Start sharing on the other PC, then type what it shows:",
              wraplength=400).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(join, text="Address").grid(row=1, column=0, sticky="w", pady=(10, 2))
    host_var = tk.StringVar(value=cfg.get("last_host", ""))
    ttk.Entry(join, textvariable=host_var, width=24).grid(row=1, column=1, sticky="ew",
                                                          pady=(10, 2))
    ttk.Label(join, text="Pairing code").grid(row=2, column=0, sticky="w", pady=2)
    jcode_var = tk.StringVar()
    ttk.Entry(join, textvariable=jcode_var, width=24).grid(row=2, column=1, sticky="ew",
                                                           pady=2)
    join_btn = ttk.Button(join, text="Connect")
    join_btn.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(14, 0))
    join.columnconfigure(1, weight=1)

    # ---- status, devices, log ----------------------------------------------
    status_var = tk.StringVar(value="Not sharing.")
    ttk.Label(outer, textvariable=status_var, style="Head.TLabel",
              wraplength=420).pack(anchor="w", pady=(14, 4))
    ttk.Label(outer, text="Connected devices").pack(anchor="w")
    devices = tk.Listbox(outer, height=4, activestyle="none")
    devices.pack(fill="x", pady=(2, 10))
    ttk.Label(outer, text="Activity").pack(anchor="w")
    log_box = tk.Text(outer, height=8, wrap="word", state="disabled", font=base,
                      relief="flat", padx=6, pady=4)
    log_box.pack(fill="both", expand=True, pady=(2, 0))

    def append_log(line: str) -> None:
        line = line.replace("[edgeflow] ", "")
        log_box.configure(state="normal")
        log_box.insert("end", line + "\n")
        log_box.see("end")
        log_box.configure(state="disabled")

    def set_busy(busy: bool) -> None:
        for b in (share_btn, join_btn, new_btn):
            b.state(["disabled"] if busy else ["!disabled"])

    def refresh_buttons() -> None:
        set_busy(False)
        if session.mode == "host":
            share_btn.configure(text="Stop sharing")
            join_btn.state(["disabled"])
            status_var.set("Sharing. Move the mouse off a screen edge to reach a "
                           "connected device.")
        elif session.mode == "join":
            join_btn.configure(text="Disconnect")
            share_btn.state(["disabled"])
            status_var.set("Connected. The other PC's mouse can now reach this screen.")
        else:
            share_btn.configure(text="Start sharing")
            join_btn.configure(text="Connect")
            status_var.set("Not sharing.")

    # Worker threads never touch tk: they post results here and tick() applies
    # them on the UI thread.
    results: queue.Queue = queue.Queue()

    def in_background(work, done_msg: str) -> None:
        set_busy(True)

        def worker() -> None:
            try:
                work()
            except BaseException as exc:   # noqa: BLE001 - shown to the user
                results.put(("error", friendly_error(exc)))
                return
            results.put(("ok", done_msg))

        threading.Thread(target=worker, name="ef-gui-work", daemon=True).start()

    def on_share() -> None:
        if session.mode == "host":
            session.stop()
            refresh_buttons()
            append_log("stopped sharing")
            return
        ip_var.set(local_ip())
        in_background(lambda: session.start_host(cfg),
                      f"ready: on the phone type {ip_var.get()} and {cfg['code']}")

    def on_join() -> None:
        if session.mode == "join":
            session.stop()
            refresh_buttons()
            append_log("disconnected")
            return
        host = host_var.get().strip()
        code = jcode_var.get().strip()
        if not host or not code:
            messagebox.showwarning("edgeflow", "Type the other PC's address and "
                                               "pairing code first.")
            return
        cfg["last_host"] = host
        config.save(cfg)
        in_background(lambda: session.start_join(cfg, host, code), f"connected to {host}")

    share_btn.configure(command=on_share)
    join_btn.configure(command=on_join)

    def tick() -> None:
        try:
            while True:
                append_log(logs.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                kind, msg = results.get_nowait()
                refresh_buttons()
                if kind == "ok":
                    append_log(msg)
                else:
                    messagebox.showerror("edgeflow", msg)
        except queue.Empty:
            pass
        rows = session.peers()
        if list(devices.get(0, "end")) != rows:
            devices.delete(0, "end")
            for r in rows or (["(none yet)"] if session.mode == "host" else []):
                devices.insert("end", r)
        root.after(400, tick)

    def on_close() -> None:
        session.stop()
        remove_listener(logs.put)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh_buttons()
    tick()
    # Opening the app means "I want to share": start straight away.
    root.after(300, on_share)
    root.mainloop()
    return 0
