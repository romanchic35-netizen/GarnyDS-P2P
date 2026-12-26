"""Дымовой тест GarnyDS: HTTP-эндпоинты и WebSocket-сигналинг."""

from __future__ import annotations

import asyncio
import json
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "smoke.txt"
lines: list[str] = []
# Сервер GarnyDS работает по самоподписанному HTTPS-сертификату.
SSL_CTX = ssl._create_unverified_context()


def report(text: str) -> None:
    lines.append(text)
    try:
        print(text)
    except UnicodeEncodeError:
        # Консоль Windows может не поддерживать отдельные символы (×, ·).
        print(text.encode("ascii", "replace").decode("ascii"))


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


async def ws_checks(port: int, scheme: str = "http") -> None:
    import urllib.parse

    import websockets

    secure = scheme == "https"
    base = f"{'wss' if secure else 'ws'}://127.0.0.1:{port}/ws"
    ws_options = {"ssl": SSL_CTX} if secure else {}

    def ws_url(name: str) -> str:
        return base + "?name=" + urllib.parse.quote(name)

    async def connect(name: str):
        return await websockets.connect(ws_url(name), **ws_options)

    async def recv_type(socket, expected: str, timeout: float = 10.0) -> dict:
        """Ждёт сообщение нужного типа, пропуская служебные (games-tables и т. п.)."""
        deadline = time.time() + timeout
        while True:
            remaining = max(0.05, deadline - time.time())
            message = json.loads(await asyncio.wait_for(socket.recv(), remaining))
            if message.get("type") == expected:
                return message
            if time.time() >= deadline:
                raise TimeoutError(
                    "не пришло сообщение %s, последнее: %s" % (expected, message.get("type"))
                )

    async with await connect("Хост") as first:
        welcome_first = json.loads(await asyncio.wait_for(first.recv(), 10))
        report(
            "ws welcome#1: "
            f"name={welcome_first.get('name')}, maxPeers={welcome_first.get('maxPeers')}, "
            f"peers={welcome_first.get('peers')}"
        )

        async with await connect("Гость 1") as second:
            welcome_second = json.loads(await asyncio.wait_for(second.recv(), 10))
            joined = await recv_type(first, "peer-joined")
            report(
                "ws welcome#2: "
                f"name={welcome_second.get('name')}, peers={welcome_second.get('peers')}"
            )
            report(f"ws peer-joined: {joined}")

            await second.send(json.dumps({"type": "media-state", "mic": True, "cam": False}))
            relayed_media = await recv_type(first, "media-state")
            report(f"ws relay media-state: {relayed_media}")

            await second.send(
                json.dumps(
                    {
                        "type": "description",
                        "to": welcome_first["peerId"],
                        "description": {"type": "offer", "sdp": "v=0 test"},
                    }
                )
            )
            relayed_sdp = await recv_type(first, "description")
            report(
                "ws relay description (адресно): "
                f"type={relayed_sdp['description']['type']}, "
                f"from={relayed_sdp.get('from')}, fromName={relayed_sdp.get('fromName')}"
            )

            await first.send(
                json.dumps(
                    {
                        "type": "ice",
                        "to": welcome_second["peerId"],
                        "candidate": {"candidate": "candidate:1 1 udp"},
                    }
                )
            )
            relayed_ice = await recv_type(second, "ice")
            report(f"ws relay ice (адресно): {bool(relayed_ice.get('candidate'))}")

            await second.send(json.dumps({"type": "rename", "name": "Гость 1 (новый)"}))
            renamed = await recv_type(first, "peer-renamed")
            report(f"ws peer-renamed: {renamed}")

            await second.send(json.dumps({"type": "chat", "text": "привет из теста"}))
            relayed_chat = await recv_type(first, "chat")
            report(
                "ws relay chat: "
                f"text={relayed_chat.get('text')!r}, name={relayed_chat.get('name')!r}, "
                f"from={relayed_chat.get('from')}, fromName={relayed_chat.get('fromName')!r}"
            )

            await second.send(
                json.dumps(
                    {
                        "type": "file",
                        "fileId": "abc123def456ghi789jkl",
                        "name": "документ.txt",
                        "size": 42,
                        "kind": "chat",
                        "port": 9100,
                        "url": "http://127.0.0.1:9100/download/abc123def456ghi789jkl",
                    }
                )
            )
            relayed_file = await recv_type(first, "file")
            report(
                "ws relay file: "
                f"fileId={relayed_file.get('fileId')}, name={relayed_file.get('name')!r}, "
                f"size={relayed_file.get('size')}, kind={relayed_file.get('kind')}, "
                f"чужой url удалён={relayed_file.get('url') is None}, "
                f"fromName={relayed_file.get('fromName')!r}"
            )

            await second.close()
            left = await recv_type(first, "peer-left")
            report(f"ws peer-left: {left}")

    limit = app_main.MAX_PEERS
    sockets = []
    try:
        for index in range(1, limit + 1):
            socket = await connect(f"Участник {index}")
            welcome = json.loads(await asyncio.wait_for(socket.recv(), 10))
            sockets.append(socket)
            report(
                f"ws комната {index}/{limit}: "
                f"peers={len(welcome.get('peers') or [])}, name={welcome.get('name')}"
            )

        extra = await connect("Лишний")
        received: list[str] = []
        try:
            while True:
                received.append(str(await asyncio.wait_for(extra.recv(), 10)))
        except Exception as exc:  # noqa: BLE001
            full = any("room-full" in item for item in received)
            closed = type(exc).__name__.startswith("ConnectionClosed")
            verdict = "ОТКЛОНЁН" if (full and closed) else "ПРОВЕРИТЬ"
            report(
                f"ws участник сверх лимита: {received}, "
                f"закрытие={type(exc).__name__} -> {verdict}"
            )
        else:
            report(f"ws участник сверх лимита НЕ был отклонён: {received}")
    finally:
        for socket in sockets:
            await socket.close()


def main() -> int:
    port = app_main.find_free_port(8123, 5)
    report(f"порт: {port}")
    server = app_main.start_server(port)
    if not app_main.wait_for_server(port, 20):
        report("ОШИБКА: сервер не поднялся")
        return 1
    report("сервер запущен")

    scheme = detect_scheme(port)
    report(f"схема: {scheme}")
    base = f"{scheme}://127.0.0.1:{port}"
    try:
        status, body = http_get(base + "/")
        report(f"GET / -> {status}, GarnyDS в теле: {'GarnyDS' in body}, {len(body)} байт")

        status, body = http_get(base + "/static/app.js")
        report(f"GET /static/app.js -> {status}, {len(body)} байт")

        status, body = http_get(base + "/static/styles.css")
        report(f"GET /static/styles.css -> {status}, {len(body)} байт")

        with urllib.request.urlopen(
            base + "/favicon.ico", timeout=10, context=SSL_CTX
        ) as response:
            icon = response.read()
            report(
                f"GET /favicon.ico -> {response.status}, {len(icon)} байт, "
                f"ICO-заголовок верный: {icon[:4] == bytes((0, 0, 1, 0))}"
            )

        with urllib.request.urlopen(
            base + "/static/icon.ico", timeout=10, context=SSL_CTX
        ) as response:
            static_icon = response.read()
            report(f"GET /static/icon.ico -> {response.status}, {len(static_icon)} байт")

        status, body = http_get(base + "/api/files")
        report(f"GET /api/files -> {status}, {body[:160]}")

        sample = ROOT / "tools" / "smoke_file_sample.txt"
        sample.write_text("garnyds smoke", encoding="utf-8")
        try:
            status, body = http_post(
                base + "/api/files/register",
                {"path": str(sample), "name": "sample.txt"},
            )
            data = json.loads(body)
            report(
                f"POST /api/files/register -> {status}, fileId={data.get('fileId')}, "
                f"name={data.get('name')}, size={data.get('size')}, "
                f"sharePort={data.get('sharePort')}"
            )
        finally:
            try:
                sample.unlink()
            except OSError:
                pass

        upload_name = urllib.parse.quote("upload.txt")
        # /api/files/upload принимает только фильм кинозала с компьютера хоста:
        # файлы чата на диск сервера больше не загружаются (идут по WS-туннелю).
        upload_request = urllib.request.Request(
            base + f"/api/files/upload?name={upload_name}&kind=cinema",
            data=b"garnyds upload",
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(
            upload_request, timeout=10, context=SSL_CTX
        ) as response:
            uploaded = json.loads(response.read().decode("utf-8"))
            report(
                f"POST /api/files/upload -> {response.status}, "
                f"fileId={uploaded.get('fileId')}, size={uploaded.get('size')}"
            )

        status, body = http_get(base + "/api/network")
        data = json.loads(body)
        report(
            "GET /api/network -> "
            f"{status}, port={data.get('port')}, ips={data.get('ips')}, "
            f"labels={list((data.get('labels') or {}).items())[:3]}"
        )

        status, body = http_get(base + "/api/version")
        version = json.loads(body)
        report(
            "GET /api/version -> "
            f"{status}, current={version.get('current')}, latest={version.get('latest')}, "
            f"status={version.get('status')}, source={version.get('source')}"
        )
        if version.get("current") != app_main.APP_VERSION:
            raise RuntimeError(
                f"/api/version отдаёт {version.get('current')}, "
                f"ожидалось {app_main.APP_VERSION}"
            )
        if version.get("status") not in ("update", "actual", "newer"):
            raise RuntimeError(f"некорректный статус версии: {version.get('status')}")

        status, body = http_post(
            base + "/api/config", {"last_code": "AbCdEfGhIjKlMnO", "volume": 42}
        )
        report(f"POST /api/config -> {status}, {body}")

        status, body = http_get(base + "/api/config")
        report(f"GET /api/config -> {status}, {body}")

        status, body = http_get(base + "/api/health")
        report(f"GET /api/health -> {status}, {body}")

        asyncio.run(ws_checks(port, scheme))

        status, body = http_post(base + "/api/config", {"last_code": "", "volume": 100})
        report(f"POST /api/config (сброс) -> {status}, {body}")
    except Exception as exc:  # noqa: BLE001
        report(f"ОШИБКА: {type(exc).__name__}: {exc}")
        return 1
    finally:
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass

    report("ИТОГ: дымовой тест пройден")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    code = main()
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.exit(code)
