# edgeflow

One mouse and keyboard across **all** your devices: a PC, a Mac, another PC, and
an Android phone or tablet. Push the pointer through the edge of your screen and
it carries on into the next device — same as if the phone were an extra monitor.

No account. No cloud. No sign-in of any kind. Pair once with a 6-digit code on
your own network and you are done.

```
     ┌──────────────┐  edge   ┌──────────────┐  edge   ┌──────────────┐
     │   Windows    │────────▶│  Ubuntu/PC   │◀────────│   macOS      │
     └──────────────┘         │   (host)     │         └──────────────┘
                              └──────┬───────┘
                                     │ edge
                              ┌──────▼───────┐
                              │Android phone │
                              │  / tablet    │
                              └──────────────┘
```

## Why no account

Pairing is local: the host prints a 6-digit code, the other device types it, and
both derive an HMAC key from it (`sha256("edgeflow-pair-v1:" + code)`). The TCP
link is TLS with a self-signed certificate whose fingerprint you can pin, and
every keystroke and clipboard blob stays between those two machines. Nothing is
uploaded, there is no telemetry, and the app works with the internet unplugged.

## Install

Nothing to install, no pip packages, no compilation. Python 3.10+ only.

```bash
cd edgeflow
./bin/edgeflow info        # backend, screen size, capabilities, your code
```

Windows and macOS use ctypes against user32 / CoreGraphics, which ship with the
OS. Linux uses libX11 + libXtst, which every desktop already has.

## Use

On the machine with the mouse and keyboard:

```bash
./bin/edgeflow host
#   [edgeflow] hosting on port 47821; pairing code 482-913
#   [edgeflow] screen 1920x1080, backend x11
```

On the device to be controlled (phone, tablet, second PC, Mac):

```bash
./bin/edgeflow join 192.168.1.20 --code 482-913
```

Then push the pointer off the edge of the host screen. While the pointer is on
the other device, the host grabs the keyboard, so every keystroke goes there.
Push back and it returns home.

Other commands:

```bash
./bin/edgeflow code --new                 # rotate the pairing code
./bin/edgeflow send FILE --to 192.168.1.20 --code 482-913   # push a file
./bin/edgeflow info                       # backend + screen + fingerprints
```

Edge assignment is remembered per peer name in
`~/.config/edgeflow/config.json`:

```json
{ "edges": { "right": "Pixel 8", "left": "MacBook Pro" }, "code": "482-913" }
```

## What actually works (and what is verified)

| Piece | Linux/X11 | Windows | macOS | Android |
|---|---|---|---|---|
| Pointer capture | tested here | hooks written, not run | event tap written, not run | n/a |
| Pointer injection | tested here | SendInput, not run | CGEventPost, not run | `dispatchGesture`, not built |
| Keyboard capture | grab, tested here | WH_KEYBOARD_LL, not run | CGEventTap, not run | n/a |
| Clipboard | tested here (X selection) | Win32 clipboard, not run | pbcopy/pbpaste, not run | clipboard write, not built |
| File transfer | tested end-to-end | same code | same code | not built |

"tested here" means executed on Ubuntu 24.04 with XWayland during this build:
pointer warping, edge detection, the cross-over, key forwarding, and the
clipboard were all exercised by `tests/`.

## Build the APK in CI (no Android SDK needed locally)

Two workflows ship in `.github/workflows/`:

| Workflow | What it does |
|---|---|
| `android-apk` | generates the Gradle wrapper, builds `debug` + `release` APKs, uploads both as artifacts; on a `v*` tag it also attaches them to a GitHub Release |
| `python-tests` | runs the 38 protocol/agent tests under `xvfb-run`, so the real X11 backend is exercised, then smoke-tests the CLI |

Push and open the **Actions** tab → *android-apk* → download
`edgeflow-debug-apk`. Or run it by hand: *Run workflow*.

```bash
git init && git add -A && git commit -m "edgeflow"
git branch -M main
git remote add origin git@github.com:YOU/edgeflow.git
git push -u origin main
```

### Optional: sign the release APK

Add these four repository secrets (Settings → Secrets and variables → Actions):

| Secret | Value |
|---|---|
| `EDGEFLOW_KEYSTORE_BASE64` | `base64 -w0 my-release.keystore` |
| `EDGEFLOW_STORE_PASSWORD` | keystore password |
| `EDGEFLOW_KEY_ALIAS` | key alias |
| `EDGEFLOW_KEY_PASSWORD` | key password |

Without them the release APK is signed with the throwaway debug key, which is
fine for sideloading but not for the Play Store. The debug APK installs
alongside as `dev.edgeflow.debug`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

38 tests: framing, HMAC pairing (including a known-answer vector shared with the
Android client), layout geometry, TLS fingerprint pinning, the full two-agent
cross-over loop, and live X11 pointer/keyboard/clipboard behaviour.

## Architecture

```
edgeflow/
  protocol.py     frame format + HMAC pairing (u32 len, u16 json len, json, payload)
  events.py       device-neutral input events, keys named with evdev names
  layout.py       screen layout, edge crossing, entry position, hysteresis
  transport.py    TLS + challenge-response, reconnectable Connection, Server
  tlsutil.py      self-signed cert generation and fingerprint pinning
  clipboard.py    X11 selection protocol, Win32, pbcopy, wl-clipboard
  agent.py        the state machine: local vs remote, virtual pointer, files
  cli.py          host / join / send / info / code
  backends/
    base.py       backend interface + FakeBackend for tests
    x11.py        XQueryPointer + XTEST + XGrabKeyboard + XRecord
    windows.py    SendInput + WH_MOUSE_LL / WH_KEYBOARD_LL
    macos.py      CGEventPost + CGEventTap
android/          Kotlin companion (Wire.kt mirrors protocol.py byte for byte)
```

The two rules that make it feel native:

1. **Normalised coordinates.** Motion is sent as `0.0..1.0` inside the target
   screen, so a 1080p laptop and a 2400x1080 phone agree on where the cursor is.
2. **A virtual pointer while away.** The host parks its own cursor and counts
   deltas, scaled to the peer's resolution, so the peer's cursor can reach its
   own edges even though the host's screen has already ended.

## Limitations worth knowing

- **Wayland:** pointer movement and keyboard capture only reach X11/XWayland
  windows. Native Wayland clients refuse synthetic input by design. Real
  Wayland support needs libei (`org.freedesktop.portal.RemoteDesktop`).
- **macOS:** the event tap needs Accessibility permission, otherwise edgeflow
  falls back to pointer polling (sharing works, keys do not).
- **Android typing:** gestures cannot type into most apps; text arrives through
  the clipboard channel until an IME bridge is added.
- **Same network only by default** — no relay server, on purpose.

## Security notes

- The pairing code is only ever used to derive an HMAC key; it is never sent.
- The TLS certificate is self-signed, and the client pins the fingerprint on
  first pairing (`known_hosts` in the config). A changed fingerprint aborts.
- The host accepts a peer only after a correct HMAC proof, and the code is
  rotatable with `edgeflow code --new`.

## License

MIT.
