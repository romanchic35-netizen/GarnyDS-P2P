"""Проверка модалки «? Правила» и фейерверка в headless-браузере (CDP).

Открывает игровой зал, создаёт стол и проверяет:
* кнопку «? Правила» в шапке стола;
* модалку с правилами для каждой из восьми игр;
* запуск фейерверка на canvas.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import Page, find_edge, free_port, launch_edge, start_server, wait_port  # noqa: E402
from games_ui_check import page_socket, wait_for  # noqa: E402

OUT = ROOT / "tools" / "games_rules_report.txt"
EXPECTED = {
    "tictactoe": ("Крестики-нолики", "три своих знака"),
    "chess": ("Шахматы", "мат"),
    "checkers": ("Шашки", "Бить обязательно"),
    "backgammon": ("Нарды", "кубика"),
    "battleship": ("Морской бой", "четырёхпалубный"),
    "durak": ("Дурак", "Козырь"),
    "cvetosbros": ("Цветосброс", "Ценность карт"),
    "kozel": ("Козёл", "Народный"),
}
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


async def click(page: Page, selector: str) -> None:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { throw new Error('нет элемента: ' + %s); }"
        " el.click(); return true; })()" % (json.dumps(selector), json.dumps(selector))
    )
    await page.eval(code)


async def check_rules(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(0.8)
    await click(page, '[data-game="tictactoe"]')
    await asyncio.sleep(0.4)
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15
    )
    report("стол tictactoe создан: %s" % started)
    ok = ok and bool(started)

    has_button = await page.eval(
        "Boolean(document.querySelector('#games-table-buttons [data-act=\"rules\"]'))"
    )
    button_text = await page.eval(
        "(document.querySelector('#games-table-buttons [data-act=\"rules\"]') || {}).textContent || ''"
    )
    report("кнопка правил: %s, текст=%r" % (has_button, str(button_text).strip()))
    ok = ok and bool(has_button) and "Правила" in str(button_text)

    await click(page, '#games-table-buttons [data-act="rules"]')
    await asyncio.sleep(0.3)
    opened = await page.eval(
        "document.getElementById('games-rules').classList.contains('is-open')"
    )
    title = await page.eval("document.getElementById('games-rules-title').textContent")
    body_len = await page.eval("document.getElementById('games-rules-body').innerHTML.length")
    report("модалка открыта: %s, заголовок=%r, тело=%s симв." % (opened, title, body_len))
    ok = (
        ok
        and bool(opened)
        and str(title).strip() == "Крестики-нолики"
        and int(body_len or 0) > 200
    )

    for game_id, (expect_title, needle) in EXPECTED.items():
        code = (
            "(() => { const g = window.GarnyDS;"
            " g.state.gameTable = Object.assign({}, g.state.gameTable, { gameId: %s });"
            " g.showGameRules();"
            " const body = document.getElementById('games-rules-body').innerHTML;"
            " return { title: document.getElementById('games-rules-title').textContent,"
            " body: body.length, has: body.indexOf(%s) >= 0 }; })()"
        ) % (json.dumps(game_id), json.dumps(needle))
        info = await page.eval(code) or {}
        good = (
            str(info.get("title") or "").strip() == expect_title
            and int(info.get("body") or 0) > 200
            and bool(info.get("has"))
        )
        report(
            "правила %s: заголовок=%r, тело=%s, ключевое слово=%s -> %s"
            % (
                game_id,
                info.get("title"),
                info.get("body"),
                info.get("has"),
                "ок" if good else "ОШИБКА",
            )
        )
        ok = ok and good
        await asyncio.sleep(0.05)

    await page.eval("window.GarnyDS.hideGameRules(); true")
    closed = await page.eval(
        "!document.getElementById('games-rules').classList.contains('is-open')"
    )
    report("модалка закрыта: %s" % closed)
    ok = ok and bool(closed)

    celebration = await page.eval(
        "(() => { window.GarnyDS.celebrate();"
        " const c = document.getElementById('fx-canvas');"
        " return { active: c.classList.contains('is-active'),"
        " w: c.width, h: c.height }; })()"
    ) or {}
    report(
        "фейерверк: активен=%s, canvas=%sx%s"
        % (celebration.get("active"), celebration.get("w"), celebration.get("h"))
    )
    ok = ok and bool(celebration.get("active")) and int(celebration.get("w") or 0) > 0

    await asyncio.sleep(0.6)
    painted = await page.eval(
        "(() => { const c = document.getElementById('fx-canvas');"
        " const ctx = c.getContext('2d');"
        " if (!ctx) { return -1; }"
        " const data = ctx.getImageData(0, 0, c.width, c.height).data;"
        " let count = 0;"
        " for (let i = 3; i < data.length; i += 4) { if (data[i] > 0) { count += 1; } }"
        " return count; })()"
    )
    report("пикселей фейерверка: %s" % painted)
    ok = ok and int(painted or 0) > 20

    try:
        await click(page, '[data-act="delete"]')
    except Exception:  # noqa: BLE001
        pass
    return ok


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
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
        return await check_rules(page)
    finally:
        await page.close()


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
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся")
        return 1
    report("сервер поднят на порту %s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_rules_"))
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
    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
