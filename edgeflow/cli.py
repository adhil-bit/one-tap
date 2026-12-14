"""edgeflow command line.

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
    agent.start_host(layout)
    log(f"screen {layout.host_w}x{layout.host_h}, backend {backend.name}")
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
    except BackendError as exc:
        out["backend_error"] = str(exc)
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="edgeflow",
                                description="One mouse and keyboard across your devices.")
    p.add_argument("--config", default=None, help="alternative config file")
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("host", help="share this screen's mouse/keyboard")
    h.add_argument("--code", default=None)
    h.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    h.add_argument("--backend", default="auto")
    h.add_argument("--no-tls", action="store_true")
    h.add_argument("--cooldown", type=float, default=0.35)
    h.set_defaults(func=cmd_host)

    j = sub.add_parser("join", help="be driven by a host")
    j.add_argument("host")
    j.add_argument("--code", default=None)
    j.add_argument("--port", type=int, default=config.DEFAULTS["port"])
    j.add_argument("--backend", default="auto")
    j.add_argument("--no-tls", action="store_true")
    j.add_argument("--fingerprint", default=None,
                   help="expected host certificate fingerprint")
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
