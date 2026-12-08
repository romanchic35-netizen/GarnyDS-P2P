"""Проверка подключения смартфона (APK) к комнате на компьютере.

APK открывает интерфейс локального сервера по http://127.0.0.1, поэтому схема
WebSocket должна выбираться по адресу комнаты: чужой хост — wss (серверы
GarnyDS поднимаются с TLS), свой локальный — ws. Раньше схема бралась из
адресной строки страницы, телефон уходил на ws://<IP ПК>:<порт> и получал
«Не удалось подключиться к комнате».

Сценарий:
  * хост GarnyDS с TLS слушает 0.0.0.0 на свободном порту;
  * «страница APK» (тот же static, ?shell=android) открывается по http;
  * wsUrlFor для внешнего адреса даёт wss, для loopback — ws;
  * гость входит в комнату по адресу хоста: welcome, state.ws — wss.

Запуск: python tools/android_join_check.py
Отчёт: tools/android_join_report.txt
"""

from __future__ import annotations

import asyncio
import http.server
import json
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import uvicorn  # noqa: E402

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    open_page_url,
    wait_port,
)

REPORT = ROOT / "tools" / "android_join_report.txt"
STATIC = ROOT / "app" / "static"

lines: list[str] = []
failures: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
PROBE_JS = """(() => {
  const g = window.GarnyDS;
  const state = g.state;
  const status = g.ui.statusText || null;
  return {
    inCall: !!state.inCall,
    welcomed: !!state.welcomed,
    peerId: state.peerId || null,
    ws: state.ws ? String(state.ws.url || '') : '',
    roomBase: String(state.roomBase || ''),
    wsUrl: String(window.GarnyDS.wsUrlFor({ ip: %(ip)s, port: %(port)d }, '') || ''),
    status: status ? String(status.textContent || '') : '',
  };
})()"""

JOIN_JS = """(() => {
  const el = document.getElementById('name-input');
  if (el) {
    el.value = 'Телефон';
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }
  return window.GarnyDS.joinByAddress(%(ip)s, %(port)d)
    .then(() => 'ok')
    .catch((error) => 'err: ' + ((error && error.message) || error));
})()"""


class QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    """Раздаёт app/static по http — так же, как локальный сервер APK.

    index.html подключает файлы по путям /static/app.js и /static/styles.css
    (на боевом сервере FastAPI монтирует их в /static). Простая раздача
    каталога app/static отдавала такие запросы как 404, страница оставалась
    пустой и проверка падала на «интерфейс загрузился».
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def translate_path(self, path: str) -> str:
        raw = urllib.parse.urlsplit(path).path or "/"
        if raw.startswith("/static/"):
            raw = raw[len("/static"):]
        elif raw in ("", "/"):
            raw = "/index.html"
        return super().translate_path(raw)

    def log_message(self, format, *args):  # noqa: A002
        return


def start_static_server() -> tuple:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietStaticHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, int(server.server_address[1])


def start_room_server(port: int) -> tuple:
    """Хост GarnyDS с TLS на всех интерфейсах (как окно программы)."""
    app = app_main.create_app(host_port=port, host_mode=True)
    certificates = app_main.ensure_certificates()
    options: dict = {
        "app": app,
        "host": "0.0.0.0",
        "port": port,
        "log_level": "warning",
        "access_log": False,
        "ws": "websockets-sansio",
        "loop": "asyncio",
        "lifespan": "on",
    }
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    config = uvicorn.Config(**options)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    threading.Thread(target=server.run, daemon=True).start()
    return server, bool(certificates)


def lan_address() -> str:
    """Локальный IPv4 компьютера для гостя: без 127.* и служебных .0/.255."""
    candidates = []
    for ip in app_main.collect_ipv4_addresses():
        if ip.startswith("127.") or ip.startswith("169.254."):
            continue
        candidates.append(ip)

    def rank(ip: str) -> tuple:
        parts = ip.split(".")
        last = parts[-1] if len(parts) == 4 else ""
        private = ip.startswith("192.168.") or ip.startswith("10.")
        if not private and ip.startswith("172.") and len(parts) == 4:
            try:
                private = 16 <= int(parts[1]) <= 31
            except ValueError:
                private = False
        return (1 if last in ("0", "255") else 0, 0 if private else 1, ip)

    candidates.sort(key=rank)
    return candidates[0] if candidates else ""
SCHEME_JS = """(() => {
  const foreign = window.GarnyDS.wsUrlFor({ ip: %(lan)s, port: %(port)d }, '');
  const loop = window.GarnyDS.wsUrlFor({ ip: '127.0.0.1', port: %(port)d }, '');
  return { foreign: String(foreign), loop: String(loop) };
})()"""


def wait_page_target(debug_port: int, marker: str, timeout: float = 60.0) -> str:
    """Ждёт вкладку со страницей APK в CDP и отдаёт её адрес."""
    deadline = time.time() + timeout
    endpoint = "http://127.0.0.1:%d/json/list" % debug_port
    seen: list[str] = []
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(endpoint, timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        seen = []
        for target in targets:
            href = str(target.get("url") or "")
            if href:
                seen.append(href)
            if marker in href and target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        time.sleep(0.3)
    raise RuntimeError(
        "страница APK не появилась в CDP; вкладки: %s" % (", ".join(seen) or "нет")
    )


async def wait_state(page: Page, expression: str, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.3)
    return False


async def drive(page: Page, lan: str, room_port: int) -> bool:
    joined = await page.eval(JOIN_JS % {"ip": json.dumps(lan), "port": room_port})
    if not str(joined).startswith("ok"):
        report("вход в комнату: %s" % joined)
        return False
    return await wait_state(
        page,
        "!!(window.GarnyDS.state.inCall && window.GarnyDS.state.welcomed"
        " && window.GarnyDS.state.peerId)",
        timeout=45.0,
    )


async def run() -> int:
    edge = find_edge()
    if not check("headless Edge найден", bool(edge), str(edge or "")):
        save_report()
        return 1
    lan = lan_address()
    if not check("локальный IPv4 компьютера", bool(lan), lan or "нет"):
        save_report()
        return 1

    room_port = free_port()
    room_server, tls = start_room_server(room_port)
    started = wait_port(room_port, 25.0)
    if not check("сервер комнаты поднялся", started, "порт %d" % room_port):
        room_server.should_exit = True
        save_report()
        return 1
    # Без сертификата сервер комнаты открыт по http: проверять wss нечего.
    if not check("сервер комнаты с TLS", tls):
        room_server.should_exit = True
        save_report()
        return 1

    static_server, static_port = start_static_server()
    page_url = "http://127.0.0.1:%d/?shell=android" % static_port
    report("страница APK (http): %s" % page_url)
    report("комната (TLS): https://%s:%d" % (lan, room_port))

    profile = Path(tempfile.mkdtemp(prefix="garnyds-join-"))
    debug_port = free_port()
    browser = launch_edge(edge, profile, debug_port, page_url)
    ok = False
    try:
        target = wait_page_target(debug_port, "127.0.0.1:%d" % static_port)
        report("CDP-вкладка: %s" % target[:60])
        page = await open_page_url(target)
        try:
            ready = await page.wait_ready(timeout=45.0)
            if not check("интерфейс «страницы APK» загрузился", ready):
                return 1
            shell = await page.eval("document.body.classList.contains('shell-android')")
            check("мобильная оболочка включена (?shell=android)", bool(shell))

            schemes = await page.eval(SCHEME_JS % {"lan": json.dumps(lan), "port": room_port}) or {}
            check(
                "внешний адрес комнаты -> wss",
                str(schemes.get("foreign", "")).startswith("wss://"),
                str(schemes.get("foreign", "")),
            )
            check(
                "свой локальный адрес -> ws",
                str(schemes.get("loop", "")).startswith("ws://"),
                str(schemes.get("loop", "")),
            )

            entered = await drive(page, lan, room_port)
            probe = await page.eval(PROBE_JS % {"ip": json.dumps(lan), "port": room_port}) or {}
            report("статус: %s" % probe.get("status"))
            report("сокет: %s" % probe.get("ws"))
            check(
                "гость вошёл в комнату на ПК",
                entered and bool(probe.get("welcomed")) and bool(probe.get("peerId")),
                "welcomed=%s, peerId=%s" % (probe.get("welcomed"), probe.get("peerId")),
            )
            check(
                "гость подключён по wss",
                str(probe.get("ws", "")).startswith("wss://"),
                str(probe.get("ws", "")),
            )
            check(
                "адрес сервера комнаты — https",
                str(probe.get("roomBase", "")).startswith("https://"),
                str(probe.get("roomBase", "")),
            )
            ok = not failures
        finally:
            await page.close()
    except Exception as exc:  # noqa: BLE001
        check("прогон без сбоев", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            browser.terminate()
            browser.wait(timeout=15)
        except Exception:  # noqa: BLE001
            pass
        room_server.should_exit = True
        try:
            static_server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(profile, ignore_errors=True)

    save_report()
    return 0 if ok else 1


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    report("=== Проверка подключения смартфона к комнате на ПК ===")
    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())