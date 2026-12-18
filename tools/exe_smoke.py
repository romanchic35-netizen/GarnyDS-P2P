"""Дымовой тест собранной onedir-сборки dist\\GarnyDS в режиме --server-only.

Запускает exe на свободном порту, ждёт сервер, проверяет здоровье API,
версию, гостевые и адаптивные маркеры в статике сборки и
отсутствие трассировок в журнале приложения.

Запуск: python tools/exe_smoke.py
Отчёт:  tools/exe_smoke_report.txt
"""

from __future__ import annotations

import json
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

EXE = ROOT / "dist" / "GarnyDS" / "GarnyDS.exe"
OUT = ROOT / "tools" / "exe_smoke_report.txt"
SSL_CTX = ssl._create_unverified_context()

# Маркеры отзывчивой вёрстки и гостевого режима, которые обязана
# содержать собранная в exe статика.
HTML_MARKERS = [
    'name="viewport"',
    'id="addr-details"',
    'id="room-code-input"',
    'id="guest-mode-note"',
    'id="invite-btn"',
    'id="chat-close-btn"',
    'id="chat-toggle-badge"',
    'id="mic-select"',
    'id="mic-group"',
    'id="camera-select"',
    'id="keep-alive-audio"',
    'id="cinema-load-btn"',
    'id="cinema-stop-btn"',
    'id="cinema-waiting"',
    'id="cinema-volume"',
    'id="cinema-details"',
    'id="cinema-variants"',
    'id="cinema-keys"',
    'id="cinema-keys-status"',
    'id="copy-link-btn"',
    'id="copy-link-v6-btn"',
    'id="ipv6-hint"',
    'id="invite-links"',
    'maxlength="31"',
]
JS_MARKERS = [
    "garnyds.guest.v1",
    "function isBrowserGuest",
    "function inviteLink",
    "function applyInviteLink",
    "function isMobileLayout",
    "function updateResponsiveChrome",
    "function roomHost",
    "function applyHostRestrictions",
    "function collapseChatForWorkspace",
    "function playChatSound",
    "function setupMediaSession",
    "function startKeepAlive",
    "function startKeepAliveAudio",
    "function checkMicAlive",
    "function pollPeerPings",
    "participant-ping",
    "function resolveCinemaStream",
    "function finishCinemaViewing",
    "function cinemaVariantsRender",
    "function cinemaCatalogPlay",
    "function cinemaKeysOpen",
    "function cinemaKeysRender",
    "set_fullscreen",
    "function hostForUrl",
    "function hostFromUrl",
    "function inviteLinks",
    "function ipv6Link",
]
CSS_MARKERS = [
    "body.is-guest-view #card-host",
    "body.is-mobile .chat-close-btn",
    ".ctrl-group-icon",
    ".ctrl-badge",
    ".participant-ping",
    ".keep-alive-audio",
    ".cinema-waiting",
    ".cinema-panel.is-fullscreen",
    ".cinema-details",
    ".cinema-variants",
    ".cinema-keys-window",
    ".cinema-key-card",
    ".invite-links",
    ".ipv6-hint",
    "@media",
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


def fetch(port: int, path: str, timeout: float = 15.0) -> tuple[int, str]:
    url = "https://127.0.0.1:%s%s" % (port, path)
    with urllib.request.urlopen(url, timeout=timeout, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", "replace")


def traceback_lines(log_file: Path, timeout: float = 3.0) -> str:
    """Читает журнал приложения и возвращает строки с трассировкой."""
    deadline = time.time() + timeout
    while not log_file.exists() and time.time() < deadline:
        time.sleep(0.2)
    if not log_file.exists():
        return ""
    try:
        text = log_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(line for line in text.splitlines() if "Traceback" in line)


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass

    if not EXE.is_file():
        report("нет файла: %s" % EXE)
        OUT.write_text("нет файла\n", encoding="utf-8")
        return 1

    info = EXE.stat()
    report(
        "exe: %s (%s МБ, изменён %s)"
        % (
            EXE,
            round(info.st_size / 1048576, 1),
            time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(info.st_mtime)),
        )
    )

    port = app_main.find_free_port(8180, 10)
    report("свободный порт: %s" % port)
    try:
        process = subprocess.Popen(
            [str(EXE), "--server-only", "--port", str(port)],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
    except OSError as exc:
        # Сборка идёт с --uac-admin (служба WireGuard и raw-сокеты требуют прав),
        # поэтому Windows не даёт запустить exe из обычного процесса.
        report(
            "FAIL exe не запускается без прав администратора: %s — "
            "запустите этот тест из консоли «от имени администратора»" % exc
        )
        report("ИТОГ: ошибка")
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1

    ok = True
    try:
        started = app_main.wait_for_server(port, 60)
        ok = check(started, "exe: сервер поднялся", "порт %s" % port) and ok
        if not started:
            report("ИТОГ: ошибка")
            OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return 1

        status, body = fetch(port, "/api/health")
        ok = check(
            status == 200, "exe: /api/health", "status=%s, %s" % (status, body.strip()[:80])
        ) and ok

        status, body = fetch(port, "/api/network")
        network = json.loads(body)
        ok = check(
            status == 200 and network.get("mode") == "host",
            "exe: /api/network в режиме хоста",
            "mode=%s, port=%s, maxPeers=%s, ips=%s"
            % (
                network.get("mode"),
                network.get("port"),
                network.get("maxPeers"),
                network.get("ips"),
            ),
        ) and ok

        status, body = fetch(port, "/api/version")
        version = json.loads(body)
        ok = check(
            status == 200 and version.get("current") == app_main.APP_VERSION,
            "exe: /api/version",
            "current=%s, ожидалось %s" % (version.get("current"), app_main.APP_VERSION),
        ) and ok

        status, html = fetch(port, "/")
        ok = check(
            status == 200 and len(html) > 5000, "exe: главная страница", "%s байт" % len(html)
        ) and ok
        for marker in HTML_MARKERS:
            ok = check(marker in html, "exe: index.html %s" % marker) and ok

        status, js = fetch(port, "/static/app.js")
        ok = check(
            status == 200 and len(js) > 100000, "exe: app.js отдаётся", "%s байт" % len(js)
        ) and ok
        for marker in JS_MARKERS:
            ok = check(marker in js, "exe: app.js %s" % marker) and ok

        status, css = fetch(port, "/static/styles.css")
        ok = check(
            status == 200 and len(css) > 50000, "exe: styles.css отдаётся", "%s байт" % len(css)
        ) and ok
        for marker in CSS_MARKERS:
            ok = check(marker in css, "exe: styles.css %s" % marker) and ok
        media_count = css.count("@media")
        ok = check(
            media_count >= 10, "exe: медиазапросы в styles.css", "@media = %s" % media_count
        ) and ok

        trace = traceback_lines(app_main.LOG_FILE)
        ok = check(not trace, "exe: журнал без трассировок", trace[:200] or "чисто") and ok
    except Exception as exc:  # noqa: BLE001
        ok = check(False, "exe: сбой проверки", "%s: %s" % (type(exc).__name__, exc)) and ok
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
