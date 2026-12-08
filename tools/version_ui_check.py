"""Проверка цифры версии в главном меню GarnyDS.

Сценарий: сервер поднимается, /api/version отдаёт текущую и доступную версию,
бейдж в главном меню показывает текущую версию, а подпись выводится только
при реально доступном обновлении (строки сравнения «эта новее» в меню нет).
Затем в latest_version.json пишется более новая версия и проверяется, что
бейдж обновляется без перезапуска приложения, в том числе сам — по возврату
фокуса в окно (без вызова window.GarnyDS.refreshVersion).

Запуск: python tools/version_ui_check.py
"""

from __future__ import annotations

import asyncio
import json
import ssl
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

OUT = ROOT / "tools" / "version_ui_report.txt"
lines: list[str] = []
failed = 0
# Сервер GarnyDS работает по самоподписанному HTTPS-сертификату.
SSL_CTX = ssl._create_unverified_context()


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


def http_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10, context=SSL_CTX) as response:
        return json.loads(response.read().decode("utf-8"))


def drop_cache() -> None:
    app_main._latest_version_cache.update({"stamp": 0.0, "version": "", "source": ""})


def write_latest(version: str) -> None:
    app_main.LATEST_VERSION_FILE.write_text(
        json.dumps({"version": version}, ensure_ascii=False), encoding="utf-8"
    )
    drop_cache()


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


async def wait_value(page: Page, expression: str, timeout: float = 20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = await page.eval(expression)
        except Exception:  # noqa: BLE001
            value = None
        if value:
            return value
        await asyncio.sleep(0.3)
    return None


def read_badge_js() -> str:
    return (
        "(() => {"
        " const badge = document.getElementById('app-version');"
        " const note = document.getElementById('app-version-note');"
        " if (!badge) { return null; }"
        " const rect = badge.getBoundingClientRect();"
        " return {"
        "  badge: badge.textContent || '',"
        "  status: badge.dataset.status || '',"
        "  visible: rect.width > 0 && rect.height > 0"
        "    && getComputedStyle(badge).visibility !== 'hidden',"
        "  note: note ? (note.textContent || '') : '',"
        "  noteHidden: note ? note.hidden : true,"
        "  noteClass: note ? note.className : '',"
        "  api: window.GarnyDS && typeof window.GarnyDS.refreshVersion === 'function'"
        " };"
        "})()"
    )


async def check_ui(page: Page) -> None:
    await wait_value(
        page,
        "(() => { const b = document.getElementById('app-version');"
        " return b && /^v[0-9]/.test(b.textContent || '') ? b.textContent : ''; })()",
    )
    info = await page.eval(read_badge_js()) or {}
    report(
        "бейдж версии в главном меню: %s" % (info.get("badge") or "нет"),
        info.get("badge") == "v%s" % app_main.APP_VERSION,
    )
    report("бейдж видим на экране (не скрыт стилями)", bool(info.get("visible")))
    latest, _source = app_main.read_version_source()
    expected_status = app_main.compare_versions(app_main.APP_VERSION, latest)
    note_text = info.get("note") or ""
    if expected_status == "update":
        report(
            "подпись версии при доступном обновлении: %s" % (note_text or "-"),
            not info.get("noteHidden")
            and bool(note_text)
            and latest in note_text
            and "is-update" in (info.get("noteClass") or ""),
        )
    else:
        report(
            "строки сравнения версий нет: подпись скрыта",
            bool(info.get("noteHidden"))
            and not note_text.strip()
            and "эта новее" not in note_text,
        )
    report(
        "статус бейджа соответствует сравнению версий: %s" % (info.get("status") or "-"),
        info.get("status") == expected_status,
    )
    report("window.GarnyDS.refreshVersion доступен", bool(info.get("api")))

    # Доступная версия выросла: бейдж должен обновиться без перезапуска.
    write_latest("9.9.9")
    fresh = await page.eval("window.GarnyDS.refreshVersion()") or {}
    info = await page.eval(read_badge_js()) or {}
    report(
        "после latest_version.json=9.9.9: статус=%s, подпись=%s"
        % (info.get("status") or "-", info.get("note") or "-"),
        info.get("status") == "update"
        and "9.9.9" in (info.get("note") or "")
        and "is-update" in (info.get("noteClass") or "")
        and isinstance(fresh, dict)
        and fresh.get("latest") == "9.9.9",
    )


async def main_async(debug_port: int, port: int, restore) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена")
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        ready = await page.wait_ready()
        report("страница готова: %s" % ready, bool(ready))
        if not ready:
            return False
        await check_ui(page)
        restore()
        await page.eval("window.GarnyDS.refreshVersion()")
        info = await page.eval(read_badge_js()) or {}
        report(
            "после восстановления файла: версия=%s, статус=%s"
            % (info.get("badge") or "-", info.get("status") or "-"),
            info.get("badge") == "v%s" % app_main.APP_VERSION,
        )

        # Автообновление без вызова API: достаточно вернуть фокус в окно.
        write_latest("9.9.9")
        await page.eval("window.dispatchEvent(new Event('focus'))")
        fresh = await wait_value(
            page,
            "(() => { const b = document.getElementById('app-version');"
            " return b && b.dataset.status === 'update' ? b.textContent : ''; })()",
            timeout=8.0,
        )
        report(
            "автообновление по фокусу окна: %s" % (fresh or "-"),
            fresh == "v%s" % app_main.APP_VERSION,
        )
        restore()
        await page.eval("window.GarnyDS.refreshVersion()")
        info = await page.eval(read_badge_js()) or {}
        report(
            "после восстановления файла: версия=%s, статус=%s"
            % (info.get("badge") or "-", info.get("status") or "-"),
            info.get("badge") == "v%s" % app_main.APP_VERSION,
        )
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

    path = app_main.LATEST_VERSION_FILE
    previous = path.read_text(encoding="utf-8") if path.is_file() else None

    def restore() -> None:
        try:
            if previous is None:
                if path.is_file():
                    path.unlink()
            else:
                path.write_text(previous, encoding="utf-8")
        except OSError as exc:
            report("не удалось восстановить latest_version.json: %s" % exc, False)
        drop_cache()

    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся", False)
        return 1
    report("сервер поднят на порту %s" % port)

    data = http_json("https://127.0.0.1:%s/api/version" % port)
    report(
        "GET /api/version: current=%s, latest=%s, status=%s, source=%s"
        % (data.get("current"), data.get("latest"), data.get("status"), data.get("source"))
    )
    report("current совпадает с APP_VERSION",
           data.get("current") == app_main.APP_VERSION)
    report("latest заполнен", bool(str(data.get("latest") or "").strip()))
    report(
        "статус из допустимых (update/actual/newer)",
        data.get("status") in ("update", "actual", "newer"),
    )

    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_version_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    report("браузер запущен, отладка на порту %s" % debug_port)
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port, restore))
    except Exception as exc:  # noqa: BLE001
        report("ошибка: %s: %s" % (type(exc).__name__, exc), False)
    finally:
        restore()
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
