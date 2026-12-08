"""Проверка собранной onedir-сборки dist\\GarnyDS: статика «Кинозала».

Запускает exe в режиме --server-only, читает index.html, app.js и локальный
hls.js через HTTPS, проверяет версию (в том числе что бейдж в главном меню
обновляется сам: таймер, фокус окна, /api/version) и завершает процесс.

Запуск: python tools/cinema_exe_check.py
"""

from __future__ import annotations

import json
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

EXE = ROOT / "dist" / "GarnyDS" / "GarnyDS.exe"
OUT = ROOT / "tools" / "cinema_exe_report.txt"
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
        time.sleep(0.3)
    return False


def fetch(url: str, context: ssl.SSLContext) -> tuple[int, bytes, str]:
    request = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(request, timeout=20, context=context) as response:
            return int(response.status), response.read(), response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:  # noqa: PERF203
        return int(exc.code), exc.read(), ""


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    report("=== Проверка сборки dist\\GarnyDS: «Кинозал» ===")
    bundle = (sum(item.stat().st_size for item in EXE.parent.rglob("*") if item.is_file())
              if EXE.is_file() else 0)
    report(f"сборка: {EXE.parent} ({bundle / (1024 * 1024):.1f} МБ)",
           EXE.is_file() and bundle > 20_000_000)
    if not EXE.is_file():
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1

    port = free_port()
    process = subprocess.Popen(
        [str(EXE), "--server-only", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=app_main.CREATE_NO_WINDOW,
    )
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        ready = wait_port(port)
        report(f"exe слушает 127.0.0.1:{port}", ready)
        if not ready:
            return 1
        base = f"https://127.0.0.1:{port}"

        status, body, content_type = fetch(base + "/static/vendor/hls/hls.min.js", context)
        report(
            f"hls.min.js в сборке: {status} {content_type} {len(body)} байт",
            status == 200 and len(body) > 100_000,
        )

        status, body, _ = fetch(base + "/", context)
        html = body.decode("utf-8", errors="ignore")
        report(
            "index.html в сборке содержит кнопку и панель «Кинозала»",
            status == 200 and "cinema-toggle-btn" in html and "cinema-panel" in html,
        )
        report("index.html подключает локальный hls.js",
               "/static/vendor/hls/hls.min.js" in html)
        report(
            "index.html в сборке содержит бейдж версии в главном меню",
            status == 200 and "app-version" in html and "app-version-note" in html,
        )

        status, body, _ = fetch(base + "/static/app.js", context)
        js = body.decode("utf-8", errors="ignore")
        report(
            "app.js в сборке содержит cinema_sync и cinemaApplyUntil",
            status == 200 and "cinema_sync" in js and "cinemaApplyUntil" in js,
        )
        report(
            "app.js в сборке обновляет версию через /api/version",
            status == 200 and "/api/version" in js and "refreshVersion" in js,
        )
        report(
            "app.js в сборке обновляет версию сама (таймер и фокус окна)",
            status == 200
            and "setInterval(refreshVersion" in js
            and 'addEventListener("focus"' in js
            and 'addEventListener("visibilitychange"' in js,
        )

        version_status, body, _ = fetch(base + "/api/version", context)
        try:
            version = json.loads(body.decode("utf-8"))
        except ValueError:
            version = {}
        report(
            "/api/version в сборке: current=%s, latest=%s, status=%s"
            % (version.get("current"), version.get("latest"), version.get("status")),
            version_status == 200
            and version.get("current") == app_main.APP_VERSION
            and bool(str(version.get("latest") or "").strip()),
        )

        status, body, _ = fetch(base + "/api/network", context)
        try:
            network = json.loads(body.decode("utf-8"))
        except ValueError:
            network = {}
        report(
            "версия в сборке: %s" % network.get("version", "?"),
            network.get("version") == app_main.APP_VERSION,
        )
        report(
            "приватный endpoint пароля комнаты доступен",
            status == 200 and "roomPassword" in network,
        )

        proxy_status = 0
        try:
            status, _, _ = fetch(base + "/api/media/proxy", context)
        except Exception as exc:  # noqa: BLE001
            report(f"прокси: ошибка {exc}", False)
        else:
            proxy_status = status
            report(
                "прокси /api/media/proxy отвечает 400 на пустой src",
                status == 400,
            )
    finally:
        try:
            process.terminate()
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            process.kill()

    summary = "все проверки пройдены" if not failed else f"ошибок: {failed}"
    report(f"=== ИТОГ: {summary} ===", failed == 0)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
