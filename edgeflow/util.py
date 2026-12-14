"""Small shared helpers.

`emit` exists because a daemon thread printing while the interpreter shuts down
takes the whole process with it:

    Fatal Python error: _enter_buffered_busy: could not acquire lock for
    <_io.BufferedWriter name='<stdout>'> at interpreter shutdown

Every log line in edgeflow goes through here: one lock, and failures during
finalisation are swallowed instead of aborting the process.
"""
from __future__ import annotations

import sys
import threading

_lock = threading.Lock()


def emit(text: str) -> None:
    with _lock:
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
