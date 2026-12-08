"""Проверка доски нард в headless-браузере через CDP.

Создаёт столы для длинных и коротких нард, читает публичное состояние,
проверяет разметку доски, делает по одному ходу кликом и сохраняет скриншоты.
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

OUT = ROOT / "tools" / "bg_ui_report.txt"
VARIANTS = ["long", "short"]
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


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
        await asyncio.sleep(0.4)
    return False


async def click(page: Page, selector: str) -> None:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { throw new Error('нет элемента: ' + %s); }"
        " el.click(); return true; })()" % (json.dumps(selector), json.dumps(selector))
    )
    await page.eval(code)


async def click_dataset(page: Page, selector: str, name: str):
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { return null; } el.click(); return el.dataset[%s]; })()"
        % (json.dumps(selector), json.dumps(name))
    )
    return await page.eval(code)


VIEW_JS = """(() => {
  const table = window.GarnyDS.state.gameTable || {};
  const view = table.state || {};
  const board = document.getElementById('games-board');
  const count = (sel) => (board ? board.querySelectorAll(sel).length : 0);
  const points = Array.isArray(view.points) ? view.points : [];
  return {
    started: !!table.started,
    finished: !!table.finished,
    error: table.error || '',
    variant: view.variant || '',
    points: points.length,
    total: points.reduce((sum, item) => sum + Math.abs(Number(item) || 0), 0),
    home: Array.isArray(view.home) ? view.home.length : 0,
    rolled: Array.isArray(view.rolled) ? view.rolled.map(Number) : [],
    used: Array.isArray(view.usedDice) ? view.usedDice.length : 0,
    headLimit: Number(view.headLimit) || 0,
    headUsed: Number(view.headUsed) || 0,
    hint: String(view.hint || ''),
    moves: Array.isArray(view.moves) ? view.moves.length : 0,
    needEntry: !!view.needEntry,
    flip: !!view.flip,
    pointsDom: count('.bg-point'),
    diceDom: count('.bg-die'),
    trayDom: count('.bg-tray'),
    barDom: count('.bg-bar-col'),
    courtDom: count('.bg-court'),
    sideDom: count('.bg-side'),
    selectedDom: count('.bg-point.is-selected'),
    pickDom: count('[data-gbg]'),
    targetDom: count('[data-gbgt]'),
    offDom: count('[data-gbgoff]'),
    status: (document.getElementById('games-status').textContent || '').trim(),
    actions: (document.getElementById('games-actions').textContent || '').trim(),
  };
})()"""


async def view_info(page: Page) -> dict:
    return await page.eval(VIEW_JS) or {}


async def set_variant(page: Page, variant: str) -> str:
    code = (
        "(() => { const el = document.querySelector('[data-option=\"variant\"]');"
        " if (!el) { return 'нет поля варианта'; }"
        " el.value = %s;"
        " el.dispatchEvent(new Event('change', { bubbles: true }));"
        " return el.value; })()" % json.dumps(variant)
    )
    return str(await page.eval(code) or "")


async def shoot(page: Page, name: str) -> str:
    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if not data:
        return ""
    path = ROOT / "tools" / name
    path.write_bytes(base64.b64decode(data))
    return str(path)


async def shoot_board(page: Page, name: str) -> str:
    rect = await page.eval(
        "(() => { const el = document.querySelector('.bg-wrap');"
        " if (!el) { return null; }"
        " el.scrollIntoView({ block: 'center' });"
        " const box = el.getBoundingClientRect();"
        " return { x: Math.max(0, box.x - 8), y: Math.max(0, box.y - 8),"
        " width: box.width + 16, height: box.height + 16 }; })()"
    )
    if not rect:
        return ""
    await asyncio.sleep(0.3)
    rect = await page.eval(
        "(() => { const el = document.querySelector('.bg-wrap');"
        " if (!el) { return null; }"
        " const box = el.getBoundingClientRect();"
        " return { x: Math.max(0, box.x - 8), y: Math.max(0, box.y - 8),"
        " width: box.width + 16, height: box.height + 16 }; })()"
    )
    if not rect:
        return ""
    shot = await page.send(
        "Page.captureScreenshot",
        format="png",
        clip={
            "x": float(rect["x"]),
            "y": float(rect["y"]),
            "width": float(rect["width"]),
            "height": float(rect["height"]),
            "scale": 1.5,
        },
    )
    data = shot.get("data") or ""
    if not data:
        return ""
    path = ROOT / "tools" / name
    path.write_bytes(base64.b64decode(data))
    return str(path)


async def drop_table(page: Page) -> None:
    try:
        await click(page, '[data-act="delete"]')
    except Exception:  # noqa: BLE001
        return
    await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=8)


async def check_variant(page: Page, variant: str) -> bool:
    ok = True
    await click(page, '[data-game="backgammon"]')
    await asyncio.sleep(0.4)
    picked = await set_variant(page, variant)
    report("%s: вариант в форме = %s" % (variant, picked))
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page,
        "(window.GarnyDS.state.gameTable || {}).started === true",
        timeout=15,
    )
    await asyncio.sleep(0.8)
    info = await view_info(page)
    report(
        "%s: старт=%s вариант=%s точек=%s шашек=%s дом=%s кубики=%s голова=%s/%s"
        % (
            variant,
            started,
            info.get("variant"),
            info.get("points"),
            info.get("total"),
            info.get("home"),
            info.get("rolled"),
            info.get("headUsed"),
            info.get("headLimit"),
        )
    )
    report(
        "%s: DOM двор=%s стороны=%s точки=%s кубики=%s лотки=%s бар=%s | статус: %s | действия: %s"
        % (
            variant,
            info.get("courtDom"),
            info.get("sideDom"),
            info.get("pointsDom"),
            info.get("diceDom"),
            info.get("trayDom"),
            info.get("barDom"),
            info.get("status"),
            info.get("actions"),
        )
    )
    report(
        "%s: подсказка=%s | ходов=%s | шашек доступно=%s | целей=%s | ввод с бара=%s | флип=%s"
        % (
            variant,
            info.get("hint"),
            info.get("moves"),
            info.get("pickDom"),
            info.get("targetDom"),
            info.get("needEntry"),
            info.get("flip"),
        )
    )
    if not started or info.get("error"):
        report("%s: стол не стартовал (%s)" % (variant, info.get("error")))
        ok = False
    if info.get("variant") != variant:
        report("%s: вариант в состоянии = %s" % (variant, info.get("variant")))
        ok = False
    if int(info.get("points") or 0) != 24 or int(info.get("total") or 0) != 30:
        report("%s: раскладка шашек неверная" % variant)
        ok = False
    if int(info.get("home") or 0) != 6:
        report("%s: домашних пунктов %s вместо 6" % (variant, info.get("home")))
        ok = False
    if int(info.get("courtDom") or 0) != 1 or int(info.get("sideDom") or 0) != 2:
        report("%s: DOM двора неверный" % variant)
        ok = False
    if int(info.get("pointsDom") or 0) != 24:
        report("%s: точек на доске %s вместо 24" % (variant, info.get("pointsDom")))
        ok = False
    if int(info.get("barDom") or 0) != 1 or int(info.get("trayDom") or 0) < 2:
        report("%s: DOM бара или лотков неверный" % variant)
        ok = False
    if not info.get("rolled"):
        report("%s: кубики не брошены" % variant)
        ok = False
    shot = await shoot_board(page, "bg_ui_%s.png" % variant)
    report("%s: скриншот доски %s" % (variant, shot or "не получен"))
    return ok and bool(shot)


async def play_one(page: Page, variant: str, ok: bool) -> bool:
    pick = await click_dataset(page, "[data-gbg]", "gbg")
    if pick is None:
        report("%s: нет доступных шашек для выбора" % variant)
        return False
    after = await view_info(page)
    report(
        "%s: выбрана шашка %s, выделено=%s, целей=%s"
        % (variant, pick, after.get("selectedDom"), after.get("targetDom"))
    )
    if int(after.get("selectedDom") or 0) < 1:
        report("%s: выбор шашки не подсветился" % variant)
        ok = False
    target = await click_dataset(page, "[data-gbgt]", "gbgt")
    if target is None:
        report("%s: нет подсвеченных целей после выбора" % variant)
        return False
    await asyncio.sleep(1.2)
    moved = await view_info(page)
    report(
        "%s: ход %s -> %s, кубики=%s, использовано=%s, статус: %s"
        % (variant, pick, target, moved.get("rolled"), moved.get("used"), moved.get("status"))
    )
    if moved.get("error"):
        report("%s: ошибка после хода: %s" % (variant, moved.get("error")))
        ok = False
    if int(moved.get("points") or 0) != 24 or int(moved.get("total") or 0) != 30:
        report("%s: шашки потерялись после хода" % variant)
        ok = False
    shot = await shoot_board(page, "bg_ui_%s_move.png" % variant)
    report("%s: скриншот после хода %s" % (variant, shot or "не получен"))
    return ok and bool(shot)


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена: %s" % socket_url)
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
        await page.eval("document.getElementById('games-toggle-btn').click(); true")
        await asyncio.sleep(1.0)
        opened = await page.eval(
            "document.getElementById('games-screen').classList.contains('is-open')"
        )
        report("экран игр открыт: %s" % opened)
        if not opened:
            return False
        ok = True
        for variant in VARIANTS:
            board_ok = await check_variant(page, variant)
            move_ok = await play_one(page, variant, board_ok)
            await drop_table(page)
            ok = board_ok and move_ok and ok
        return ok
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_bg_ui_"))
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
