"""Проверка «Кинозала» GarnyDS.

Что проверяется:
  * статика: локальный hls.js, поля «Кинозала» в index.html/app.js/styles.css;
  * раздатчик файлов: /media/<id> отдаёт видео с MIME и Range (206 Partial Content);
  * сервер комнаты: /api/media/proxy?src=... пробрасывает Range-запрос;
  * WebSocket: cinema_load / cinema_sync / cinema_stop рассылаются участникам,
    а новый участник получает текущий фильм в welcome (позднее подключение);
  * фильм с диска включает только хост комнаты: проверяются запреты в app.js
    (cinemaCanPickFile) и в main.py (объявление фильма и cinema_load гостя);
  * поток перекодирования (MKV) у зрителя идёт через его /api/media/proxy и
    тянется с сервера хоста: свой /api/cinema/stream у зрителя отвечает 404,
    потому что файла на его компьютере нет.

Запуск: python tools/cinema_check.py
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "cinema_report.txt"
REPORT: List[str] = []
FAILED = 0


def report(text: str, ok: Optional[bool] = None) -> bool:
    global FAILED
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + text
    REPORT.append(line)
    print(line, flush=True)
    if ok is False:
        FAILED += 1
    return bool(ok)


# ------------------------------- статика ---------------------------------- #
def static_checks() -> None:
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    hls = ROOT / "app" / "static" / "vendor" / "hls" / "hls.min.js"

    size = hls.stat().st_size if hls.is_file() else 0
    report(f"hls.min.js: {'есть, ' + str(size) + ' байт' if size else 'ОТСУТСТВУЕТ'}",
           size > 100_000)
    for needle, name in (
        ("cinema-toggle-btn", "index.html: кнопка «Кинозал»"),
        ("cinema-panel", "index.html: панель кинозала"),
        ("cinema-video", "index.html: <video> плеер"),
        ("cinema-url-input", "index.html: поле ссылки на видео"),
        ("cinema-load-btn", "index.html: кнопка «Включить для всех»"),
        ("cinema-stop-btn", "index.html: кнопка «Завершить просмотр»"),
        ("cinema-file-input", "index.html: выбор файла с ПК"),
        ("cinema-waiting", "index.html: экран ожидания потока"),
        ("cinema-sound-btn", "index.html: кнопка «Включить звук»"),
        ("cinema-volume", "index.html: громкость фильма"),
        ("cinema-catalog-btn", "index.html: кнопка «Каталог»"),
        ("cinema-catalog-input", "index.html: поиск по онлайн-каталогу"),
        ("cinema-catalog-grid", "index.html: сетка фильмов каталога"),
        ("/static/vendor/hls/hls.min.js", "index.html: локальный hls.js"),
    ):
        report(f"{name}: {'есть' if needle in html else 'ОТСУТСТВУЕТ'}", needle in html)

    for needle, name in (
        ("cinemaApplyUntil", "app.js: защита от эха"),
        ('type: "cinema_sync"', "app.js: отправка cinema_sync"),
        ("CINEMA_DRIFT_LIMIT = 1.5", "app.js: порог рассинхрона 1.5 с"),
        ("CINEMA_INTERNET_DRIFT_LIMIT = 0.5", "app.js: жёсткая сверка интернет-потока"),
        ("CINEMA_HEARTBEAT_INTERVAL = 2000", "app.js: heartbeat ведущего раз в 2 с"),
        ("CINEMA_CHECK_INTERVAL = 4000", "app.js: сверка раз в 4 с"),
        ("/api/cinema/resolve", "app.js: разбор ссылки на сервере"),
        ("/api/cinema/proxy", "app.js: поток через прокси комнаты"),
        ("/api/media/proxy", "app.js: прокси http-видео"),
        ("function resolveCinemaStream", "app.js: серверный разбор ссылки"),
        ("function updateCinemaRoleUi", "app.js: роли ведущего и зрителя"),
        ("function cinemaCanPickFile", "app.js: фильм с диска только у хоста"),
        ("function cinemaStreamOwnServer", "app.js: поток транскода идёт с сервера комнаты"),
        ("cinemaPlayableUrl(roomUrl(path))", "app.js: адрес транскода от сервера комнаты"),
        ('"Хост комнаты не смог отдать поток', "app.js: подсказка зрителю при отказе хоста"),
        ("function syncCinemaSoundUi", "app.js: кнопка «Включить звук» в кинозале"),
        ("function cinemaEnableSound", "app.js: звук включается действием пользователя"),
        ("function finishCinemaViewing", "app.js: завершение просмотра"),
        ("function startCinemaHeartbeat", "app.js: heartbeat ведущего"),
        ("/api/cinema/catalog/search", "app.js: поиск по онлайн-каталогу"),
        ("/api/cinema/catalog/play", "app.js: поток из онлайн-каталога"),
        ("/api/cinema/poster", "app.js: афиши через сервер комнаты"),
        ("function cinemaCatalogSearch", "app.js: поиск каталога"),
        ("function cinemaCatalogStart", "app.js: включение фильма из каталога"),
        ("set_fullscreen", "app.js: нативный полный экран окна"),
    ):
        report(f"{name}: {'есть' if needle in js else 'ОТСУТСТВУЕТ'}", needle in js)

    report("styles.css: .call-main.is-cinema .peer-grid",
           ".call-main.is-cinema .peer-grid" in css)
    report("styles.css: .cinema-panel.is-fullscreen",
           ".cinema-panel.is-fullscreen" in css)
    report("styles.css: .cinema-flash", ".cinema-flash" in css)
    report("styles.css: .cinema-sound-btn", ".cinema-sound-btn" in css)
    report("styles.css: .cinema-waiting", ".cinema-waiting" in css)
    report("styles.css: body.is-cinema-fullscreen", "body.is-cinema-fullscreen" in css)
    report("styles.css: .cinema-catalog", ".cinema-catalog" in css)
    report("styles.css: .cinema-card", ".cinema-card" in css)
    report("styles.css: .cinema-chip", ".cinema-chip" in css)

    for needle, name in (
        ('@app.get("/media/{file_id}")', "main.py: /media/<id>"),
        ("share_media", "main.py: Range-раздача видео"),
        ('@app.api_route("/api/media/proxy"', "main.py: /api/media/proxy"),
        ('@app.api_route("/api/cinema/resolve"', "main.py: /api/cinema/resolve"),
        ('@app.api_route("/api/cinema/proxy"', "main.py: /api/cinema/proxy"),
        ('@app.get("/api/cinema/catalog/sources")', "main.py: /api/cinema/catalog/sources"),
        ('@app.get("/api/cinema/catalog/search")', "main.py: /api/cinema/catalog/search"),
        ('@app.post("/api/cinema/catalog/play")', "main.py: /api/cinema/catalog/play"),
        ('@app.api_route("/api/cinema/poster"', "main.py: /api/cinema/poster"),
        ("def set_cinema", "main.py: память кинозала"),
        ("def clear_cinema_leader", "main.py: выход ведущего снимает фильм"),
        ("def cinema_rewrite_manifest", "main.py: переписывание HLS через прокси"),
        ("CINEMA_USER_AGENT", "main.py: User-Agent для CDN"),
        ("def set_fullscreen", "main.py: нативный полный экран окна"),
        ('"cinema": room.cinema_now()', "main.py: фильм в welcome"),
        ('if kind == "cinema" and not is_host', "main.py: фильм гостя не объявляется"),
        ("фильм с диска гостя не включён", "main.py: cinema_load гостя отклоняется"),
    ):
        report(f"{name}: {'есть' if needle in server else 'ОТСУТСТВУЕТ'}", needle in server)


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


def start_uvicorn(app: Any, port: int, host: str = "127.0.0.1") -> Any:
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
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


def lan_address() -> str:
    """Адрес этого компьютера в локальной сети: по нему гость не «хост»."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            return str(probe.getsockname()[0])
    except OSError:
        return ""


def http_get(
    url: str, headers: Optional[Dict[str, str]] = None
) -> Tuple[int, Dict[str, str], bytes]:
    """GET с нормализованными (нижний регистр) заголовками ответа."""
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            normalized = {name.lower(): value for name, value in response.headers.items()}
            return int(response.status), normalized, response.read()
    except urllib.error.HTTPError as exc:
        normalized = {name.lower(): value for name, value in (exc.headers or {}).items()}
        return int(exc.code), normalized, exc.read()


# ------------------------------- серверные -------------------------------- #
def run_server_checks() -> None:
    registry = app_main.FileRegistry()
    data = bytes(range(256)) * 400  # 102400 байт
    tempdir = tempfile.mkdtemp(prefix="garnyds-cinema-")
    media_path = Path(tempdir) / "movie.mp4"
    media_path.write_bytes(data)
    entry = registry.register(str(media_path), "movie.mp4")
    file_id = entry["id"]

    share_port = free_port()
    share_server = start_uvicorn(app_main.create_share_app(registry), share_port)
    app_port = free_port()
    app = app_main.create_app(
        host_port=app_port,
        host_mode=True,
        registry=registry,
        share_port=share_port,
    )
    app_server = start_uvicorn(app, app_port, host="0.0.0.0")

    try:
        share_ready = wait_port(share_port)
        app_ready = wait_port(app_port)
        report(f"раздатчик файлов слушает 127.0.0.1:{share_port}", share_ready)
        report(f"сервер комнаты слушает 127.0.0.1:{app_port}", app_ready)
        if not (share_ready and app_ready):
            return

        media_url = f"http://127.0.0.1:{share_port}/media/{file_id}"
        status, headers, body = http_get(media_url)
        content_type = headers.get("content-type", "")
        report(
            f"/media: {status} {content_type} {len(body)} байт",
            status == 200 and content_type.startswith("video/mp4") and body == data,
        )
        report(
            f"/media: Accept-Ranges={headers.get('accept-ranges', '-')}",
            headers.get("accept-ranges", "").lower() == "bytes",
        )

        status, headers, body = http_get(media_url, {"Range": "bytes=100-199"})
        content_range = headers.get("content-range", "")
        report(
            f"Range /media: {status} {content_range} {len(body)} байт",
            status == 206
            and body == data[100:200]
            and content_range == f"bytes 100-199/{len(data)}",
        )

        quoted = urllib.parse.quote(media_url, safe="")
        proxy_url = f"http://127.0.0.1:{app_port}/api/media/proxy?src={quoted}"
        status, headers, body = http_get(proxy_url, {"Range": "bytes=200-299"})
        content_range = headers.get("content-range", "")
        report(
            f"прокси Range: {status} {content_range} {len(body)} байт",
            status == 206
            and body == data[200:300]
            and content_range == f"bytes 200-299/{len(data)}",
        )
        status, headers, body = http_get(proxy_url)
        report(
            f"прокси целиком: {status} {len(body)} байт, {headers.get('content-type', '-')}",
            status == 200 and body == data,
        )

        resolve_url = (
            f"http://127.0.0.1:{app_port}/api/cinema/resolve"
            f"?url={urllib.parse.quote(media_url, safe='')}"
        )
        try:
            resolve_status, _resolve_headers, resolve_body = http_get(resolve_url)
            resolved = json.loads(resolve_body.decode("utf-8", "replace"))
        except (urllib.error.URLError, ValueError) as exc:  # noqa: BLE001
            resolve_status, resolved = 0, {}
            report(f"разбор ссылки: ошибка {exc}", False)
        report(
            "разбор ссылки кинозала: прямая .mp4 отдаётся как есть",
            resolve_status == 200
            and resolved.get("ok") is True
            and resolved.get("provider") == "internet"
            and resolved.get("url") == media_url,
        )

        asyncio.run(ws_flow(app_port))
        asyncio.run(ws_guest_restrictions(app_port, lan_address()))
    finally:
        for server in (app_server, share_server):
            server.should_exit = True
        time.sleep(0.6)
        try:
            media_path.unlink(missing_ok=True)
            Path(tempdir).rmdir()
        except OSError:
            pass


# ------------------- поток кинозала через прокси зрителя ------------------ #
def make_test_mkv(folder: Path, ffmpeg: str) -> Optional[Path]:
    """Короткий MKV (MPEG-4 + AAC) — такой файл браузер сам не проиграет.

    Возвращает путь к файлу или None, если ffmpeg не смог его записать.
    """
    import subprocess

    target = folder / "sample.mkv"
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=320x240:rate=15:duration=3",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=3",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        "-shortest",
        str(target),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=60,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
    except Exception as exc:  # noqa: BLE001
        report(f"тестовый MKV: ffmpeg не запустился ({exc})", None)
        return None
    if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        error = (result.stderr or b"").decode("utf-8", "replace").strip()
        report(f"тестовый MKV не создан: {error or result.returncode}", None)
        return None
    return target


def guest_transcode_proxy_check() -> None:
    """Зритель получает поток перекодирования с сервера хоста.

    Сервер A — компьютер хоста: фильм лежит в его реестре, ffmpeg запускается
    там. Сервер B — компьютер зрителя: файла нет, поэтому прямой запрос
    /api/cinema/stream вернёт 404 — именно этот адрес и уходил зрителю раньше
    (относительный путь), из-за чего MKV не играл вовсе. Верный путь:
    B/api/media/proxy?src=<A>/api/cinema/stream?... тянет поток у сервера A.
    """
    transcode = getattr(app_main, "cinema_transcode", None)
    ffmpeg = transcode.find_ffmpeg() if transcode is not None else ""
    if not ffmpeg:
        report(
            "поток перекодирования зрителю: нет cinema_transcode/ffmpeg, проверка пропущена",
            None,
        )
        return

    tempdir = Path(tempfile.mkdtemp(prefix="garnyds-cinema-mkv-"))
    movie = make_test_mkv(tempdir, ffmpeg)
    if movie is None:
        return

    host_registry = app_main.FileRegistry()
    entry = host_registry.register(str(movie), movie.name)
    file_id = str(entry["id"])

    host_port = free_port()
    host_share_port = free_port()
    host_share = start_uvicorn(
        app_main.create_share_app(host_registry), host_share_port
    )
    host_app = app_main.create_app(
        host_port=host_port,
        host_mode=True,
        registry=host_registry,
        share_port=host_share_port,
    )
    host_server = start_uvicorn(host_app, host_port)

    guest_registry = app_main.FileRegistry()
    guest_port = free_port()
    guest_share_port = free_port()
    guest_app = app_main.create_app(
        host_port=guest_port,
        host_mode=False,
        registry=guest_registry,
        share_port=guest_share_port,
    )
    guest_server = start_uvicorn(guest_app, guest_port)

    try:
        host_ready = wait_port(host_port)
        guest_ready = wait_port(guest_port)
        report(f"хост слушает 127.0.0.1:{host_port}", host_ready)
        report(f"зритель слушает 127.0.0.1:{guest_port}", guest_ready)
        if not (host_ready and guest_ready):
            return

        query = f"/api/cinema/stream?fileId={file_id}&start=0.0&sid=checker1"

        status, headers, body = http_get(f"http://127.0.0.1:{guest_port}{query}")
        report(
            f"зритель: свой /api/cinema/stream -> {status} (файла на его диске нет)",
            status in (404, 409),
        )

        source = f"http://127.0.0.1:{host_port}{query}"
        proxy_url = (
            f"http://127.0.0.1:{guest_port}/api/media/proxy"
            f"?src={urllib.parse.quote(source, safe='')}"
        )
        status, headers, body = http_get(proxy_url)
        content_type = headers.get("content-type", "")
        head = body[:64]
        report(
            f"зритель: прокси -> {status} {content_type} {len(body)} байт",
            status == 200
            and content_type.startswith("video/mp4")
            and len(body) > 100_000
            and (b"ftyp" in head or b"moof" in head),
        )
    finally:
        for server in (guest_server, host_server, host_share):
            server.should_exit = True
        time.sleep(0.6)
        try:
            movie.unlink(missing_ok=True)
            tempdir.rmdir()
        except OSError:
            pass


# ------------------------------- WebSocket -------------------------------- #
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

async def ws_flow(port: int) -> None:
    import websockets

    url = f"ws://127.0.0.1:{port}/ws"
    host = await websockets.connect(f"{url}?name=%D0%90%D0%BD%D1%8F")
    welcome_host = json.loads(await asyncio.wait_for(host.recv(), timeout=10))
    report(
        "welcome хоста: cinema пуст",
        welcome_host.get("type") == "welcome" and not welcome_host.get("cinema"),
    )
    guest = await websockets.connect(f"{url}?name=%D0%91%D0%BE%D1%80%D0%B8%D1%81")
    welcome_guest = json.loads(await asyncio.wait_for(guest.recv(), timeout=10))
    report(
        "welcome гостя получен",
        welcome_guest.get("type") == "welcome" and bool(welcome_guest.get("peerId")),
    )

    source = {
        "kind": "video",
        "provider": "",
        "url": "http://127.0.0.1:9/movie.mp4",
        "title": "Тестовый фильм",
    }
    await host.send(
        json.dumps(
            {"type": "cinema_load", "source": source, "time": 7.5, "paused": False}
        )
    )
    loaded = await recv_type(guest, "cinema_load")
    report(
        "гость получил cinema_load от хоста",
        bool(loaded)
        and loaded.get("fromName") == "Аня"
        and loaded.get("from") == welcome_host.get("peerId")
        and loaded.get("source", {}).get("url") == source["url"]
        and abs(float(loaded.get("time") or 0) - 7.5) < 0.01,
    )

    await host.send(
        json.dumps(
            {"type": "cinema_sync", "action": "pause", "time": 12.5, "paused": True}
        )
    )
    paused = await recv_type(guest, "cinema_sync")
    report(
        "гость получил cinema_sync (пауза 12.5 с)",
        bool(paused)
        and paused.get("action") == "pause"
        and paused.get("from") == welcome_host.get("peerId")
        and paused.get("paused") is True
        and abs(float(paused.get("time") or 0) - 12.5) < 0.01,
    )

    late = await websockets.connect(f"{url}?name=%D0%92%D0%B5%D1%80%D0%B0")
    welcome_late = json.loads(await asyncio.wait_for(late.recv(), timeout=10))
    cinema = welcome_late.get("cinema") or {}
    report(
        "поздний участник получил фильм в welcome (12.5 с, пауза)",
        welcome_late.get("type") == "welcome"
        and cinema.get("url") == source["url"]
        and cinema.get("title") == "Тестовый фильм"
        and cinema.get("paused") is True
        and abs(float(cinema.get("time") or 0) - 12.5) < 0.01,
    )

    # Интернет-поток: управляет только тот, кто его открыл.
    internet = {
        "kind": "video",
        "provider": "internet",
        "url": "http://127.0.0.1:9/stream.mp4",
        "link": "https://example.com/watch/1",
        "title": "Интернет-поток",
    }
    await host.send(
        json.dumps(
            {"type": "cinema_load", "source": internet, "time": 30.0, "paused": False}
        )
    )
    stream = await recv_type(guest, "cinema_load")
    report(
        "гость получил cinema_load (интернет-поток)",
        bool(stream)
        and stream.get("source", {}).get("provider") == "internet"
        and stream.get("source", {}).get("url") == internet["url"]
        and stream.get("from") == welcome_host.get("peerId"),
    )

    late_stream = await websockets.connect(f"{url}?name=%D0%94%D0%B0%D1%88%D0%B0")
    welcome_stream = json.loads(await asyncio.wait_for(late_stream.recv(), timeout=10))
    leader_cinema = welcome_stream.get("cinema") or {}
    report(
        "поздний участник видит ведущего в welcome (fromId)",
        welcome_stream.get("type") == "welcome"
        and leader_cinema.get("provider") == "internet"
        and leader_cinema.get("fromId") == welcome_host.get("peerId"),
    )

    await guest.send(
        json.dumps({"type": "cinema_sync", "action": "seek", "time": 5.0, "paused": True})
    )
    report(
        "команда зрителя не рассылается (управляет ведущий)",
        await recv_type(host, "cinema_sync", timeout=1.5) is None,
    )
    await guest.send(json.dumps({"type": "cinema_stop"}))
    report(
        "cinema_stop от зрителя не рассылается",
        await recv_type(host, "cinema_stop", timeout=1.5) is None,
    )

    await host.send(
        json.dumps(
            {"type": "cinema_sync", "action": "pause", "time": 42.5, "paused": True}
        )
    )
    paused_stream = await recv_type(guest, "cinema_sync")
    report(
        "пауза ведущего дошла до зрителя (42.5 с)",
        bool(paused_stream)
        and paused_stream.get("paused") is True
        and abs(float(paused_stream.get("time") or 0) - 42.5) < 0.01,
    )

    await host.send(json.dumps({"type": "cinema_stop"}))
    stopped = await recv_type(guest, "cinema_stop")
    report("гость получил cinema_stop", bool(stopped))

    last = await websockets.connect(f"{url}?name=%D0%93%D0%BB%D0%B5%D0%B1")
    welcome_last = json.loads(await asyncio.wait_for(last.recv(), timeout=10))
    report(
        "после cinema_stop фильм в welcome отсутствует",
        welcome_last.get("type") == "welcome" and not welcome_last.get("cinema"),
    )

    # Ведущий вышел из комнаты: фильм снимается, зрители получают стоп.
    await host.send(
        json.dumps(
            {"type": "cinema_load", "source": internet, "time": 3.0, "paused": False}
        )
    )
    report("фильм снова включён для проверки выхода", bool(await recv_type(guest, "cinema_load")))
    await host.close()
    leader_gone = await recv_type(guest, "cinema_stop", timeout=6.0)
    report(
        "выход ведущего останавливает фильм у зрителей",
        bool(leader_gone) and leader_gone.get("reason") == "leader-left",
    )

    for socket in (last, late_stream, late, guest):
        await socket.close()


async def ws_guest_restrictions(port: int, lan: str) -> None:
    """Гость по сети не включает фильм с диска: сервер читает только свой диск.

    Проверка идёт по сетевому адресу компьютера: для сервера «хост» — это
    подключение с localhost, поэтому такой гость получает настоящую роль гостя.
    Если Windows не пускает соединение по LAN (брандмауэр), проверка
    пропускается, а не падает.
    """
    import websockets

    if not lan or lan.startswith("127."):
        report("фильм гостя: сетевой адрес не найден, проверка пропущена", None)
        return

    local = f"ws://127.0.0.1:{port}/ws"
    remote = f"ws://{lan}:{port}/ws"
    host = await websockets.connect(f"{local}?name=%D0%A5%D0%BE%D1%81%D1%82")
    welcome_host = json.loads(await asyncio.wait_for(host.recv(), timeout=10))
    guest = None
    try:
        try:
            guest = await asyncio.wait_for(websockets.connect(remote), timeout=6)
        except (OSError, asyncio.TimeoutError) as exc:  # noqa: BLE001
            report(f"фильм гостя: {lan} недоступен ({exc}), проверка пропущена", None)
            return
        welcome_guest = json.loads(await asyncio.wait_for(guest.recv(), timeout=10))
        report(
            "гость по сети не считается хостом",
            welcome_guest.get("type") == "welcome"
            and welcome_guest.get("isHost") is False,
        )

        local_file = {
            "kind": "video",
            "provider": "room",
            "fileId": "abcdef1234567890",
            "url": "/api/files/abcdef1234567890/stream",
            "title": "Фильм гостя",
        }
        await guest.send(
            json.dumps(
                {
                    "type": "cinema_load",
                    "source": local_file,
                    "time": 0.0,
                    "paused": False,
                }
            )
        )
        report(
            "фильм с диска гостя не включается",
            await recv_type(host, "cinema_load", timeout=1.5) is None,
        )

        stream = {
            "kind": "video",
            "provider": "internet",
            "url": "http://127.0.0.1:9/stream.mp4",
            "title": "Интернет-поток гостя",
        }
        await guest.send(
            json.dumps(
                {
                    "type": "cinema_load",
                    "source": stream,
                    "time": 0.0,
                    "paused": False,
                }
            )
        )
        loaded = await recv_type(host, "cinema_load", timeout=6.0)
        report(
            "ссылку на видео гость по-прежнему включает",
            bool(loaded)
            and loaded.get("source", {}).get("provider") == "internet"
            and loaded.get("from") == welcome_guest.get("peerId")
            and welcome_host.get("type") == "welcome",
        )
    finally:
        if guest is not None:
            await guest.close()
        await host.close()


# ---------------------------------- итог ---------------------------------- #
def main() -> int:
    report("=== Проверка «Кинозала» GarnyDS ===")
    try:
        static_checks()
        run_server_checks()
        guest_transcode_proxy_check()
    except Exception as exc:  # noqa: BLE001
        # Проверка не должна терять отчёт: печатаем причину и всё равно пишем итог.
        report(f"проверка прервана ошибкой: {exc}", False)
        traceback.print_exc()
    finally:
        summary = "все проверки пройдены" if not FAILED else f"ошибок: {FAILED}"
        report(f"=== ИТОГ: {summary} ===", FAILED == 0)
        try:
            OUT.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
        except OSError:
            pass
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

