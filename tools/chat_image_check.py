"""Проверка картинок чата GarnyDS (скриншоты и вставка из буфера, без диска).

Что проверяется:
  * статика: хранилище картинок в памяти, маршруты /api/chat/images,
    объявление по WS, обработчики app.js, разметка просмотрщика и стили;
  * отдельной кнопки «Скриншот» нет — только Ctrl+V и перетаскивание;
  * картинка с диска (перетаскивание из проводника в окне программы) идёт
    через /api/chat/images/from-path: только чтение в память вкладки, только
    для своего компьютера;
  * кнопка скачивания есть на превью и в просмотрщике, но автозагрузки нет;
  * в полном экране просмотрщика «На весь экран» прячется, появляется
    «Свернуть»;
  * хранилище: сигнатуры форматов, лимит 6 МБ, вытеснение по 5 штук,
    забывание картинок вышедшего участника;
  * сервер: POST/GET/HEAD картинки, no-store и CORS, отказ не-картинке (415),
    отказ слишком большой (413), неизвестный imageId → 404;
  * WebSocket: объявление {type:"image"} доходит до соседей, чужой imageId
    подставить нельзя;
  * на диск хоста не записано ни одного байта.

Запуск: python tools/chat_image_check.py
Отчёт: tools/chat_image_report.txt
"""

from __future__ import annotations

import asyncio
import http.client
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

OUT = ROOT / "tools" / "chat_image_report.txt"
REPORT: List[str] = []
FAILED = 0

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 512
GIF = b"GIF89a" + b"\x00" * 128
WEBP = b"RIFF" + (32).to_bytes(4, "little") + b"WEBP" + b"VP8 " + b"\x00" * 24
BMP = b"BM" + b"\x00" * 64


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


def http_request(
    url: str,
    method: str = "GET",
    data: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    request = urllib.request.Request(
        url, data=data, headers=headers or {}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            normalized = {name.lower(): value for name, value in response.headers.items()}
            return int(response.status), normalized, response.read()
    except urllib.error.HTTPError as exc:
        normalized = {name.lower(): value for name, value in (exc.headers or {}).items()}
        return int(exc.code), normalized, exc.read()


def http_get(url: str) -> Tuple[int, Dict[str, str], bytes]:
    return http_request(url)


def http_post_image(
    url: str, payload: bytes, content_type: str = "image/png"
) -> Tuple[int, bytes]:
    status, _headers, body = http_request(
        url, "POST", data=payload, headers={"Content-Type": content_type}
    )
    return status, body


def http_post_json(
    url: str, payload: Dict[str, Any]
) -> Tuple[int, Dict[str, str], bytes]:
    return http_request(
        url,
        "POST",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def http_post_image_from(
    source: str, url: str, payload: bytes, content_type: str = "image/png"
) -> Tuple[int, bytes]:
    """POST с другого адреса loopback: сервер различает участников по IP."""
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    connection = http.client.HTTPConnection(
        parsed.hostname or "127.0.0.1",
        parsed.port or 80,
        timeout=25,
        source_address=(source, 0),
    )
    try:
        connection.request(
            "POST",
            path,
            body=payload,
            headers={
                "Content-Type": content_type,
                "Content-Length": str(len(payload)),
            },
        )
        response = connection.getresponse()
        return int(response.status), response.read()
    except OSError:
        return 0, b""
    finally:
        connection.close()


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


def start_uvicorn(app: Any, port: int) -> Any:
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
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server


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


# ------------------------------- статика ---------------------------------- #
def static_checks() -> None:
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")

    for needle, name in (
        ("class ChatImageStore", "main.py: хранилище картинок в памяти"),
        ("def detect_chat_image_mime", "main.py: тип картинки по сигнатуре"),
        ("CHAT_IMAGE_LIMIT = 5", "main.py: в памяти только 5 картинок"),
        ("CHAT_IMAGE_MAX_BYTES = 6 * 1024 * 1024", "main.py: лимит 6 МБ"),
        ('@app.post("/api/chat/images")', "main.py: приём картинки"),
        (
            '@app.post("/api/chat/images/from-path")',
            "main.py: картинка с диска этого компьютера",
        ),
        (
            "CHAT_IMAGE_LOCAL_MAX_BYTES",
            "main.py: лимит исходника с диска",
        ),
        (
            "if not client_is_local(request):",
            "main.py: from-path только для своего компьютера",
        ),
        ('@app.get("/api/chat/images/{image_id}")', "main.py: выдача картинки"),
        ('@app.head("/api/chat/images/{image_id}")', "main.py: HEAD картинки"),
        ('"Cache-Control": "no-store"', "main.py: картинка не кэшируется"),
        ("chat_images.drop_peer(peer_id)", "main.py: выход участника забывает картинки"),
        ('if message_type == "image":', "main.py: объявление картинки по WS"),
        ("chat_images.get(payload_id)", "main.py: сервер проверяет imageId"),
    ):
        report(f"{name}: {'есть' if needle in server else 'ОТСУТСТВУЕТ'}", needle in server)

    # В приёме картинки нет записи на диск: ни open(), ни uploads.
    start = server.find("async def api_chat_images_add")
    end = server.find("async def api_chat_images_get", start if start >= 0 else 0)
    block = server[start:end] if start >= 0 and end > start else ""
    report(
        "main.py: приём картинки не пишет на диск (нет open/write/uploads)",
        bool(block)
        and "open(" not in block
        and "uploads" not in block
        and "unlink" not in block,
    )

    # Чтение картинки с диска этого компьютера: только чтение в память
    # вкладки, в хранилище картинок и на диск ничего не попадает.
    start = server.find("async def api_chat_images_from_path")
    end = server.find("async def api_chat_images_get", start if start >= 0 else 0)
    from_path_block = server[start:end] if start >= 0 and end > start else ""
    report(
        "main.py: from-path только читает файл (нет записи и хранилища)",
        bool(from_path_block)
        and "read_bytes()" in from_path_block
        and "chat_images.add" not in from_path_block
        and "open(" not in from_path_block
        and "uploads" not in from_path_block
        and "unlink" not in from_path_block,
    )

    for needle, name in (
        ("function prepareChatImage", "app.js: подготовка картинки (сжатие в памяти)"),
        ("function sendChatImage", "app.js: отправка картинки в чат"),
        ("function onImageMessage", "app.js: приём объявления картинки"),
        ("function setupImageViewer", "app.js: встроенный просмотрщик"),
        ("function openImageViewer", "app.js: открытие просмотрщика"),
        ("function onChatImagePaste", "app.js: вставка картинки из буфера"),
        ('document.addEventListener("paste", onChatImagePaste)', "app.js: Ctrl+V работает"),
        ("function chatImageMimeOf", "app.js: картинка узнаётся по типу и расширению"),
        ("function sendChatImageFromPath", "app.js: картинка с диска читается в память"),
        ("/api/chat/images/from-path", "app.js: запрос картинки с диска"),
        ("function sharePathOrImage", "app.js: перетаскивание картинки из проводника"),
        ("function downloadChatImage", "app.js: скачивание картинки по кнопке"),
        ("function chatImageFileName", "app.js: имя файла картинки при скачивании"),
        ("chat-image-save", "app.js: кнопка скачивания на превью"),
        (
            "function syncImageViewerFullscreen",
            "app.js: «Свернуть» вместо «На весь экран»",
        ),
        ('document.addEventListener("fullscreenchange", syncImageViewerFullscreen)',
         "app.js: полный экран просмотрщика отслеживается"),
        ("CHAT_IMAGE_LIMIT = 5", "app.js: в ленте только 5 картинок"),
        ('case "image":', "app.js: диспетчер сообщений знает type image"),
        ("/api/chat/images", "app.js: запрос к памяти сервера комнаты"),
        ("URL.revokeObjectURL", "app.js: objectURL освобождается"),
        ('cache: "no-store"', "app.js: картинка не кэшируется браузером"),
    ):
        report(f"{name}: {'есть' if needle in js else 'ОТСУТСТВУЕТ'}", needle in js)

    # Скачивание картинки — только по кнопке: при показе строки в ленте
    # download_file не вызывается, файл на диск сам не сохраняется.
    images_block = js[js.find("function buildChatImageElement"):]
    images_block = images_block[: images_block.find("function updateChatBadge")]
    load_start = js.find("async function loadChatImage")
    load_block = js[load_start:] if load_start >= 0 else ""
    load_block = load_block[: load_block.find("function openImageViewer")]
    report(
        "app.js: картинка скачивается только по кнопке (автозагрузки нет)",
        "function downloadChatImage" in images_block
        and "download_file" in images_block
        and bool(load_block)
        and "downloadChatImage" not in load_block
        and "download_file" not in load_block,
    )

    report(
        "index.html: отдельной кнопки «Скриншот» нет",
        "shot-btn" not in html and "shot-btn" not in js,
    )
    for needle, name in (
        ('id="image-viewer"', "index.html: оверлей просмотра"),
        ('id="image-viewer-img"', "index.html: картинка просмотра"),
        ('id="image-viewer-full"', "index.html: кнопка «На весь экран»"),
        ('id="image-viewer-restore"', "index.html: кнопка «Свернуть» в полном экране"),
        ('id="image-viewer-save"', "index.html: кнопка «Скачать» в просмотрщике"),
        ('href="#i-collapse"', "index.html: значок «Свернуть»"),
        ('id="image-viewer-close"', "index.html: кнопка «Закрыть»"),
        ('id="chat-input"', "index.html: поле ввода чата на месте"),
    ):
        report(f"{name}: {'есть' if needle in html else 'ОТСУТСТВУЕТ'}", needle in html)

    for needle, name in (
        (".chat-image {", "styles.css: превью картинки в чате"),
        (".chat-image-wrap {", "styles.css: обёртка превью с кнопкой"),
        (".chat-image-preview", "styles.css: сама картинка превью"),
        (".chat-image-save {", "styles.css: кнопка скачивания на превью"),
        (".chat-image-save[hidden]", "styles.css: кнопка скачивания скрывается"),
        (".chat-image.is-unavailable", "styles.css: заглушка «недоступна»"),
        (".image-viewer {", "styles.css: просмотрщик"),
        (".image-viewer.is-zoomed", "styles.css: увеличение 1:1"),
        (
            ".image-viewer-restore[hidden]",
            "styles.css: «Свернуть» скрыта вне полного экрана",
        ),
        (".image-viewer.is-fullscreen", "styles.css: стили полного экрана"),
    ):
        report(f"{name}: {'есть' if needle in css else 'ОТСУТСТВУЕТ'}", needle in css)

    for phrase in (
        "Открыть картинку",
        "Картинка недоступна",
        "Картинка отправлена в чат",
        "На весь экран",
        "Скачать картинку",
        "Свернуть (Esc)",
    ):
        report(f"EN-перевод есть: {phrase}", f'"{phrase}"' in js)


# --------------------------- хранилище картинок ---------------------------- #
def unit_checks() -> None:
    for data, mime in (
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (GIF, "image/gif"),
        (WEBP, "image/webp"),
        (BMP, "image/bmp"),
    ):
        report(
            f"сигнатура {mime}",
            app_main.detect_chat_image_mime(data) == mime,
        )
    report("мусор не считается картинкой", app_main.detect_chat_image_mime(b"<html>") == "")
    report("пустые данные не картинка", app_main.detect_chat_image_mime(b"") == "")

    store = app_main.ChatImageStore()
    entries = []
    for index in range(6):
        entry = store.add(PNG + bytes([index]), f"peer-{index}", 100, 50)
        entries.append(entry)
        report(
            f"картинка {index + 1} принята с размерами",
            bool(entry)
            and entry["width"] == 100
            and entry["height"] == 50
            and entry["mime"] == "image/png",
        )
    report("в памяти только 5 картинок", store.count() == 5)
    report("самая старая вытеснена", store.get(entries[0]["id"]) is None)
    report("последняя на месте", store.get(entries[5]["id"]) is not None)

    report("мусор не принимается", store.add(b"not an image", "peer-x") is None)
    too_big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (app_main.CHAT_IMAGE_MAX_BYTES + 1)
    report("больше 6 МБ не принимается", store.add(too_big, "peer-x") is None)

    removed = store.drop_peer("peer-5")
    report("выход участника забывает его картинки", len(removed) == 1)
    report("после выхода картинки нет", store.get(entries[5]["id"]) is None)
    report("чужие картинки остались", store.count() == 4)


# ------------------------------- WebSocket -------------------------------- #
async def ws_flow(app_port: int, api: str) -> None:
    """Комната: хост объявляет картинку, гость получает; чужой imageId — нет."""
    import websockets

    ws_url = f"ws://127.0.0.1:{app_port}/ws"
    host = await websockets.connect(f"{ws_url}?name=%D0%A5%D0%BE%D1%81%D1%82")
    welcome_host = json.loads(await asyncio.wait_for(host.recv(), timeout=10))
    report("welcome хоста получен", welcome_host.get("type") == "welcome")
    # Гость подключается с другого адреса loopback: сервер различает
    # участников комнаты по IP, иначе оба были бы «127.0.0.1».
    guest = await websockets.connect(
        f"{ws_url}?name=%D0%93%D0%BE%D1%81%D1%82%D1%8C",
        local_addr=("127.0.0.2", 0),
    )
    welcome_guest = json.loads(await asyncio.wait_for(guest.recv(), timeout=10))
    report("welcome гостя получен", welcome_guest.get("type") == "welcome")

    # Хост кладёт картинку в память сервера комнаты и объявляет её.
    status, body = http_post_image(f"{api}/api/chat/images?w=320&h=200", PNG)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (TypeError, ValueError):
        payload = {}
    image_id = str(payload.get("imageId") or "")
    report(
        f"хост загрузил картинку (HTTP {status}, id {image_id[:8]})",
        status == 200 and len(image_id) == 32,
    )
    await host.send(json.dumps({"type": "image", "imageId": image_id, "size": len(PNG)}))
    announced = await recv_type(guest, "image")
    announced = announced or {}
    report("гость получил объявление картинки", announced.get("imageId") == image_id)
    report(
        f"размеры дошли до гостя ({announced.get('width')}x{announced.get('height')})",
        announced.get("width") == 320 and announced.get("height") == 200,
    )
    report(
        "в WS-объявлении нет байтов картинки",
        "data" not in announced and len(json.dumps(announced)) < 512,
    )

    # Чужой imageId подставить нельзя: гость объявляет картинку хоста.
    await guest.send(json.dumps({"type": "image", "imageId": image_id}))
    stolen = await recv_type(host, "image", timeout=2.0)
    report("гость не может объявить чужую картинку", stolen is None)

    # Гость кладёт свою картинку и объявляет её — хост должен получить.
    status, body = http_post_image_from(
        "127.0.0.2", f"{api}/api/chat/images", JPEG, "image/jpeg"
    )
    try:
        guest_payload = json.loads(body.decode("utf-8"))
    except (TypeError, ValueError):
        guest_payload = {}
    guest_id = str(guest_payload.get("imageId") or "")
    await guest.send(json.dumps({"type": "image", "imageId": guest_id}))
    relayed = await recv_type(host, "image")
    relayed = relayed or {}
    report(
        f"картинка гостя дошла до хоста ({relayed.get('mime')})",
        relayed.get("imageId") == guest_id and relayed.get("mime") == "image/jpeg",
    )

    await host.close()
    await guest.close()


# ------------------------------- сервер ----------------------------------- #
def run_checks() -> None:
    app_port = free_port()
    app = app_main.create_app(
        host_port=app_port,
        host_mode=True,
        registry=app_main.FileRegistry(),
        share_port=free_port(),
    )
    server = start_uvicorn(app, app_port)
    api = f"http://127.0.0.1:{app_port}"
    try:
        ready = wait_port(app_port)
        report(f"сервер комнаты слушает 127.0.0.1:{app_port}", ready)
        if not ready:
            return

        before = disk_snapshot()

        status, body = http_post_image(f"{api}/api/chat/images?w=640&h=480", PNG)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (TypeError, ValueError):
            payload = {}
        image_id = str(payload.get("imageId") or "")
        report(
            f"POST картинки: {status}, id {image_id[:8]}, {payload.get('size')} байт",
            status == 200
            and len(image_id) == 32
            and payload.get("size") == len(PNG)
            and payload.get("mime") == "image/png",
        )

        status, headers, data = http_get(f"{api}/api/chat/images/{image_id}")
        report(
            f"GET картинки: {status}, {headers.get('content-type')}",
            status == 200 and data == PNG and headers.get("content-type") == "image/png",
        )
        report(
            "картинка не кэшируется и доступна с любого origin",
            headers.get("cache-control") == "no-store"
            and headers.get("access-control-allow-origin") == "*",
        )
        report(
            "картинка отдаётся без Content-Disposition (не «скачать файл»)",
            "content-disposition" not in headers,
        )

        status, headers, data = http_request(
            f"{api}/api/chat/images/{image_id}", "HEAD"
        )
        report(
            f"HEAD картинки: {status}, тело {len(data)} байт",
            status == 200
            and not data
            and headers.get("content-type") == "image/png",
        )

        status, body = http_post_image(f"{api}/api/chat/images", b"<html>no</html>")
        report(f"не картинка отклонена: HTTP {status}", status == 415)

        # Картинка с диска этого компьютера (перетаскивание из проводника в
        # окне программы): /api/chat/images/from-path только читает файл.
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "photo.png"
            source.write_bytes(PNG)
            status, headers, data = http_post_json(
                f"{api}/api/chat/images/from-path", {"path": str(source)}
            )
            report(
                f"from-path: картинка с диска отдана ({status}, {len(data)} байт, "
                f"{headers.get('content-type')})",
                status == 200
                and data == PNG
                and headers.get("content-type") == "image/png",
            )
            report(
                "from-path: без кэша, без «скачать файл», тип не угадывается",
                headers.get("cache-control") == "no-store"
                and headers.get("x-content-type-options") == "nosniff"
                and "content-disposition" not in headers,
            )

            text_file = Path(folder) / "notes.txt"
            text_file.write_text("просто текст", encoding="utf-8")
            status, _headers, _body = http_post_json(
                f"{api}/api/chat/images/from-path", {"path": str(text_file)}
            )
            report(f"from-path: не картинка отклонена: HTTP {status}", status == 415)

            status, _headers, _body = http_post_json(
                f"{api}/api/chat/images/from-path",
                {"path": str(Path(folder) / "нет-такого-файла.png")},
            )
            report(f"from-path: нет файла: HTTP {status}", status == 404)

            status, _headers, _body = http_post_json(
                f"{api}/api/chat/images/from-path", {"path": folder}
            )
            report(f"from-path: каталог вместо файла: HTTP {status}", status == 400)

            status, _headers, _body = http_post_json(
                f"{api}/api/chat/images/from-path", {"path": "   "}
            )
            report(f"from-path: пустой путь: HTTP {status}", status == 400)

            big = Path(folder) / "big.png"
            big.write_bytes(PNG + b"\x00" * 2048)
            limit_before = app_main.CHAT_IMAGE_LOCAL_MAX_BYTES
            app_main.CHAT_IMAGE_LOCAL_MAX_BYTES = 1024
            try:
                status, _headers, _body = http_post_json(
                    f"{api}/api/chat/images/from-path", {"path": str(big)}
                )
            finally:
                app_main.CHAT_IMAGE_LOCAL_MAX_BYTES = limit_before
            report(f"from-path: больше лимита отклонено: HTTP {status}", status == 413)

        huge = b"\x89PNG\r\n\x1a\n" + b"\x00" * (app_main.CHAT_IMAGE_MAX_BYTES + 1024)
        status, body = http_post_image(f"{api}/api/chat/images", huge)
        report(f"больше 6 МБ отклонено: HTTP {status}", status == 413)

        status, headers, data = http_get(f"{api}/api/chat/images/{'0' * 32}")
        report(f"неизвестный imageId: HTTP {status}", status == 404)
        status, headers, data = http_get(f"{api}/api/chat/images/not-an-id")
        report(f"мусорный imageId: HTTP {status}", status == 404)

        asyncio.run(ws_flow(app_port, api))

        after = disk_snapshot()
        added = sorted(set(after) - set(before))
        names = ", ".join(Path(item).name for item in added[:3])
        report(
            f"на диск хоста не записано байт (новых файлов: {len(added)}"
            + (f": {names}" if names else "")
            + ")",
            not added,
        )
        uploads = app_main.uploads_dir()
        report(
            "в uploads картинок нет",
            not uploads.exists() or not any(uploads.iterdir()),
        )
    finally:
        server.should_exit = True
        time.sleep(0.6)


def main() -> int:
    report(f"GarnyDS: картинки чата (скриншоты, Ctrl+V), версия {app_main.APP_VERSION}")
    static_checks()
    unit_checks()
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



