#!/usr/bin/env python3
"""CI smoke test for speaker sync with the PACKAGED Linux binary.

Starts `<binary> host --audio` with tools/fake_parec.py as the capture tool,
pairs like the Android app (plain TCP, ping first) and decodes the UDP audio
the way android/.../AudioReceiver.kt does (little-endian header). Fails if
the capture tool inherited PyInstaller's bundled library path, or if the
tablet would not hear a clean 440 Hz tone.

    xvfb-run -a python3 tools/ci_audio_smoke.py dist/edgeflow-linux-x86_64
"""
import hashlib, hmac, json, math, os, shutil, socket, struct, subprocess, sys, tempfile, time


def pack(t, h=None, p=b""):
    h = dict(h or {}); h["t"] = t
    js = json.dumps(h).encode()
    return struct.pack(">IH", len(js) + len(p), len(js)) + js + p


def frames(sock):
    buf = b""
    while True:
        while len(buf) < 6:
            c = sock.recv(65536)
            if not c:
                return
            buf += c
        body, jl = struct.unpack(">IH", buf[:6])
        while len(buf) < 6 + body:
            buf += sock.recv(65536)
        h = json.loads(buf[6:6 + jl]); buf = buf[6 + body:]
        yield h.pop("t"), h


def main(binary):
    home = tempfile.mkdtemp(prefix="ef-audio-")
    fake = tempfile.mkdtemp(prefix="ef-fakebin-")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fake_parec.py"), os.path.join(fake, "parec"))
    os.chmod(os.path.join(fake, "parec"), 0o755)
    log = os.path.join(home, "parec.json")
    env = dict(os.environ, HOME=home, PATH=fake + ":" + os.environ["PATH"], FAKE_PAREC_LOG=log)
    app = subprocess.Popen([binary, "host", "--audio"], env=env)
    try:
        cfg = os.path.join(home, ".config", "edgeflow", "config.json")
        for _ in range(100):
            if os.path.exists(cfg):
                break
            time.sleep(0.1)
        time.sleep(2)
        code = json.load(open(cfg))["code"]
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 47822)); udp.settimeout(0.5)
        s = socket.create_connection(("127.0.0.1", 47821), timeout=10)
        s.sendall(pack("ping"))
        it = frames(s)
        t, h = next(f for f in it if f[0] in ("challenge", "reject"))
        key = hashlib.sha256(b"edgeflow-pair-v1:" + "".join(c for c in code if c.isalnum()).encode()).digest()
        proof = hmac.new(key, f"edgeflow-auth:{h['nonce']}:CI tablet".encode(), hashlib.sha256).hexdigest()
        s.sendall(pack("auth", {"id": "ci-tab", "name": "CI tablet", "platform": "android",
                                "w": 1920, "h": 1200, "edge": "right", "proof": proof}))
        t, h = next(f for f in it if f[0] in ("welcome", "reject"))
        assert t == "welcome", "pairing failed"
        pkts, end = [], time.time() + 4
        while time.time() < end:
            try:
                pkts.append(udp.recvfrom(65536)[0])
            except socket.timeout:
                pass
    finally:
        app.terminate()

    info = json.load(open(log))
    print("capture tool args:", " ".join(info["args"]))
    print("capture tool LD_LIBRARY_PATH:", repr(info["LD_LIBRARY_PATH"]))
    ok = []
    for b in pkts:                                    # AudioReceiver.parseAndQueue
        if len(b) > 22 and b[:4] == b"EFAU":
            seq, ts, rate, ch = struct.unpack("<IQIH", b[4:22])
            if 8000 <= rate <= 192000 and 1 <= ch <= 8:
                ok.append((seq, b[22:]))
    print(f"packets: {len(pkts)} received, {len(ok)} decodable")
    errors = []
    if "_MEI" in info["LD_LIBRARY_PATH"]:
        errors.append("capture tool inherited the bundled library path")
    if "@DEFAULT_MONITOR@" not in " ".join(info["args"]):
        errors.append("capture is not recording the speakers' monitor")
    if len(ok) < 150:
        errors.append(f"only {len(ok)} audio packets in 4 s (expected ~200)")
    if ok:
        seqs = [q for q, _ in ok]
        gaps = sum(1 for a, b in zip(seqs, seqs[1:]) if b != a + 1)
        pcm = b"".join(p for _, p in ok)
        left = struct.unpack("<%dh" % (len(pcm) // 2), pcm)[0::2][:48000]
        crossings = sum(1 for a, b in zip(left, left[1:]) if a < 0 <= b)
        freq = crossings / (len(left) / 48000)
        print(f"sequence gaps: {gaps}, tone: {freq:.0f} Hz")
        if gaps > 2:
            errors.append(f"{gaps} gaps in the audio")
        if abs(freq - 440) > 10:
            errors.append(f"tone is {freq:.0f} Hz, expected 440")
    if errors:
        print("FAIL: " + "; ".join(errors))
        return 1
    print("speaker sync OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
