"""Быстрая проверка CDP: один headless Edge, оценка выражения на странице."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import Page, debugger_url, find_edge, free_port, launch_edge, start_server, wait_port  # noqa: E402


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    url = debugger_url(debug_port)
    print(f"devtools: {url}", flush=True)
    ws = await connect(url, max_size=None, open_timeout=15)
    page = Page(ws)
    await page.send("Runtime.enable")
    print("CDP подключён", flush=True)
    ready = await page.wait_ready(timeout=20)
    print(f"ready: {ready}", flush=True)
    title = await page.eval("document.title")
    print(f"title: {title!r}", flush=True)
    hook = await page.eval("typeof window.GarnyDS")
    print(f"hook: {hook}", flush=True)
    local = await page.eval("(window.GarnyDS.state.localIps || []).join(',')")
    print(f"localIps: {local}", flush=True)
    media = await page.eval(
        "navigator.mediaDevices.getUserMedia({audio:true, video:true})"
        ".then((s) => s.getTracks().map((t) => t.kind + ':' + t.readyState).join(','))"
        ".catch((e) => 'err: ' + e.name + ' ' + e.message)"
    )
    print(f"getUserMedia: {media}", flush=True)
    await page.close()
    return ready and media is not None and not str(media).startswith("err")


def main() -> int:
    edge = find_edge()
    if edge is None:
        print("Edge не найден")
        return 1
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        print("сервер не поднялся")
        return 1
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cdp_"))
    proc = launch_edge(edge, profile, debug_port, f"http://127.0.0.1:{port}/")
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        print(f"ошибка: {type(exc).__name__}: {exc}", flush=True)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
    print("ИТОГ: " + ("ок" if ok else "ошибка"), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
