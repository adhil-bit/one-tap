"""Small shared helpers.

`emit` exists because a daemon thread printing while the interpreter shuts down
takes the whole process with it:

    Fatal Python error: _enter_buffered_busy: could not acquire lock for
    <_io.BufferedWriter name='<stdout>'> at interpreter shutdown

Every log line in edgeflow goes through here: one lock, and failures during
finalisation are swallowed instead of aborting the process.
"""
from __future__ import annotations

import atexit
import sys
import threading

_lock = threading.Lock()
_closed = False
_listeners: list = []


def system_env() -> dict:
    """Environment for starting system programs (ffmpeg, pw-record, xdg-open).

    A PyInstaller build points LD_LIBRARY_PATH at its bundled libraries; a
    system program started with that can load the wrong versions and fail.
    PyInstaller keeps the original value in LD_LIBRARY_PATH_ORIG."""
    import os
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def add_listener(fn) -> None:
    """Also hand every log line to fn (the desktop window shows them)."""
    _listeners.append(fn)


def remove_listener(fn) -> None:
    try:
        _listeners.remove(fn)
    except ValueError:
        pass


def _close_output() -> None:
    """Runs at exit, before the interpreter starts finalising. Taking the lock
    waits for any daemon thread that is mid-print; the flag then stops every
    later print. Catching exceptions is not enough on its own: a thread that
    still holds stdout's buffer lock when finalisation starts aborts the process
    from C code (seen in CI as exit code 134 after test_agent)."""
    global _closed
    with _lock:
        _closed = True
        try:
            sys.stdout.flush()
        except Exception:
            pass


atexit.register(_close_output)


def emit(text: str) -> None:
    with _lock:
        if _closed or sys.is_finalizing():
            return
        for fn in list(_listeners):
            try:
                fn(text)
            except Exception:
                pass
        try:
            print(text, flush=True)
        except (ValueError, OSError, AttributeError):
            # interpreter is going away (or stdout was closed): stay quiet
            pass
        except Exception:
            pass


def join_all(threads, timeout: float = 1.0) -> None:
    """Join daemon threads so nothing outlives the tests or a clean shutdown."""
    for th in threads:
        if th is not None and th.is_alive():
            try:
                th.join(timeout=timeout)
            except RuntimeError:
                pass
