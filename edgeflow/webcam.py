"""Phone as webcam (premium): the phone streams JPEG frames over the paired link.

On Linux the frames go into a v4l2loopback virtual camera through ffmpeg, so
Zoom, Meet, OBS and the browser can pick "edgeflow" as a camera. Everywhere
(Windows and macOS too) the window app can show the latest frame in a
"Phone camera" window, which OBS can capture and expose with its Virtual
Camera.

One-time Linux setup (the window shows it when the camera is missing):

    sudo apt install v4l2loopback-dkms ffmpeg
    sudo modprobe v4l2loopback exclusive_caps=1 card_label=edgeflow
"""
from __future__ import annotations

import glob
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

LINUX_SETUP = ("sudo apt install v4l2loopback-dkms ffmpeg && "
               "sudo modprobe v4l2loopback exclusive_caps=1 card_label=edgeflow")


def find_loopback() -> str | None:
    """The /dev/videoN of a v4l2loopback camera, preferring one named edgeflow."""
    found = []
    for name_file in sorted(glob.glob("/sys/class/video4linux/video*/name")):
        try:
            with open(name_file, "r", encoding="utf-8") as fh:
                label = fh.read().strip().lower()
        except OSError:
            continue
        dev = "/dev/" + os.path.basename(os.path.dirname(name_file))
        if "edgeflow" in label:
            return dev
        if "loopback" in label or "dummy" in label:
            found.append(dev)
    return found[0] if found else None


class WebcamSink:
    def __init__(self) -> None:
        self.latest: bytes | None = None
        self.size = (0, 0)
        self.source = ""
        self.frames = 0
        self.last_at = 0.0
        self.device: str | None = None
        self.message = ""
        self._proc: subprocess.Popen | None = None
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=2)
        self._writer: threading.Thread | None = None
        self.on_frame = None          # window app: fn() when a new frame arrives

    # ---------------------------------------------------------- frames in
    def feed(self, jpeg: bytes, w: int = 0, h: int = 0, source: str = "") -> None:
        if not jpeg:
            return
        self.latest = jpeg
        self.size = (w, h)
        self.source = source or self.source
        self.frames += 1
        self.last_at = time.monotonic()
        if self._proc is not None:
            try:
                self._q.put_nowait(jpeg)
            except queue.Full:          # never let the camera fall behind: drop
                pass
        if self.on_frame:
            self.on_frame()

    def source_stopped(self) -> None:
        self.last_at = 0.0

    @property
    def live(self) -> bool:
        return self.last_at > 0 and time.monotonic() - self.last_at < 2.0

    # ---------------------------------------------------------- virtual camera
    def start_virtual(self) -> tuple[bool, str]:
        """Linux: pipe frames into a v4l2loopback camera. Returns (ok, message)."""
        if self._proc is not None:
            return True, f"Virtual camera on ({self.device})"
        if not sys.platform.startswith("linux"):
            self.message = ("On this computer, open the Phone camera window and add it to "
                            "OBS (Window Capture), then press Start Virtual Camera.")
            return False, self.message
        dev = find_loopback()
        ffmpeg = shutil.which("ffmpeg")
        if not dev or not ffmpeg:
            missing = "the virtual camera driver" if not dev else "ffmpeg"
            self.message = f"Needs {missing}. Run once: {LINUX_SETUP}"
            return False, self.message
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "mjpeg", "-i", "-",
               "-vf", "format=yuv420p", "-f", "v4l2", dev]
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.message = f"Could not start ffmpeg: {exc}"
            return False, self.message
        self.device = dev
        self._writer = threading.Thread(target=self._write_loop, daemon=True, name="ef-webcam")
        self._writer.start()
        self.message = f"Virtual camera on: pick \"edgeflow\" ({dev}) in your video app"
        return True, self.message

    def _write_loop(self) -> None:
        proc = self._proc
        while proc is not None and proc.poll() is None:
            try:
                jpeg = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                proc.stdin.write(jpeg)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break
        if self._proc is proc:
            self._proc = None

    def stop_virtual(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
        self.device = None

    def stop(self) -> None:
        self.stop_virtual()

    def status(self) -> dict:
        return {"live": self.live, "source": self.source, "frames": self.frames,
                "size": list(self.size), "virtual": self._proc is not None,
                "device": self.device or "", "message": self.message}
