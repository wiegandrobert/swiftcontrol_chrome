#!/usr/bin/env python3
"""
click2whoosh: Bridge a Zwift Click (Cog & Click) BLE controller to MyWhoosh.

Connects to the Zwift Click over Bluetooth LE, decodes its + / - buttons and
simulates the MyWhoosh virtual-shifting keys:

    Click "+"  ->  K   (MyWhoosh: shift up / harder)
    Click "-"  ->  I   (MyWhoosh: shift down / easier)

MyWhoosh must be the focused (frontmost) window, because the keypresses go to
whichever app has focus.

Setup:
    pip install bleak pynput
    python3 click2whoosh.py            # normal use
    python3 click2whoosh.py --debug    # print raw BLE messages

macOS: allow your terminal app under System Settings > Privacy & Security for
both "Bluetooth" and "Accessibility" (the second one is needed to send keys).
Close the Zwift Companion app and Zwift itself: the Click accepts only one
connection at a time.

Protocol notes (as used by the open-source BikeControl/SwiftControl project and
ajchellew/zwiftplay):
  * Click v1 service 00000001-19CA-4651-86E5-FA29DCDD09D1,
    Click v2 / Ride service 0xFC82, both with the same three characteristics.
  * Writing "RideOn" to SyncRx starts the controller without encryption.
  * Click v1 sends 0x37 messages: protobuf field 1 = plus, field 2 = minus,
    value 0 = pressed (and proto3 omits 0, so a missing field means pressed).
  * Click v2 sends 0x23 messages: protobuf field 1 = button bitmap,
    a CLEARED bit means pressed. Plus = 0x1000, minus = 0x0100.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys

try:
    from bleak import BleakClient, BleakScanner
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData
except ImportError:
    sys.exit("Missing dependency: pip install bleak pynput")

try:
    from pynput.keyboard import Controller as KeyboardController
except ImportError:
    sys.exit("Missing dependency: pip install bleak pynput")


# --------------------------------------------------------------------------- #
# Zwift BLE constants
# --------------------------------------------------------------------------- #

ZWIFT_MANUFACTURER_ID = 2378  # 0x094A

DEVICE_TYPES = {
    0x09: "Zwift Click",
    0x0A: "Zwift Click v2 (right)",
    0x0B: "Zwift Click v2 (left)",
}

SERVICE_V1 = "00000001-19ca-4651-86e5-fa29dcdd09d1"
SERVICE_V2 = "0000fc82-0000-1000-8000-00805f9b34fb"
CHAR_ASYNC = "00000002-19ca-4651-86e5-fa29dcdd09d1"    # notify: button data
CHAR_SYNC_RX = "00000003-19ca-4651-86e5-fa29dcdd09d1"  # write: commands
CHAR_SYNC_TX = "00000004-19ca-4651-86e5-fa29dcdd09d1"  # indicate: replies

RIDE_ON = b"RideOn"
CLICK_V2_START = bytes([0xFF, 0x04, 0x00])

MSG_PLAY = 0x07
MSG_EMPTY = 0x15
MSG_BATTERY = 0x19
MSG_RIDE = 0x23
MSG_CLICK = 0x37

# Click v2 / Ride button bitmap (bit CLEARED = pressed)
V2_PLUS_MASK = 0x01000   # SHFT_UP_R
V2_MINUS_MASK = 0x00100  # SHFT_UP_L

PLUS, MINUS = "plus", "minus"


# --------------------------------------------------------------------------- #
# Minimal protobuf decoder (no .proto files needed)
# --------------------------------------------------------------------------- #

def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def parse_protobuf(buf: bytes) -> dict[int, int | bytes]:
    """Return {field_number: value} for the top-level fields of a message."""
    fields: dict[int, int | bytes] = {}
    i = 0
    try:
        while i < len(buf):
            key, i = _read_varint(buf, i)
            field, wire = key >> 3, key & 0x07
            if wire == 0:           # varint
                fields[field], i = _read_varint(buf, i)
            elif wire == 2:         # length-delimited
                length, i = _read_varint(buf, i)
                fields[field] = bytes(buf[i:i + length])
                i += length
            elif wire == 1:         # 64-bit
                i += 8
            elif wire == 5:         # 32-bit
                i += 4
            else:
                break
    except IndexError:
        pass
    return fields


def decode_buttons(data: bytes) -> dict[str, bool] | None:
    """Decode a notification into {"plus": pressed, "minus": pressed}."""
    if not data:
        return None
    msg_type, body = data[0], data[1:]

    if msg_type == MSG_CLICK:  # Click v1
        f = parse_protobuf(body)
        return {PLUS: f.get(1, 0) == 0, MINUS: f.get(2, 0) == 0}

    if msg_type == MSG_RIDE:  # Click v2 / Ride
        bitmap = parse_protobuf(body).get(1)
        if not isinstance(bitmap, int):
            return None
        return {
            PLUS: not (bitmap & V2_PLUS_MASK),
            MINUS: not (bitmap & V2_MINUS_MASK),
        }

    return None


# --------------------------------------------------------------------------- #
# Key output
# --------------------------------------------------------------------------- #

class Shifter:
    """Turns button press/release edges into MyWhoosh keypresses."""

    def __init__(self, key_map: dict[str, str], repeat_delay: float,
                 repeat_interval: float, dry_run: bool):
        self.key_map = key_map
        self.repeat_delay = repeat_delay
        self.repeat_interval = repeat_interval
        self.dry_run = dry_run
        self.keyboard = KeyboardController()
        self.state: dict[tuple[str, str], bool] = {}
        self.repeaters: dict[tuple[str, str], asyncio.Task] = {}

    def _tap(self, button: str) -> None:
        key = self.key_map[button]
        action = "shift up  " if button == PLUS else "shift down"
        print(f"  [{button:>5}] {action} -> '{key}'", flush=True)
        if not self.dry_run:
            self.keyboard.tap(key)

    async def _repeat(self, button: str) -> None:
        await asyncio.sleep(self.repeat_delay)
        while True:
            self._tap(button)
            await asyncio.sleep(self.repeat_interval)

    def update(self, device_id: str, buttons: dict[str, bool]) -> None:
        for button, pressed in buttons.items():
            k = (device_id, button)
            was_pressed = self.state.get(k, False)
            self.state[k] = pressed
            if pressed and not was_pressed:
                self._tap(button)
                if self.repeat_delay > 0:
                    self.repeaters[k] = asyncio.create_task(self._repeat(button))
            elif was_pressed and not pressed:
                task = self.repeaters.pop(k, None)
                if task:
                    task.cancel()

    def release_all(self, device_id: str) -> None:
        for k in [k for k in self.repeaters if k[0] == device_id]:
            self.repeaters.pop(k).cancel()
        for k in list(self.state):
            if k[0] == device_id:
                self.state[k] = False


# --------------------------------------------------------------------------- #
# BLE handling
# --------------------------------------------------------------------------- #

def zwift_device_type(adv: AdvertisementData) -> int | None:
    data = adv.manufacturer_data.get(ZWIFT_MANUFACTURER_ID)
    if data and data[0] in DEVICE_TYPES:
        return data[0]
    return None


async def find_clicks(timeout: float, name_filter: str | None) -> list[tuple[BLEDevice, int]]:
    print(f"Scanning {timeout:.0f}s for Zwift Click... (press a button to wake it)")
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    clicks = []
    for device, adv in found.values():
        dtype = zwift_device_type(adv)
        if dtype is None:
            continue
        if name_filter and name_filter.lower() not in (device.name or "").lower() \
                and name_filter.lower() != device.address.lower():
            continue
        clicks.append((device, dtype))
        print(f"  found {DEVICE_TYPES[dtype]}: {device.name} [{device.address}] "
              f"RSSI {adv.rssi}")
    return clicks


async def write_rx(client: BleakClient, data: bytes) -> None:
    try:
        await client.write_gatt_char(CHAR_SYNC_RX, data, response=False)
    except Exception:
        await client.write_gatt_char(CHAR_SYNC_RX, data, response=True)


async def run_device(device: BLEDevice, dtype: int, shifter: Shifter,
                     debug: bool, stop: asyncio.Event) -> None:
    """Connect to one controller and keep reconnecting until stopped."""
    label = f"{DEVICE_TYPES[dtype]} {device.address[-8:]}"
    while not stop.is_set():
        disconnected = asyncio.Event()

        def on_disconnect(_client: BleakClient) -> None:
            disconnected.set()

        def on_async(_char, data: bytearray) -> None:
            data = bytes(data)
            if debug and (not data or data[0] != MSG_EMPTY):
                print(f"  [{label}] async {data.hex(' ')}  "
                      f"fields={parse_protobuf(data[1:])}")
            if data and data[0] == MSG_BATTERY and len(data) > 1:
                print(f"  [{label}] battery {data[1]}%")
                return
            buttons = decode_buttons(data)
            if buttons is not None:
                shifter.update(label, buttons)

        def on_sync_tx(_char, data: bytearray) -> None:
            data = bytes(data)
            if data.startswith(RIDE_ON):
                print(f"  [{label}] handshake OK ({data.hex(' ')})")
            elif debug:
                print(f"  [{label}] sync  {data.hex(' ')}")

        try:
            print(f"Connecting to {label}...")
            async with BleakClient(device, disconnected_callback=on_disconnect,
                                   timeout=20) as client:
                uuids = {s.uuid.lower() for s in client.services}
                if SERVICE_V2 not in uuids and SERVICE_V1 not in uuids:
                    print(f"  [{label}] no Zwift service found; services: {sorted(uuids)}")
                    return
                await client.start_notify(CHAR_ASYNC, on_async)
                await client.start_notify(CHAR_SYNC_TX, on_sync_tx)
                await write_rx(client, RIDE_ON)
                if dtype in (0x0A, 0x0B):
                    await write_rx(client, CLICK_V2_START)
                print(f"Connected to {label}. Focus the MyWhoosh window and ride!")

                stop_wait = asyncio.create_task(stop.wait())
                disc_wait = asyncio.create_task(disconnected.wait())
                await asyncio.wait({stop_wait, disc_wait},
                                   return_when=asyncio.FIRST_COMPLETED)
                stop_wait.cancel()
                disc_wait.cancel()
        except Exception as exc:  # noqa: BLE001 - keep the bridge alive
            print(f"  [{label}] connection error: {exc}")

        shifter.release_all(label)
        if not stop.is_set():
            print(f"  [{label}] disconnected, retrying in 3s...")
            try:
                await asyncio.wait_for(stop.wait(), timeout=3)
            except asyncio.TimeoutError:
                pass


async def main() -> None:
    p = argparse.ArgumentParser(description="Zwift Click -> MyWhoosh shifting bridge")
    p.add_argument("--up-key", default="k", help="key for shift up / Click + (default: k)")
    p.add_argument("--down-key", default="i", help="key for shift down / Click - (default: i)")
    p.add_argument("--swap", action="store_true", help="swap the + and - buttons")
    p.add_argument("--repeat-delay", type=float, default=0.5,
                   help="seconds held before auto-repeat starts; 0 disables (default 0.5)")
    p.add_argument("--repeat-interval", type=float, default=0.25,
                   help="seconds between repeated shifts while held (default 0.25)")
    p.add_argument("--scan-time", type=float, default=8.0, help="BLE scan time in seconds")
    p.add_argument("--device", help="only use a device whose name or address matches")
    p.add_argument("--debug", action="store_true", help="print raw BLE messages")
    p.add_argument("--dry-run", action="store_true", help="print shifts but send no keys")
    args = p.parse_args()

    key_map = {PLUS: args.up_key, MINUS: args.down_key}
    if args.swap:
        key_map = {PLUS: args.down_key, MINUS: args.up_key}
    shifter = Shifter(key_map, args.repeat_delay, args.repeat_interval, args.dry_run)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    clicks: list[tuple[BLEDevice, int]] = []
    while not clicks and not stop.is_set():
        clicks = await find_clicks(args.scan_time, args.device)
        if not clicks:
            print("No Zwift Click found. Is Zwift / Companion still connected to it? Retrying...")

    if stop.is_set():
        return
    await asyncio.gather(*(run_device(d, t, shifter, args.debug, stop) for d, t in clicks))
    print("Bye.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
