"""Entry point used by PyInstaller for the standalone desktop binaries."""
import multiprocessing
import os
import sys

from edgeflow.cli import main


def _launched_by_double_click() -> bool:
    """True when Windows opened a fresh console just for us (Explorer, Start
    menu, desktop shortcut) rather than us being run from cmd/PowerShell."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        buf = (ctypes.c_uint * 4)()
        # only our own process attached to the console -> it was created for us
        return ctypes.windll.kernel32.GetConsoleProcessList(buf, 4) <= 1
    except Exception:
        return False


if __name__ == "__main__":
    multiprocessing.freeze_support()   # harmless, needed if we ever add pools
    argv = sys.argv[1:]
    double_clicked = _launched_by_double_click()
    if not argv:
        # No subcommand used to mean an argparse error and a console window
        # that vanished instantly - which looked like "it doesn't open".
        # Started with no arguments, share this PC's mouse and keyboard.
        argv = ["host"]
    try:
        code = main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except KeyboardInterrupt:
        code = 0
    except Exception as exc:  # show the error instead of a vanishing window
        print(f"edgeflow: {exc}", file=sys.stderr)
        code = 1
    if double_clicked:
        try:
            input("\nedgeflow stopped. Press Enter to close this window...")
        except Exception:
            pass
    sys.exit(code)
