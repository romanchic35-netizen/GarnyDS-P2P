"""UI-проверка пароля комнаты в headless Edge (CDP).

1. Хост задаёт пароль в форме «Создать комнату» и входит в звонок.
2. Сервер подтверждает защиту (GET /api/network -> roomPassword).
3. Гость с неверным паролем получает уведомление и остаётся на главном экране.
4. Гость с верным паролем попадает в звонок, хост видит нового участника.

Запуск: python tools/password_ui_check.py
Отчёт:  tools/password_ui_report.txt
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
import urllib.parse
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
    new_tab,
    start_server,
    wait_port,
)
from games_ui_check import page_socket  # noqa: E402

OUT = ROOT / "tools" / "password_ui_report.txt"
PASSWORD = "ui-pass-42"
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


async def wait_for(page: Page, expression: str, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.3)
    return False


async def click(page: Page, selector: str) -> None:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { throw new Error('нет элемента: ' + %s); }"
        " el.click(); return true; })()" % (json.dumps(selector), json.dumps(selector))
    )
    await page.eval(code)


async def set_value(page: Page, selector: str, value: str) -> None:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { throw new Error('нет элемента: ' + %s); }"
        " el.focus(); el.value = %s;"
        " el.dispatchEvent(new Event('input', { bubbles: true }));"
        " return el.value; })()"
        % (json.dumps(selector), json.dumps(selector), json.dumps(value))
    )
    await page.eval(code)


async def fetch_json(page: Page, path: str):
    return await page.eval(
        "fetch(%s, {cache:'no-store'}).then((r) => r.json())" % json.dumps(path)
    )


async def wait_app_ready(page: Page) -> bool:
    """Ждёт завершения init(): сеть запрошена, подсказка про имя обновлена."""
    return await wait_for(
        page,
        "(() => { const g = window.GarnyDS;"
        " if (!g || !g.state) { return false; }"
        " const hint = g.ui && g.ui.nameHint;"
        " return !!g.state.network && !!hint"
        " && hint.textContent.indexOf('Имя видят') >= 0; })()",
        30,
    )


async def host_flow(page: Page) -> bool:
    ok = True
    has_field = await page.eval(
        "Boolean(document.getElementById('room-password-input'))"
    )
    ok = report_check(ok and bool(has_field), "поле пароля в форме хоста", str(has_field))

    diag = await page.eval(
        "(() => { const g = window.GarnyDS; const el = document.getElementById('room-password-input');"
        " return { hasUi: !!g.ui.hostPasswordInput, same: g.ui.hostPasswordInput === el,"
        " value: el ? el.value : null }; })()"
    )
    report("диагностика поля пароля: %s" % diag)

    await set_value(page, "#room-password-input", PASSWORD)
    filled = await page.eval("document.getElementById('room-password-input').value")
    ok = report_check(
        filled == PASSWORD, "поле пароля заполнено", repr(filled)
    ) and ok

    await click(page, "#start-host-btn")
    joined = await wait_for(
        page, "window.GarnyDS.state.inCall === true && !!window.GarnyDS.state.peerId", 30
    )
    screen = await page.eval(
        "document.getElementById('call-screen').classList.contains('is-active')"
    )
    ok = report_check(
        joined and bool(screen), "хост вошёл в звонок с паролем", f"inCall={joined}, call={screen}"
    ) and ok

    network = await fetch_json(page, "/api/network") or {}
    ok = report_check(
        network.get("roomPassword") is True,
        "сервер: комната защищена",
        f"roomPassword={network.get('roomPassword')}, version={network.get('version')}",
    ) and ok

    await asyncio.sleep(0.8)
    config = await fetch_json(page, "/api/config") or {}
    ok = report_check(
        config.get("room_password") == PASSWORD,
        "пароль сохранён в конфиге",
        repr(config.get("room_password")),
    ) and ok
    return ok


async def guest_flow(guest: Page, host: Page) -> bool:
    ok = True
    has_field = await guest.eval(
        "Boolean(document.getElementById('join-password-input'))"
    )
    ok = report_check(ok and bool(has_field), "поле пароля у гостя", str(has_field))

    await set_value(guest, "#join-password-input", "wrong-pass")
    await click(guest, "#join-btn")
    denied = await wait_for(
        guest,
        "document.getElementById('toast').textContent.indexOf('Неверный пароль') >= 0"
        " && document.getElementById('home-screen').classList.contains('is-active')"
        " && window.GarnyDS.state.inCall === false",
        30,
    )
    toast = await guest.eval("document.getElementById('toast').textContent")
    hint = await guest.eval(
        "(document.getElementById('join-hint') || {}).textContent || ''"
    )
    ok = report_check(
        denied, "гость с неверным паролем не пущен", f"тост={toast!r}"
    ) and ok
    ok = report_check(
        "парол" in str(hint), "подсказка про пароль", str(hint)
    ) and ok

    await asyncio.sleep(0.5)
    host_peers = await host.eval("window.GarnyDS.peers().length")
    ok = report_check(
        int(host_peers or 0) == 0,
        "у хоста не появился посторонний",
        f"peers={host_peers}",
    ) and ok

    await set_value(guest, "#join-password-input", PASSWORD)
    await click(guest, "#join-btn")
    joined = await wait_for(
        guest,
        "window.GarnyDS.state.inCall === true && window.GarnyDS.state.welcomed === true",
        30,
    )
    peers = await guest.eval("window.GarnyDS.peers().length")
    ok = report_check(
        joined and bool(peers), "гость с верным паролем в звонке", f"peers={peers}"
    ) and ok

    seen = await wait_for(host, "window.GarnyDS.peers().length >= 1", 20)
    ok = report_check(seen, "хост видит гостя") and ok
    return ok


def report_check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    host_ws = await connect(page_socket(debug_port, port), max_size=None, open_timeout=20)
    host = Page(host_ws)
    await host.send("Runtime.enable")
    guest = None
    try:
        ready = await host.wait_ready()
        if not ready:
            report("хост-страница не готова")
            return False
        inited = await wait_app_ready(host)
        report("init() завершён: %s" % inited)
        ok = await host_flow(host)

        origin = "https://127.0.0.1:%s/" % port
        guest_url = origin + "?join=" + urllib.parse.quote("127.0.0.1:%s" % port, safe="")
        guest_ws = await connect(
            new_tab(debug_port, guest_url), max_size=None, open_timeout=20
        )
        guest = Page(guest_ws)
        await guest.send("Runtime.enable")
        if not await guest.wait_ready():
            report("страница гостя не готова")
            return False
        guest_inited = await wait_app_ready(guest)
        report("init() гостя завершён: %s" % guest_inited)
        allow_self = await guest.eval("window.GarnyDS.state.allowSelf === true")
        report("приглашение по ссылке: allowSelf=%s" % allow_self)
        ok = await guest_flow(guest, host) and ok
        return ok
    finally:
        if guest is not None:
            await guest.close()
        await host.close()


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    edge = find_edge()
    if edge is None:
        report("Edge не найден")
        return 1
    report("браузер: %s" % edge)

    # Сохраняем пользовательский конфиг: тест пишет в него пароль и имя.
    config_file = app_main.CONFIG_FILE
    backup = config_file.read_bytes() if config_file.exists() else None

    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся")
        return 1
    report("сервер поднят на порту %s" % port)

    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_password_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    report("браузер запущен, отладка на порту %s" % debug_port)

    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        report("ошибка: %s: %s" % (type(exc).__name__, exc))
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
        try:
            if backup is None:
                config_file.unlink()
            else:
                config_file.write_bytes(backup)
        except OSError:
            pass

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
