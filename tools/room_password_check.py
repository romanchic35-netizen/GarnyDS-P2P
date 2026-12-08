"""Проверка пароля комнаты GarnyDS: статические маркеры + живой сервер.

Запуск: python tools/room_password_check.py
Отчёт:  tools/room_password_report.txt
"""

from __future__ import annotations

import asyncio
import json
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "room_password_report.txt"
SSL_CTX = ssl._create_unverified_context()

STATIC_CHECKS = [
    ("app/static/index.html", 'id="room-password-input"'),
    ("app/static/index.html", 'id="join-password-input"'),
    ("app/static/index.html", 'type="password"'),
    ("app/static/app.js", 'joinPasswordInput: $("join-password-input")'),
    ("app/static/app.js", 'hostPasswordInput: $("room-password-input")'),
    ("app/static/app.js", "function applyRoomPassword"),
    ("app/static/app.js", 'fetch("/api/room/password"'),
    ("app/static/app.js", '&pw='),
    ("app/static/app.js", 'message.type === "bad-password"'),
    ("app/static/app.js", "room_password:"),
    ("app/main.py", "def clean_password"),
    ("app/main.py", "def set_password"),
    ("app/main.py", "def check_password"),
    ("app/main.py", '"/api/room/password"'),
    ("app/main.py", '{"type": "bad-password", "message": "Неверный пароль комнаты"}'),
    ("app/main.py", 'websocket.query_params.get("pw")'),
]

lines: list[str] = []


def report(text: str) -> None:
    lines.append(text)
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"), flush=True)


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def http_get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=10, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", errors="ignore")


def http_post(url: str, payload: dict) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=10, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", errors="ignore")


def detect_scheme(port: int) -> str:
    for scheme in ("https", "http"):
        try:
            http_get(f"{scheme}://127.0.0.1:{port}/api/health")
            return scheme
        except Exception:  # noqa: BLE001
            continue
    return "http"


def close_code(exc: BaseException) -> object:
    code = getattr(exc, "code", None)
    if code is None:
        rcvd = getattr(exc, "rcvd", None)
        code = getattr(rcvd, "code", None)
    return code


async def ws_probe(port: int, scheme: str, password: object) -> tuple[list[dict], object]:
    """Подключается к /ws и возвращает (сообщения до закрытия, код закрытия)."""
    import websockets

    secure = scheme == "https"
    base = f"{'wss' if secure else 'ws'}://127.0.0.1:{port}/ws"
    url = base + "?name=" + urllib.parse.quote("Проверка")
    if password is not None:
        url += "&pw=" + urllib.parse.quote(str(password))
    options = {"ssl": SSL_CTX} if secure else {}

    messages: list[dict] = []
    code: object = None
    socket = await websockets.connect(url, **options)
    try:
        while True:
            try:
                raw = await asyncio.wait_for(socket.recv(), 10)
            except asyncio.TimeoutError:
                break
            except Exception as exc:  # noqa: BLE001
                code = close_code(exc)
                break
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            messages.append(message)
            if message.get("type") == "welcome":
                break
            if message.get("type") == "bad-password":
                continue  # сервер присылает отказ и сразу закрывает сокет
    finally:
        try:
            await socket.close()
        except Exception:  # noqa: BLE001
            pass
    return messages, code


async def live_checks(port: int, scheme: str) -> bool:
    base = f"{scheme}://127.0.0.1:{port}"
    ok = True

    status, body = http_post(base + "/api/room/password", {"password": "sekre t1"})
    payload = json.loads(body)
    ok = check(
        status == 200 and payload.get("password") is True,
        "POST /api/room/password (пароль задан)",
        f"status={status}, password={payload.get('password')}",
    )

    status, body = http_get(base + "/api/network")
    network = json.loads(body)
    ok = check(
        network.get("roomPassword") is True,
        "GET /api/network: roomPassword",
        f"roomPassword={network.get('roomPassword')}, version={network.get('version')}",
    ) and ok

    messages, code = await ws_probe(port, scheme, None)
    types = [item.get("type") for item in messages]
    text = messages[-1].get("message") if messages else ""
    ok = check(
        "bad-password" in types and text == "Неверный пароль комнаты" and code == 4003,
        "WS без пароля отклонён",
        f"types={types}, message={text!r}, close={code}",
    ) and ok

    messages, code = await ws_probe(port, scheme, "неверный")
    types = [item.get("type") for item in messages]
    ok = check(
        "bad-password" in types and code == 4003,
        "WS с неверным паролем отклонён",
        f"types={types}, close={code}",
    ) and ok

    messages, code = await ws_probe(port, scheme, "sekre t1")
    types = [item.get("type") for item in messages]
    ok = check(
        types[:1] == ["welcome"],
        "WS с верным паролем пущен в комнату",
        f"types={types}, close={code}",
    ) and ok

    status, body = http_post(base + "/api/room/password", {"password": ""})
    payload = json.loads(body)
    ok = check(
        status == 200 and payload.get("password") is False,
        "POST /api/room/password (пароль снят)",
        f"status={status}, password={payload.get('password')}",
    ) and ok

    messages, code = await ws_probe(port, scheme, None)
    types = [item.get("type") for item in messages]
    ok = check(
        types[:1] == ["welcome"],
        "WS без пароля после снятия защиты",
        f"types={types}, close={code}",
    ) and ok

    return ok


def served_checks(port: int, scheme: str) -> bool:
    """Маркеры новой версии в статике, которую раздаёт сам exe."""
    base = f"{scheme}://127.0.0.1:{port}"
    ok = True
    status, html = http_get(base + "/")
    ok = check(
        status == 200 and 'id="room-password-input"' in html and 'id="join-password-input"' in html,
        "exe: поля пароля в index.html",
        f"status={status}, {len(html)} байт",
    )
    status, js = http_get(base + "/static/app.js")
    markers = ['fetch("/api/room/password"', '"bad-password"', "applyRoomPassword"]
    ok = check(
        status == 200 and all(item in js for item in markers),
        "exe: клиент передаёт пароль",
        f"status={status}, {len(js)} байт",
    ) and ok
    return ok


def exe_checks(exe: Path) -> bool:
    """Запускает сборку dist\\GarnyDS в режиме --server-only и проверяет защиту."""
    import subprocess

    if not exe.is_file():
        return check(False, "exe", f"нет файла {exe}")

    port = app_main.find_free_port(8170, 10)
    report(f"exe: {exe} ({round(exe.stat().st_size / 1048576, 1)} МБ), порт {port}")
    process = subprocess.Popen(
        [str(exe), "--server-only", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=app_main.CREATE_NO_WINDOW,
    )
    try:
        if not app_main.wait_for_server(port, 40):
            return check(False, "exe: сервер", "не поднялся")
        scheme = detect_scheme(port)
        report(f"exe: схема {scheme}")
        ok = asyncio.run(live_checks(port, scheme))
        ok = served_checks(port, scheme) and ok
        return ok
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    ok = True

    for rel, needle in STATIC_CHECKS:
        target = ROOT / rel
        if not target.exists():
            ok = check(False, f"файл {rel}", "не найден") and ok
            continue
        body = target.read_text(encoding="utf-8")
        ok = check(needle in body, f"{rel}: {needle}") and ok

    ok = check(
        app_main.MAX_ROOM_PASSWORD >= 32,
        "main.MAX_ROOM_PASSWORD",
        str(app_main.MAX_ROOM_PASSWORD),
    ) and ok
    ok = check(
        "room_password" in app_main._DEFAULT_CONFIG,
        "конфиг хранит room_password",
        repr(app_main._DEFAULT_CONFIG.get("room_password")),
    ) and ok

    port = app_main.find_free_port(8150, 10)
    report(f"порт: {port}")
    if "--exe" in sys.argv:
        ok = exe_checks(ROOT / "dist" / "GarnyDS" / "GarnyDS.exe") and ok
        report("ИТОГ: " + ("ок" if ok else "ошибка"))
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 0 if ok else 1

    server = app_main.start_server(port)
    if not app_main.wait_for_server(port, 20):
        ok = check(False, "сервер", "не поднялся") and ok
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    scheme = detect_scheme(port)
    report(f"схема: {scheme}")
    try:
        ok = asyncio.run(live_checks(port, scheme)) and ok
    finally:
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
