# edgeflow for Android

The phone/tablet half of edgeflow: it pairs with `edgeflow host` on a PC and
turns the PC's pointer into a virtual cursor on the phone.

## Build

```bash
cd android
# needs Android SDK 34 + JDK 17
gradle wrapper --gradle-version 8.7   # once, if you have no wrapper
./gradlew :app:assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Supports Android 7.0 (API 24) and newer. The APK has no native libraries, so
it installs on any CPU.

## Run

1. On the PC: `./bin/edgeflow host` — it prints a pairing code.
2. On the phone: open edgeflow, type the PC's LAN address and the code, Connect.
3. First time only: Settings → Accessibility → edgeflow → On.

## How it works

| PC message | What the phone does |
|---|---|
| `in` with `e:"m"` | moves the accessibility overlay cursor to `(x,y)` (normalised) |
| `in` with `e:"b"` | `dispatchGesture` tap at the cursor (press/release) |
| `in` with `e:"s"` | vertical swipe from the cursor, then repositions it |
| `clip` | writes the PC clipboard into the Android clipboard |
| `ctl enter/leave` | the PC pointer arrived at / left this screen |

The service uses `dispatchGesture` through the Accessibility API, so no root
and no ADB is required. `Wire.kt` implements the exact same frame format and
HMAC pairing as `edgeflow/protocol.py`; there is a Python test that checks both
sides produce identical proofs.

## Limits on Android

- Typing: `dispatchGesture` cannot type into most apps. Characters are delivered
  by the clipboard channel; a full IME bridge (`InputConnection`) is the next
  step.
- Drag needs a continuous gesture; the current build sends repeated strokes.
- Android only receives input here. Phone → PC input works (the PC injects
  `ctl input` frames) but the phone UI for it is not wired yet.
