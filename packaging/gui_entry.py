"""Entry point for the windowed desktop app (no console window on Windows)."""
import multiprocessing
import sys

from edgeflow.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main(["gui"] + sys.argv[1:]))
