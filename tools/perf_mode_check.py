"""Проверка режима экономии ресурсов GarnyDS.

Что проверяется:
  1. Статика интерфейса и сервера: кнопка «Экономия», тумблер авто-режима,
     ленивый hls.js, CSS-режим html.perf-throttle, параметры сборки.
  2. Обнаружение игры: процесс из списка включает режим, браузер и сам GarnyDS
     — нет, полноэкранное окно считается игрой, результат кэшируется.
  3. Статика сервера: gzip для app.js/styles.css с кэшем по mtime+size,
     immutable-кэш для /static/vendor/*.
  4. Живой сервер: GET /api/perf/game-mode отдаёт active/game/auto,
     /static/app.js приходит сжатым и разворачивается в исходный файл.
  5. Профиль WebView2: крэш-дампы удаляются, файлы настроек профиля остаются.

Запуск: python tools/perf_mode_check.py
"""

from __future__ import annotations

import gzip
import json
import os
import ssl
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

# Данные программы (config.json, журнал, сертификаты) — во временном каталоге:
# проверка не трогает настройки пользователя.
SANDBOX = Path(tempfile.mkdtemp(prefix="garnyds_perf_"))
os.environ["APPDATA"] = str(SANDBOX)
os.environ.pop("GARNYDS_DATA_DIR", None)

import main as app_main  # noqa: E402

from e2e_call import free_port, wait_port  # noqa: E402

OUT = ROOT / "tools" / "perf_report.txt"
REPORT: List[str] = []
FAILED = 0
SSL_CTX = ssl._create_unverified_context()


def report(text: str, ok: Optional[bool] = None) -> bool:
    global FAILED
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + text
    REPORT.append(line)
    print(line, flush=True)
    if ok is False:
        FAILED += 1
    return bool(ok)


def read_text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")



# ------------------------------- статика ---------------------------------- #
def static_checks() -> bool:
    report("--- 1. Статика интерфейса и сервера ---")
    html = read_text("app/static/index.html")
    js = read_text("app/static/app.js")
    css = read_text("app/static/styles.css")
    server = read_text("app/main.py")
    spec = read_text("GarnyDS.spec")
    ok = True

    for needle, title in (
        ('id="perf-btn"', "index.html: кнопка «Экономия» в комнате"),
        ('id="perf-text"', "index.html: подпись кнопки экономии"),
        ('id="perf-auto-input"', "index.html: тумблер авто-режима"),
        ('<meta name="hls-src"', "index.html: адрес hls.js в meta"),
        ("Экономия ресурсов", "index.html: спойлер настроек экономии"),
    ):
        ok = report(
            f"{title}: {'есть' if needle in html else 'ОТСУТСТВУЕТ'}", needle in html
        ) and ok

    eager = '<script src="/static/vendor/hls/hls.min.js"></script>' in html
    ok = report(
        "index.html: hls.js грузится только при первом HLS-фильме"
        if not eager
        else "index.html: hls.js всё ещё подключён в разметке (415 КБ на старте)",
        not eager,
    ) and ok

    for needle, title in (
        ("PERF_POLL_INTERVAL = 10000", "app.js: опрос игры раз в 10 с"),
        ("PERF_CHAT_LIMIT = 300", "app.js: потолок сообщений в DOM"),
        ("PERF_VIDEO_BITRATE = 150000", "app.js: 150 кбит/с в экономии"),
        ("PERF_VIDEO_FPS = 5", "app.js: 5 кадров в экономии"),
        ("PERF_VIDEO_SCALE = 4", "app.js: уменьшенный кадр в экономии"),
        ("METER_FRAME_MS = 80", "app.js: метраж ~12 раз в секунду"),
        ("function ensureHlsLibrary", "app.js: ленивая загрузка hls.js"),
        ("function perfDropCamera", "app.js: камера отпускается в экономии"),
        ("function applyPerfMode", "app.js: включение режима экономии"),
        ("function resetPerfMode", "app.js: выключение режима экономии"),
        ("function perfTick", "app.js: один опрос состояния игры"),
        ("function togglePerfMode", "app.js: ручное переключение"),
        ('type: "perf"', "app.js: отправка своего уровня экономии"),
        ('case "perf"', "app.js: приём уровня экономии соседа"),
        ("perf-throttle", "app.js: класс режима на <html>"),
    ):
        ok = report(f"{title}: {'есть' if needle in js else 'ОТСУТСТВУЕТ'}", needle in js) and ok

    for needle, title in (
        (".perf-pill", "styles.css: кнопка экономии"),
        (".perf-toggle", "styles.css: тумблер авто-режима"),
        ("html.perf-throttle", "styles.css: режим без анимаций и размытия"),
        ("contain: layout paint", "styles.css: ограничение перерисовки панелей"),
    ):
        ok = report(f"{title}: {'есть' if needle in css else 'ОТСУТСТВУЕТ'}", needle in css) and ok

    for needle, title in (
        ("GAME_PROCESS_HINTS", "main.py: список игровых процессов"),
        ("IGNORED_PROCESS_HINTS", "main.py: чёрный список (браузер, IDE)"),
        ("_GAME_PROBE_TTL = 5.0", "main.py: кэш опроса игры 5 с"),
        ("def detect_game_mode", "main.py: определение игры"),
        ('"/api/perf/game-mode"', "main.py: эндпоинт состояния игры"),
        ("def game_mode", "main.py: мост pywebview"),
        ("def set_perf_auto", "main.py: сохранение выбора авто-режима"),
        ("def perf_settings", "main.py: чтение настроек экономии"),
        ("def static_gzip_payload", "main.py: gzip статики с кэшем"),
        ("def static_cache_control", "main.py: заголовки кэша статики"),
        ("def trim_webview_cache", "main.py: очистка профиля WebView2"),
        ("WEBVIEW_CACHE_LIMIT_BYTES", "main.py: лимит дискового кэша"),
        ("LOG_MAX_BYTES = 2 * 1024 * 1024", "main.py: ротация журнала 2 МБ"),
        ("--disk-cache-size=67108864", "main.py: дисковый кэш Edge 64 МБ"),
        ("--js-flags=--max-old-space-size=512", "main.py: куча JS 512 МБ"),
    ):
        ok = report(
            f"{title}: {'есть' if needle in server else 'ОТСУТСТВУЕТ'}", needle in server
        ) and ok

    for needle, title in (
        ("optimize=1", "GarnyDS.spec: optimize=1 (без докстрингов и assert)"),
        ("upx=False", "GarnyDS.spec: без UPX (быстрый запуск)"),
    ):
        ok = report(
            f"{title}: {'есть' if needle in spec else 'ОТСУТСТВУЕТ'}", needle in spec
        ) and ok

    # Сервер не фильтрует типы сигналов по белому списку: всё, чего нет в
    # RESERVED_SIGNALS, уходит соседям. Если "perf" попадёт в служебные,
    # уровень экономии перестанет доходить до собеседников.
    ok = report(
        "main.py: сигнал perf ретранслируется соседям (не служебный): %s"
        % ("perf" not in app_main.RESERVED_SIGNALS),
        "perf" not in app_main.RESERVED_SIGNALS,
    ) and ok

    return ok



# --------------------------- обнаружение игры ------------------------------ #
def detection_checks() -> bool:
    report("--- 2. Определение игры (WinAPI подменён) ---")
    saved_process = app_main._win_foreground_process
    saved_fullscreen = app_main._win_foreground_fullscreen
    saved_config = app_main.load_config
    saved_cache = dict(app_main._game_probe_cache)
    ok = True
    try:
        app_main.load_config = lambda: {  # type: ignore[assignment]
            "perf_auto": True,
            "perf_games": ["MyGame"],
            "perf_ignore": [],
        }
        app_main._win_foreground_fullscreen = lambda: False  # type: ignore[assignment]

        def probe(process: str, title: str = "") -> None:
            app_main._game_probe_cache["stamp"] = 0.0
            app_main._game_probe_cache["value"] = {}
            app_main._win_foreground_process = lambda: (process, title)  # type: ignore[assignment]

        probe("cs2.exe", "Counter-Strike 2")
        info = app_main.detect_game_mode(True)
        ok = report(
            "игра из списка включает режим: %s (%s)"
            % (info.get("game"), info.get("reason")),
            info.get("active") is True and info.get("reason") == "process",
        ) and ok
        ok = report(
            "имя игры без расширения: %r" % info.get("game"),
            info.get("game") == "cs2",
        ) and ok

        # Пока жив кэш (5 с), повторный вызов не пересчитывает окно.
        app_main._win_foreground_process = lambda: ("explorer.exe", "")  # type: ignore[assignment]
        cached = app_main.detect_game_mode(False)
        ok = report(
            "результат кэшируется (WinAPI не дёргается повторно)",
            cached.get("active") is True,
        ) and ok

        forced = app_main.detect_game_mode(True)
        ok = report(
            "принудительная проверка: проводник — не игра",
            forced.get("active") is False,
        ) and ok

        probe("unknown.exe", "Some Window")
        app_main._win_foreground_fullscreen = lambda: True  # type: ignore[assignment]
        full = app_main.detect_game_mode(True)
        ok = report(
            "полноэкранное окно считается игрой: reason=%s" % full.get("reason"),
            full.get("active") is True and full.get("reason") == "fullscreen",
        ) and ok

        probe("MyGame.exe", "Своя игра")
        app_main._win_foreground_fullscreen = lambda: False  # type: ignore[assignment]
        custom = app_main.detect_game_mode(True)
        ok = report(
            "дополнительная игра из config.json: %s" % custom.get("process"),
            custom.get("active") is True and custom.get("game") == "MyGame",
        ) and ok

        ok = report(
            "perf_auto из config.json попадает в ответ",
            custom.get("auto") is True,
        ) and ok
    finally:
        app_main._win_foreground_process = saved_process  # type: ignore[assignment]
        app_main._win_foreground_fullscreen = saved_fullscreen  # type: ignore[assignment]
        app_main.load_config = saved_config  # type: ignore[assignment]
        app_main._game_probe_cache.clear()
        app_main._game_probe_cache.update(saved_cache)
    return ok


# ------------------------------ gzip статики ------------------------------- #
def gzip_checks() -> bool:
    report("--- 3. Сжатие и кэш статики ---")
    ok = True
    for name in ("app.js", "styles.css"):
        path = "/static/" + name
        payload = app_main.static_gzip_payload(path)
        if payload is None:
            ok = report(f"{name}: gzip не подготовлен", False) and ok
            continue
        media_type, packed = payload
        raw = (ROOT / "app" / "static" / name).read_bytes()
        unpacked = gzip.decompress(packed)
        ok = report(
            "%s: gzip %d -> %d байт (%s)" % (name, len(raw), len(packed), media_type),
            unpacked == raw and len(packed) < len(raw),
        ) and ok

    started = time.perf_counter()
    app_main.static_gzip_payload("/static/app.js")
    cached_ms = (time.perf_counter() - started) * 1000
    ok = report(
        "повторный запрос отдаётся из кэша: %.2f мс" % cached_ms,
        cached_ms < 20.0,
    ) and ok

    vendor = app_main.static_cache_control("/static/vendor/hls/hls.min.js")
    ok = report("вендорная статика кэшируется на год: %s" % vendor, "immutable" in vendor) and ok
    plain = app_main.static_cache_control("/static/app.js")
    ok = report(
        "обычная статика кэшируется на сутки: %s" % plain,
        plain == "public, max-age=86400",
    ) and ok
    ok = report(
        "wasm и картинки не сжимаются",
        app_main.static_gzip_payload("/static/vendor/rnnoise/rnnoise.wasm") is None
        and app_main.static_gzip_payload("/static/icon.png") is None,
    ) and ok
    return ok


# --------------------------- профиль WebView2 ------------------------------ #
def webview_checks() -> bool:
    report("--- 4. Очистка профиля WebView2 ---")
    storage = Path(tempfile.mkdtemp(prefix="garnyds_wv_"))
    root = storage / "EBWebView"
    reports = root / "Crashpad" / "reports"
    attachments = root / "Crashpad" / "attachments"
    reports.mkdir(parents=True)
    attachments.mkdir(parents=True)
    dumps = [reports / "dump1.dmp", attachments / "dump2.dmp"]
    for item in dumps:
        item.write_bytes(b"x" * 4096)
    profile = root / "Default"
    profile.mkdir(parents=True)
    keep = [profile / "Local State", profile / "Preferences"]
    for item in keep:
        item.write_text("{}", encoding="utf-8")
    app_main.trim_webview_cache(storage)
    ok = report(
        "крэш-дампы удалены: %d из %d" % (sum(1 for item in dumps if not item.exists()), len(dumps)),
        all(not item.exists() for item in dumps),
    )
    ok = report(
        "файлы профиля остались (имя, пароль, STUN)",
        all(item.exists() for item in keep),
    ) and ok
    return ok


# ------------------------------ живой сервер ------------------------------- #
def live_checks() -> bool:
    report("--- 5. Живой сервер: /api/perf/game-mode и gzip статики ---")
    port = free_port()
    registry = app_main.FileRegistry()
    upnp = app_main.UpnpController()
    upnp.configure(port, 0)
    server = app_main.start_server(port, registry, 0, upnp)
    if not wait_port(port, 25.0):
        report("сервер GarnyDS не поднялся на порту %d" % port, False)
        return False
    certificates = app_main.ensure_certificates()
    scheme = "https" if certificates else "http"
    base = "%s://127.0.0.1:%d" % (scheme, port)
    context = SSL_CTX if certificates else None
    ok = True
    try:
        with urllib.request.urlopen(
            base + "/api/perf/game-mode", timeout=15, context=context
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
        brief = {key: data.get(key) for key in ("ok", "active", "game", "auto")}
        ok = report(
            "GET /api/perf/game-mode: %s" % brief,
            data.get("ok") is True
            and isinstance(data.get("active"), bool)
            and isinstance(data.get("auto"), bool),
        ) and ok

        request = urllib.request.Request(
            base + "/static/app.js", headers={"Accept-Encoding": "gzip"}
        )
        with urllib.request.urlopen(request, timeout=20, context=context) as response:
            encoding = str(response.headers.get("Content-Encoding") or "")
            cache = str(response.headers.get("Cache-Control") or "")
            body = response.read()
        raw = (ROOT / "app" / "static" / "app.js").read_bytes()
        ok = report(
            "/static/app.js: Content-Encoding=%s, %d -> %d байт"
            % (encoding or "нет", len(raw), len(body)),
            encoding.lower() == "gzip" and gzip.decompress(body) == raw,
        ) and ok
        ok = report("статика отдаёт Cache-Control: %s" % cache, "max-age" in cache) and ok

        request = urllib.request.Request(
            base + "/static/vendor/hls/hls.min.js", headers={"Accept-Encoding": "gzip"}
        )
        with urllib.request.urlopen(request, timeout=25, context=context) as response:
            vendor_cache = str(response.headers.get("Cache-Control") or "")
            response.read()
        ok = report(
            "вендор: Cache-Control=%s" % vendor_cache, "immutable" in vendor_cache
        ) and ok
    except Exception as exc:  # noqa: BLE001
        ok = report("живой сервер: ошибка проверки (%s)" % exc, False) and ok
    finally:
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass
    return ok


def main() -> int:
    report("=== Проверка режима экономии GarnyDS ===")
    ok = static_checks()
    ok = detection_checks() and ok
    ok = gzip_checks() and ok
    ok = webview_checks() and ok
    ok = live_checks() and ok
    report("")
    report("ИТОГ: %s" % ("всё в порядке" if ok and not FAILED else "есть ошибки"))
    OUT.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
    print("отчёт: %s" % OUT)
    return 0 if ok and not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())

