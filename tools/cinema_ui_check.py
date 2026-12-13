"""Проверка интерфейса «Кинозала» в headless Edge через CDP.

Сценарий: заходим в комнату (inCall), открываем кинозал, проверяем компактную
ленту участников, панель источника, разбор ссылок VK/Rutube/YouTube/HLS,
загрузку прямого видео через прокси и горячую клавишу K.

Запуск: python tools/cinema_ui_check.py
"""

from __future__ import annotations

import asyncio
import base64
import json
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
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

OUT = ROOT / "tools" / "cinema_ui_report.txt"
SHOT = ROOT / "tools" / "cinema_ui.png"
lines: list[str] = []
failed = 0


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


def page_socket(debug_port: int, app_port: int, timeout: float = 30.0) -> str:
    deadline = time.time() + timeout
    marker = "127.0.0.1:%s" % app_port
    list_url = "http://127.0.0.1:%s/json/list" % debug_port
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(list_url, timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") != "page":
                continue
            if marker not in str(target.get("url") or ""):
                continue
            if target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        time.sleep(0.3)
    raise RuntimeError("вкладка приложения не найдена в CDP")


async def wait_for(page: Page, expression: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.35)
    return False


async def check_ui(page: Page) -> None:
    await page.eval(
        "window.GarnyDS.state.inCall = true;"
        "window.GarnyDS.state.mode = 'host';"
        "document.getElementById('home-screen').classList.remove('is-active');"
        "document.getElementById('call-screen').classList.add('is-active'); true"
    )
    await page.eval("window.GarnyDS.openCinema(); true")
    await asyncio.sleep(0.5)

    opened = await page.eval(
        "document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    compact = await page.eval(
        "document.querySelector('.call-main').classList.contains('is-cinema')"
    )
    display = await page.eval(
        "getComputedStyle(document.getElementById('cinema-panel')).display"
    )
    flow = await page.eval(
        "getComputedStyle(document.getElementById('peer-grid')).gridAutoFlow"
    )
    active = await page.eval(
        "document.getElementById('cinema-toggle-btn').classList.contains('is-active')"
    )
    report(
        "кинозал открыт: панель=%s, display=%s, компактная лента=%s, кнопка активна=%s"
        % (opened, display, compact, active),
        bool(opened) and display == "flex" and bool(compact) and bool(active),
    )
    report("карточки участников выстроены в строку: grid-auto-flow=%s" % flow,
           flow == "column")

    controls = await page.eval(
        "(() => {"
        " const ids = ['cinema-url-input','cinema-load-btn','cinema-stop-btn',"
        " 'cinema-file-btn','cinema-fullscreen-btn','cinema-close-btn','cinema-video'];"
        " return ids.every((id) => !!document.getElementById(id));"
        "})()"
    )
    report("все элементы панели источника на месте", bool(controls))
    report(
        "подсказка про прямые ссылки содержит .m3u8",
        bool(await page.eval(
            "(document.getElementById('cinema-url-input').placeholder || '').includes('.m3u8')"
        )),
    )

    kinds = await page.eval(
        "(() => {"
        " const d = window.GarnyDS.detectCinemaSource;"
        " const out = {};"
        " out.mp4 = d('https://cdn.example.com/movie.mp4');"
        " out.token = d('https://cdn.example.com/stream?token=abc&expires=1');"
        " out.hls = d('https://cdn.example.com/live/index.m3u8?token=1');"
        " out.youtube = d('https://www.youtube.com/watch?v=dQw4w9WgXcQ');"
        " out.youtu = d('https://youtu.be/dQw4w9WgXcQ');"
        " out.rutube = d('https://rutube.ru/video/1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d/');"
        " out.vk = d('https://vk.com/video-220754053_456239017');"
        " return out;"
        "})()"
    ) or {}
    report("прямая ссылка .mp4 -> native video",
           (kinds.get("mp4") or {}).get("kind") == "video"
           and (kinds.get("mp4") or {}).get("provider") == "internet")
    report("поток без расширения с токеном -> native video",
           (kinds.get("token") or {}).get("kind") == "video"
           and "token=abc" in (kinds.get("token") or {}).get("url", ""))
    report("m3u8 -> hls",
           (kinds.get("hls") or {}).get("kind") == "hls")
    report("YouTube watch -> серверный разбор",
           (kinds.get("youtube") or {}).get("kind") == "video"
           and (kinds.get("youtube") or {}).get("provider") == "internet"
           and (kinds.get("youtube") or {}).get("title") == "YouTube")
    report("youtu.be -> серверный разбор",
           (kinds.get("youtu") or {}).get("kind") == "video"
           and (kinds.get("youtu") or {}).get("provider") == "internet")
    report("Rutube -> серверный разбор",
           (kinds.get("rutube") or {}).get("kind") == "video"
           and (kinds.get("rutube") or {}).get("provider") == "internet"
           and (kinds.get("rutube") or {}).get("title") == "Rutube")
    report("VK Видео -> серверный разбор",
           (kinds.get("vk") or {}).get("kind") == "video"
           and (kinds.get("vk") or {}).get("provider") == "internet"
           and (kinds.get("vk") or {}).get("title") == "VK Видео")

    target = "http://127.0.0.1:8001/movie.mp4"
    loaded = await page.eval(
        "window.GarnyDS.loadCinemaSource("
        "{kind:'video', provider:'local', url:%s, title:'Проверка'}, {})"
        % json.dumps(target)
    )
    await asyncio.sleep(0.6)
    video = await page.eval(
        "(() => { const v = document.getElementById('cinema-video');"
        " const src = window.GarnyDS.state.cinemaSource || {};"
        " return { hidden: v.hidden, attr: v.getAttribute('src') || '',"
        " kind: src.kind || '', url: src.url || '', title: src.title || '' }; })()"
    ) or {}
    report(
        "прямое http-видео открыто в <video> через прокси: src=%s"
        % (video.get("attr") or "-")[:70],
        bool(loaded)
        and video.get("hidden") is False
        and video.get("kind") == "video"
        and video.get("url") == target
        and "/api/media/proxy?src=" in (video.get("attr") or ""),
    )
    report(
        "название источника показано в шапке: %s"
        % (await page.eval("document.getElementById('cinema-now').textContent") or ""),
        (await page.eval("document.getElementById('cinema-now').textContent") or "")
        == "Проверка",
    )

    # Автозапуск со звуком запрещён: Chromium и WebView2 внутри приложения
    # разрешают play() со звуком только сразу после действия пользователя.
    # Кинозал обязан показать кнопку «Включить звук» и не обнулять громкость.
    await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " if (!window.__garnyRealPlay) { window.__garnyRealPlay = v.play.bind(v); }"
        " v.play = () => Promise.reject("
        "   Object.assign(new Error('blocked'), { name: 'NotAllowedError' }));"
        " window.GarnyDS.state.cinemaVolume = 0.7;"
        " window.GarnyDS.state.cinemaSource = {"
        "   kind: 'video', provider: 'local', fileId: '',"
        "   url: 'http://127.0.0.1:8001/movie.mp4', link: '', localUrl: '',"
        "   title: 'Проверка', transcode: false, duration: 0 };"
        " window.GarnyDS.tryPlayRemote(v);"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.7)
    blocked = await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " const button = document.getElementById('cinema-sound-btn');"
        " return { hidden: button.hidden, blocked: window.GarnyDS.cinemaSoundBlocked(),"
        "   volume: window.GarnyDS.state.cinemaVolume, muted: v.muted,"
        "   slider: document.getElementById('cinema-volume').value };"
        "})()"
    ) or {}
    report(
        "автозапуск без звука: кнопка видна, громкость цела "
        "(muted=%s, volume=%s, slider=%s)"
        % (blocked.get("muted"), blocked.get("volume"), blocked.get("slider")),
        blocked.get("hidden") is False
        and blocked.get("blocked") is True
        and blocked.get("muted") is True
        and abs(float(blocked.get("volume") or 0) - 0.7) < 0.01
        and abs(float(blocked.get("slider") or 0) - 0.7) < 0.01,
    )
    await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " if (window.__garnyRealPlay) { v.play = window.__garnyRealPlay; }"
        " document.getElementById('cinema-sound-btn').click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.6)
    enabled = await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " return { muted: v.muted, volume: v.volume,"
        "   hidden: document.getElementById('cinema-sound-btn').hidden,"
        "   blocked: window.GarnyDS.cinemaSoundBlocked() };"
        "})()"
    ) or {}
    report(
        "клик по кнопке вернул звук (muted=%s, volume=%s)"
        % (enabled.get("muted"), enabled.get("volume")),
        enabled.get("muted") is False
        and abs(float(enabled.get("volume") or 0) - 0.7) < 0.01
        and enabled.get("hidden") is True
        and enabled.get("blocked") is False,
    )

    await page.eval(
        "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', bubbles: true})); true"
    )
    await asyncio.sleep(0.4)
    closed = await page.eval(
        "!document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    await page.eval(
        "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', bubbles: true})); true"
    )
    await asyncio.sleep(0.4)
    reopened = await page.eval(
        "document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    report("горячая клавиша K сворачивает и открывает кинозал",
           bool(closed) and bool(reopened))

    shot = await page.send("Page.captureScreenshot", format="png")
    data = (shot or {}).get("data") or ""
    if data:
        SHOT.write_bytes(base64.b64decode(data))
        report("скриншот: %s" % SHOT, True)
    else:
        report("скриншот не получен", False)


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена")
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        ready = await page.wait_ready()
        report("страница готова: %s" % ready)
        if not ready:
            return False
        hook = await page.eval("typeof window.GarnyDS")
        report("window.GarnyDS: %s" % hook)
        if hook != "object":
            return False
        await check_ui(page)
    finally:
        await page.close()
    return failed == 0


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    edge = find_edge()
    if edge is None:
        report("Edge не найден", False)
        return 1
    report("браузер: %s" % edge)
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся", False)
        return 1
    report("сервер поднят на порту %s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cinema_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    report("браузер запущен, отладка на порту %s" % debug_port)
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        report("ошибка: %s: %s" % (type(exc).__name__, exc), False)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
    report("ИТОГ: " + ("ок" if ok else "ошибка"), ok)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
