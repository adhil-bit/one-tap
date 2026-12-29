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

## Install (direct downloads, no zip)

Latest builds are always attached to a Release as plain files:

```
https://github.com/adhil-bit/one-tap/releases/download/latest/edgeflow-release.apk
https://github.com/adhil-bit/one-tap/releases/download/latest/edgeflow-setup.exe
https://github.com/adhil-bit/one-tap/releases/download/latest/edgeflow_0.1.0_amd64.deb
```

- **Android 7.0+**: open `edgeflow-release.apk` on the phone, allow "install
  unknown apps" for the browser, install. If Play Protect says "unsafe app",
  tap *More details -> Install anyway*. Builds before December 2026 were signed
  with a random key: if one of those is installed, uninstall it once first.
  After that, every new build installs over the old one.
- **Ubuntu/Debian**: `sudo apt install ./edgeflow_0.1.0_amd64.deb`, then start
  "edgeflow" from the app menu (or run `edgeflow host`).
  To update, download it again, run the same command, then quit edgeflow and
  open it again. Builds before 24 December 2026 all had the same version number,
  so `apt` kept the old one: update those once with
  `sudo dpkg -i ./edgeflow_0.1.0_amd64.deb`.
- **Windows**: run `edgeflow-setup.exe` (SmartScreen: *More info -> Run
  anyway*). It adds edgeflow to the Start menu and opens the firewall for it.
- **Any OS from source**: `./bin/edgeflow info`

CI artifact downloads are zips (that is how GitHub stores artifacts); the
Release assets are the raw files.

## Install from source

Nothing to install, no pip packages, no compilation. Python 3.10+ only.

```bash
cd edgeflow
./bin/edgeflow info        # backend, screen size, capabilities, your code
```

Windows and macOS use ctypes against user32 / CoreGraphics, which ship with the
OS. Linux uses libX11 + libXtst, which every desktop already has.

## Use

edgeflow does two separate things, and both apps keep them apart:

* **Mouse & keyboard** (blue): this PC's mouse and keyboard move onto your
  phones, tablets and other PCs on the same Wi-Fi, with clipboard, files and
  sound. Like OneMouse.
* **Remote screen** (purple): see and control another device's screen from
  anywhere by ID + code, or let someone see and control this one. Like AnyDesk.

### The app (Windows and Ubuntu)

Open **edgeflow** from the Start menu (Windows) or the app menu (Ubuntu). The
side menu has **Mouse & keyboard**, **Remote screen** and **Settings**. The
window starts sharing straight away; *Mouse & keyboard* shows this PC's
**address** and **pairing code** for the phone app. Connected devices appear
in the list with the screen edge to push the mouse through. To have this PC
driven by another PC instead, use *Use another PC's mouse and keyboard here*
further down.

Phones and tablets connect to a normal host - no `--no-tls` needed.

### On the phone or tablet

The app has three tabs: **Mouse & keyboard**, **Remote screen** and
**Settings**. The first start explains the two and then asks for the
permissions one at a time.

1. Turn on **Accessibility -> edgeflow** (the setup page, or *Settings ->
   Permissions*, walks through it, plus background running and notifications).
2. In **Mouse & keyboard** your PC appears under **PCs on this Wi-Fi** - tap
   it and type the code, or tap **Scan QR code** and point at the PC window.
   The phone's own camera also opens edgeflow from that QR code.
3. Pick the side of the PC screen the device sits on (*Change* next to the
   position, or *Settings -> Phone position*). Push the mouse off that edge.

edgeflow keeps running in the background with a notification (*Return cursor*,
*Disconnect*) and reconnects by itself.

### Shortcuts

| On the PC (Ctrl+Alt+...) | |
|---|---|
| Backspace | bring the mouse back to this PC |
| 1 - 9 | jump to device 1-9 (again: come back) |
| S | screenshot of the phone, saved on the PC |
| V | copy the code from the last phone notification |
| D | floating drop zone for sending files |

While the mouse is on the phone: Esc back, Win home, Alt+Tab recent apps,
Alt+Up/Down volume, Alt+Shift+Up/Down brightness, PrintScreen screenshot,
Ctrl+A/C/X/V editing, right-click back. Hold the right button and draw for
gestures: left back, up/down scroll, up-right recent apps, down-right home,
up-then-down refresh.

### Files, clipboard, notifications

* PC -> phone: *Choose files* or drop files on the window / floating zone.
  They land in the phone's Downloads/edgeflow.
* Phone -> PC: *Send files* in the app, **Share -> edgeflow** anywhere, or
  select text -> ⋮ -> **edgeflow to PC** (goes to the PC clipboard).
* Turn on *Notifications* (Mouse & keyboard tab, or *Settings*) to see phone notifications as toasts on
  the PC, copy verification codes and reply.

### Remote screen (see and control the PC from the tablet, like AnyDesk)

On the same Wi-Fi, once connected in *Mouse & keyboard*: **Remote screen ->
Your PC on this Wi-Fi**. From anywhere: **Remote screen -> Control a device**
with the PC's ID and code. The PC's screen appears on the device and you
control it with touch:

| Touch mode (default)        | Touchpad mode                    |
|-----------------------------|----------------------------------|
| Tap = click                 | Slide = move the pointer         |
| Hold = right-click          | Tap = click                      |
| Drag = drag (select, move)  | Two-finger tap = right-click     |
| Two fingers = scroll        | Two fingers = scroll             |
| Pinch = zoom, *Fit screen* resets | |

*Keyboard* opens the on-screen keyboard plus Ctrl / Alt / Win / Shift
(tap once, then the next key: Ctrl, then C = copy), Esc, Tab, arrows, Del,
Home/End, PgUp/PgDn, F5 and PrtSc. A tablet's physical keyboard works too,
shortcuts included.

On the PC a red bar shows who is viewing, with **Stop**. *Remote screen →
People who connect can* chooses **See and control**, **Only see** or **Nobody**
(`edgeflow host --screen view|off` on the command line). It uses the same
port and pairing code as everything else, and needs the Xorg desktop on Ubuntu
and Screen Recording permission on macOS (asked the first time).

### From anywhere (over the internet, free)

Turn on **Let others control this PC** in the *Remote screen* section
(`edgeflow host --internet` on the command line). The PC gets an ID like
**482 913 117**. Then on any phone, tablet or laptop:

* open **https://adhil-bit.github.io/one-tap/** in the browser, or use the
  Android app's **Remote screen** tab → **Control a device**,
* type the ID and the pairing code.

The same touch / touchpad / keyboard controls work; on a laptop the mouse and
keyboard simply control the PC. The PC shows the red "is controlling this
screen" bar with **Stop**, and the see / only-see / nobody choice applies too.

How, without paying for a server:

| Part | What | Cost |
|------|------|------|
| Introduction | the free public PeerJS server swaps a few kB of connection details | free |
| Screen and input | WebRTC directly between the two devices, always encrypted | free |
| Finding the way | public STUN (Google, Cloudflare) | free |
| Relay, only when both networks block direct links (often mobile data) | *Settings → Connection help → Relay for mobile data*: paste free TURN details from metered.ca (Open Relay, 20 GB/month) | free |
| Viewer page | GitHub Pages (one-time: repo Settings → Pages → Source: GitHub Actions) | free |

On the PC this needs **Google Chrome, Microsoft Edge or Chromium**: a small
edgeflow window of that browser captures the screen (Windows always has
Edge). Keep it open; closing it turns internet access off, and the browser's
own "sharing your screen" bar shows it's on. The pairing code never travels:
both sides prove they know it (HMAC), so a wrong code or a fake PC is refused,
and five wrong codes lock the PC for a minute. *New ID* makes a fresh one.
On macOS allow Screen Recording for the browser the first time.

#### The other way: control the tablet or phone from the laptop

In the Android app open **Remote screen → Let others in** and turn on **Allow
remote access** (Accessibility for edgeflow must be on; Android asks each time
to allow screen sharing, tap **Start now**). It shows the device's ID and
code. On the laptop open edgeflow → *Remote screen* → **Control another
device** (or the GitHub Pages link in any browser) and type them. The laptop's mouse moves the device's
pointer, clicks tap, the wheel scrolls and typing goes into the focused
field. A notification on the device shows who is connected, with **Stop**.

Inside the app this runs the same `host.html` page as the PC, in a tiny
hidden WebView: Android's screen capture serves JPEG frames to it over
127.0.0.1 only (`LocalBridge`, token-protected), and it sends them on with
WebRTC. Android needs the screen-sharing permission again every time it's
turned on - that is Android's rule, not edgeflow's.

Discovery uses UDP port 47820, the link TCP 47821 (audio UDP 47822). The
Windows installer opens the firewall; on Ubuntu with ufw active:
`sudo ufw allow 47820:47822/udp && sudo ufw allow 47821/tcp`.

### Command line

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
| Speaker sync | tested (50/50 frames, 0 loss) | WASAPI-via-ffmpeg, not run | BlackHole-via-ffmpeg, not run | AudioTrack code written, not built |

"tested here" means executed on Ubuntu 24.04 with XWayland during this build:
pointer warping, edge detection, the cross-over, key forwarding, and the
clipboard were all exercised by `tests/`.

## Speaker sync (the PC's audio on a phone, tablet or second PC)

```bash
./bin/edgeflow host --audio                    # share this machine's audio
./bin/edgeflow join 192.168.1.20 --audio       # play it on this device
./bin/edgeflow audio-test 192.168.1.20         # 440 Hz tone, proves the path
```

How it works: the host captures its own output (PipeWire/PulseAudio monitor on
Linux, WASAPI loopback on Windows, BlackHole on macOS), cuts it into 20 ms PCM
frames and sends them over UDP (`port + 1`). The peer holds them in a jitter
buffer paced by a clock and plays them; a `ClockSync` (NTP-style `t1..t4` over
the control link) keeps the estimate honest as the two clocks drift.

Honest expectations:

| Situation | What you get |
|---|---|
| LAN, wired, 80 ms buffer | ~90-120 ms glass-to-glass, clean |
| Wi-Fi, 80 ms buffer | add 20-40 ms, occasional 1-frame concealment |
| Several peers at once | aligned to the same host clock, within a few ms of each other |
| Remote video lip-sync | **not** covered — the picture would need the same delay |

No codec on purpose: 48 kHz stereo s16 is 1.54 Mbit/s, which a LAN carries
easily. Opus would cut that ~10× and save ~10 ms, at the cost of a native
dependency. `--audio-buffer 40` halves the latency if your network is clean.

Measured on this machine: 50 frames sent, 50 played, 0 lost, pacing exact.

## Build the APK in CI (no Android SDK needed locally)

Two workflows ship in `.github/workflows/`:

| Workflow | What it does |
|---|---|---|
| `android-apk` | generates the Gradle wrapper, builds `debug` + `release` APKs, uploads both as artifacts; on a `v*` tag it also attaches them to a GitHub Release |
| `desktop-builds` | matrix over **ubuntu-latest / windows-latest / macos-latest**: runs the cross-platform tests, builds a PyInstaller one-file binary (`edgeflow-linux-x86_64`, `edgeflow-windows-x86_64.exe`, `edgeflow-macos-arm64`), smoke-tests it, zips and uploads it per OS |
| `python-tests` | core, transport, agent and audio tests, then the X11 backend under `xvfb-run`; on failure the log tail is posted as annotations |

Every artifact is also attached to the GitHub Release when you push a `v*` tag,
so one tag ships the APK plus all three desktop binaries.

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

58 tests: framing, HMAC pairing (including a known-answer vector shared with the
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
- **Internet access** relies on free public services (PeerJS, STUN, optional
  Open Relay TURN); if one changes its free plan, set `signal_url` / the relay
  in `~/.config/edgeflow/config.json` to your own.
- **Remote screen** streams JPEG frames (about 15 per second, fewer on a busy
  Wi-Fi), the main monitor only, and like the phone link it is not encrypted on
  the Wi-Fi (the internet route is always encrypted). Typing uses a US key layout; other characters are pasted.

## Security notes

- The pairing code is only ever used to derive an HMAC key; it is never sent.
- The TLS certificate is self-signed, and the client pins the fingerprint on
  first pairing (`known_hosts` in the config). A changed fingerprint aborts.
- The host accepts a peer only after a correct HMAC proof, and the code is
  rotatable with `edgeflow code --new`.

## Premium features and license keys

**Normal features** (mouse & keyboard sharing, remote screen) are **free for one year**
from the first time the app runs on a device (`TRIAL_DAYS = 365`; 0 turns it off); after
that they need a key for their plan (Remote screen \$6, Mouse & keyboard \$7, or All
premium \$9, one-time).

**Premium features** are a one-time purchase from day one, with no trial
(`PAID_FEATURES_LOCKED` in `edgeflow/pricing.py` and Android's `Pricing.kt`; set both to
false to make them free):

- **File transfer** both ways (drop zone, Send files, Android share menu)
- **Reply from PC** to phone notifications
- **QR pairing** (typing the address and code stays free)
- **Phone as webcam**: on the phone, Settings > Premium > Phone as webcam. On Linux
  the PC turns it into a camera named "edgeflow" (Settings > Premium > Virtual
  camera; one-time setup: `sudo apt install v4l2loopback-dkms ffmpeg && sudo modprobe
  v4l2loopback exclusive_caps=1 card_label=edgeflow`). On Windows and macOS open
  Camera window and capture it in OBS (Window Capture, then Start Virtual Camera).

Keys work offline, with no server and no login. The owner makes them:

```
python tools/license_tool.py genkey     # once: private key in ~/.edgeflow-license/, public key into the apps
python tools/license_tool.py issue      # one premium key per buyer, e.g. EF1-...
python tools/license_tool.py check EF1-...
```

Rebuild and release after `genkey`. Keep `~/.edgeflow-license/private.pem` backed up and
private: anyone holding it can make keys. A buyer pastes the key in Settings > Premium on
the PC or the phone; paired devices share it.

## Publishing an update (the "Update available" popup)

The PC and Android apps check `edgeflow/web/version.json` (published with the web viewer
at https://adhil-bit.github.io/one-tap/version.json) when they open, at most twice a day.
If its version is newer than theirs, they show **Update available** with the notes and
Download / Later / Skip this version. The check is a plain download with no ID or device
data.

To ship an update:

1. Bump the version in `pyproject.toml`, `edgeflow/__init__.py` and
   `android/app/build.gradle.kts` (`versionName`).
2. Merge and let the release builds finish.
3. Edit `edgeflow/web/version.json`: the new `version`, a short `title` and the `notes`
   (what's fixed and new), and the download links. Merging it publishes the file and
   every app shows the popup.

## License

Proprietary. Free to use: no login, no account, nothing to pay.
The source code is not licensed for redistribution.
