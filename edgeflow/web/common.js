/* edgeflow internet remote screen: code shared by the viewer (index.html)
 * and the PC side (host.html).
 *
 *  - pairing proofs: HMAC-SHA256 with the same key as edgeflow/protocol.py
 *    (pure JS, so it also works where crypto.subtle is missing, e.g. file://)
 *  - a client for the PeerJS signaling server (only introduces the two
 *    sides; the screen itself goes directly, or through a TURN relay,
 *    always encrypted by WebRTC)
 */
"use strict";
(function (root) {
  const EF = {};

  // ---------------------------------------------------------------- SHA-256
  const K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);

  function sha256(bytes) {
    const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const len = bytes.length;
    const total = ((len + 9 + 63) >> 6) << 6;
    const m = new Uint8Array(total);
    m.set(bytes);
    m[len] = 0x80;
    const bits = len * 8;
    const dv = new DataView(m.buffer);
    dv.setUint32(total - 8, Math.floor(bits / 0x100000000));
    dv.setUint32(total - 4, bits >>> 0);
    const w = new Uint32Array(64);
    for (let off = 0; off < total; off += 64) {
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4);
      for (let i = 16; i < 64; i++) {
        const a = w[i - 15], b = w[i - 2];
        const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3);
        const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let [A, B, C, D, E, F, G, H] = h;
      for (let i = 0; i < 64; i++) {
        const S1 = ((E >>> 6) | (E << 26)) ^ ((E >>> 11) | (E << 21)) ^ ((E >>> 25) | (E << 7));
        const ch = (E & F) ^ (~E & G);
        const t1 = (H + S1 + ch + K[i] + w[i]) >>> 0;
        const S0 = ((A >>> 2) | (A << 30)) ^ ((A >>> 13) | (A << 19)) ^ ((A >>> 22) | (A << 10));
        const maj = (A & B) ^ (A & C) ^ (B & C);
        const t2 = (S0 + maj) >>> 0;
        H = G; G = F; F = E; E = (D + t1) >>> 0;
        D = C; C = B; B = A; A = (t1 + t2) >>> 0;
      }
      h[0] = (h[0] + A) >>> 0; h[1] = (h[1] + B) >>> 0; h[2] = (h[2] + C) >>> 0;
      h[3] = (h[3] + D) >>> 0; h[4] = (h[4] + E) >>> 0; h[5] = (h[5] + F) >>> 0;
      h[6] = (h[6] + G) >>> 0; h[7] = (h[7] + H) >>> 0;
    }
    const out = new Uint8Array(32);
    const odv = new DataView(out.buffer);
    for (let i = 0; i < 8; i++) odv.setUint32(i * 4, h[i]);
    return out;
  }

  function utf8(s) { return new TextEncoder().encode(s); }
  function hex(b) { return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join(""); }

  function hmac(key, msg) {
    if (key.length > 64) key = sha256(key);
    const k = new Uint8Array(64);
    k.set(key);
    const ipad = new Uint8Array(64 + msg.length);
    const opad = new Uint8Array(64 + 32);
    for (let i = 0; i < 64; i++) { ipad[i] = k[i] ^ 0x36; opad[i] = k[i] ^ 0x5c; }
    ipad.set(msg, 64);
    opad.set(sha256(ipad), 64);
    return sha256(opad);
  }

  EF.sha256hex = (s) => hex(sha256(utf8(s)));
  EF.normCode = (code) => String(code || "").replace(/[^0-9a-zA-Z]/g, "").toUpperCase();
  /** Same key as edgeflow/protocol.py pairing_key(). */
  EF.pairingKey = (code) => sha256(utf8("edgeflow-pair-v1:" + EF.normCode(code)));
  EF.proof = (key, label, text) => hex(hmac(key, utf8(label + text)));
  /** Constant-time-ish compare of two hex strings. */
  EF.same = (a, b) => {
    if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
    let d = 0;
    for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
    return d === 0;
  };

  // ------------------------------------------------------------- IDs, ICE
  EF.PREFIX = "edgeflow-";
  EF.cleanId = (s) => String(s || "").replace(/\D/g, "");
  EF.prettyId = (s) => EF.cleanId(s).replace(/(\d{3})(?=\d)/g, "$1 ");
  EF.peerId = (s) => EF.PREFIX + EF.cleanId(s);
  EF.randomId = (prefix) => prefix + Array.from(crypto.getRandomValues(new Uint8Array(8)),
    (x) => x.toString(16).padStart(2, "0")).join("");
  EF.DEFAULT_ICE = [
    { urls: ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"] },
    { urls: "stun:stun.cloudflare.com:3478" },
  ];
  EF.DEFAULT_SIGNAL = { host: "0.peerjs.com", port: 443, path: "/", secure: true, key: "peerjs" };

  /** Resolve once ICE gathering finishes (or after ms): no trickle ICE. */
  EF.gathered = (pc, ms) => new Promise((resolve) => {
    if (pc.iceGatheringState === "complete") return resolve();
    const done = () => { clearTimeout(t); pc.removeEventListener("icegatheringstatechange", chk); resolve(); };
    const chk = () => { if (pc.iceGatheringState === "complete") done(); };
    const t = setTimeout(done, ms || 4000);
    pc.addEventListener("icegatheringstatechange", chk);
  });

  /** "direct" or "relay", from the selected candidate pair. */
  EF.route = async (pc) => {
    try {
      const stats = await pc.getStats();
      let pair = null;
      stats.forEach((r) => {
        if (r.type === "transport" && r.selectedCandidatePairId) pair = stats.get(r.selectedCandidatePairId);
      });
      if (!pair) stats.forEach((r) => { if (r.type === "candidate-pair" && r.nominated && r.state === "succeeded") pair = r; });
      if (!pair) return "";
      const l = stats.get(pair.localCandidateId), r = stats.get(pair.remoteCandidateId);
      if ((l && l.candidateType === "relay") || (r && r.candidateType === "relay")) return "relay";
      return "direct";
    } catch (e) { return ""; }
  };

  // ------------------------------------------------------ PeerJS signaling
  /**
   * new EF.Signal(server, id, {onopen, onmessage, onclose, onerror})
   * server: {host, port, path, secure, key}
   */
  class Signal {
    constructor(server, id, handlers) {
      this.server = Object.assign({}, EF.DEFAULT_SIGNAL, server || {});
      this.id = id;
      this.h = handlers || {};
      this.token = Math.random().toString(36).slice(2);
      this.ws = null;
      this.open = false;
      this.closed = false;
      this._beat = null;
      this.connect();
    }
    url() {
      const s = this.server;
      let path = s.path || "/";
      if (!path.endsWith("/")) path += "/";
      return `${s.secure ? "wss" : "ws"}://${s.host}:${s.port}${path}peerjs?key=${encodeURIComponent(s.key)}` +
        `&id=${encodeURIComponent(this.id)}&token=${this.token}&version=1.5.4`;
    }
    connect() {
      let ws;
      try { ws = new WebSocket(this.url()); } catch (e) { this._fail(String(e)); return; }
      this.ws = ws;
      ws.onmessage = (e) => {
        let m;
        try { m = JSON.parse(e.data); } catch (_) { return; }
        if (m.type === "OPEN") {
          this.open = true;
          if (this.h.onopen) this.h.onopen();
        } else if (m.type === "ID-TAKEN") {
          this._fail("This ID is already in use (is edgeflow open twice?)", "id-taken");
        } else if (m.type === "ERROR") {
          this._fail((m.payload && m.payload.msg) || "signaling error");
        } else if (this.h.onmessage) {
          this.h.onmessage(m);
        }
      };
      ws.onclose = () => {
        const was = this.open;
        this.open = false;
        clearInterval(this._beat);
        if (this.h.onclose) this.h.onclose(was);
      };
      ws.onerror = () => {};
      clearInterval(this._beat);
      this._beat = setInterval(() => this.raw({ type: "HEARTBEAT" }), 5000);
    }
    _fail(msg, code) {
      if (this.h.onerror) this.h.onerror(msg, code);
    }
    raw(obj) {
      if (this.ws && this.ws.readyState === 1) { this.ws.send(JSON.stringify(obj)); return true; }
      return false;
    }
    send(type, dst, payload) { return this.raw({ type, dst, payload }); }
    close() {
      this.closed = true;
      clearInterval(this._beat);
      try { this.raw({ type: "LEAVE" }); } catch (_) {}
      try { this.ws && this.ws.close(); } catch (_) {}
    }
  }
  EF.Signal = Signal;

  // ---------------------------------------------------------- ntfy.sh relay
  /* A second, independent way to introduce the two sides: ntfy.sh is a free
   * publish/subscribe service (no account). Messages are deflated + base64 to
   * stay under its 4 kB message limit; nothing secret is in them (offers and
   * answers carry HMAC proofs, the screen itself never passes through). */
  EF.DEFAULT_NTFY = "https://ntfy.sh";
  function b64(bytes) {
    let s = "";
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }
  function unb64(str) {
    const s = atob(str), out = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
    return out;
  }
  async function pipe(bytes, stream) {
    const blob = new Blob([bytes]).stream().pipeThrough(stream);
    return new Uint8Array(await new Response(blob).arrayBuffer());
  }
  EF.pack = async (obj) => {
    const raw = utf8(JSON.stringify(obj));
    if (typeof CompressionStream === "undefined") return "j1:" + b64(raw);
    return "z1:" + b64(await pipe(raw, new CompressionStream("deflate-raw")));
  };
  EF.unpack = async (str) => {
    if (typeof str !== "string") return null;
    try {
      if (str.startsWith("j1:")) return JSON.parse(new TextDecoder().decode(unb64(str.slice(3))));
      if (str.startsWith("z1:")) {
        const raw = await pipe(unb64(str.slice(3)), new DecompressionStream("deflate-raw"));
        return JSON.parse(new TextDecoder().decode(raw));
      }
    } catch (_) {}
    return null;
  };
  EF.topic = (pcId) => "edgeflow-" + EF.sha256hex("edgeflow-topic-v1:" + EF.cleanId(pcId)).slice(0, 32);

  class Ntfy {
    constructor(base, topic, handlers) {
      this.base = String(base || EF.DEFAULT_NTFY).replace(/\/+$/, "");
      this.topic = topic;
      this.h = handlers || {};
      this.closed = false;
      this.open = false;
      this.retry = 1000;
      this.connect();
    }
    connect() {
      let ws;
      try { ws = new WebSocket(this.base.replace(/^http/, "ws") + "/" + this.topic + "/ws"); }
      catch (e) { if (this.h.onerror) this.h.onerror(String(e)); return; }
      this.ws = ws;
      ws.onmessage = async (e) => {
        let ev; try { ev = JSON.parse(e.data); } catch (_) { return; }
        if (ev.event === "open") {
          this.open = true; this.retry = 1000;
          if (this.h.onopen) this.h.onopen();
        } else if (ev.event === "message") {
          const m = await EF.unpack(ev.message);
          if (m && this.h.onmessage) this.h.onmessage(m);
        }
      };
      ws.onclose = () => {
        const was = this.open;
        this.open = false;
        if (this.h.onclose) this.h.onclose(was);
        if (!this.closed) {
          setTimeout(() => { if (!this.closed) this.connect(); }, this.retry);
          this.retry = Math.min(this.retry * 2, 30000);
        }
      };
      ws.onerror = () => {};
    }
    /** Publish obj to any topic (a "simple" request: no CORS preflight). */
    async publish(topic, obj) {
      try {
        const r = await fetch(`${this.base}/${topic}?cache=no&firebase=no`,
          { method: "POST", body: await EF.pack(obj) });
        this.lastStatus = r.status;
        return r.ok;
      } catch (e) { this.lastStatus = "network: " + (e && e.message || e); return false; }
    }
    close() { this.closed = true; try { this.ws && this.ws.close(); } catch (_) {} }
  }
  EF.Ntfy = Ntfy;

  // -------------------------------------------------- public MQTT brokers
  /* A third way to introduce the two sides, independent of the other two:
   * free public MQTT brokers over secure WebSockets (several at once). Like
   * ntfy, only the HMAC-proven offer/answer passes through, never the screen. */
  EF.DEFAULT_MQTT = ["wss://broker.emqx.io:8084/mqtt", "wss://broker.hivemq.com:8884/mqtt"];
  EF.mqttTopic = (name) => "edgeflow/v1/" + name;

  function mqttLen(n) {
    const out = [];
    do { let b = n % 128; n = Math.floor(n / 128); if (n > 0) b |= 128; out.push(b); } while (n > 0);
    return out;
  }
  function mqttStr(str) { const b = utf8(str); return [b.length >> 8, b.length & 255, ...b]; }
  function mqttPacket(first, body) { return new Uint8Array([first, ...mqttLen(body.length), ...body]); }

  /** One MQTT 3.1.1 connection: subscribes to one topic, publishes QoS 0. */
  class Mqtt {
    constructor(url, topic, handlers) {
      this.url = url;
      this.topic = topic;
      this.h = handlers || {};
      this.closed = false;
      this.open = false;
      this.retry = 2000;
      this.connect();
    }
    connect() {
      let ws;
      try { ws = new WebSocket(this.url, "mqtt"); } catch (e) { return; }
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      this.buf = new Uint8Array(0);
      ws.onopen = () => {
        const id = "ef" + Math.random().toString(36).slice(2, 14);
        // CONNECT: "MQTT", level 4, clean session, keep-alive 30 s
        ws.send(mqttPacket(0x10, [...mqttStr("MQTT"), 4, 2, 0, 30, ...mqttStr(id)]));
      };
      ws.onmessage = (e) => this._feed(new Uint8Array(e.data));
      ws.onclose = () => {
        const was = this.open;
        this.open = false;
        clearInterval(this._ping);
        if (this.h.onclose) this.h.onclose(was);
        if (!this.closed) {
          setTimeout(() => { if (!this.closed) this.connect(); }, this.retry);
          this.retry = Math.min(this.retry * 2, 30000);
        }
      };
      ws.onerror = () => {};
    }
    _feed(chunk) {
      const b = new Uint8Array(this.buf.length + chunk.length);
      b.set(this.buf); b.set(chunk, this.buf.length);
      let i = 0;
      while (b.length - i >= 2) {
        let len = 0, mul = 1, j = i + 1, byte;
        do {
          if (j >= b.length) { this.buf = b.slice(i); return; }
          byte = b[j++]; len += (byte & 127) * mul; mul *= 128;
        } while (byte & 128);
        if (j + len > b.length) break;
        this._packet(b[i], b.subarray(j, j + len));
        i = j + len;
      }
      this.buf = b.slice(i);
    }
    _packet(first, body) {
      const type = first >> 4;
      if (type === 2) {                                  // CONNACK
        if (body[1] !== 0) { try { this.ws.close(); } catch (_) {} return; }
        // SUBSCRIBE packet id 1, QoS 0
        this.ws.send(mqttPacket(0x82, [0, 1, ...mqttStr(this.topic), 0]));
        clearInterval(this._ping);
        this._ping = setInterval(() => { try { this.ws.send(new Uint8Array([0xC0, 0])); } catch (_) {} }, 20000);
      } else if (type === 9) {                           // SUBACK
        this.open = true; this.retry = 2000;
        if (this.h.onopen) this.h.onopen();
      } else if (type === 3) {                           // PUBLISH
        const tl = (body[0] << 8) | body[1];
        let off = 2 + tl;
        if ((first >> 1) & 3) off += 2;                  // QoS > 0 carries a packet id
        const text = new TextDecoder().decode(body.subarray(off));
        EF.unpack(text).then((m) => { if (m && this.h.onmessage) this.h.onmessage(m); });
      }
    }
    async publish(topic, obj) {
      if (!this.ws || this.ws.readyState !== 1 || !this.open) return false;
      try {
        this.ws.send(mqttPacket(0x30, [...mqttStr(topic), ...utf8(await EF.pack(obj))]));
        return true;
      } catch (_) { return false; }
    }
    close() {
      this.closed = true;
      clearInterval(this._ping);
      try { this.ws && this.ws.readyState === 1 && this.ws.send(new Uint8Array([0xE0, 0])); } catch (_) {}
      try { this.ws && this.ws.close(); } catch (_) {}
    }
  }
  EF.Mqtt = Mqtt;

  // -------------------------------------------------- keys (KeyboardEvent.code)
  EF.KEYS = (() => {
    const m = {};
    for (let i = 0; i < 26; i++) {
      const c = String.fromCharCode(65 + i);
      m["Key" + c] = "KEY_" + c;
    }
    for (let i = 0; i < 10; i++) { m["Digit" + i] = "KEY_" + i; m["Numpad" + i] = "KEY_" + i; }
    for (let i = 1; i <= 12; i++) m["F" + i] = "KEY_F" + i;
    Object.assign(m, {
      Enter: "KEY_ENTER", NumpadEnter: "KEY_ENTER", Escape: "KEY_ESC", Backspace: "KEY_BACKSPACE",
      Tab: "KEY_TAB", Space: "KEY_SPACE", Minus: "KEY_MINUS", Equal: "KEY_EQUAL",
      BracketLeft: "KEY_LEFTBRACE", BracketRight: "KEY_RIGHTBRACE", Backslash: "KEY_BACKSLASH",
      Semicolon: "KEY_SEMICOLON", Quote: "KEY_APOSTROPHE", Backquote: "KEY_GRAVE",
      Comma: "KEY_COMMA", Period: "KEY_DOT", Slash: "KEY_SLASH", CapsLock: "KEY_CAPSLOCK",
      ShiftLeft: "KEY_LEFTSHIFT", ShiftRight: "KEY_RIGHTSHIFT", ControlLeft: "KEY_LEFTCTRL",
      ControlRight: "KEY_RIGHTCTRL", AltLeft: "KEY_LEFTALT", AltRight: "KEY_RIGHTALT",
      MetaLeft: "KEY_LEFTMETA", MetaRight: "KEY_RIGHTMETA", OSLeft: "KEY_LEFTMETA",
      OSRight: "KEY_RIGHTMETA", ArrowUp: "KEY_UP", ArrowDown: "KEY_DOWN", ArrowLeft: "KEY_LEFT",
      ArrowRight: "KEY_RIGHT", Home: "KEY_HOME", End: "KEY_END", PageUp: "KEY_PAGEUP",
      PageDown: "KEY_PAGEDOWN", Insert: "KEY_INSERT", Delete: "KEY_DELETE", PrintScreen: "KEY_SYSRQ",
      NumpadDecimal: "KEY_DOT", NumpadAdd: "KEY_KPPLUS", NumpadMultiply: "KEY_KPASTERISK", NumpadSubtract: "KEY_MINUS",
      NumpadDivide: "KEY_SLASH",
    });
    return m;
  })();

  root.EF = EF;
  if (typeof module !== "undefined") module.exports = EF;
})(typeof window !== "undefined" ? window : globalThis);
