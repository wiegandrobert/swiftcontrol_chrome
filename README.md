# swiftcontrol_chrome

Use a **Zwift Click** (Cog & Click) controller for virtual shifting in **MyWhoosh**,
with a Chrome user interface.

```
Zwift Click ──BLE──▶ Chrome page (Web Bluetooth) ──WebSocket──▶ keyhelper.py ──keypress──▶ MyWhoosh
```

A web page can't send keypresses to another app, so a small local helper
(`keyhelper.py`) presses the keys. It also serves the page.

| Click button | Key | MyWhoosh action |
|---|---|---|
| `+` | `K` | shift up (harder) |
| `−` | `I` | shift down (easier) |

## Quick start

```bash
pip install -r requirements.txt
python3 keyhelper.py
# open http://localhost:8765 in Chrome
```

1. Click **Connect controller**, press a button on the Click to wake it, and pick it
   in Chrome's list. A Click v2 has two halves: connect each one.
2. Click into the MyWhoosh window. Keys go to the frontmost app; the Chrome tab
   can stay in the background.

Close Zwift and Zwift Companion first: the Click accepts only one connection.

### macOS permissions

- **Chrome**: Bluetooth (System Settings → Privacy & Security → Bluetooth).
- **Your terminal app**: Accessibility. Without it, macOS silently drops the keypresses.
  Restart `keyhelper.py` after granting it.

## Features

- Live `−` / `+` indicators, shift counter, battery level, auto-reconnect
- Configurable keys (single characters or names like `page_up`, `space`), swap `+`/`−`
- Hold to repeat shifting (timed in the helper, so background-tab throttling doesn't matter)
- "Test in 3 s" buttons and a raw BLE message log for debugging
- The helper listens on `127.0.0.1` only and accepts WebSocket connections only from its own page

## Without Chrome

`click2whoosh.py` does the same from the terminal, using `bleak` for Bluetooth:

```bash
python3 click2whoosh.py          # --debug, --dry-run, --swap, --up-key, --down-key
```

## Protocol notes

- Click v1 service `00000001-19CA-4651-86E5-FA29DCDD09D1`; Click v2 / Ride service `0xFC82`.
  Characteristics: `…0002` async (notify), `…0003` sync RX (write), `…0004` sync TX (indicate).
- Writing `RideOn` to sync RX starts the controller without encryption.
- Click v1 sends `0x37` messages: protobuf field 1 = plus, field 2 = minus, `0` = pressed.
- Click v2 sends `0x23` messages: field 1 = button bitmap, a cleared bit = pressed
  (plus `0x1000`, minus `0x0100`).
- The Click v2 may only send button data after being unlocked by the Zwift app recently.

Protocol details are based on the open-source
[BikeControl (formerly SwiftControl)](https://github.com/OpenBikeControl/bikecontrol) project and
[ajchellew/zwiftplay](https://github.com/ajchellew/zwiftplay).
This project is not affiliated with Zwift or MyWhoosh.
