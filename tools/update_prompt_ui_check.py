"""Проверка окна «Доступно новое обновление» при запуске GarnyDS.

Сценарий (headless-Edge через CDP, сервер поднимает сам тест, ответ
``/api/update/status`` подменяется в браузере на «доступна версия 9.9.9»):

  * окно всплывает само при запуске — без клика по кнопке в шапке;
  * заголовок «Доступно новое обновление», кнопки «Скачать» и «Отложить»,
    кнопка скачивания видима и активна;
  * «Отложить» закрывает окно и запоминает версию в localStorage
    (``garnyds.update.deferred``);
  * после перезагрузки страницы для той же версии окно больше не всплывает,
    а точка на кнопке обновления в шапке остаётся;
  * когда выходит следующая версия — окно всплывает снова;
  * во время звонка (``state.inCall``) окно не всплывает, а после выхода из
    звонка показывается;
  * браузерный гость (``state.guestView``) окно не получает.

Запуск: python tools/update_prompt_ui_check.py
Отчёт: tools/update_prompt_report.txt
"""

from __future__ import annotations

import asyncio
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

OUT = ROOT / "tools" / "update_prompt_report.txt"
lines: list[str] = []
failed = 0
FUTURE = "9.9.9"
FUTURE_NEXT = "9.9.10"
FUTURE_CALL = "9.9.11"

try:  # консоль Windows любит cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


def mock_script(version: str) -> str:
    """Подменяет GET /api/update/status на «доступна новая версия»."""
    payload = json.dumps(
        {
            "ok": True,
            "mode": "windows",
            "current": version,
            "latest": FUTURE,
            "tag": "v" + FUTURE,
            "available": True,
            "installable": True,
            "stage": "idle",
            "percent": 0,
            "downloaded": 0,
            "total": 0,
            "error": "",
            "notes": "Тестовая заметка о новой версии.",
            "checkedAt": 1,
            "htmlUrl": "https://github.com/example/releases",
            "assetName": "GarnyDS-%s-setup.exe" % FUTURE,
            "assetUrl": "https://example.invalid/GarnyDS-%s-setup.exe" % FUTURE,
            "sha256": "",
            "apkUrl": "",
        },
        ensure_ascii=False,
    )
    return (
        "(() => {\n"
        "  window.__updateMock = " + payload + ";\n"
        "  const original = window.fetch.bind(window);\n"
        "  window.fetch = (input, init) => {\n"
        "    const url = typeof input === 'string' ? input : (input && input.url) || '';\n"
        "    if (url.indexOf('/api/update/status') >= 0) {\n"
        "      const body = window.__updateMock || {};\n"
        "      return Promise.resolve(new Response(JSON.stringify(body), {\n"
        "        status: 200,\n"
        "        headers: { 'Content-Type': 'application/json' },\n"
        "      }));\n"
        "    }\n"
        "    return original(input, init);\n"
        "  };\n"
        "})();\n"
    )


MODAL_STATE_JS = """
(() => {
  const modal = document.getElementById('update-modal');
  const title = document.getElementById('update-title');
  const install = document.getElementById('update-install-btn');
  const close = document.getElementById('update-close-btn');
  if (!modal) { return null; }
  const g = window.GarnyDS || {};
  const state = g.state || {};
  let deferred = '';
  try { deferred = window.localStorage.getItem('garnyds.update.deferred') || ''; } catch (e) { deferred = ''; }
  return {
    open: !modal.hidden && modal.classList.contains('is-visible'),
    hidden: modal.hidden,
    title: title ? title.textContent.trim() : '',
    installText: install ? install.textContent.trim() : '',
    installHidden: install ? !!install.hidden : true,
    installDisabled: install ? !!install.disabled : true,
    closeText: close ? close.textContent.trim() : '',
    dot: !!document.querySelector('#update-btn.is-new'),
    deferred: deferred,
    autoShown: !!state.updateAutoShown,
    latest: String((state.update && state.update.latest) || ''),
  };
})()
"""

OPEN_JS = (
    "(() => { const m = document.getElementById('update-modal');"
    " return m && !m.hidden && m.classList.contains('is-visible') ? 'open' : ''; })()"
)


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


async def state_of(page: Page) -> dict:
    return await page.eval(MODAL_STATE_JS) or {}


async def check_ui(page: Page) -> None:
    # 1. Автопоказ при запуске: без клика окно всплывает само.
    opened = await wait_value(page, OPEN_JS, timeout=35.0)
    info = await state_of(page)
    report("окно «Доступно новое обновление» всплыло само при запуске", bool(opened))
    report("заголовок окна: %s" % (info.get("title") or "-"),
           info.get("title") == "Доступно новое обновление")
    report("кнопка скачивания: %s" % (info.get("installText") or "-"),
           info.get("installText") == "Скачать"
           and not info.get("installHidden")
           and not info.get("installDisabled"))
    report("кнопка «Отложить»: %s" % (info.get("closeText") or "-"),
           info.get("closeText") == "Отложить")
    report("state.updateAutoShown = true", bool(info.get("autoShown")))
    report("точка обновления в шапке горит", bool(info.get("dot")))

    # 2. «Отложить» закрывает окно и запоминает версию.
    await page.eval("document.getElementById('update-close-btn').click(); true")
    await asyncio.sleep(0.5)
    info = await state_of(page)
    report("после «Отложить» окно закрыто",
           not info.get("open") and bool(info.get("hidden")))
    report("версия отложена в localStorage: %s" % (info.get("deferred") or "-"),
           info.get("deferred") == FUTURE)
    report("точка обновления в шапке осталась", bool(info.get("dot")))

    # 3. Перезагрузка: та же версия — окно больше не всплывает.
    await page.send("Page.reload", ignoreCache=True)
    ready = await page.wait_ready()
    report("страница готова после перезагрузки", bool(ready))
    await asyncio.sleep(3.0)
    info = await state_of(page)
    report("после перезагрузки окно не всплыло (версия отложена)",
           not info.get("open") and not info.get("autoShown"))
    report("после перезагрузки отложенная версия на месте: %s"
           % (info.get("deferred") or "-"),
           info.get("deferred") == FUTURE)
    report("после перезагрузки точка обновления горит", bool(info.get("dot")))

    # 4. Вышла следующая версия — окно всплывает снова.
    await page.eval(
        "window.__updateMock.latest = '%s';"
        "window.GarnyDS.refreshUpdateStatus(); true" % FUTURE_NEXT
    )
    opened = await wait_value(page, OPEN_JS, timeout=15.0)
    info = await state_of(page)
    report("новая версия %s: окно всплыло снова" % FUTURE_NEXT,
           bool(opened) and info.get("latest") == FUTURE_NEXT)

    # 5. Во время звонка окно не всплывает, после выхода — показывается.
    await page.eval(
        "window.GarnyDS.hideUpdateModal();"
        "window.localStorage.removeItem('garnyds.update.deferred');"
        "window.GarnyDS.state.updateAutoShown = false;"
        "window.GarnyDS.state.inCall = true;"
        "window.__inCallShown = window.GarnyDS.maybeAutoShowUpdate("
        "Object.assign({}, window.__updateMock, { latest: '%s' }));"
        "true" % FUTURE_CALL
    )
    await asyncio.sleep(0.4)
    info = await state_of(page)
    in_call_shown = await page.eval("!!window.__inCallShown")
    report("во время звонка окно не всплывает",
           in_call_shown is False and not info.get("open"))
    await page.eval(
        "window.GarnyDS.state.inCall = false;"
        "window.__afterCallShown = window.GarnyDS.maybeAutoShowUpdate("
        "Object.assign({}, window.__updateMock, { latest: '%s' }));"
        "true" % FUTURE_CALL
    )
    await asyncio.sleep(0.5)
    info = await state_of(page)
    after_call_shown = await page.eval("!!window.__afterCallShown")
    report("после выхода из звонка окно всплыло",
           after_call_shown is True and bool(info.get("open")))

    # 6. Браузерный гость окно не получает.
    await page.eval(
        "window.GarnyDS.hideUpdateModal();"
        "window.localStorage.removeItem('garnyds.update.deferred');"
        "window.GarnyDS.state.updateAutoShown = false;"
        "window.GarnyDS.state.guestView = true;"
        "window.__guestShown = window.GarnyDS.maybeAutoShowUpdate("
        "Object.assign({}, window.__updateMock, { latest: '%s' }));"
        "true" % FUTURE_CALL
    )
    await asyncio.sleep(0.4)
    guest_shown = await page.eval("!!window.__guestShown")
    report("браузерный гость окно не получает", guest_shown is False)


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена")
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    await page.send("Page.enable")
    try:
        # Подмена статуса обновления до запуска app.js, чтобы автопоказ
        # сработал так же, как в жизни — сразу при старте.
        await page.send(
            "Page.addScriptToEvaluateOnNewDocument",
            source=mock_script(app_main.APP_VERSION),
        )
        await page.send("Page.reload", ignoreCache=True)
        ready = await page.wait_ready()
        report("страница готова: %s" % ready, bool(ready))
        if not ready:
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_update_prompt_"))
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
