#!/usr/bin/env python3
"""Stand-in for PulseAudio's `parec` in CI: records how edgeflow started it
(arguments + LD_LIBRARY_PATH) and streams a real-time 440 Hz tone as raw
s16le 48 kHz stereo on stdout, like parec does with the speakers' monitor."""
import json
import math
import os
import struct
import sys
import time

with open(os.environ.get("FAKE_PAREC_LOG", "/tmp/fake-parec.json"), "w") as fh:
    json.dump({"args": sys.argv[1:], "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}, fh)

rate, n = 48000, 960                      # 20 ms frames
t0, i = time.monotonic(), 0
out = sys.stdout.buffer
while True:
    frame = b"".join(struct.pack("<hh", s, s) for s in
                     (int(12000 * math.sin(2 * math.pi * 440 * (i * n + k) / rate))
                      for k in range(n)))
    out.write(frame)
    out.flush()
    i += 1
    delay = t0 + i * 0.02 - time.monotonic()
    if delay > 0:
        time.sleep(delay)
