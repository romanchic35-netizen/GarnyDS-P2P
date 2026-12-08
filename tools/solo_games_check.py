"""Проверка игр без комнаты: боты ходят, а интерфейс это видит (CDP).

Главная комната не создаётся: страница открывается как в главном меню, где
WebSocket-рассылки нет и состояние стола можно получить только запросом.
Проверяется:

* зал игр открывается без комнаты, сокета нет (`state.ws === null`);
* стол «Крестики-нолики» 10×10 с ботом создаётся и стартует;
* после хода человека интерфейс сам подтягивает ответ бота за 1–3 секунды
  (опрос стола `state.gamePoll`), без действий игрока;
* «К списку» останавливает опрос и закрывает стол;
* в комнате опрос не включается — состоянием заведует WebSocket, но ход бота
  всё равно виден.

Запуск: python tools/solo_games_check.py
Отчёт: tools/solo_games_report.txt
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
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
from games_ui_check import page_socket, wait_for  # noqa: E402

OUT = ROOT / "tools" / "solo_games_report.txt"
lines: list[str] = []
failures: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = "" if not detail else " — %s" % detail
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


FORM_JS = """(() => {
  const set = (selector, value) => {
    const el = document.querySelector(selector);
    if (!el) { return false; }
    el.value = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  };
  return {
    size: set('[data-option="size"]', '10'),
    players: set('[data-field="players"]', '2'),
    bots: set('[data-field="bots"]', '1'),
  };
})()"""

STATE_JS = """(() => {
  const state = window.GarnyDS.state;
  const table = state.gameTable || null;
  const view = (table && table.state) || {};
  const cells = Array.isArray(view.cells) ? view.cells.map((v) => Number(v) || 0) : [];
  const board = document.getElementById('games-board');
  return {
    inCall: !!state.inCall,
    wsState: state.ws ? state.ws.readyState : null,
    gamesOpen: !!state.gamesOpen,
    tableId: table ? table.id : '',
    started: !!(table && table.started),
    turn: view.turn == null ? null : Number(view.turn),
    humans: cells.filter((v) => v === 1).length,
    bots: cells.filter((v) => v === 2).length,
    pollId: state.gamePoll.id || '',
    pollActive: !!state.gamePoll.active,
    pollTimer: state.gamePoll.timer || 0,
    pollErrors: state.gamePoll.errors || 0,
    boardLen: board ? String(board.innerHTML || '').length : 0,
  };
})()"""


async def open_games(page: Page) -> bool:
    opened = await page.eval(
        "(() => { const screen = document.getElementById('games-screen');"
        " if (screen && screen.classList.contains('is-open')) { return true; }"
        " const btn = document.getElementById('games-toggle-btn');"
        " if (!btn) { return false; } btn.click(); return true; })()"
    )
    if not opened:
        return False
    return await wait_for(page, "!!window.GarnyDS.state.gamesOpen", timeout=10)


async def create_bot_table(page: Page) -> str:
    """Создаёт стол «Крестики-нолики» 10×10 с одним ботом и запускает партию."""

    # Каталог игр приезжает запросом, поэтому кнопку игры ждём, а не кликаем вслепую.
    if not await wait_for(
        page, "!!document.querySelector('[data-game=\"tictactoe\"]')", timeout=15
    ):
        report("каталог игр не появился")
        return ""
    await page.eval("document.querySelector('[data-game=\"tictactoe\"]').click(); true")
    await asyncio.sleep(0.4)
    await page.eval(FORM_JS)
    await asyncio.sleep(0.3)
    await page.eval("document.querySelector('[data-act=\"create-table\"]').click(); true")
    if not await wait_for(page, "!!(window.GarnyDS.state.gameTable || {}).id", timeout=15):
        return ""
    await page.eval("document.querySelector('[data-act=\"start\"]').click(); true")
    started = await wait_for(
        page, "!!(window.GarnyDS.state.gameTable || {}).started", timeout=15
    )
    info = await page.eval(STATE_JS) or {}
    if not started:
        report("партия не началась: %s" % (info,))
        return ""
    return str(info.get("tableId") or "")


async def play_one_move(page: Page, label: str) -> bool:
    """Ходит человеком в свободную клетку и ждёт ответ бота без своих действий."""

    ok = True
    info = await page.eval(STATE_JS) or {}
    if info.get("turn") != 0:
        return check("%s: первый ход у человека" % label, False, str(info.get("turn")))
    humans_before = int(info.get("humans") or 0)
    bots_before = int(info.get("bots") or 0)
    board_before = int(info.get("boardLen") or 0)
    clicked = await page.eval(
        "(() => { const cell = document.querySelector('[data-gcell=\"0\"]');"
        " if (!cell) { return false; } cell.click(); return true; })()"
    )
    ok = check("%s: клетка для хода найдена" % label, bool(clicked)) and ok
    if not clicked:
        return False

    # Ключевая проверка: бот отвечает, а интерфейс узнаёт об этом сам — без
    # комнаты и без действий игрока (опрос стола вместо WebSocket).
    answer = await wait_for(
        page,
        "(() => { const t = window.GarnyDS.state.gameTable || {};"
        " const v = t.state || {}; const c = Array.isArray(v.cells) ? v.cells : [];"
        " return c.filter((x) => Number(x) === 2).length > %d; })()" % bots_before,
        timeout=15,
    )
    after = await page.eval(STATE_JS) or {}
    ok = check(
        "%s: ход человека засчитан" % label,
        int(after.get("humans") or 0) > humans_before,
        "было %s, стало %s" % (humans_before, after.get("humans")),
    ) and ok
    ok = check(
        "%s: интерфейс получил ответ бота" % label,
        bool(answer),
        "метки бота: было %s, стало %s" % (bots_before, after.get("bots")),
    ) and ok
    ok = check(
        "%s: доска перерисована" % label,
        int(after.get("boardLen") or 0) != board_before,
        "было %s, стало %s" % (board_before, after.get("boardLen")),
    ) and ok
    return ok


async def check_solo(page: Page) -> bool:
    ok = True
    report("--- игры без комнаты ---")
    opened = await open_games(page)
    ok = check("зал игр открылся без комнаты", opened) and ok
    if not opened:
        return False
    info = await page.eval(STATE_JS) or {}
    ok = check("комнаты нет", not info.get("inCall"), str(info.get("inCall"))) and ok
    ok = check("WebSocket не открыт", info.get("wsState") is None, str(info.get("wsState"))) and ok

    table_id = await create_bot_table(page)
    ok = check("стол с ботом создан и партия началась", bool(table_id), table_id) and ok
    if not table_id:
        return False

    info = await page.eval(STATE_JS) or {}
    ok = check(
        "опрос открытого стола запущен",
        str(info.get("pollId") or "") == table_id and bool(info.get("pollActive")),
    ) and ok

    ok = await play_one_move(page, "без комнаты") and ok

    await page.eval("document.querySelector('[data-act=\"close-table\"]').click(); true")
    await asyncio.sleep(1.2)
    closed = await page.eval(STATE_JS) or {}
    ok = check(
        "«К списку» остановил опрос",
        str(closed.get("pollId") or "") == "" and not closed.get("pollActive"),
    ) and ok
    ok = check("«К списку» закрыл стол", not closed.get("tableId"), str(closed.get("tableId"))) and ok
    return ok


async def check_room(page: Page) -> bool:
    ok = True
    report("--- игры в комнате ---")
    joined = await page.eval(
        "window.GarnyDS.startCall({ mode: 'host' })"
        ".then(() => 'ok').catch((e) => 'err: ' + (e && e.message))"
    )
    report("вход в комнату: %s" % joined)
    ready = await wait_for(
        page,
        "!!(window.GarnyDS.state.ws && window.GarnyDS.state.ws.readyState === 1)",
        timeout=30,
    )
    ok = check("WebSocket комнаты открыт", ready) and ok
    if not ready:
        return False

    if not await open_games(page):
        return check("зал игр открылся в комнате", False)

    table_id = await create_bot_table(page)
    ok = check("стол в комнате создан и партия началась", bool(table_id), table_id) and ok
    if not table_id:
        return False

    info = await page.eval(STATE_JS) or {}
    ok = check(
        "в комнате опрос не включается",
        str(info.get("pollId") or "") == "" and not info.get("pollActive"),
    ) and ok

    ok = await play_one_move(page, "в комнате") and ok
    return ok


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена: %s" % socket_url)
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    if not await page.wait_ready(timeout=30):
        report("страница не готова")
        await page.close()
        return False
    solo = await check_solo(page)
    room = await check_room(page)
    await page.close()
    return solo and room


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass
    edge = find_edge()
    if edge is None:
        report("Edge не найден")
        save_report()
        return 1
    report("браузер: %s" % edge)
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся")
        save_report()
        return 1
    report("сервер поднят на порту %s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_solo_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    report("браузер запущен, отладка на порту %s" % debug_port)
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        ok = check("сценарий прошёл без исключений", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
    save_report()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

