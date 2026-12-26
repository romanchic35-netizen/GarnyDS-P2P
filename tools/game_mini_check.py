# -*- coding: utf-8 -*-
"""Проверка окна партии поверх всех окон (?mini=1) в headless-браузере.

Окно партии — отдельное безрамочное окно поверх всех окон: системной рамки
Windows у него нет, её заменяет своя шапка (перетаскивание, «Свернуть»,
«Закрыть») и ручка размера в правом нижнем углу. Стол создаётся через API
локального сервера, затем открывается вкладка с адресом окна партии — тем же,
что открывает pywebview для кнопки «В окно». Проверяется:

* окно со столом: только стол, доска тянется на всю ширину окна, а стол
  целиком влезает в окно без большой прокрутки;
* своя шапка окна и ручка размера видны, шапка — полоса перетаскивания;
* кнопка «В зал» есть, опрос подтягивает ходы без WebSocket;
* закрытый стол возвращает окно в игровой зал;
* окно без стола (?mini=1&lobby=1) показывает зал целиком: каталог, создание
  стола и список столов, а созданный стол открывается прямо в этом окне;
* кнопка «В окно» в главном окне зовёт open_game_mini со столом и без него;
* разметка и main.py: безрамочное окно, мост мини-окна, ручка перетаскивания.
"""

from __future__ import annotations

import asyncio
import base64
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
    new_tab,
    start_server,
    wait_port,
)

OUT = ROOT / "tools" / "game_mini_report.txt"
SHOT = ROOT / "tools" / "game_mini.png"
SHOT_LOBBY = ROOT / "tools" / "game_mini_lobby.png"
PEER = "mini-peer-1"
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    # В файл пишем до печати в консоль: так отчёт виден, даже если вывод в
    # терминал задерживается.
    try:
        with OUT.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def api(port: int, method: str, path: str, payload=None) -> dict:
    """Запрос к локальному серверу (сертификат самоподписанный)."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    url = "https://127.0.0.1:%s%s" % (port, path)
    data = None
    headers: dict = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            body = response.read().decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        report("API %s %s -> ошибка (%s)" % (method, path, exc))
        return {}
    try:
        return json.loads(body)
    except ValueError:
        return {}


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


MINI_VIEW = """(() => {
  const s = window.GarnyDS.state;
  const t = s.gameTable || {};
  const disp = (sel) => {
    const el = document.querySelector(sel);
    return el ? getComputedStyle(el).display : null;
  };
  const board = document.getElementById('games-board');
  const placeholder = document.getElementById('games-placeholder');
  const bar = document.getElementById('game-mini-bar');
  const area = document.getElementById('games-board-area');
  const view = document.getElementById('games-table-view');
  const arena = document.getElementById('games-arena');
  return {
    mini: !!s.gameMiniWindow,
    miniKey: String(s.gameMiniKey || ''),
    miniTable: String(s.gameMiniTable || ''),
    tableId: String(t.id || ''),
    yourSeat: t.yourSeat == null ? null : Number(t.yourSeat),
    taken: (t.seats || []).filter((seat) => seat.taken).length,
    logLen: ((t.state || {}).log || []).length,
    screen: disp('#games-screen'),
    head: disp('.games-head'),
    lobby: disp('.games-lobby'),
    home: disp('#home-screen'),
    call: disp('#call-screen'),
    chat: disp('#chat-panel'),
    barDisplay: bar ? getComputedStyle(bar).display : null,
    barTitle: (document.getElementById('game-mini-bar-title') || {}).textContent || '',
    dragRegion: !!document.querySelector('#game-mini-drag.pywebview-drag-region'),
    minBtn: disp('#mini-win-min'),
    closeBtn: disp('#mini-win-close'),
    resizeHandle: disp('#mini-win-resize'),
    miniTableMode: document.body.classList.contains('is-mini-table'),
    catalogCards: document.querySelectorAll('#games-catalog .game-card').length,
    tableRows: document.querySelectorAll('#games-tables .game-table-row').length,
    boardLen: board ? board.innerHTML.length : -1,
    status: (document.getElementById('games-status').textContent || '').trim(),
    toMain: !!document.querySelector('#games-table-buttons [data-act="mini-to-main"]'),
    placeholder: placeholder ? (placeholder.textContent || '').trim() : '',
    placeholderDisplay: placeholder ? getComputedStyle(placeholder).display : null,
    areaPadding: area ? getComputedStyle(area).padding : '',
    areaOverflow: area ? Math.round(area.scrollHeight - area.clientHeight) : -1,
    arenaW: arena ? Math.round(arena.getBoundingClientRect().width) : -1,
    viewZoom: view ? String(view.style.zoom || '') : '',
    innerW: window.innerWidth,
    innerH: window.innerHeight,
  };
})()"""


async def open_mini_tab(
    debug_port: int, port: int, table_id: str = "", lobby: bool = False
) -> Page:
    """Открывает окно партии так же, как его открывает pywebview."""
    from websockets.asyncio.client import connect

    if table_id:
        url = "https://127.0.0.1:%s/?mini=1&table=%s&peer=%s&name=Mini" % (
            port,
            table_id,
            PEER,
        )
    else:
        url = "https://127.0.0.1:%s/?mini=1&lobby=1&peer=%s&name=Mini" % (port, PEER)
    socket_url = new_tab(debug_port, url)
    page = Page(await connect(socket_url, max_size=None, open_timeout=30))
    try:
        # События Runtime (консоль) не включаем: поток событий мешает ждать
        # ответ на запрос. Размер окна эмулируем под компактное окно pywebview.
        await page.send(
            "Emulation.setDeviceMetricsOverride",
            width=430,
            height=620,
            deviceScaleFactor=1,
            mobile=False,
        )
    except Exception as exc:  # noqa: BLE001
        report("окно партии: размер вкладки не задан — %s" % exc)
    return page


async def check_mini_page(page: Page, port: int, table_id: str) -> bool:
    """Окно партии: только стол, своя шапка, «В зал», опрос и возврат в зал."""
    ready = await page.wait_ready()
    report("окно партии: страница готова=%s" % ready)
    if not ready:
        return False
    opened = await wait_for(
        page, "!!(window.GarnyDS.state.gameTable && window.GarnyDS.state.gameTable.id)", timeout=20
    )
    info = await page.eval(MINI_VIEW) or {}
    report(
        "окно партии: стол открыт=%s, номер=%s, место=%s, доска=%s симв., статус «%s»"
        % (
            opened,
            info.get("tableId"),
            info.get("yourSeat"),
            info.get("boardLen"),
            info.get("status"),
        )
    )
    report(
        "окно партии: экран=%s, шапка зала=%s, лобби=%s, меню=%s, звонок=%s, чат=%s"
        % (
            info.get("screen"),
            info.get("head"),
            info.get("lobby"),
            info.get("home"),
            info.get("call"),
            info.get("chat"),
        )
    )
    report(
        "окно партии: своя шапка=%s (заголовок «%s»), перетаскивание=%s, "
        "свернуть=%s, закрыть=%s, ручка размера=%s"
        % (
            info.get("barDisplay"),
            (info.get("barTitle") or "").strip(),
            info.get("dragRegion"),
            info.get("minBtn"),
            info.get("closeBtn"),
            info.get("resizeHandle"),
        )
    )
    report(
        "окно партии: окно %sx%s, доска %s px, масштаб стола «%s», "
        "прокрутка стола %s px, отступ области «%s»"
        % (
            info.get("innerW"),
            info.get("innerH"),
            info.get("arenaW"),
            info.get("viewZoom") or "1",
            info.get("areaOverflow"),
            info.get("areaPadding"),
        )
    )
    ok = (
        bool(opened)
        and info.get("mini") is True
        and info.get("tableId") == table_id
        and info.get("miniTableMode") is True
        and int(info.get("boardLen") or 0) > 0
        and info.get("screen") != "none"
        # Со столом окно и есть один стол: шапка зала и лобби скрыты.
        and info.get("head") == "none"
        and info.get("lobby") == "none"
        and info.get("home") == "none"
        and info.get("call") == "none"
        and info.get("toMain") is True
        # Безрамочное окно: своя шапка, полоса перетаскивания и ручка размера.
        and info.get("barDisplay") == "flex"
        and info.get("dragRegion") is True
        and info.get("minBtn") not in (None, "none")
        and info.get("closeBtn") not in (None, "none")
        and info.get("resizeHandle") not in (None, "none")
        # Доска тянется на всю ширину окна и стол влезает без большой прокрутки.
        and info.get("areaPadding") == "8px"
        and int(info.get("arenaW") or 0) >= 320
        and int(info.get("areaOverflow") or 0) <= 160
        # Пока стол открыт, заглушка «Стол закрыт» не видна.
        and info.get("placeholderDisplay") == "none"
    )

    # Опрос: ход делается в обход окна партии (как будто с другого клиента) —
    # окно обязано показать его само, WebSocket в окне партии не открывается.
    before_log = int(info.get("logLen") or 0)
    acted = api(
        port,
        "POST",
        "/api/games/tables/%s/act" % table_id,
        {"peerId": PEER, "move": 4},
    )
    report("окно партии: ход сделан через API=%s" % bool(acted.get("id")))
    polled = await wait_for(
        page,
        "((window.GarnyDS.state.gameTable || {}).state.log || []).length > %d" % before_log,
        timeout=15,
    )
    after = await page.eval(MINI_VIEW) or {}
    report(
        "окно партии: опрос подтянул ход — записей в журнале %s -> %s"
        % (before_log, after.get("logLen"))
    )
    ok = ok and bool(acted.get("id")) and bool(polled)

    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if data:
        SHOT.write_bytes(base64.b64decode(data))
        report("окно партии: скриншот %s" % SHOT)
    else:
        report("окно партии: скриншот не получен")

    # Стол закрыли: окно возвращается в игровой зал — там можно выбрать
    # другую игру и создать новый стол, не закрывая окно.
    closed = api(port, "DELETE", "/api/games/tables/%s?peer=%s" % (table_id, PEER))
    report("окно партии: стол закрыт на сервере=%s" % bool(closed.get("closed")))
    gone = await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=15)
    await asyncio.sleep(0.8)
    empty = await page.eval(MINI_VIEW) or {}
    report(
        "окно партии: после закрытия стол %s, шапка зала=%s, лобби=%s, "
        "режим стола=%s, каталог=%s карточек, заглушка=%s"
        % (
            "убран" if gone else "остался",
            empty.get("head"),
            empty.get("lobby"),
            empty.get("miniTableMode"),
            empty.get("catalogCards"),
            empty.get("placeholderDisplay"),
        )
    )
    ok = (
        ok
        and bool(closed.get("closed"))
        and bool(gone)
        and empty.get("miniTableMode") is False
        and empty.get("head") not in (None, "none")
        and empty.get("lobby") not in (None, "none")
        and int(empty.get("catalogCards") or 0) > 0
        and empty.get("placeholderDisplay") in (None, "none")
    )
    return ok


async def check_mini_lobby(debug_port: int, port: int) -> bool:
    """Окно без стола (?mini=1&lobby=1): игровой зал целиком и стол прямо в нём."""
    page = await open_mini_tab(debug_port, port, lobby=True)
    try:
        ready = await page.wait_ready()
        report("окно зала: страница готова=%s" % ready)
        if not ready:
            return False
        await wait_for(
            page, "document.querySelectorAll('#games-catalog .game-card').length > 0", timeout=20
        )
        info = await page.eval(MINI_VIEW) or {}
        report(
            "окно зала: шапка=%s, лобби=%s, своя шапка=%s, перетаскивание=%s, "
            "ручка=%s, каталог=%s карточек, столов=%s, режим стола=%s"
            % (
                info.get("head"),
                info.get("lobby"),
                info.get("barDisplay"),
                info.get("dragRegion"),
                info.get("resizeHandle"),
                info.get("catalogCards"),
                info.get("tableRows"),
                info.get("miniTableMode"),
            )
        )
        ok = (
            info.get("mini") is True
            and info.get("miniTableMode") is False
            and info.get("head") not in (None, "none")
            and info.get("lobby") not in (None, "none")
            and info.get("home") == "none"
            and info.get("call") == "none"
            and info.get("barDisplay") == "flex"
            and info.get("dragRegion") is True
            and info.get("resizeHandle") not in (None, "none")
            and int(info.get("catalogCards") or 0) > 0
            and info.get("placeholderDisplay") in (None, "none")
        )

        shot = await page.send("Page.captureScreenshot", format="png")
        data = shot.get("data") or ""
        if data:
            SHOT_LOBBY.write_bytes(base64.b64decode(data))
            report("окно зала: скриншот %s" % SHOT_LOBBY)

        # Стол создаётся прямо в окне зала: «Играть с ботами».
        await click(page, '[data-game="tictactoe"]')
        await asyncio.sleep(0.4)
        await click(page, '[data-act="quick-table"]')
        started = await wait_for(
            page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=20
        )
        await asyncio.sleep(0.8)
        table = await page.eval(MINI_VIEW) or {}
        report(
            "окно зала: стол создан=%s (%s), шапка зала=%s, лобби=%s, режим стола=%s, "
            "доска=%s симв., доска %s px"
            % (
                started,
                table.get("tableId"),
                table.get("head"),
                table.get("lobby"),
                table.get("miniTableMode"),
                table.get("boardLen"),
                table.get("arenaW"),
            )
        )
        ok = (
            ok
            and bool(started)
            and str(table.get("tableId") or "") != ""
            and table.get("miniTableMode") is True
            and table.get("head") == "none"
            and table.get("lobby") == "none"
            and int(table.get("boardLen") or 0) > 0
            and int(table.get("arenaW") or 0) >= 320
        )

        # Опрос окна работает и для стола, созданного в нём: ход с другого
        # клиента (API) появляется в окне без WebSocket.
        table_id = str(table.get("tableId") or "")
        before_log = int(table.get("logLen") or 0)
        acted = api(
            port,
            "POST",
            "/api/games/tables/%s/act" % table_id,
            {"peerId": PEER, "move": 4},
        )
        polled = await wait_for(
            page,
            "((window.GarnyDS.state.gameTable || {}).state.log || []).length > %d" % before_log,
            timeout=15,
        )
        report(
            "окно зала: ход через API=%s, опрос подтянул его=%s"
            % (bool(acted.get("id")), polled)
        )
        ok = ok and bool(acted.get("id")) and bool(polled)

        # «К списку» возвращает в игровой зал внутри того же окна.
        if await page.eval("!!document.querySelector('[data-act=\"close-table\"]')"):
            await click(page, '[data-act="close-table"]')
            back = await wait_for(
                page,
                "document.body.classList.contains('is-mini-table') === false",
                timeout=10,
            )
            await asyncio.sleep(0.5)
            lobby = await page.eval(MINI_VIEW) or {}
            report(
                "окно зала: «К списку» вернул зал=%s (шапка=%s, лобби=%s, режим стола=%s)"
                % (
                    back,
                    lobby.get("head"),
                    lobby.get("lobby"),
                    lobby.get("miniTableMode"),
                )
            )
            ok = (
                ok
                and bool(back)
                and lobby.get("miniTableMode") is False
                and lobby.get("head") not in (None, "none")
                and lobby.get("lobby") not in (None, "none")
            )
        else:
            report("окно зала: кнопки «К списку» нет — шаг пропущен")
            ok = False
        if table_id:
            api(port, "DELETE", "/api/games/tables/%s?peer=%s" % (table_id, PEER))
        return ok
    finally:
        await page.close()


MAIN_BUTTON = """(() => {
  const s = window.GarnyDS.state;
  const label = document.querySelector('#games-min-btn .games-min-label');
  const btn = document.getElementById('games-min-btn');
  return {
    args: Array.isArray(window.__miniArgs) ? window.__miniArgs : null,
    native: String(s.gamesMiniNative || ''),
    lobbyNative: !!s.gamesMiniLobby,
    gamesOpen: !!s.gamesOpen,
    minimized: !!s.gamesMinimized,
    label: label ? (label.textContent || '').trim() : '',
    title: btn ? (btn.title || '') : '',
    disabled: btn ? !!btn.disabled : null,
  };
})()"""

# Мост pywebview в браузере отсутствует, поэтому подменяем его: проверяем, что
# кнопка «В окно» зовёт open_game_mini с нужными аргументами. mini_windows
# отвечает так же, как настоящее окно: открыт стол или окно игрового зала.
MOCK_API = """(() => {
  window.__miniArgs = null;
  window.__closedMini = null;
  window.pywebview = { api: {
    open_game_mini: (...args) => { window.__miniArgs = args; return Promise.resolve(true); },
    close_game_mini: (id) => { window.__closedMini = id; return Promise.resolve(true); },
    mini_to_main: () => Promise.resolve(true),
    mini_windows: () => Promise.resolve(
      window.__miniArgs && String(window.__miniArgs[0] || '')
        ? [String(window.__miniArgs[0])]
        : ['lobby']
    )
  } };
  return true;
})()"""


async def check_main_button(page: Page) -> bool:
    """Кнопка «В окно» в главном окне: окно стола и окно игрового зала."""
    # Подменяем мост pywebview: в браузере его нет, а проверить вызов нужно.
    await page.eval(MOCK_API)
    # Зал перерисовывает подпись кнопки при открытии, поэтому открываем его
    # заново уже с подменённым мостом.
    if await page.eval("!!document.querySelector('#games-screen.is-open')"):
        await page.eval("document.getElementById('games-close-btn').click(); true")
        await asyncio.sleep(0.3)
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(0.8)
    idle = await page.eval(MAIN_BUTTON) or {}
    report(
        "главное окно: без стола кнопка «%s» доступна=%s, подсказка «%s»"
        % (idle.get("label"), idle.get("disabled") is False, idle.get("title"))
    )
    ok = (
        idle.get("label") == "В окно"
        and idle.get("disabled") is False
        and "зал" in str(idle.get("title") or "")
    )
    # Без открытого стола окно открывает игровой зал целиком.
    await page.eval("document.getElementById('games-min-btn').click(); true")
    await asyncio.sleep(0.8)
    lobby_call = await page.eval(MAIN_BUTTON) or {}
    args = lobby_call.get("args") or []
    report(
        "главное окно: без стола -> open_game_mini(%s), окно зала=%s"
        % (", ".join(str(item) for item in args), lobby_call.get("lobbyNative"))
    )
    ok = (
        ok
        and len(args) == 4
        and str(args[0]) == ""
        and str(args[1]) == ""
        and lobby_call.get("lobbyNative") is True
    )

    # Теперь со столом: окно открывается на этот стол.
    await click(page, '[data-game="tictactoe"]')
    await asyncio.sleep(0.4)
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15
    )
    table_id = await page.eval("String((window.GarnyDS.state.gameTable || {}).id || '')")
    report("главное окно: стол для кнопки «В окно»=%s (%s)" % (started, table_id))
    if not started or not table_id:
        return False

    await page.eval("document.getElementById('games-min-btn').click(); true")
    await asyncio.sleep(0.8)
    info = await page.eval(MAIN_BUTTON) or {}
    args = info.get("args") or []
    report(
        "главное окно: кнопка «%s» -> open_game_mini(%s), зал открыт=%s, свёрнут=%s"
        % (
            info.get("label"),
            ", ".join(str(item) for item in args),
            info.get("gamesOpen"),
            info.get("minimized"),
        )
    )
    ok = (
        ok
        and len(args) == 4
        and str(args[0]) == str(table_id)
        and bool(args[1])
        and info.get("native") == str(table_id)
        and info.get("lobbyNative") is False
        and info.get("gamesOpen") is True
        and info.get("minimized") is False
        and info.get("label") == "В окно"
    )
    # «Закрыть стол» в главном окне закрывает и окно партии.
    await page.eval(
        "(() => { window.__closedMini = null;"
        " window.pywebview.api.close_game_mini = (id) => { window.__closedMini = id;"
        " return Promise.resolve(true); }; return true; })()"
    )
    has_delete = await page.eval(
        "!!document.querySelector('#games-table-view [data-act=\\\"delete\\\"]')"
    )
    if has_delete:
        await click(page, "#games-table-view [data-act=\"delete\"]")
        await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=10)
        closed = await page.eval("window.__closedMini")
        report(
            "главное окно: закрытие стола закрыло окно партии=%s (%s)" % (bool(closed), closed)
        )
        ok = ok and str(closed) == str(table_id)
    else:
        report("главное окно: кнопки «Закрыть стол» нет — шаг пропущен")
    return ok


def check_static() -> bool:
    """Разметка, стили и main.py: безрамочное окно и его своя шапка."""
    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    checks = [
        ("main.py: окно без системной рамки", "frameless=True" in main_py),
        ("main.py: тень безрамочного окна", "shadow=True" in main_py),
        ("main.py: окно игрового зала", 'MINI_LOBBY_KEY = "lobby"' in main_py),
        ("main.py: адрес окна зала ?lobby=1", 'params["lobby"] = "1"' in main_py),
        ("main.py: сворачивание окна", "def mini_minimize(" in main_py),
        ("main.py: размер окна из JS", "def mini_resize(" in main_py),
        ("index.html: полоса перетаскивания", 'id="game-mini-drag"' in html),
        ("index.html: класс pywebview для перетаскивания", "pywebview-drag-region" in html),
        ("index.html: кнопка «Свернуть» окна", 'id="mini-win-min"' in html),
        ("index.html: кнопка «Закрыть» окна", 'id="mini-win-close"' in html),
        ("index.html: ручка размера окна", 'id="mini-win-resize"' in html),
        ("styles.css: своя шапка окна", "body.is-game-mini .game-mini-bar" in css),
        ("styles.css: зал в окне без стола",
         "body.is-game-mini:not(.is-mini-table) .games-lobby" in css),
        ("styles.css: отступ области стола остался 8px",
         "body.is-game-mini .games-board-area {" in css and "padding: 8px;" in css),
        ("app.js: подгонка стола под окно", "function gameMiniFitTable()" in js),
        ("app.js: ручка размера окна", "function gameMiniResizeStart(" in js),
        ("app.js: своя шапка окна", "function setupGameMiniBar()" in js),
        ("app.js: зал без стола в окне", 'state.gameMiniKey = params.table || "lobby"' in js),
    ]
    ok = True
    for name, passed in checks:
        report("%s %s" % ("OK  " if passed else "FAIL", name))
        ok = ok and bool(passed)
    return ok


def main_socket(debug_port: int, port: int) -> str:
    """CDP-адрес главного окна: вкладка приложения, открытая не с ?mini=1."""
    list_url = "http://127.0.0.1:%s/json/list" % debug_port
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(list_url, timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") != "page":
                continue
            url = str(target.get("url") or "")
            if "mini=1" in url:
                continue
            if url.startswith("https://127.0.0.1:%s" % port) and target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        time.sleep(0.3)
    return ""


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    table = api(
        port,
        "POST",
        "/api/games/tables",
        {
            "peerId": PEER,
            "name": "Mini",
            "gameId": "tictactoe",
            "players": 3,
            "bots": 1,
            "botLevel": "easy",
        },
    )
    table_id = str(table.get("id") or "")
    report("стол создан через API: %s" % (table_id or "нет"))
    if not table_id:
        return False
    started = api(port, "POST", "/api/games/tables/%s/start" % table_id, {"peerId": PEER})
    report("партия началась: %s" % bool(started.get("started")))

    ok = False
    mini = await open_mini_tab(debug_port, port, table_id)
    try:
        ok = await check_mini_page(mini, port, table_id)
    finally:
        await mini.close()

    socket_url = main_socket(debug_port, port)
    if not socket_url:
        report("главное окно: вкладка приложения не найдена в CDP")
        ok = False
    else:
        main_page = Page(await connect(socket_url, max_size=None, open_timeout=30))
        try:
            await main_page.send("Runtime.enable")
            if await main_page.wait_ready():
                ok = (await check_main_button(main_page)) and ok
            else:
                report("главное окно: страница не готова")
                ok = False
        finally:
            await main_page.close()

    # Убираем за собой: стол мог остаться, если шаг закрытия не выполнялся.
    api(port, "DELETE", "/api/games/tables/%s?peer=%s" % (table_id, PEER))
    # Окно без стола — это игровой зал целиком: в нём создаётся стол и идёт игра.
    lobby_ok = await check_mini_lobby(debug_port, port)
    report("окно зала: итог=%s" % lobby_ok)
    ok = ok and bool(lobby_ok)
    # Разметка и main.py: безрамочное окно и его своя шапка.
    static_ok = check_static()
    report("статическая проверка: итог=%s" % static_ok)
    ok = ok and bool(static_ok)
    return ok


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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_mini_"))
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

