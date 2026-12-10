#!/usr/bin/env python3
"""
keyhelper: local companion for the Click -> MyWhoosh web page.

A web page cannot press keys in another app, so the page (which talks to the
Zwift Click over Web Bluetooth) sends button events here over a WebSocket and
this helper presses the keys that MyWhoosh listens for.

    pip install aiohttp pynput
    python3 keyhelper.py
    -> open http://localhost:8765 in Chrome

It listens on 127.0.0.1 only and accepts WebSocket connections only from its
own page, so other websites cannot use it to type on your machine.

macOS: allow your terminal app under System Settings > Privacy & Security >
Accessibility, otherwise the keypresses are silently dropped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

try:
    from aiohttp import WSMsgType, web
    from pynput.keyboard import Controller, Key
except ImportError:
    sys.exit("Missing dependency: pip install aiohttp pynput")

WEB_DIR = Path(__file__).resolve().parent / "web"
keyboard = Controller()

config = {
    "keys": {"plus": "k", "minus": "i"},
    "repeatDelay": 0.5,     # seconds held before auto-repeat; 0 = off
    "repeatInterval": 0.25,
}
clients: set[web.WebSocketResponse] = set()
repeaters: dict[tuple, asyncio.Task] = {}


def resolve_key(name: str):
    """'k' -> 'k'; 'page_up' / 'up' / 'space' -> pynput Key."""
    name = (name or "").strip()
    if len(name) == 1:
        return name.lower()
    key = getattr(Key, name.lower(), None)
    if key is None:
        raise ValueError(f"unknown key {name!r}")
    return key


async def broadcast(msg: dict) -> None:
    data = json.dumps(msg)
    for ws in list(clients):
        try:
            await ws.send_str(data)
        except Exception:
            clients.discard(ws)


async def tap(button: str, reason: str) -> None:
    name = config["keys"].get(button)
    try:
        keyboard.tap(resolve_key(name))
    except Exception as exc:
        await broadcast({"type": "error", "message": f"could not press {name!r}: {exc}"})
        return
    print(f"{button:>5} -> {name!r} ({reason})", flush=True)
    await broadcast({"type": "tapped", "button": button, "key": name, "reason": reason})


async def repeat(button: str) -> None:
    await asyncio.sleep(config["repeatDelay"])
    while True:
        await tap(button, "repeat")
        await asyncio.sleep(max(0.05, config["repeatInterval"]))


def stop_repeat(key: tuple) -> None:
    task = repeaters.pop(key, None)
    if task:
        task.cancel()


async def handle_message(ws_id: int, msg: dict) -> None:
    kind = msg.get("type")
    button = msg.get("button")
    if kind == "config":
        for k in ("keys", "repeatDelay", "repeatInterval"):
            if k in msg:
                config[k] = msg[k]
        print(f"config: {config}", flush=True)
    elif kind == "press" and button in ("plus", "minus"):
        key = (ws_id, msg.get("source"), button)
        stop_repeat(key)
        await tap(button, "press")
        if config["repeatDelay"] > 0:
            repeaters[key] = asyncio.create_task(repeat(button))
    elif kind == "release" and button in ("plus", "minus"):
        stop_repeat((ws_id, msg.get("source"), button))
    elif kind == "release_all":
        for key in [k for k in repeaters if k[0] == ws_id]:
            stop_repeat(key)
    elif kind == "test" and button in ("plus", "minus"):
        await asyncio.sleep(float(msg.get("delay", 3)))
        await tap(button, "test")


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    origin = request.headers.get("Origin", "")
    allowed = {f"http://localhost:{request.app['port']}",
               f"http://127.0.0.1:{request.app['port']}"}
    if origin not in allowed:
        print(f"rejected WebSocket from origin {origin!r}", flush=True)
        raise web.HTTPForbidden(text="origin not allowed")

    ws = web.WebSocketResponse(heartbeat=10)
    await ws.prepare(request)
    clients.add(ws)
    ws_id = id(ws)
    await ws.send_str(json.dumps({"type": "hello", "config": config}))
    print("page connected", flush=True)
    try:
        async for raw in ws:
            if raw.type != WSMsgType.TEXT:
                continue
            try:
                msg = json.loads(raw.data)
            except json.JSONDecodeError:
                continue
            # 'test' sleeps, so run it without blocking further messages
            asyncio.create_task(handle_message(ws_id, msg))
    finally:
        clients.discard(ws)
        for key in [k for k in repeaters if k[0] == ws_id]:
            stop_repeat(key)
        print("page disconnected", flush=True)
    return ws


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "index.html")


def main() -> None:
    p = argparse.ArgumentParser(description="Key helper for the Click -> MyWhoosh page")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args()

    app = web.Application()
    app["port"] = args.port
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    print(f"Open http://localhost:{args.port} in Chrome  (Ctrl+C to quit)")
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
