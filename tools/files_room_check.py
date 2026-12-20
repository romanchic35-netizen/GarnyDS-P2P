"""Проверка файлов комнаты GarnyDS (раздача без копий на диске хоста).

Что проверяется:
  * статика: реестр файлов комнаты, новые маршруты, CORS, адрес из WebSocket;
  * своя копия: /api/files/<id>/content отдаёт файл с этого диска (Range → 206);
  * файл участника: объявление по WS без чужого адреса, скачивание через
    сервер комнаты по roomPort владельца (закрытый порт старого раздатчика),
    и отдельно — совместимость со старым мини-раздатчиком (port);
  * резервный путь: закрытые порты владельца → файл идёт потоком через
    WebSocket комнаты (file_need + бинарные кадры), Range тоже работает;
  * копия на сервере комнаты (кнопка «Через сервер»): после неё файл
    отдаётся с диска хоста, а не через туннель;
  * недоступный владелец → 502 с причиной вместо молчаливой потери файла;
  * /api/files/<id>/stream отдаёт видео с корректным MIME для кинозала;
  * неизвестный file_id → 404, вышедший участник → файла в комнате нет;
  * кинозал: provider="room" и поздний участник получает фильм в welcome,
    выход владельца снимает фильм (cinema_stop);
  * на диск хоста не записано ни одного байта (снимок каталога данных).

Запуск: python tools/files_room_check.py
Отчёт: tools/files_room_report.txt
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "files_room_report.txt"
REPORT: List[str] = []
FAILED = 0
DATA = bytes(range(256)) * 400  # 102400 байт


def report(text: str, ok: Optional[bool] = None) -> bool:
    global FAILED
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + text
    REPORT.append(line)
    print(line, flush=True)
    if ok is False:
        FAILED += 1
    return bool(ok)


# ------------------------------ HTTP/утилиты ------------------------------- #
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_port(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.25)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


# ------------------------------- статика ---------------------------------- #
def static_checks() -> None:
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    for needle, name in (
        ("class RoomFileIndex", "main.py: реестр файлов комнаты"),
        ('@app.api_route("/api/files/{file_id}/{mode}"',
         "main.py: /api/files/<id>/content|stream"),
        ("def owner_file_urls", "main.py: адреса владельца файла (перебор)"),
        ("def own_host_addresses", "main.py: свои адреса для обхода петли NAT"),
        ("UPLOAD_FREE_RESERVE", "main.py: запас места под копии файлов"),
        ('"roomPort": int(host_port or 0)', "main.py: порт комнаты в /api/files"),
        ("def remote_stream_response", "main.py: поток с Range и 206"),
        ("CORSMiddleware", "main.py: CORS сервера комнаты"),
        ("room_files.drop_peer(peer_id)", "main.py: выход участника забывает файлы"),
        ("def cleanup_uploads", "main.py: очистка временных загрузок"),
        ("def format_host_for_url", "main.py: IPv6 в квадратных скобках"),
        ("lan_ips_now().get(peer_id)", "main.py: маршрут через виртуальную LAN"),
        ("FILE_ID_RE.match", "main.py: проверка file_id"),
        ("def forget", "main.py: файл забывается после выхода"),
        ("class FileTunnelHub", "main.py: передача файлов через WS (туннель)"),
        ("def prepare_file_tunnel", "main.py: сервер просит файл у владельца по WS"),
        ("def tunnel_stream_response", "main.py: поток из туннеля без копии на диске"),
        ("def iter_tunnel_chunks", "main.py: чтение туннеля для копии на сервере"),
        ('@app.post("/api/files/push")', "main.py: копия файла на сервере комнаты"),
        ("FILE_DIRECT_COOLDOWN", "main.py: пауза прямого пути после отказа"),
        ('scheme: Any = "https",', "main.py: объявление принимает схему владельца"),
        ('"scheme": scheme_value,', "main.py: схема хранится в записи файла"),
        (
            "if port_number <= 0 and room_port_number <= 0 and not tunnel_flag:",
            "main.py: без портов остаётся только туннель",
        ),
        (
            'scheme = "http" if str(entry.get("scheme") or "").lower() == "http" else "https"',
            "main.py: ссылки владельца собираются по его схеме",
        ),
    ):
        report(f"{name}: {'есть' if needle in server else 'ОТСУТСТВУЕТ'}", needle in server)

    # Резерв места: фиксированные 512 МБ отказывали в приёме даже мелкого файла
    # на почти заполненном диске. Теперь резерв — десятая часть свободного
    # места, но не больше 64 МБ.
    report(
        "запас места на маленьком диске — десятая часть: %d"
        % app_main.upload_free_reserve(1024),
        app_main.upload_free_reserve(1024) == 102,
    )
    report(
        "запас места на среднем диске — десятая часть: %d"
        % app_main.upload_free_reserve(100 * 1024 * 1024),
        app_main.upload_free_reserve(100 * 1024 * 1024) == 10 * 1024 * 1024,
    )
    report(
        "запас места на большом диске ограничен 64 МБ: %d"
        % app_main.upload_free_reserve(5 * 1024 * 1024 * 1024),
        app_main.upload_free_reserve(5 * 1024 * 1024 * 1024)
        == app_main.UPLOAD_FREE_RESERVE,
    )
    report(
        "нулевое свободное место даёт нулевой запас",
        app_main.upload_free_reserve(0) == 0,
    )
    report(
        "отрицательное свободное место не ломает расчёт",
        app_main.upload_free_reserve(-5) == 0,
    )
    reserve_600 = app_main.upload_free_reserve(600 * 1024 * 1024)
    report(
        "файл 512 МБ принимается при 600 МБ свободных (раньше 413)",
        512 * 1024 * 1024 + reserve_600 <= 600 * 1024 * 1024,
    )
    reserve_tiny = app_main.upload_free_reserve(1024 * 1024)
    report(
        "файл 1 КБ принимается при 1 МБ свободных",
        1024 + reserve_tiny <= 1024 * 1024,
    )
    reserve_zero = app_main.upload_free_reserve(10 * 1024 * 1024)
    report(
        "файл больше свободного места по-прежнему отклоняется",
        200 * 1024 * 1024 + reserve_zero > 10 * 1024 * 1024,
    )

    # Приложение для смартфона отдельного раздатчика файлов не поднимает:
    # объявление приходит с port = 0, а файл забирают через сервер комнаты.
    index = app_main.RoomFileIndex()
    android_entry = index.announce(
        "Andr0idFileId-0123456789abcdefABCDEF",
        "peer-android",
        "photo.jpg",
        1024,
        0,
        "chat",
        8123,
        True,
        "http",
    )
    report(
        "main.py: файл с телефона принимается без раздатчика (port 0)",
        isinstance(android_entry, dict) and android_entry.get("port") == 0,
    )
    report(
        "main.py: объявление телефона помнит схему http",
        isinstance(android_entry, dict) and android_entry.get("scheme") == "http",
    )
    report(
        "main.py: порт комнаты сохранён у файла с телефона",
        isinstance(android_entry, dict) and android_entry.get("roomPort") == 8123,
    )
    report(
        "main.py: без портов и без туннеля объявление отклоняется",
        index.announce(
            "NoPorts0FileId-0123456789abcdefABCDEF",
            "peer-x",
            "x.bin",
            1,
            0,
            "chat",
            0,
            False,
        )
        is None,
    )
    report(
        "main.py: туннель без портов всё равно принимается",
        isinstance(
            index.announce(
                "Tunnel0FileId-0123456789abcdefABCDEF",
                "peer-y",
                "y.bin",
                1,
                0,
                "chat",
                0,
                True,
            ),
            dict,
        ),
    )

    for needle, name in (
        ("function baseFromWsUrl", "app.js: адрес сервера из WebSocket"),
        ("function roomBase", "app.js: базовый адрес комнаты"),
        ("function roomUrl", "app.js: абсолютный адрес пути"),
        ("function fileUrl", "app.js: ссылка на файл комнаты"),
        ("port: Number(state.sharePort)", "app.js: порт раздатчика в объявлении"),
        ('provider: "room"', "app.js: фильм с компьютера участника"),
        ('fileUrl(fileId, "stream")', "app.js: поток кинозала без чужого адреса"),
        ("function cinemaErrorText", "app.js: подсказка про MKV/HEVC"),
        ("Готовлю файл к раздаче", "app.js: статус без процентов загрузки"),
        ("function ownRoomPort", "app.js: порт своего сервера комнаты"),
        ("function announceCinemaFile", "app.js: фильм объявляется комнате"),
        ("roomPort: ownRoomPort()", "app.js: объявление несёт порт комнаты"),
        ("const DROP_FILE_LIMIT = 512 * 1024 * 1024;",
         "app.js: перетаскивание ограничено 512 МБ"),
        ("async function uploadWithoutProgress",
         "app.js: повтор загрузки через fetch без прогресса"),
        ("Не удалось прочитать перетащенный файл",
         "app.js: подсказка, когда перетаскивание не прочиталось"),
        ("Не удалось загрузить файл",
         "app.js: ошибка загрузки не проглатывается"),
        ("state.roomBase = baseFromWsUrl(url);", "app.js: адрес комнаты из приглашения"),
        ("function serveFileTunnel", "app.js: файл уходит через сокет комнаты"),
        ('case "file_need"', "app.js: сервер просит файл по WS"),
        ("function pushFileToServer", "app.js: кнопка «Через сервер»"),
        ("tunnel: true,", "app.js: объявление несёт флаг tunnel"),
        ("function ownFileScheme", "app.js: схема своего сервера (в APK http)"),
        ("scheme: ownFileScheme(),", "app.js: объявление несёт схему владельца"),
        (
            "if (!Number(state.sharePort) && !ownRoomPort())",
            "app.js: файл уходит и без отдельного раздатчика",
        ),
        ("function androidShellBridge", "app.js: мост сохранения файла на телефоне"),
        ("bridge.saveFile(", "app.js: сохранение через DownloadManager"),
        ("function localFileContentUrl", "app.js: ссылка на файл своего сервера"),
    ):
        report(f"{name}: {'есть' if needle in js else 'ОТСУТСТВУЕТ'}", needle in js)

    report(
        "app.js: свои адреса не проксируются повторно",
        "function isSameOriginUrl" in js,
    )
    report(
        "app.js: fileId объявления не обрезается",
        ".slice(0, 32)" not in js.split("function broadcastFile", 1)[-1][:1200],
    )

    # Кнопка «Выбрать файл с ПК» ломалась молча: loadCinemaSource получал
    # объект источника первым аргументом, а второй (options) — пустым,
    # поэтому detectCinemaSource видел "[object Object]" и фильм не включался.
    register_block = js.split("async function registerCinemaFile", 1)[-1][:3000]
    upload_block = js.split("async function uploadCinemaFile", 1)[-1][:3000]
    load_block = js.split("async function loadCinemaSource", 1)[-1][:1500]
    report(
        "app.js: файл с ПК включается готовым источником (оба пути)",
        "loadCinemaSource(source, { source });" in register_block
        and "loadCinemaSource(source, { source });" in upload_block
        and js.count("loadCinemaSource(source, { source });") == 2,
    )
    report(
        "app.js: loadCinemaSource принимает объект источника",
        'typeof raw === "object"' in load_block,
    )
    report(
        "app.js: вызова с пустыми опциями у файла с ПК нет",
        "loadCinemaSource(\n      {\n        kind: \"video\"," not in js,
    )


def start_uvicorn(app: Any, port: int, tls: bool = False) -> Any:
    import uvicorn

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        loop="asyncio",
        lifespan="on",
    )
    if tls:
        # Раздатчик участника работает по самоподписанному сертификату.
        app_main.apply_tls(config)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server


def http_get(
    url: str, headers: Optional[Dict[str, str]] = None
) -> Tuple[int, Dict[str, str], bytes]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            normalized = {name.lower(): value for name, value in response.headers.items()}
            return int(response.status), normalized, response.read()
    except urllib.error.HTTPError as exc:
        normalized = {name.lower(): value for name, value in (exc.headers or {}).items()}
        return int(exc.code), normalized, exc.read()


def http_post(url: str, payload: Dict[str, Any]) -> Tuple[int, bytes]:
    """POST JSON на сервер комнаты без requests (как app.js: кнопка «Через сервер»)."""
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def disk_snapshot() -> Dict[str, int]:
    """Файлы каталога данных: журнал и кэш версии не считаем изменениями."""
    folder = app_main.data_dir()
    snapshot: Dict[str, int] = {}
    for item in folder.rglob("*"):
        try:
            if not item.is_file():
                continue
            if item.name in {"garnyds.log", "latest_version.json"}:
                continue
            snapshot[str(item)] = item.stat().st_size
        except OSError:
            continue
    return snapshot


async def recv_type(
    websocket: Any, wanted: str, timeout: float = 8.0
) -> Optional[Dict[str, Any]]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            raw = await asyncio.wait_for(
                websocket.recv(), timeout=max(0.2, deadline - time.time())
            )
        except asyncio.TimeoutError:
            return None
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(message, dict) and message.get("type") == wanted:
            return message
    return None


# ------------------------------- WebSocket -------------------------------- #
async def serve_tunnel(websocket: Any, path: Path) -> None:
    """Отвечает на file_need как app.js: 32 байта ticket + куски данных.

    Имитирует компьютер владельца: порты закрыты, но исходящий WS открыт,
    поэтому сервер комнаты забирает файл по нему.
    """
    while True:
        raw = await websocket.recv()
        if not isinstance(raw, str):
            continue
        try:
            message = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("type") != "file_need":
            continue
        ticket = str(message.get("ticket") or "")
        if not ticket:
            continue
        offset = max(0, int(message.get("offset") or 0))
        length = max(0, int(message.get("length") or 0))
        payload = path.read_bytes()[offset:]
        if length:
            payload = payload[:length]
        key = ticket.encode("ascii", "ignore")[:32].ljust(32, b" ")
        for start in range(0, len(payload), 32768):
            await websocket.send(key + payload[start:start + 32768])
        await websocket.send(json.dumps({"type": "file_end", "ticket": ticket}))


async def stop_task(task: Any) -> None:
    """Гасит фоновую задачу владельца и ждёт её завершения."""
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass


async def ws_flow(
    app_port: int,
    share_port: int,
    guest_app_port: int,
    chat_entry: Dict[str, Any],
    movie_entry: Dict[str, Any],
    dead_entry: Dict[str, Any],
    tunnel_entry: Dict[str, Any],
    tunnel_path: Path,
    host_registry: Any,
) -> None:
    """Сценарий комнаты: объявление файлов, скачивание через сервер, кинозал."""
    import websockets

    ws_url = f"ws://127.0.0.1:{app_port}/ws"
    api = f"http://127.0.0.1:{app_port}"
    host = await websockets.connect(f"{ws_url}?name=%D0%A5%D0%BE%D1%81%D1%82")
    welcome_host = json.loads(await asyncio.wait_for(host.recv(), timeout=10))
    report(
        "welcome хоста получен",
        welcome_host.get("type") == "welcome" and not welcome_host.get("cinema"),
    )
    guest = await websockets.connect(f"{ws_url}?name=%D0%93%D0%BE%D1%81%D1%82%D1%8C")
    welcome_guest = json.loads(await asyncio.wait_for(guest.recv(), timeout=10))
    report(
        "welcome гостя получен",
        welcome_guest.get("type") == "welcome" and bool(welcome_guest.get("peerId")),
    )

    # Порт старого раздатчика заведомо закрыт: файл обязан прийти по новому
    # пути — сервер комнаты владельца с портом из roomPort.
    closed_port = free_port()
    await guest.send(json.dumps({
        "type": "file",
        "fileId": chat_entry["id"],
        "name": chat_entry["name"],
        "size": chat_entry["size"],
        "kind": "chat",
        "port": closed_port,
        "roomPort": guest_app_port,
        "url": f"https://192.0.2.10:{share_port}/download/{chat_entry['id']}",
    }))
    announcement = await recv_type(host, "file")
    report("хост получил объявление файла", bool(announcement))
    announcement = announcement or {}
    report(
        f"объявление без чужого адреса: поля {sorted(announcement)[:8]}",
        "url" not in announcement,
    )
    report(
        f"fileId дошёл целым ({announcement.get('fileId')})",
        announcement.get("fileId") == chat_entry["id"],
    )

    # Фильм — со старым раздатчиком и закрытым roomPort: проверяем, что
    # совместимость со сборками до 3.2.2 сохранилась.
    await guest.send(json.dumps({
        "type": "file",
        "fileId": movie_entry["id"],
        "name": movie_entry["name"],
        "size": movie_entry["size"],
        "kind": "cinema",
        "port": share_port,
        "roomPort": closed_port,
    }))
    film_announcement = await recv_type(host, "file")
    report(
        "объявление фильма с kind=cinema",
        bool(film_announcement) and film_announcement.get("kind") == "cinema",
    )

    content_url = f"{api}/api/files/{chat_entry['id']}/content"
    status, headers, body = http_get(content_url)
    report(
        f"файл участника через сервер комнаты владельца (roomPort): {status} {len(body)} байт",
        status == 200 and body == DATA,
    )
    report(
        f"заголовок скачивания: {headers.get('content-disposition', '-')}",
        "attachment" in headers.get("content-disposition", "").lower(),
    )

    status, headers, body = http_get(content_url, {"Range": "bytes=100-199"})
    report(
        f"Range файла участника: {status} {headers.get('content-range', '-')}",
        status == 206
        and body == DATA[100:200]
        and headers.get("content-range") == f"bytes 100-199/{len(DATA)}",
    )

    stream_url = f"{api}/api/files/{movie_entry['id']}/stream"
    status, headers, body = http_get(stream_url)
    report(
        f"поток кинозала через мини-раздатчик (port): {status} {headers.get('content-type', '-')}",
        status == 200
        and headers.get("content-type", "").startswith("video/mp4")
        and body == DATA,
    )
    report(
        "поток кинозала: Accept-Ranges=bytes",
        headers.get("accept-ranges", "").lower() == "bytes",
    )

    proxied = f"{api}/api/media/proxy?src={urllib.parse.quote(stream_url, safe='')}"
    status, _headers, body = http_get(proxied, {"Range": "bytes=200-299"})
    report(
        f"прокси комнаты на свой файл: {status} {len(body)} байт",
        status == 206 and body == DATA[200:300],
    )

    status, _headers, _body = http_get(f"{api}/api/files/unknown-file-id/content")
    report(f"неизвестный файл: {status}", status == 404)

    # Владелец недоступен: сервер перебирает адреса и отвечает 502 с причиной,
    # а не теряет файл молча.
    await guest.send(json.dumps({
        "type": "file",
        "fileId": dead_entry["id"],
        "name": dead_entry["name"],
        "size": dead_entry["size"],
        "kind": "chat",
        "port": closed_port,
        "roomPort": closed_port,
    }))
    dead_notice = await recv_type(host, "file")
    report(
        "объявление файла с недоступным владельцем",
        bool(dead_notice) and dead_notice.get("fileId") == dead_entry["id"],
    )
    status, _headers, dead_body = http_get(
        f"{api}/api/files/{dead_entry['id']}/content"
    )
    report(
        f"недоступный владелец: {status} {dead_body.decode('utf-8', 'replace')[:80]}",
        status == 502 and "недоступен" in dead_body.decode("utf-8", "replace"),
    )

    # Резервный путь: порты владельца закрыты, но WS комнаты открыт — сервер
    # забирает файл потоком через сокет (на диск хоста ничего не пишется).
    await guest.send(json.dumps({
        "type": "file",
        "fileId": tunnel_entry["id"],
        "name": tunnel_entry["name"],
        "size": tunnel_entry["size"],
        "kind": "chat",
        "port": closed_port,
        "roomPort": closed_port,
        "tunnel": True,
    }))
    tunnel_notice = await recv_type(host, "file")
    report(
        "объявление файла с резервным туннелем",
        bool(tunnel_notice) and tunnel_notice.get("fileId") == tunnel_entry["id"],
    )
    report(
        "служебный флаг tunnel не уходит в чат",
        "tunnel" not in (tunnel_notice or {}),
    )

    tunnel_url = f"{api}/api/files/{tunnel_entry['id']}/content"
    owner = asyncio.create_task(serve_tunnel(guest, tunnel_path))
    relay = asyncio.create_task(asyncio.to_thread(http_get, tunnel_url))
    status, headers, body = await relay
    await stop_task(owner)
    report(
        "файл через WS-туннель: %s %d байт, %s"
        % (status, len(body), headers.get("x-garnyds-relay", "-")),
        status == 200 and body == DATA and headers.get("x-garnyds-relay") == "ws",
    )
    report(
        "туннель: Content-Disposition как у обычного скачивания",
        "attachment" in headers.get("content-disposition", "").lower(),
    )

    owner = asyncio.create_task(serve_tunnel(guest, tunnel_path))
    relay = asyncio.create_task(
        asyncio.to_thread(http_get, tunnel_url, {"Range": "bytes=1000-1999"})
    )
    status, headers, body = await relay
    await stop_task(owner)
    report(
        "туннель с Range: %s %s" % (status, headers.get("content-range", "-")),
        status == 206
        and body == DATA[1000:2000]
        and headers.get("content-range") == f"bytes 1000-1999/{len(DATA)}",
    )

    # Кнопка «Через сервер»: копия файла комнаты на диске хоста, после неё
    # файл отдаётся уже локально (перемотка в кинозале не ждёт отправителя).
    owner = asyncio.create_task(serve_tunnel(guest, tunnel_path))
    push = asyncio.create_task(
        asyncio.to_thread(
            http_post, f"{api}/api/files/push", {"fileId": tunnel_entry["id"]}
        )
    )
    push_status, push_body = await push
    await stop_task(owner)
    try:
        pushed = json.loads(push_body.decode("utf-8", "replace"))
    except ValueError:
        pushed = {}
    report(
        "копия на сервере комнаты: %s %s"
        % (push_status, push_body.decode("utf-8", "replace")[:80]),
        push_status == 200
        and pushed.get("ok") is True
        and int(pushed.get("size") or 0) == len(DATA),
    )

    copy_entry = host_registry.get(tunnel_entry["id"]) or {}
    copy_path = Path(str(copy_entry.get("path") or ""))
    report(
        "копия зарегистрирована под тем же fileId",
        copy_path.is_file() and copy_path.stat().st_size == len(DATA),
    )
    status, headers, body = http_get(tunnel_url)
    report(
        "после копии файл отдаётся с диска хоста: %s" % status,
        status == 200
        and body == DATA
        and headers.get("x-garnyds-relay") != "ws",
    )
    # Убираем копию, иначе проверка «на диск хоста не записано байт» провалится.
    # Windows освобождает файл после закрытия ответа не сразу, поэтому пробуем
    # удалить несколько раз с короткой паузой.
    copy_entry = host_registry.get(tunnel_entry["id"]) or {}
    copy_file = Path(str(copy_entry.get("path") or ""))
    for attempt in range(8):
        try:
            copy_file.unlink(missing_ok=True)
            break
        except OSError:
            time.sleep(0.25)

    await guest.send(json.dumps({
        "type": "cinema_load",
        "source": {
            "kind": "video",
            "provider": "room",
            "fileId": movie_entry["id"],
            "title": "movie.mp4",
        },
        "time": 12.5,
        "paused": False,
    }))
    cinema_message = await recv_type(host, "cinema_load")
    report(
        "кинозал: cinema_load разослан без адреса раздатчика",
        bool(cinema_message)
        and cinema_message.get("source", {}).get("provider") == "room"
        and "url" not in cinema_message.get("source", {}),
    )

    late = await websockets.connect(
        f"{ws_url}?name=%D0%9F%D0%BE%D0%B7%D0%B4%D0%BD%D0%B8%D0%B9"
    )
    welcome_late = json.loads(await asyncio.wait_for(late.recv(), timeout=10))
    film = welcome_late.get("cinema") or {}
    report(
        f"поздний участник получил фильм: {film.get('url', '-')}",
        welcome_late.get("type") == "welcome"
        and film.get("provider") == "room"
        and film.get("fileId") == movie_entry["id"]
        and film.get("url") == f"/api/files/{movie_entry['id']}/stream",
    )

    await guest.close()
    stop = await recv_type(late, "cinema_stop", timeout=10)
    report(
        "выход владельца снимает фильм у зрителей",
        bool(stop) and stop.get("reason") == "leader-left",
    )
    if stop is None:
        stop = await recv_type(host, "cinema_stop", timeout=5)
        report("cinema_stop дошёл хотя бы ведущему", bool(stop))

    status, _headers, _body = http_get(f"{api}/api/files/{movie_entry['id']}/content")
    report(f"файл вышедшего участника: {status}", status == 404)

    status, _headers, body = http_get(f"{api}/api/files")
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        payload = {}
    report(
        f"список файлов комнаты после выхода: {payload.get('roomFiles')}",
        status == 200 and not payload.get("roomFiles"),
    )

    await late.close()
    await host.close()


# ------------------------------- сценарий --------------------------------- #
def run_checks() -> None:
    tempdir = Path(tempfile.mkdtemp(prefix="garnyds-files-"))
    chat_path = tempdir / "manual.pdf"
    chat_path.write_bytes(DATA)
    movie_path = tempdir / "movie.mp4"
    movie_path.write_bytes(DATA)

    dead_path = tempdir / "dead.bin"
    dead_path.write_bytes(b"gone")

    tunnel_path = tempdir / "relay.bin"
    tunnel_path.write_bytes(DATA)

    guest_registry = app_main.FileRegistry()
    chat_entry = guest_registry.register(str(chat_path), "manual.pdf")
    movie_entry = guest_registry.register(str(movie_path), "movie.mp4")
    dead_entry = guest_registry.register(str(dead_path), "dead.bin")
    tunnel_entry = guest_registry.register(str(tunnel_path), "relay.bin")

    host_registry = app_main.FileRegistry()
    own_path = tempdir / "own.txt"
    own_path.write_bytes(b"hello-room")
    own_entry = host_registry.register(str(own_path), "own.txt")

    share_port = free_port()
    share_server = start_uvicorn(
        app_main.create_share_app(guest_registry), share_port, tls=True
    )
    # Сервер комнаты гостя: основной путь к его файлам (/api/files/<id>/...).
    guest_app_port = free_port()
    guest_app = app_main.create_app(
        host_port=guest_app_port,
        host_mode=True,
        registry=guest_registry,
        share_port=free_port(),
    )
    guest_app_server = start_uvicorn(guest_app, guest_app_port, tls=True)
    app_port = free_port()
    app = app_main.create_app(
        host_port=app_port,
        host_mode=True,
        registry=host_registry,
        share_port=free_port(),
    )
    app_server = start_uvicorn(app, app_port)

    try:
        share_ready = wait_port(share_port)
        app_ready = wait_port(app_port)
        guest_app_ready = wait_port(guest_app_port)
        report(f"раздатчик участника слушает 127.0.0.1:{share_port}", share_ready)
        report(f"сервер комнаты слушает 127.0.0.1:{app_port}", app_ready)
        report(
            f"сервер комнаты гостя слушает 127.0.0.1:{guest_app_port}",
            guest_app_ready,
        )
        if not (share_ready and app_ready and guest_app_ready):
            return

        api = f"http://127.0.0.1:{app_port}"
        status, _headers, body = http_get(f"{api}/api/files/{own_entry['id']}/content")
        report(
            f"свой файл: {status} {len(body)} байт",
            status == 200 and body == b"hello-room",
        )
        status, headers, _body = http_get(
            f"{api}/api/files/{own_entry['id']}/content", {"Range": "bytes=0-4"}
        )
        report(
            f"свой файл с Range: {status} {headers.get('content-range', '-')}",
            status == 206 and headers.get("content-range") == "bytes 0-4/10",
        )
        status, headers, _body = http_get(f"{api}/api/files/{own_entry['id']}/stream")
        report(
            f"свой файл /stream: {status} {headers.get('content-type', '-')}",
            status == 200,
        )

        before = disk_snapshot()
        asyncio.run(
            ws_flow(
                app_port,
                share_port,
                guest_app_port,
                chat_entry,
                movie_entry,
                dead_entry,
                tunnel_entry,
                tunnel_path,
                host_registry,
            )
        )
        after = disk_snapshot()
        added = sorted(set(after) - set(before))
        names = ", ".join(Path(item).name for item in added[:3])
        report(
            f"на диск хоста не записано байт (новых файлов: {len(added)}"
            + (f": {names}" if names else "")
            + ")",
            not added,
        )
        changed = sorted(
            path for path in set(before) & set(after) if before[path] != after[path]
        )
        report(
            f"существующие файлы не изменены (изменено: {len(changed)})",
            not changed,
        )
    finally:
        for server in (app_server, guest_app_server, share_server):
            server.should_exit = True
        time.sleep(0.6)
        for path in (chat_path, movie_path, own_path, dead_path, tunnel_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            tempdir.rmdir()
        except OSError:
            pass


def main() -> int:
    report(f"GarnyDS: файлы комнаты, версия {app_main.APP_VERSION}")
    static_checks()
    run_checks()
    OUT.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
    print(f"\nотчёт: {OUT}")
    if FAILED:
        print(f"провалов: {FAILED}")
        return 1
    print("все проверки пройдены")
    return 0


if __name__ == "__main__":
    sys.exit(main())
