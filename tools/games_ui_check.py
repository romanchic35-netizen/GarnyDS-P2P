"""Проверка игрового зала в headless-браузере через CDP.

Страница входит в комнату как хост, чтобы обновления столов приходили по
WebSocket, затем открывает экран игр, создаёт для каждой из девяти игр стол с
ботами, проверяет выбор сложности и покерный стол с фишками, сохраняет
скриншоты.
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

GAMES = [
    "tictactoe",
    "chess",
    "checkers",
    "backgammon",
    "battleship",
    "durak",
    "cvetosbros",
    "kozel",
    "poker",
]
OUT = ROOT / "tools" / "games_ui_report.txt"
SHOT = ROOT / "tools" / "games_ui.png"
SHOT_POKER = ROOT / "tools" / "games_ui_poker.png"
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


def page_socket(debug_port: int, app_port: int, timeout: float = 30.0) -> str:
    """Ищет среди целей CDP именно вкладку нашего приложения."""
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


async def table_info(page: Page) -> dict:
    code = """(() => {
      const g = window.GarnyDS;
      const t = g.state.gameTable || {};
      const board = document.getElementById('games-board');
      const classes = new Set();
      board.querySelectorAll('*').forEach((el) => el.classList.forEach((c) => classes.add(c)));
      return {
        id: t.id || '',
        gameId: t.gameId || '',
        started: !!t.started,
        finished: !!t.finished,
        error: t.error || '',
        status: (document.getElementById('games-status').textContent || '').trim(),
        actions: (document.getElementById('games-actions').textContent || '').trim(),
        seats: (document.getElementById('games-seats').textContent || '').trim(),
        boardLen: board.innerHTML.length,
        classes: Array.from(classes).sort().slice(0, 30),
        phase: (t.state && t.state.phase) || '',
        street: (t.state && t.state.street) || '',
        canAct: !!(t.state && t.state.canAct),
        pot: (t.state && t.state.pot) || 0,
        chips: board.querySelectorAll('.poker-chip').length,
        levels: (t.seats || []).map((s) => s.levelLabel || '').filter(Boolean),
      };
    })()"""
    return await page.eval(code) or {}


async def drop_table(page: Page) -> None:
    try:
        await click(page, '[data-act="delete"]')
    except Exception:  # noqa: BLE001
        return
    await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=8)


MINI_STATE = """(() => {
  const screen = document.getElementById('games-screen');
  const mini = document.getElementById('game-mini');
  if (!screen || !mini) { return null; }
  const cs = getComputedStyle(mini);
  return {
    minimized: screen.classList.contains('is-minimized'),
    display: getComputedStyle(screen).display,
    ariaHidden: screen.getAttribute('aria-hidden'),
    miniShown: !mini.hidden && cs.display !== 'none' && cs.visibility !== 'hidden',
    title: (document.getElementById('game-mini-title').textContent || '').trim(),
    status: (document.getElementById('game-mini-status').textContent || '').trim(),
    stateMin: !!window.GarnyDS.state.gamesMinimized,
  };
})()"""


async def check_mini_window(page: Page) -> bool:
    """Кнопка «Свернуть» прячет зал, мини-окно возвращает его по кнопке и клику."""
    try:
        clicked = await page.eval(
            "(() => { const btn = document.getElementById('games-min-btn');"
            " if (!btn) { return 'нет кнопки'; }"
            " if (btn.disabled) { return 'disabled'; }"
            " btn.click(); return 'ok'; })()"
        )
        await asyncio.sleep(0.5)
        hidden = await page.eval(MINI_STATE) or {}
        report(
            "мини-окно: клик «Свернуть»=%s, зал скрыт=%s (display=%s), мини-окно видно=%s,"
            " «%s» — %s"
            % (
                clicked,
                hidden.get("minimized"),
                hidden.get("display"),
                hidden.get("miniShown"),
                hidden.get("title"),
                hidden.get("status"),
            )
        )
        good = (
            clicked == "ok"
            and hidden.get("minimized") is True
            and hidden.get("display") == "none"
            and hidden.get("miniShown") is True
            and bool(hidden.get("title"))
            and bool(hidden.get("status"))
            and hidden.get("stateMin") is True
        )

        await click(page, "#game-mini-expand")
        await asyncio.sleep(0.5)
        back = await page.eval(MINI_STATE) or {}
        report(
            "мини-окно: «Развернуть» -> зал открыт=%s (display=%s), мини-окно видно=%s"
            % (not back.get("minimized"), back.get("display"), back.get("miniShown"))
        )
        good = (
            good
            and back.get("minimized") is False
            and back.get("display") == "block"
            and back.get("miniShown") is False
            and back.get("ariaHidden") == "false"
            and back.get("stateMin") is False
        )

        # Повторное сворачивание и возврат кликом по самому мини-окну.
        await click(page, "#games-min-btn")
        await asyncio.sleep(0.5)
        again = await page.eval(MINI_STATE) or {}
        await click(page, "#game-mini-status")
        await asyncio.sleep(0.5)
        by_body = await page.eval(MINI_STATE) or {}
        report(
            "мини-окно: повторное сворачивание=%s, клик по мини-окну -> зал открыт=%s"
            % (again.get("minimized"), not by_body.get("minimized"))
        )
        good = (
            good
            and again.get("minimized") is True
            and by_body.get("minimized") is False
            and by_body.get("miniShown") is False
        )

        # Стол закрылся, пока зал свёрнут: зал обязан вернуться сам, иначе игрок
        # остался бы без зала и без мини-окна.
        await click(page, "#games-min-btn")
        await asyncio.sleep(0.5)
        has_delete = await page.eval(
            "!!document.querySelector('#games-table-view [data-act=\\\"delete\\\"]')"
        )
        if has_delete:
            await click(page, "#games-table-view [data-act=\"delete\"]")
            gone = await wait_for(
                page, "!window.GarnyDS.state.gameTable", timeout=10
            )
            await asyncio.sleep(0.6)
            after = await page.eval(MINI_STATE) or {}
            report(
                "мини-окно: стол закрыли в свёрнутом виде -> стол убран=%s,"
                " зал открыт=%s (display=%s), мини-окно видно=%s"
                % (
                    gone,
                    not after.get("minimized"),
                    after.get("display"),
                    after.get("miniShown"),
                )
            )
            good = (
                good
                and bool(gone)
                and after.get("minimized") is False
                and after.get("display") == "block"
                and after.get("miniShown") is False
            )
        else:
            report("мини-окно: кнопки «Закрыть стол» нет — шаг про закрытие пропущен")
        return good
    except Exception as exc:  # noqa: BLE001
        report("мини-окно: ошибка — %s: %s" % (type(exc).__name__, exc))
        return False


async def check_games(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(1.0)
    opened = await page.eval("document.getElementById('games-screen').classList.contains('is-open')")
    display = await page.eval("getComputedStyle(document.getElementById('games-screen')).display")
    report("экран игр открыт: %s, display=%s" % (opened, display))
    ok = ok and bool(opened) and display == "block"

    cards = await page.eval("document.querySelectorAll('#games-catalog .game-card').length")
    radius = await page.eval(
        "getComputedStyle(document.querySelector('#games-catalog .game-card')).borderRadius"
    )
    report("карточек игр: %s, радиус карточки: %s" % (cards, radius))
    ok = ok and int(cards or 0) == len(GAMES) and radius == "12px"

    # Плитки без описаний, с эмблемой; каталог свёрнут в <details open>.
    tags = await page.eval("document.querySelectorAll('#games-catalog .game-card-tag').length")
    arts = await page.eval(
        "document.querySelectorAll('#games-catalog .game-card .game-card-emblem svg').length"
    )
    picker = await page.eval(
        "(() => { const el = document.querySelector('.games-picker');"
        " return el ? { tag: el.tagName.toLowerCase(), open: el.getAttribute('open') !== null } : null; })()"
    ) or {}
    report(
        "описаний в плитках: %s, эмблем: %s, каталог: %s открыт=%s"
        % (tags, arts, picker.get("tag"), picker.get("open"))
    )
    ok = ok and int(tags or 0) == 0
    ok = ok and int(arts or 0) == len(GAMES)
    ok = ok and picker.get("tag") == "details" and picker.get("open") is True

    # Свёрнутый каталог не должен прятать панель настройки выбранной игры.
    collapsed = await page.eval(
        "(() => { const picker = document.querySelector('.games-picker');"
        " const card = document.querySelector('#games-create .games-create-card');"
        " if (!picker || !card) { return null; }"
        " picker.open = false; const shown = card.getBoundingClientRect().height > 0;"
        " picker.open = true; return { shown, emblem: !!card.querySelector('.games-create-emblem svg') }; })()"
    ) or {}
    report("панель видна при свёрнутом каталоге: %s, эмблема панели: %s"
           % (collapsed.get("shown"), collapsed.get("emblem")))
    ok = ok and collapsed.get("shown") is True and collapsed.get("emblem") is True

    # Кнопка «Звук игр» должна быть подсвечена в активном состоянии.
    sound = await page.eval(
        "(() => { const el = document.getElementById('games-sound-btn');"
        " if (!el) { return null; } const cs = getComputedStyle(el);"
        " return { on: el.classList.contains('is-on'), color: cs.color,"
        "  bg: cs.backgroundColor, border: cs.borderTopColor }; })()"
    ) or {}
    report("звук игр подсвечен: %s (%s / %s)" % (sound.get("on"), sound.get("color"), sound.get("bg")))
    ok = ok and sound.get("on") is True and sound.get("bg") not in (None, "rgba(0, 0, 0, 0)")

    # Сложность ботов выбирается в форме создания стола.
    await click(page, '[data-game="tictactoe"]')
    await asyncio.sleep(0.4)
    await page.eval(
        "(() => { const sel = document.querySelector('[data-field=\"level\"]');"
        " if (!sel) { return false; } sel.value = 'hard';"
        " sel.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"
    )
    await asyncio.sleep(0.3)
    chosen = await page.eval("window.GarnyDS.state.gameForm.botLevel")
    await click(page, '[data-act="quick-table"]')
    await wait_for(page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15)
    await asyncio.sleep(0.5)
    levels = await page.eval(
        "(window.GarnyDS.state.gameTable.seats || []).map((s) => s.levelLabel || '')"
    )
    report("сложность ботов: выбор=%s, метки=%s" % (chosen, levels))
    ok = ok and chosen == "hard" and "Сложный" in (levels or [])
    await drop_table(page)

    for game_id in GAMES:
        await click(page, '[data-game="%s"]' % game_id)
        await asyncio.sleep(0.4)
        await click(page, '[data-act="quick-table"]')
        started = await wait_for(
            page,
            "(window.GarnyDS.state.gameTable || {}).started === true",
            timeout=15,
        )
        info = await table_info(page)
        report(
            "%s: старт=%s, доска=%s симв., классы=%s"
            % (game_id, started, info.get("boardLen"), ",".join(info.get("classes") or []))
        )
        report(
            "   статус: %s | действия: %s | места: %s"
            % (info.get("status"), info.get("actions"), info.get("seats"))
        )
        good = bool(started) and int(info.get("boardLen") or 0) > 0 and not info.get("error")
        if game_id == "battleship":
            try:
                await click(page, '[data-gact="bs-random"]')
                await asyncio.sleep(0.4)
                await click(page, '[data-gact="bs-ready"]')
                battle = await wait_for(
                    page,
                    "(window.GarnyDS.state.gameTable || {}).state.phase === 'fight'",
                    timeout=10,
                )
                report("   морской бой: после «Готово» фаза боя = %s" % battle)
                good = good and bool(battle)
            except Exception as exc:  # noqa: BLE001
                report("   морской бой: ошибка %s" % exc)
                good = False
        if not good:
            ok = False
        await drop_table(page)

    # Покер: пять мест, фишки, карты и улицы.
    await click(page, '[data-game="poker"]')
    await asyncio.sleep(0.4)
    await page.eval(
        "(() => { const sel = document.querySelector('[data-field=\"players\"]');"
        " if (!sel) { return false; } sel.value = '5';"
        " sel.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"
    )
    await asyncio.sleep(0.3)
    await click(page, '[data-act="quick-table"]')
    poker_started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15
    )
    await asyncio.sleep(2.2)
    can_act = False
    for _ in range(100):
        probe = await page.eval(
            "(() => { const t = window.GarnyDS.state.gameTable || {};"
            " const v = t.state || {};"
            " return !!v.canAct && !!document.querySelector('[data-gpact=\"gp-call\"], [data-gpact=\"gp-check\"]'); })()"
        )
        if probe:
            can_act = True
            break
        await asyncio.sleep(0.6)
    info = await table_info(page)
    actions_text = str(info.get("actions") or "")
    if not can_act:
        can_act = "Колл" in actions_text or "Чек" in actions_text
    cards_on_table = await page.eval(
        "document.querySelectorAll('.poker-table .gcard, .poker-table .poker-card-back,"
        " .poker-hand .gcard, .poker-board .gcard,"
        " .chair-cards .chair-card-back').length"
    )
    has_pot = await page.eval("document.querySelectorAll('.poker-pot').length")
    report(
        "покер: старт=%s, улица=%s, чипов=%s, карт в игре=%s, банк=%s"
        % (
            poker_started,
            info.get("street"),
            info.get("chips"),
            cards_on_table,
            has_pot,
        )
    )
    report("   ваш ход доступен: %s" % can_act)
    report(
        "   статус: %s | действия: %s | ошибка: %s | canAct: %s"
        % (info.get("status"), info.get("actions"), info.get("error"), info.get("canAct"))
    )
    poker_ok = (
        bool(poker_started)
        and int(info.get("chips") or 0) > 0
        and int(cards_on_table or 0) > 0
        and int(has_pot or 0) > 0
        and int(info.get("boardLen") or 0) > 0
        and bool(can_act)
        and not info.get("error")
    )
    try:
        acted = await page.eval(
            "(() => { const btn = document.querySelector('[data-gpact=\"gp-call\"], [data-gpact=\"gp-check\"]');"
            " if (!btn) { return false; } btn.click(); return true; })()"
        )
        if acted:
            await asyncio.sleep(1.6)
            after = await table_info(page)
            report("покер: действие игрока принято, статус «%s»" % after.get("status"))
            poker_ok = poker_ok and not after.get("error")
        else:
            report("покер: кнопки хода не было (ходит бот)")
    except Exception as exc:  # noqa: BLE001
        report("покер: ошибка действия игрока — %s" % exc)
        poker_ok = False
    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if data:
        SHOT_POKER.write_bytes(base64.b64decode(data))
        report("скриншот покера: %s" % SHOT_POKER)
    else:
        report("скриншот покера не получен")
        poker_ok = False
    ok = ok and poker_ok
    await drop_table(page)

    # Клик по кнопке торговли: два места, один бот — ход доходит быстро.
    await click(page, '[data-game="poker"]')
    await asyncio.sleep(0.3)
    await page.eval(
        "(() => { const sel = document.querySelector('[data-field=\"players\"]');"
        " if (!sel) { return false; } sel.value = '2';"
        " sel.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"
    )
    await asyncio.sleep(0.3)
    await click(page, '[data-act="quick-table"]')
    started2 = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15
    )
    seats_probe = await page.eval(
        "((window.GarnyDS.state.gameTable || {}).seats || []).length"
    )
    report("покер (2 места): старт=%s, мест=%s" % (started2, seats_probe))
    clicked = False
    before_pot = after_pot = None
    for _ in range(100):
        await asyncio.sleep(0.6)
        probe = await page.eval(
            "(() => { const t = window.GarnyDS.state.gameTable || {};"
            " const v = t.state || {};"
            " return !!v.canAct && !!document.querySelector('[data-gpact=\"gp-call\"], [data-gpact=\"gp-check\"]'); })()"
        )
        if probe:
            before_pot = await page.eval(
                "((window.GarnyDS.state.gameTable || {}).state || {}).pot || 0"
            )
            clicked = bool(
                await page.eval(
                    "(() => { const btn = document.querySelector('[data-gpact=\"gp-call\"], [data-gpact=\"gp-check\"]');"
                    " if (!btn) { return false; } btn.click(); return true; })()"
                )
            )
            await asyncio.sleep(1.2)
            after_pot = await page.eval(
                "((window.GarnyDS.state.gameTable || {}).state || {}).pot || 0"
            )
            after = await table_info(page)
            report("   после клика: статус «%s», действия «%s»" % (after.get("status"), after.get("actions")))
            break
    report("покер (2 места): клик по кнопке=%s, банк %s -> %s" % (clicked, before_pot, after_pot))
    final = await table_info(page)
    report(
        "   статус: %s | действия: %s | ошибка: %s"
        % (final.get("status"), final.get("actions"), final.get("error"))
    )
    ok = ok and clicked and bool(started2) and not final.get("error")
    await drop_table(page)

    await click(page, '[data-game="tictactoe"]')
    await asyncio.sleep(0.4)
    await click(page, '[data-act="quick-table"]')
    await wait_for(page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15)
    await asyncio.sleep(0.6)
    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if data:
        SHOT.write_bytes(base64.b64decode(data))
        report("скриншот: %s" % SHOT)
    else:
        report("скриншот не получен")
        ok = False

    ok = ok and await check_mini_window(page)
    await drop_table(page)
    return ok


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена: %s" % socket_url)
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    report("websocket открыт")
    page = Page(ws)
    await page.send("Runtime.enable")
    report("Runtime.enable выполнен")
    try:
        ready = await page.wait_ready()
        report("страница готова: %s" % ready)
        if not ready:
            return False
        hook = await page.eval("typeof window.GarnyDS")
        report("window.GarnyDS: %s" % hook)
        if hook != "object":
            return False
        joined = await page.eval(
            "(() => { const el = document.getElementById('name-input');"
            " if (el) { el.value = 'Хост'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
            " return window.GarnyDS.startCall({ mode: 'host' })"
            "  .then(() => 'ok').catch((e) => 'err: ' + (e && e.message)); })()"
        )
        report("вход в комнату: %s" % joined)
        ws_ready = False
        for _ in range(40):
            ws_ready = bool(
                await page.eval(
                    "!!(window.GarnyDS.state.ws && window.GarnyDS.state.ws.readyState === 1)"
                )
            )
            if ws_ready:
                break
            await asyncio.sleep(0.5)
        report("WebSocket комнаты открыт: %s" % ws_ready)
        if not ws_ready:
            return False
        return await check_games(page)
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_games_"))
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

