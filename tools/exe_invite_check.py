"""Проверка собранной onedir-сборки dist\\GarnyDS: отдаёт ли он кнопку приглашения.

Читает порт из %APPDATA%\\GarnyDS\\config.json, запрашивает главную страницу
и app.js по https (самоподписанный сертификат) и ищет маркеры приглашения.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "GarnyDS" / "GarnyDS.exe"
OUT = ROOT / "tools" / "exe_invite_report.txt"
lines: list[str] = []

MARKERS_HTML = [
    'id="invite-btn"',
    'id="browser-link-btn"',
    'id="browser-warn-modal"',
    'id="room-code-input"',
    'id="invite-modal"',
    'id="copy-link-btn"',
    'id="copy-link-v6-btn"',
    'id="ipv6-hint"',
    'id="invite-links"',
    'maxlength="31"',
]
MARKERS_JS = [
    "function inviteLink",
    "function inviteLinkV4",
    "function inviteLinks",
    "function ipv6Link",
    "function hostForUrl",
    "function applyInviteLink",
    "function showBrowserWarn",
    "open_external",
]


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def config_port() -> int:
    path = Path(os.environ.get("APPDATA", "")) / "GarnyDS" / "config.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return 8000
    try:
        return int(data.get("port") or 8000)
    except (TypeError, ValueError):
        return 8000


def fetch(port: int, path: str) -> str:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    url = "https://127.0.0.1:%s%s" % (port, path)
    with urllib.request.urlopen(url, timeout=10, context=context) as response:
        return response.read().decode("utf-8", "replace")


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    if not EXE.is_file():
        report("нет файла: %s" % EXE)
        return 1
    info = EXE.stat()
    report("exe: %s (%s МБ, %s)" % (EXE, round(info.st_size / 1048576, 1), info.st_mtime_ns))
    port = config_port()
    report("порт из конфигурации: %s" % port)
    ok = True
    try:
        health = fetch(port, "/api/health")
    except Exception as exc:  # noqa: BLE001
        report("сервер не отвечает на %s: %s" % (port, exc))
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    report("health: %s" % health.strip()[:120])

    html = fetch(port, "/")
    for marker in MARKERS_HTML:
        found = marker in html
        report("html: %s -> %s" % (marker, found))
        ok = ok and found

    js = fetch(port, "/static/app.js")
    for marker in MARKERS_JS:
        found = marker in js
        report("app.js: %s -> %s" % (marker, found))
        ok = ok and found

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
