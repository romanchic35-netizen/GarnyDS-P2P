"""Проверка автопроброса UPnP в собранной onedir-сборке dist\\GarnyDS.

Запускает exe в режиме --server-only на свободном порту, проверяет
статические маркеры UPnP, состояние модуля (GET /api/upnp/status),
проброс (POST /api/upnp/open) и удаление правил (POST /api/upnp/close).

Запуск: python tools/exe_upnp_check.py
Отчёт:  tools/exe_upnp_report.txt
"""

from __future__ import annotations

import json
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "GarnyDS" / "GarnyDS.exe"
OUT = ROOT / "tools" / "exe_upnp_report.txt"
CREATE_NO_WINDOW = 0x08000000
SSL_CTX = ssl._create_unverified_context()

MARKERS_HTML = [
    'id="upnp-panel"',
    'id="upnp-pill"',
    'id="browser-warn-modal"',
    'id="net-memo"',
    'id="stage-fullscreen"',
    'id="games-rules"',
    'id="fx-canvas"',
]
MARKERS_JS = [
    "stun:stun.sipnet.ru:3478",
    "stun:stun.yandex.ru:3478",
    'fetch("/api/upnp/open"',
    "function openUpnp",
    "function closeUpnp",
    "function renderAddressOptions",
    "Интернет (внешний IP через UPnP)",
    "openUpnp(true)",
    "systemAudio: \"include\"",
    "SCREEN_MAX_BITRATE = 2500000",
    "toggleAppFullscreen",
    "toggle_fullscreen",
    "GAME_RULES = {",
    "function celebrate()",
]

lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_port(port: int, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def request(url: str, method: str = "GET", payload=None, timeout: float = 90.0):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", errors="ignore")


def detect_scheme(port: int) -> str:
    for scheme in ("https", "http"):
        try:
            request(f"{scheme}://127.0.0.1:{port}/api/health", timeout=10)
            return scheme
        except Exception:  # noqa: BLE001
            continue
    return "http"


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    if not EXE.is_file():
        report("нет файла: %s" % EXE)
        return 1
    info = EXE.stat()
    report("exe: %s (%s МБ)" % (EXE, round(info.st_size / 1048576, 1)))

    port = free_port()
    report("порт: %s" % port)
    process = subprocess.Popen(
        [str(EXE), "--server-only", "--port", str(port)],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    ok = True
    try:
        if not wait_port(port, 45):
            report("сервер exe не поднялся на порту %s" % port)
            return 1
        scheme = detect_scheme(port)
        base = f"{scheme}://127.0.0.1:{port}"
        report("сервер: %s" % base)

        status, health = request(base + "/api/health", timeout=15)
        ok &= check(status == 200 and '"ok"' in health, "GET /api/health", health.strip()[:120])

        status, html = request(base + "/", timeout=20)
        for marker in MARKERS_HTML:
            ok &= check(marker in html, "html: %s" % marker)

        status, js = request(base + "/static/app.js", timeout=20)
        for marker in MARKERS_JS:
            ok &= check(marker in js, "app.js: %s" % marker)

        status, body = request(base + "/api/upnp/status", timeout=20)
        data = json.loads(body)
        message = str(data.get("message") or "")
        ok &= check(
            status == 200 and data.get("tried") is False and "не загружен" not in message,
            "модуль UPnP загружен в exe",
            f"tried={data.get('tried')}, message={message or 'нет'}",
        )

        started = time.time()
        status, body = request(base + "/api/upnp/open", method="POST", payload={}, timeout=90)
        elapsed = time.time() - started
        opened = json.loads(body)
        open_message = str(opened.get("message") or "")
        ok &= check(
            status == 200 and bool(open_message),
            "POST /api/upnp/open в exe",
            f"{elapsed:.1f} c, ok={opened.get('ok')}, message={open_message}",
        )

        status, body = request(base + "/api/upnp/close", method="POST", payload={}, timeout=60)
        closed = json.loads(body)
        ok &= check(
            status == 200 and int(closed.get("failed") or 0) == 0,
            "POST /api/upnp/close в exe",
            body[:160],
        )
    except Exception as exc:  # noqa: BLE001
        ok &= check(False, "проверка exe", f"{type(exc).__name__}: {exc}")
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except Exception:  # noqa: BLE001
            process.kill()
        time.sleep(0.5)

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
