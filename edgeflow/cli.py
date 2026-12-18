"""edgeflow command line.

    edgeflow gui                      # desktop window (default when started with no command)
    edgeflow host                     # this machine shares its mouse with peers
    edgeflow join 192.168.1.20        # this device is driven by that host
    edgeflow code                     # show/rotate the pairing code
    edgeflow info                     # screens, backend, capabilities
    edgeflow send FILE --to HOST      # push a file to a paired host
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time

from . import audio as A
from . import config, protocol
from .agent import Agent, log
from .backends import BackendError, get_backend
from .layout import Layout, Device
from .transport import PeerInfo, connect


def _platform_name() -> str:
    return {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}.get(
        platform.system(), platform.system().lower())


def _me(name: str, backend) -> PeerInfo:
    try:
        w, h = backend.screen_size()
    except Exception:
        w, h = 0, 0
    return PeerInfo(id=protocol.new_nonce(4), name=name,
                    platform=_platform_name(), w=w, h=h)


def cmd_host(args, cfg) -> int:
    backend = get_backend(args.backend)
    me = _me(cfg["name"], backend)
    layout = Layout(*backend.screen_size(), cooldown=args.cooldown)
    code = args.code or cfg["code"]
    agent = Agent(me, backend, code, port=args.port, use_tls=not args.no_tls,
                  preferred_edges=cfg.get("edges", {}))
    agent.screen_mode = args.screen or cfg.get("screen_access", "control")
    try:
        agent.start_host(layout)
    except OSError as exc:
        if exc.errno in (98, 48, 10048):      # address in use: Linux, macOS, Windows
            agent.stop()
            print("edgeflow: already running on this PC (port "
                  f"{args.port} is in use). Close the other edgeflow window or "
                  "terminal first, or run: pkill -f edgeflow", file=sys.stderr)
            return 4
        raise
    log(f"screen {layout.host_w}x{layout.host_h}, backend {backend.name}")
    from .gui import WAYLAND_HELP, on_wayland
    if on_wayland():
        log("WARNING: " + WAYLAND_HELP)
    from . import macperm
    st = macperm.status()
    if st is not None and not all(st.values()):
        macperm.request()
        log(f"WARNING: allow {macperm.missing_text(st)} for edgeflow in System Settings "
            "→ Privacy & Security, or the mouse can't be shared")
    if args.audio:
        agent.enable_audio(device=args.audio_device, target_ms=args.audio_buffer)
        if agent.audio_tx is not None:
            log(f"speakers shared: pull it in on a peer with --audio")
    if args.internet:
        from .internet import VIEWER_URL, InternetUnavailable, new_id, pretty_id, \
            signal_from_url
        if not cfg.get("internet_id"):
            cfg["internet_id"] = new_id()
            config.save(cfg)
        try:
            agent.start_internet(cfg, signal=signal_from_url(cfg.get("signal_url", "")))
            log(f"internet access: open {cfg.get('viewer_url') or VIEWER_URL} anywhere, "
                f"ID {pretty_id(cfg['internet_id'])}, code {code}")
        except InternetUnavailable as exc:
            log(f"internet access unavailable: {exc}")
    log("point at a device edge to hand over the mouse; Ctrl+C to stop")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
        log("shutting down")
    finally:
        agent.stop()
    return 0


def cmd_join(args, cfg) -> int:
    backend = get_backend(args.backend)
    me = _me(cfg["name"], backend)
    code = args.code or cfg["code"]
    agent = Agent(me, backend, code, port=args.port, use_tls=not args.no_tls)
    agent.join(args.host, port=args.port, expected_fp=args.fingerprint)
    if args.audio:
        agent.enable_audio(target_ms=args.audio_buffer)
    log("driven by the host; Ctrl+C to stop")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
    finally:
        agent.stop()
    return 0


def cmd_code(args, cfg) -> int:
    if args.new:
        cfg["code"] = protocol.make_code()
        config.save(cfg)
        print(f"new pairing code: {cfg['code']}")
    else:
        print(cfg["code"])
    return 0


def cmd_info(args, cfg) -> int:
    out = {
        "name": cfg["name"],
        "code": cfg["code"],
        "port": cfg["port"],
        "tls": cfg["tls"],
        "edges": cfg.get("edges", {}),
        "known_hosts": cfg.get("known_hosts", {}),
        "platform": _platform_name(),
    }
    try:
        backend = get_backend(args.backend)
        out["backend"] = backend.name
        out["screen"] = list(backend.screen_size())
        out["capabilities"] = list(backend.capabilities)
        backend.close()
        out["audio_capture"] = A.capture_command()
        out["audio_player"] = A.play_command()
    except BackendError as exc:
        out["backend_error"] = str(exc)
    from . import internet as I
    out["internet"] = {
        "browser": I.find_browser(),
        "web_files": all(os.path.exists(os.path.join(I.WEB_DIR, f))
                         for f in ("index.html", "host.html", "common.js")),
        "id": cfg.get("internet_id", ""),
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_send(args, cfg) -> int:
    backend = get_backend("fake")
    me = _me(cfg["name"], backend)
    code = args.code or cfg["code"]
    agent = Agent(me, backend, code, port=args.port, use_tls=not args.no_tls)
    conn = connect(args.to, args.port, code, me,
                   expected_fp=args.fingerprint, use_tls=not args.no_tls)
    conn.on_msg = lambda c, m: None
    conn.start()
    try:
        for path in args.files:
            agent.send_file(conn, path)
        time.sleep(0.6)  # let the last chunks flush
    finally:
        conn.close()
    return 0


def cmd_audio_test(args, cfg) -> int:
    """Send a known tone to a listening peer, to prove the audio path works."""
    import socket as _socket
    import time as _time

    port = args.port + 1
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_SNDBUF, 1 << 20)
    packets = A.sine_frames(A.DEFAULT_RATE, A.DEFAULT_CHANNELS, freq=args.freq,
                            frames=int(args.seconds * 1000 / A.FRAME_MS))
    log(f"streaming {args.seconds:.1f}s of {args.freq:.0f} Hz to "
        f"{args.host}:{port} (UDP)")
    start = _time.monotonic()
    try:
        for i, pkt in enumerate(packets):
            sock.sendto(pkt.pack(), (args.host, port))
            delay = start + (i + 1) * A.FRAME_MS / 1000.0 - _time.monotonic()
            if delay > 0:
                _time.sleep(delay)
    finally:
        sock.close()
    log("done")
    return 0


def cmd_gui(args, cfg) -> int:
    try:
        from . import gui
        import tkinter  # noqa: F401
    except ImportError as exc:
        print(f"edgeflow: the window needs tkinter ({exc}); use `edgeflow host`",
              file=sys.stderr)
        return 5
    if getattr(args, "check", False):
        print("gui ok: tkinter", tkinter.TkVersion)
        return 0
    return gui.run()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="edgeflow",
                                description="One mouse and keyboard across your devices.")
    p.add_argument("--config", default=None, help="alternative config file")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gui", help="open the edgeflow window")
    g.add_argument("--check", action="store_true",
                   help="only check that the window can be built (used by CI)")
    g.set_defaults(func=cmd_gui)

    h = sub.add_parser("host", help="share this screen's mouse/keyboard")
    h.add_argument("--code", default=None)
    h.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    h.add_argument("--backend", default="auto")
    h.add_argument("--no-tls", action="store_true")
    h.add_argument("--cooldown", type=float, default=0.35)
    h.add_argument("--internet", action="store_true",
                   help="let devices see and control this PC from anywhere (browser, "
                        "needs Chrome, Edge or Chromium)")
    h.add_argument("--screen", choices=("control", "view", "off"), default=None,
                   help="remote screen: phones/tablets may control (default), "
                        "only view, or not see this screen")
    h.add_argument("--audio", action="store_true",
                   help="also share this machine's speaker output with peers")
    h.add_argument("--audio-device", default=None,
                   help="monitor source, e.g. alsa_output.pci...monitor")
    h.add_argument("--audio-buffer", type=int, default=A.DEFAULT_TARGET_MS,
                   help="jitter buffer in ms (default 80)")
    h.set_defaults(func=cmd_host)

    j = sub.add_parser("join", help="be driven by a host")
    j.add_argument("host")
    j.add_argument("--code", default=None)
    j.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    j.add_argument("--backend", default="auto")
    j.add_argument("--no-tls", action="store_true")
    j.add_argument("--fingerprint", default=None,
                   help="expected host certificate fingerprint")
    j.add_argument("--audio", action="store_true",
                   help="play the host's audio on this device")
    j.add_argument("--audio-buffer", type=int, default=A.DEFAULT_TARGET_MS)
    j.set_defaults(func=cmd_join)

    c = sub.add_parser("code", help="show or rotate the pairing code")
    c.add_argument("--new", action="store_true")
    c.set_defaults(func=cmd_code)

    i = sub.add_parser("info", help="show backend and screen details")
    i.add_argument("--backend", default="auto")
    i.set_defaults(func=cmd_info)

    s = sub.add_parser("send", help="push files to a host")
    s.add_argument("to")
    s.add_argument("files", nargs="+")
    s.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    s.add_argument("--code", default=None, help="host pairing code")
    s.add_argument("--no-tls", action="store_true")
    s.add_argument("--fingerprint", default=None)
    s.set_defaults(func=cmd_send)

    at = sub.add_parser("audio-test", help="send a test tone to a peer's speakers")
    at.add_argument("host")
    at.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    at.add_argument("--seconds", type=float, default=2.0)
    at.add_argument("--freq", type=float, default=440.0)
    at.set_defaults(func=cmd_audio_test)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config.load()
    config.save(cfg)
    try:
        return args.func(args, cfg)
    except BackendError as exc:
        print(f"edgeflow: {exc}", file=sys.stderr)
        return 2
    except ConnectionError as exc:
        print(f"edgeflow: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
