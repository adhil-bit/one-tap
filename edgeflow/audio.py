"""Speaker sharing: play the host's audio on a peer's speakers.

What this is
------------
The host captures its own output (PulseAudio/PipeWire monitor on Linux, WASAPI
loopback on Windows, BlackHole on macOS), slices it into 20 ms PCM frames, and
sends them over UDP. The peer puts them in a jitter buffer paced by a clock
offset measured over the control link, then plays them.

What "sync" honestly means
--------------------------
* One peer: 50-150 ms glass-to-glass on a LAN. Fine for music, video-ish for
  speech, noticeable for a drummer.
* Several peers at once (multi-room): sample-accurate is *not* what you get
  without a shared hardware clock. You get them within a few milliseconds of
  each other, because every peer schedules playback against the same host clock
  estimate plus a fixed, deliberately generous buffer.
* Lip-sync with a remote video is out of scope: the video path would need the
  same delay applied to the picture.

No codec: 48 kHz stereo s16 is 1.54 Mbit/s, which a LAN and even decent Wi-Fi
handle without breaking a sweat. Adding Opus would cut that ~10x and buy ~10 ms
of latency, at the cost of a native dependency.
"""
from __future__ import annotations

import math
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

MAGIC = b"EFAU"
HDR = struct.Struct("<4sIQIH")   # magic, seq, ts_us, rate, channels
FRAME_MS = 20
DEFAULT_RATE = 48000
DEFAULT_CHANNELS = 2
DEFAULT_TARGET_MS = 80
MAX_FRAME_BYTES = 48000 * 2 * 2 * 200 // 1000  # 200 ms sanity cap


def frame_bytes(rate: int = DEFAULT_RATE, channels: int = DEFAULT_CHANNELS,
                ms: int = FRAME_MS) -> int:
    return int(rate * channels * 2 * ms / 1000)


@dataclass
class Packet:
    seq: int
    ts_us: int          # host monotonic clock, microseconds
    rate: int
    channels: int
    pcm: bytes

    def pack(self) -> bytes:
        return HDR.pack(MAGIC, self.seq, self.ts_us, self.rate, self.channels) + self.pcm

    @staticmethod
    def unpack(data: bytes) -> "Packet | None":
        if len(data) < HDR.size:
            return None
        magic, seq, ts_us, rate, ch = HDR.unpack_from(data, 0)
        if magic != MAGIC or not (8000 <= rate <= 192000) or not (1 <= ch <= 8):
            return None
        pcm = data[HDR.size:]
        if len(pcm) > MAX_FRAME_BYTES:
            return None
        return Packet(seq, ts_us, rate, ch, pcm)


class ClockSync:
    """NTP-style offset estimate between host and peer clocks.

    t1 host send, t2 peer recv, t3 peer send, t4 host recv (all seconds, same
    epoch per side but different origins). offset ~= how far the peer clock is
    ahead of the host clock. We keep the lowest-delay sample seen: delay noise
    only ever makes the estimate worse, never better.
    """

    def __init__(self, keep: int = 24) -> None:
        self._samples: list[tuple[float, float]] = []   # (offset, delay)
        self._keep = keep
        self._lock = threading.Lock()

    def add(self, t1: float, t2: float, t3: float, t4: float) -> tuple[float, float]:
        offset = ((t2 - t1) + (t3 - t4)) / 2.0
        delay = (t4 - t1) - (t3 - t2)
        with self._lock:
            self._samples.append((offset, max(delay, 0.0)))
            self._samples = sorted(self._samples, key=lambda s: s[1])[-self._keep:]
        return offset, delay

    @property
    def offset(self) -> float:
        with self._lock:
            if not self._samples:
                return 0.0
            best = self._samples[0]
            close = [s for s in self._samples if s[1] <= best[1] * 1.5 + 0.001]
            return sum(o for o, _ in close) / len(close)

    @property
    def delay(self) -> float:
        with self._lock:
            return self._samples[0][1] if self._samples else 0.0


class JitterBuffer:
    """Re-orders audio packets and hands out a paced stream."""

    def __init__(self, target_ms: int = DEFAULT_TARGET_MS) -> None:
        self.target = target_ms / 1000.0
        self._buf: dict[int, Packet] = {}
        self._next: int | None = None
        self._first_arrival: float | None = None
        self._started = False
        self.received = 0
        self.played = 0
        self.lost = 0
        self.late = 0
        self.duplicates = 0

    def push(self, pkt: Packet, now: float) -> None:
        if self._first_arrival is None:
            self._first_arrival = now
        if self._next is not None and pkt.seq < self._next:
            self.duplicates += 1
            return
        if pkt.seq in self._buf:
            self.duplicates += 1
            return
        self._buf[pkt.seq] = pkt
        self.received += 1
        if self._next is None:
            self._next = pkt.seq

    @property
    def ready(self) -> bool:
        return self._started or (
            self._first_arrival is not None
            and bool(self._buf)
            and len(self._buf) >= 2)

    def pull(self, now: float) -> bytes | None:
        """Return the next contiguous frame, or None to play silence."""
        if self._next is None:
            return None
        if not self._started:
            if self._first_arrival is None or (now - self._first_arrival) < self.target:
                return None
            self._started = True
        pkt = self._buf.pop(self._next, None)
        if pkt is not None:
            self._next += 1
            self.played += 1
            return pkt.pcm
        # A gap. Only give up on the missing frame once later packets prove it
        # is really missing: an empty buffer means the stream simply paused, and
        # counting that as loss would inflate the numbers forever.
        if not self._buf:
            return None
        first = self._first_arrival if self._first_arrival is not None else now
        if (now - first) > (self.target + 0.15) and min(self._buf) > self._next:
            self._next += 1
            self.lost += 1
        return None

    def resync(self, seq: int) -> None:
        self._buf = {s: p for s, p in self._buf.items() if s >= seq}
        self._next = seq

    def stats(self) -> dict:
        return {"received": self.received, "played": self.played, "lost": self.lost,
                "duplicates": self.duplicates, "buffered": len(self._buf),
                "target_ms": int(self.target * 1000)}


# ---- host side: capture --------------------------------------------------
def capture_command(rate: int = DEFAULT_RATE, channels: int = DEFAULT_CHANNELS,
                    device: str | None = None) -> list[str] | None:
    """Best available raw-capture command for this OS, or None."""
    if sys.platform.startswith("linux"):
        # Capture what the SPEAKERS play (the default sink's monitor), never the
        # microphone. Order matters: pw-record only streams raw audio to a pipe
        # from PipeWire 1.2 on (Ubuntu 24.04 ships 1.0.5, where it gives
        # nothing), and parec is often not installed - ffmpeg talks to
        # PipeWire's PulseAudio layer and works on both.
        monitor = device or "@DEFAULT_MONITOR@"
        if shutil.which("parec"):
            return ["parec", f"--rate={rate}", f"--channels={channels}",
                    "--format=s16le", "--latency-msec=20", "--raw",
                    f"--device={monitor}"]
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-loglevel", "error", "-nostdin",
                    "-fflags", "nobuffer", "-f", "pulse",
                    "-fragment_size", str(frame_bytes(rate, channels)),
                    "-i", monitor, "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ar", str(rate), "-ac", str(channels), "-"]
        if shutil.which("pw-record"):
            cmd = ["pw-record", f"--rate={rate}", f"--channels={channels}",
                   "--format=s16", "--latency=20ms", "-"]
            if device:
                cmd.insert(-1, f"--target={device}")
            else:
                cmd.insert(-1, "--properties={ stream.capture.sink = true }")
            return cmd
        return None
    if sys.platform == "win32":
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-loglevel", "quiet", "-f", "dshow",
                    "-i", f"audio={device or 'Stereo Mix'}",
                    "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ar", str(rate), "-ac", str(channels), "-"]
        return None
    if sys.platform == "darwin":
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-loglevel", "quiet", "-f", "avfoundation",
                    "-i", f":{device or 'BlackHole 2ch'}",
                    "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ar", str(rate), "-ac", str(channels), "-"]
        return None
    return None


def play_command(rate: int = DEFAULT_RATE, channels: int = DEFAULT_CHANNELS) -> list[str] | None:
    if sys.platform.startswith("linux"):
        if shutil.which("pw-play"):
            return ["pw-play", f"--rate={rate}", f"--channels={channels}",
                    "--format=s16", "--latency=60ms", "-"]
        if shutil.which("pacat"):
            return ["pacat", f"--rate={rate}", f"--channels={channels}",
                    "--format=s16le", "--latency-msec=60", "--raw"]
        if shutil.which("aplay"):
            return ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate),
                    "-c", str(channels), "--buffer-size", "8192"]
        return None
    if sys.platform == "win32":
        if shutil.which("ffplay"):
            return ["ffplay", "-loglevel", "quiet", "-nodisp", "-autoexit",
                    "-probesize", "32", "-f", "s16le", "-ar", str(rate),
                    "-ac", str(channels), "-"]
        return None
    if sys.platform == "darwin":
        if shutil.which("ffplay"):
            return ["ffplay", "-loglevel", "quiet", "-nodisp", "-autoexit",
                    "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-"]
        return None
    return None


class SubprocessSink:
    """Plays PCM by piping it into a player that paces itself."""

    def __init__(self, rate: int = DEFAULT_RATE, channels: int = DEFAULT_CHANNELS,
                 cmd: list[str] | None = None) -> None:
        self.cmd = cmd or play_command(rate, channels)
        self.proc: subprocess.Popen | None = None
        self.written = 0

    def start(self) -> bool:
        if not self.cmd:
            return False
        try:
            from .util import system_env
            self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, env=system_env(),
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            return True
        except OSError:
            self.proc = None
            return False

    def write(self, pcm: bytes) -> None:
        if not self.proc or not self.proc.stdin:
            return
        try:
            self.proc.stdin.write(pcm)
            self.proc.stdin.flush()
            self.written += len(pcm)
        except (BrokenPipeError, ValueError):
            self.proc = None

    def stop(self) -> None:
        if self.proc:
            try:
                self.proc.stdin.close()  # type: ignore[union-attr]
            except (OSError, ValueError):
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None


class AudioSender:
    """Captures audio and pushes it to one or more peers over UDP."""

    def __init__(self, targets: list[tuple[str, int]], rate: int = DEFAULT_RATE,
                 channels: int = DEFAULT_CHANNELS, device: str | None = None,
                 capture_cmd: list[str] | None = None) -> None:
        self.targets = targets
        self.rate = rate
        self.channels = channels
        self.cmd = capture_cmd or capture_command(rate, channels, device)
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self._thread: threading.Thread | None = None
        self.sent = 0
        self.seq = 0
        self.started_at = time.monotonic()

    @property
    def available(self) -> bool:
        return bool(self.cmd)

    def start(self) -> bool:
        if not self.cmd:
            return False
        from .util import emit, system_env
        try:
            self._proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, bufsize=0,
                                          env=system_env())
        except OSError:
            self._proc = None
            return False
        self._thread = threading.Thread(target=self._run, name="ef-audio-tx",
                                        daemon=True)
        self._thread.start()

        def watchdog() -> None:     # say so instead of staying silently mute
            time.sleep(4)
            if not self._stop.is_set() and self.sent == 0:
                emit(f"[edgeflow] audio: {self.cmd[0]} captured no sound in 4 s "
                     "- is something playing? (speaker sync needs parec, "
                     "ffmpeg or PipeWire >= 1.2)")
        threading.Thread(target=watchdog, name="ef-audio-watch", daemon=True).start()
        return True

    def _run(self) -> None:
        n = frame_bytes(self.rate, self.channels)
        assert self._proc and self._proc.stdout
        fd = self._proc.stdout
        while not self._stop.is_set():
            chunk = _read_exact(fd, n)
            if not chunk:
                if not self._stop.is_set():
                    from .util import emit
                    emit(f"[edgeflow] audio: {self.cmd[0]} stopped - speaker sync off")
                break
            pkt = Packet(self.seq, int(time.monotonic() * 1e6), self.rate,
                         self.channels, chunk)
            data = pkt.pack()
            self.seq += 1
            for target in self.targets:
                try:
                    self._sock.sendto(data, target)
                except OSError:
                    pass
            self.sent += 1

    def stop(self) -> None:
        self._stop.set()
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self._proc.kill()
                except OSError:
                    pass
        try:
            self._sock.close()
        except OSError:
            pass


def _read_exact(fh, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = fh.read(n - len(buf))
        if not chunk:
            return bytes(buf)
        buf += chunk
    return bytes(buf)


class AudioReceiver:
    """Receives packets, buffers them, plays them."""

    def __init__(self, listen_port: int, rate: int = DEFAULT_RATE,
                 channels: int = DEFAULT_CHANNELS, target_ms: int = DEFAULT_TARGET_MS,
                 bind: str = "0.0.0.0", sink=None) -> None:
        self.port = listen_port
        self.rate = rate
        self.channels = channels
        self.buffer = JitterBuffer(target_ms)
        self.sink = sink if sink is not None else SubprocessSink(rate, channels)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self._sock.bind((bind, listen_port))
        self._sock.settimeout(0.05)
        self._stop = threading.Event()
        self._rx_thread = threading.Thread(target=self._rx_loop, name="ef-audio-rx",
                                          daemon=True)
        self._play_thread = threading.Thread(target=self._play_loop,
                                            name="ef-audio-play", daemon=True)

    def start(self) -> bool:
        ok = True
        if hasattr(self.sink, "start"):
            ok = self.sink.start()
        self._rx_thread.start()
        self._play_thread.start()
        return ok

    # network and playback are deliberately separate threads: pacing must come
    # from the clock, never from packet arrivals, or the buffer starves in
    # silence and time-stretches as soon as the sender stops.
    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, _addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            pkt = Packet.unpack(data)
            if pkt is not None:
                self.buffer.push(pkt, time.monotonic())

    def _play_loop(self) -> None:
        n = frame_bytes(self.rate, self.channels)
        silence = b"\x00" * n
        tick = FRAME_MS / 1000.0
        next_tick = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now < next_tick:
                time.sleep(min(next_tick - now, 0.005))
                continue
            pcm = self.buffer.pull(now)
            self.sink.write(pcm if pcm is not None else silence)
            next_tick += tick
            if next_tick < now - 0.25:      # stalled (device hiccup): resync
                next_tick = now

    def stop(self) -> None:
        self._stop.set()
        for th in (self._rx_thread, self._play_thread):
            if th.is_alive():
                th.join(timeout=1.0)
        try:
            self._sock.close()
        except OSError:
            pass
        if hasattr(self.sink, "stop"):
            self.sink.stop()

    def stats(self) -> dict:
        return self.buffer.stats()


def sine_frames(rate: int = DEFAULT_RATE, channels: int = DEFAULT_CHANNELS,
                freq: float = 440.0, frames: int = 50, seq0: int = 0,
                gap_at: int | None = None) -> list[Packet]:
    """Synthetic source: used by tests and `edgeflow audio-test`."""
    n = frame_bytes(rate, channels)
    per_frame = n // (2 * channels)
    out = []
    for i in range(frames):
        if gap_at is not None and i == gap_at:
            continue
        pcm = bytearray()
        for s in range(per_frame):
            t = (i * per_frame + s) / rate
            v = int(12000 * math.sin(2 * math.pi * freq * t))
            sample = struct.pack("<h", v) * channels
            pcm += sample
        out.append(Packet(seq0 + i, int((i * FRAME_MS) * 1000), rate, channels, bytes(pcm)))
    return out
