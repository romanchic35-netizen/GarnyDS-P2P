"""Проверка кресел карточных игр и меню правого клика в полях ввода (CDP).

Что проверяется в живом окне Edge:

* `#games-arena` получает класс `is-cardgame`, кольца мест лежат в сетке;
* на каждое место рисуется кресло `.seat-chair` с номером, аватаром и именем;
* у ботов до старта есть кнопка «×», и она действительно освобождает место
  (место становится `.seat-chair.is-empty`, бот исчезает из состояния стола);
* после старта кнопок «×» нет, зато видны карты (`.chair-card-back`);
* на узком экране 420x760 кресла остаются в сетке и нет горизонтальной прокрутки;
* правый клик по полю ввода открывает `#input-menu` с пунктом «Вставить»,
  пункт «Очистить» очищает поле, а клик вне меню его закрывает.

Запуск: python tools\\seat_chair_check.py
"""

from __future__ import annotations

import asyncio
import base64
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

OUT = ROOT / "tools" / "seat_chair_report.txt"
SHOT = ROOT / "tools" / "seat_chair.png"
SHOT_LIVE = ROOT / "tools" / "seat_chair_live.png"
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)
    try:
        with OUT.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def check(flag: bool, message: str) -> bool:
    report(("  ок: " if flag else "  ОШИБКА: ") + message)
    return bool(flag)


FORM_JS = """(() => {
  const set = (selector, value) => {
    const el = document.querySelector(selector);
    if (!el) { return false; }
    el.value = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  };
  return { players: set('[data-field="players"]', '4'), bots: set('[data-field="bots"]', '2') };
})()"""

CHAIRS_JS = """(() => {
  const arena = document.getElementById('games-arena');
  const seats = document.getElementById('games-seats');
  const chairs = seats ? Array.from(seats.querySelectorAll('.seat-chair')) : [];
  const text = (node, selector) => {
    const found = node.querySelector(selector);
    return found ? String(found.textContent || '').trim() : '';
  };
  return {
    cardgame: !!arena && arena.classList.contains('is-cardgame'),
    chairs: chairs.length,
    rings: seats ? Array.from(seats.querySelectorAll('.seat-ring')).map((el) => el.className) : [],
    names: chairs.map((el) => text(el, '.chair-name')),
    numbers: chairs.map((el) => text(el, '.chair-no')),
    avatars: chairs.map((el) => (el.querySelector('.chair-avatar') ? 1 : 0)),
    bots: chairs.filter((el) => el.classList.contains('is-bot')).length,
    empty: chairs.filter((el) => el.classList.contains('is-empty')).length,
    remove: seats ? seats.querySelectorAll('[data-act="remove-bot"]').length : 0,
    join: seats ? seats.querySelectorAll('[data-act="join"]').length : 0,
    backs: seats ? seats.querySelectorAll('.chair-card-back').length : 0,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    arenaOverflow: arena ? arena.scrollWidth - arena.clientWidth : 0,
  };
})()"""

MENU_OPEN_JS = """(() => {
  const field = document.getElementById('chat-input');
  if (!field) { return { ok: false, reason: 'нет поля чата' }; }
  field.focus();
  field.value = 'проверка меню';
  field.dispatchEvent(new Event('input', { bubbles: true }));
  const rect = field.getBoundingClientRect();
  const event = new MouseEvent('contextmenu', {
    bubbles: true,
    cancelable: true,
    clientX: Math.round(rect.left + 16),
    clientY: Math.round(rect.top + 16),
  });
  field.dispatchEvent(event);
  const menu = document.getElementById('input-menu');
  return {
    ok: true,
    prevented: event.defaultPrevented,
    visible: !!menu && !menu.hidden && menu.classList.contains('is-visible'),
    items: menu ? Array.from(menu.querySelectorAll('[data-input-action]')).map((b) => b.dataset.inputAction) : [],
    labels: menu ? String(menu.textContent || '').trim() : '',
    field: field.value,
  };
})()"""

MENU_CLEAR_JS = """(async () => {
  const menu = document.getElementById('input-menu');
  const button = menu ? menu.querySelector('[data-input-action="clear"]') : null;
  if (!button) { return { ok: false }; }
  button.click();
  await new Promise((done) => setTimeout(done, 150));
  return {
    ok: true,
    field: String((document.getElementById('chat-input') || {}).value || ''),
    visible: !!menu && menu.classList.contains('is-visible'),
    hidden: !!menu && menu.hidden,
  };
})()"""

MENU_OUTSIDE_JS = """(() => {
  const field = document.getElementById('chat-input');
  if (field) { field.value = 'ещё проверка'; }
  const rect = field.getBoundingClientRect();
  field.dispatchEvent(new MouseEvent('contextmenu', {
    bubbles: true,
    cancelable: true,
    clientX: Math.round(rect.left + 16),
    clientY: Math.round(rect.top + 16),
  }));
  const menu = document.getElementById('input-menu');
  const opened = !!menu && menu.classList.contains('is-visible');
  document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
  const closed = !!menu && !menu.classList.contains('is-visible');
  return { opened: opened, closed: closed };
})()"""


async def join_room(page: Page) -> bool:
    joined = await page.eval(
        "window.GarnyDS.startCall({ mode: 'host' })"
        ".then(() => 'ok').catch((e) => 'err: ' + (e && e.message))"
    )
    report("вход в комнату: %s" % joined)
    for _ in range(40):
        ready = bool(
            await page.eval(
                "!!(window.GarnyDS.state.ws && window.GarnyDS.state.ws.readyState === 1)"
            )
        )
        if ready:
            report("WebSocket комнаты открыт")
            return True
        await asyncio.sleep(0.5)
    report("WebSocket комнаты не открылся")
    return False


async def open_durak_table(page: Page) -> bool:
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(0.8)
    await page.eval("document.querySelector('[data-game=\"durak\"]').click(); true")
    await asyncio.sleep(0.4)
    prepared = await page.eval(FORM_JS)
    report("форма подготовки: %s" % (prepared,))
    await asyncio.sleep(0.3)
    await page.eval("document.querySelector('[data-act=\"create-table\"]').click(); true")
    created = await wait_for(
        page,
        "!!(window.GarnyDS.state.gameTable && window.GarnyDS.state.gameTable.id)",
        timeout=15,
    )
    table_id = str(await page.eval("(window.GarnyDS.state.gameTable || {}).id || ''") or "")
    report("стол «Дурак» создан: %s, создан=%s" % (table_id or "—", created))
    return bool(created) and bool(table_id)


async def shot_to(page: Page, path: Path, label: str) -> None:
    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if not data:
        report("скриншот (%s) не получен" % label)
        return
    try:
        path.write_bytes(base64.b64decode(data))
    except OSError as exc:
        report("скриншот (%s) не сохранён: %s" % (label, exc))
        return
    report("скриншот (%s): %s" % (label, path))


async def check_chairs(page: Page) -> bool:
    ok = True
    await asyncio.sleep(0.8)
    before = await page.eval(CHAIRS_JS) or {}
    report("кресла до старта: %s" % (before,))
    ok = check(bool(before.get("cardgame")), "арена получила класс is-cardgame") and ok
    ok = check(int(before.get("chairs") or 0) == 4, "четыре кресла на четыре места") and ok
    ok = check(
        all(str(item).strip() for item in (before.get("numbers") or [])),
        "у каждого кресла есть номер места",
    ) and ok
    ok = check(
        all(bool(item) for item in (before.get("avatars") or [])),
        "у каждого кресла есть аватар",
    ) and ok
    ok = check(int(before.get("bots") or 0) == 2, "два бота за столом") and ok
    ok = check(int(before.get("remove") or 0) == 2, "у ботов есть кнопка «×»") and ok
    ok = check(int(before.get("overflow") or 0) <= 0, "арена без горизонтальной прокрутки") and ok
    await shot_to(page, SHOT, "кресла до старта")

    if int(before.get("remove") or 0):
        await page.eval("document.querySelector('[data-act=\"remove-bot\"]').click(); true")
        gone = await wait_for(
            page,
            "document.querySelectorAll('#games-seats .seat-chair.is-bot').length === 1",
            timeout=12,
        )
        after = await page.eval(CHAIRS_JS) or {}
        report("кресла после «×»: %s" % (after,))
        ok = check(bool(gone), "клик по «×» убрал бота") and ok
        ok = check(int(after.get("bots") or 0) == 1, "за столом остался один бот") and ok
        ok = check(int(after.get("empty") or 0) == 2, "освободилось второе место") and ok
        ok = check(int(after.get("remove") or 0) == 1, "«×» осталась только у бота") and ok

    await page.eval("document.querySelector('[data-act=\"start\"]').click(); true")
    started = await wait_for(page, "!!(window.GarnyDS.state.gameTable || {}).started", timeout=15)
    await asyncio.sleep(0.8)
    live = await page.eval(CHAIRS_JS) or {}
    report("кресла в партии: %s" % (live,))
    ok = check(bool(started), "партия началась") and ok
    ok = check(int(live.get("remove") or 0) == 0, "после старта кнопок «×» нет") and ok
    ok = check(int(live.get("backs") or 0) > 0, "в креслах видны рубашки карт") and ok
    await shot_to(page, SHOT_LIVE, "кресла в партии")

    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=420,
        height=760,
        deviceScaleFactor=1,
        mobile=True,
    )
    await asyncio.sleep(0.8)
    narrow = await page.eval(CHAIRS_JS) or {}
    report("кресла на узком экране 420x760: %s" % (narrow,))
    ok = check(int(narrow.get("chairs") or 0) == 4, "на узком экране остаются четыре кресла") and ok
    ok = check(
        int(narrow.get("arenaOverflow") or 0) <= 0,
        "на узком экране арена без горизонтальной прокрутки",
    ) and ok
    ok = check(
        int(narrow.get("overflow") or 0) <= 0,
        "на узком экране страница без горизонтальной прокрутки",
    ) and ok
    await page.send("Emulation.clearDeviceMetricsOverride")
    await asyncio.sleep(0.4)
    return ok


async def check_input_menu(page: Page) -> bool:
    ok = True
    opened = await page.eval(MENU_OPEN_JS) or {}
    report("меню поля ввода: %s" % (opened,))
    ok = check(bool(opened.get("ok")), "поле чата найдено") and ok
    ok = check(bool(opened.get("visible")), "правый клик открыл #input-menu") and ok
    ok = check(bool(opened.get("prevented")), "нативное меню подавлено") and ok
    items = [str(item) for item in (opened.get("items") or [])]
    ok = check("paste" in items, "в меню есть пункт «Вставить»") and ok
    ok = check("clear" in items, "в меню есть пункт «Очистить»") and ok

    cleared = await page.eval(MENU_CLEAR_JS) or {}
    report("пункт «Очистить»: %s" % (cleared,))
    ok = check(bool(cleared.get("ok")), "пункт «Очистить» нажат") and ok
    ok = check(not str(cleared.get("field") or ""), "поле очищено") and ok
    ok = check(not bool(cleared.get("visible")), "меню закрылось после действия") and ok
    ok = check(bool(cleared.get("hidden")), "меню скрыто атрибутом hidden") and ok

    outside = await page.eval(MENU_OUTSIDE_JS) or {}
    report("клик вне меню: %s" % (outside,))
    ok = check(bool(outside.get("opened")), "меню открылось повторно") and ok
    ok = check(bool(outside.get("closed")), "клик вне меню его закрыл") and ok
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
    await page.prepare_clipboard("https://127.0.0.1:%s" % port)
    ok = await join_room(page)
    if ok:
        ok = await open_durak_table(page)
    if ok:
        ok = await check_chairs(page)
    menu = await check_input_menu(page)
    await page.close()
    return ok and menu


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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_chair_"))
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
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
