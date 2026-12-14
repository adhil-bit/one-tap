"""Entry point used by PyInstaller for the standalone desktop binaries."""
import multiprocessing
import sys

from edgeflow.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()   # harmless, needed if we ever add pools
    sys.exit(main())
