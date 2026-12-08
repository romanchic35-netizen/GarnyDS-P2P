"""Проверка кликов в игровом зале настоящими событиями мыши (CDP Input).

Регрессия версии 2.11.1: рассылка `games-tables`/`game-table` приходит после
каждого хода ботов (раз в 1–3 с), а рендеры игрового зала переписывали
innerHTML целиком. Из-за этого:

* `click` не рождался вовсе, если `mousedown` приходился на старый узел, а
  `mouseup` — на новый (кнопки «Сесть за стол», строки столов, клетки поля
  «не срабатывали»);
* открытый `<select>` в настройках игры закрывался сам собой;
* пустая панель стола оставалась на экране после «К списку» (атрибут hidden
  перебивался авторским `display: flex`).

Прежние проверки (`games_ui_check.py`) кликают через `el.click()`, поэтому
такой дефект они не ловят. Здесь клик отправляется как у пользователя —
`Input.dispatchMouseEvent` (mouseMoved → mousePressed → mouseReleased) в центр
элемента, с hit-тестом `document.elementFromPoint`, плюс `MutationObserver`
считает перерисовки, которых при неизменных данных быть не должно.

Запуск: python tools\\games_seat_check.py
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
import urllib.error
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
from games_ui_check import page_socket, wait_for  # noqa: E402

OUT = ROOT / "tools" / "games_seat_report.txt"
SHOT = ROOT / "tools" / "games_seat.png"
OBSERVED_IDS = [
    "games-create",
    "games-catalog",
    "games-tables",
    "games-table-buttons",
    "games-seats",
    "games-board",
    "games-actions",
    "games-status",
]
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


def http_json(port: int, method: str, path: str, payload: dict | None = None) -> dict:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    data = None
    headers: dict = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        "https://127.0.0.1:%s%s" % (port, path), data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=15, context=context) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError("%s %s -> HTTP %s: %s" % (method, path, exc.code, body)) from exc


PROBE_JS = """(() => {
  const el = document.querySelector(%s);
  if (!el) { return { ok: false, reason: 'нет элемента' }; }
  el.scrollIntoView({ block: 'center', inline: 'center' });
  const rect = el.getBoundingClientRect();
  const x = rect.left + rect.width / 2;
  const y = rect.top + rect.height / 2;
  const hit = document.elementFromPoint(x, y);
  const inside = !!(hit && (hit === el || el.contains(hit)));
  const describe = (node) => {
    if (!node) { return 'null'; }
    const cls = typeof node.className === 'string' ? node.className.trim() : '';
    return node.tagName.toLowerCase() + (node.id ? '#' + node.id : '') +
      (cls ? '.' + cls.split(/\\s+/).join('.') : '');
  };
  return {
    ok: rect.width > 0 && rect.height > 0,
    reason: '',
    x: x,
    y: y,
    w: rect.width,
    h: rect.height,
    inside: inside,
    hit: describe(hit),
  };
})()"""

OBSERVE_START_JS = """(() => {
  window.__garnyObs = window.__garnyObs || [];
  window.__garnyObs.forEach((item) => item.disconnect());
  window.__garnyObs = [];
  window.__garnyCounts = {};
  %s.forEach((id) => {
    const el = document.getElementById(id);
    if (!el) { return; }
    window.__garnyCounts[id] = 0;
    const observer = new MutationObserver((records) => {
      window.__garnyCounts[id] += records.length;
    });
    observer.observe(el, { childList: true, subtree: true, characterData: true, attributes: true });
    window.__garnyObs.push(observer);
  });
  window.__garnySel = document.querySelector('[data-field="players"]');
  if (window.__garnySel) { window.__garnySel.focus(); }
  window.__garnyWs = 0;
  const socket = window.GarnyDS && window.GarnyDS.state ? window.GarnyDS.state.ws : null;
  if (socket && socket.addEventListener) {
    socket.addEventListener('message', () => { window.__garnyWs += 1; });
  }
  return {
    ids: Object.keys(window.__garnyCounts),
    focused: !!window.__garnySel && document.activeElement === window.__garnySel,
    socket: !!socket,
  };
})()"""

OBSERVE_STOP_JS = """(() => {
  (window.__garnyObs || []).forEach((item) => item.disconnect());
  window.__garnyObs = [];
  return {
    counts: window.__garnyCounts || {},
    sameSelect: window.__garnySel === document.querySelector('[data-field="players"]'),
    focused: document.activeElement === window.__garnySel,
    ws: window.__garnyWs || 0,
  };
})()"""


async def mouse_click(page: Page, selector: str) -> dict:
    """Настоящий клик мышью по центру элемента с проверкой hit-теста."""
    probe = await page.eval(PROBE_JS % json.dumps(selector))
    if not isinstance(probe, dict) or not probe.get("ok"):
        raise RuntimeError("клик невозможен: %s (%s)" % (selector, (probe or {}).get("reason")))
    x = float(probe["x"])
    y = float(probe["y"])
    await page.send(
        "Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, button="none", clickCount=0
    )
    await page.send(
        "Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1
    )
    await asyncio.sleep(0.04)
    await page.send(
        "Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1
    )
    return probe


async def shot(page: Page) -> None:
    try:
        data = await page.send("Page.captureScreenshot", format="png")
        payload = data.get("data") or ""
        if payload:
            SHOT.write_bytes(base64.b64decode(payload))
    except Exception:  # noqa: BLE001
        pass


SEAT_HOST = "probe-seat-host"
BOT_HOST = "probe-bot-host"


def create_table(port: int, game_id: str, owner: str, bots: int, players: int) -> str:
    payload = {
        "gameId": game_id,
        "peerId": owner,
        "name": "Соперник",
        "players": players,
        "bots": bots,
        "botLevel": "medium",
        "options": {},
    }
    data = http_json(port, "POST", "/api/games/tables", payload)
    table_id = str(data.get("id") or "")
    if not table_id:
        raise RuntimeError("сервер не вернул номер стола: %r" % (data,))
    return table_id


async def drive_bot_table(port: int, table_id: str, host_peer: str, rounds: int = 9) -> int:
    """Ходит за отсутствующего человека: бот отвечает, и идёт живая рассылка."""
    actions = 0
    trail: list[str] = []
    for step in range(rounds):
        try:
            data = http_json(port, "GET", "/api/games/tables/" + table_id)
        except RuntimeError as exc:
            report("   GET стола с ботом не удался: %s" % exc)
            break
        state = data.get("state") or {}
        cells = list(state.get("cells") or [])
        trail.append("%s/%s" % (state.get("turn"), len([c for c in cells if c])))
        if step < 2:
            report(
                "   трафик: started=%s finished=%s turn=%s cells=%s"
                % (data.get("started"), data.get("finished"), state.get("turn"), len(cells))
            )
        if data.get("finished"):
            try:
                http_json(
                    port,
                    "POST",
                    "/api/games/tables/%s/restart" % table_id,
                    {"peerId": host_peer},
                )
            except RuntimeError as exc:
                report("   restart отклонён: %s" % exc)
            await asyncio.sleep(0.5)
            continue
        if int(state.get("turn") or 0) == 0:
            free = [index for index, value in enumerate(cells) if not value]
            if free:
                try:
                    http_json(
                        port,
                        "POST",
                        "/api/games/tables/%s/act" % table_id,
                        {"peerId": host_peer, "action": {"move": free[0]}},
                    )
                    actions += 1
                except RuntimeError as exc:
                    report("   act отклонён: %s" % exc)
        await asyncio.sleep(0.6)
    report("   траектория ходов (ход/меток): %s" % ", ".join(trail))
    return actions


FORM_JS = """(() => {
  const set = (selector, value) => {
    const el = document.querySelector(selector);
    if (!el) { return false; }
    el.value = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  };
  return { players: set('[data-field="players"]', '2'), bots: set('[data-field="bots"]', '0') };
})()"""


async def check_seat_flow(page: Page, port: int) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(0.8)
    opened = bool(await page.eval("document.getElementById('games-screen').classList.contains('is-open')"))
    report("экран игр открыт: %s" % opened)
    ok = ok and opened

    # 1. Клик мышью по плитке каталога.
    probe = await mouse_click(page, '[data-game="tictactoe"]')
    report("клик по плитке tictactoe: hit=%s, внутри=%s" % (probe["hit"], probe["inside"]))
    ok = ok and bool(probe["inside"])
    await asyncio.sleep(0.4)

    # 2. Подготовка формы: два места, без ботов.
    prepared = await page.eval(FORM_JS)
    report("форма подготовки: %s" % (prepared,))
    await asyncio.sleep(0.3)

    # 3. Клик мышью по «Создать стол».
    probe = await mouse_click(page, '[data-act="create-table"]')
    created = await wait_for(
        page, "!!(window.GarnyDS.state.gameTable && window.GarnyDS.state.gameTable.id)", timeout=12
    )
    created_id = str(await page.eval("(window.GarnyDS.state.gameTable || {}).id || ''") or "")
    seat = await page.eval("(window.GarnyDS.state.gameTable || {}).yourSeat")
    report(
        "«Создать стол» мышью: hit=%s, стол=%s, место=%s"
        % (probe["hit"], created_id or "—", seat)
    )
    ok = ok and bool(created) and bool(created_id) and seat == 0

    # 4. «К списку» мышью: стол закрывается, пустая панель скрыта.
    probe = await mouse_click(page, '[data-act="close-table"]')
    closed = await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=8)
    display = await page.eval(
        "getComputedStyle(document.getElementById('games-table-view')).display"
    )
    report("«К списку» мышью: hit=%s, закрыт=%s, панель display=%s" % (probe["hit"], closed, display))
    ok = ok and bool(closed) and display == "none"

    # 5. Чужой стол: проверяем кнопку «Сесть за стол» настоящим кликом.
    try:
        foreign_id = create_table(port, "tictactoe", SEAT_HOST, bots=0, players=2)
    except RuntimeError as exc:
        report("не удалось создать стол соперника: %s" % exc)
        return False
    report("стол соперника: %s" % foreign_id)
    appeared = await wait_for(
        page, "!!document.querySelector('[data-table=\"%s\"]')" % foreign_id, timeout=15
    )
    probe = await mouse_click(page, '[data-table="%s"]' % foreign_id)
    opened_foreign = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).id === '%s'" % foreign_id, timeout=12
    )
    join_visible = bool(await page.eval("!!document.querySelector('[data-act=\"join\"]')"))
    report(
        "строка стола: появилась=%s, клик мышью hit=%s, стол открыт=%s, кнопка «Сесть за стол»=%s"
        % (appeared, probe["hit"], opened_foreign, join_visible)
    )
    ok = ok and bool(appeared) and bool(opened_foreign) and join_visible
    if join_visible:
        probe = await mouse_click(page, '[data-act="join"]')
        joined = await wait_for(
            page, "(window.GarnyDS.state.gameTable || {}).yourSeat === 1", timeout=12
        )
        seat_now = await page.eval("(window.GarnyDS.state.gameTable || {}).yourSeat")
        report("«Сесть за стол» мышью: hit=%s, место=%s" % (probe["hit"], seat_now))
        ok = ok and bool(joined)
    else:
        ok = False
    try:
        http_json(port, "DELETE", "/api/games/tables/%s?peer=%s" % (foreign_id, SEAT_HOST))
    except RuntimeError as exc:
        report("уборка стола соперника: %s" % exc)
    return ok


async def check_redraw(page: Page, port: int) -> bool:
    """Живая рассылка от ботов не должна перерисовывать неизменившийся DOM."""
    try:
        bot_id = create_table(port, "tictactoe", BOT_HOST, bots=1, players=2)
        http_json(port, "POST", "/api/games/tables/%s/start" % bot_id, {"peerId": BOT_HOST})
    except RuntimeError as exc:
        report("не удалось запустить стол с ботом: %s" % exc)
        return False
    report("стол с ботом запущен: %s" % bot_id)
    await asyncio.sleep(1.6)
    started = await page.eval(OBSERVE_START_JS % json.dumps(OBSERVED_IDS))
    report("наблюдение за DOM: %s" % (started,))
    actions = await drive_bot_table(port, bot_id, BOT_HOST, rounds=9)
    stopped = await page.eval(OBSERVE_STOP_JS) or {}
    counts = stopped.get("counts") or {}
    report("ходов за отсутствующего человека: %s" % actions)
    report("сообщений WebSocket за прогон: %s" % stopped.get("ws"))
    report("мутации DOM за прогон: %s" % json.dumps(counts, ensure_ascii=False, sort_keys=True))
    report(
        "список выбора сохранён: %s, фокус в нём сохранён: %s"
        % (stopped.get("sameSelect"), stopped.get("focused"))
    )
    idle = [
        key
        for key in ("games-create", "games-catalog", "games-tables", "games-table-buttons")
        if int(counts.get(key) or 0) != 0
    ]
    if idle:
        report("перерисованы без изменения данных: %s" % ", ".join(idle))
    ok = (
        actions > 0
        and int(stopped.get("ws") or 0) >= 4
        and not idle
        and bool(stopped.get("sameSelect"))
        and bool(stopped.get("focused"))
    )
    try:
        http_json(port, "DELETE", "/api/games/tables/%s?peer=%s" % (bot_id, BOT_HOST))
    except RuntimeError as exc:
        report("уборка стола с ботом: %s" % exc)
    return ok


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
        flow = await check_seat_flow(page, port)
        await shot(page)
        redraw = await check_redraw(page, port)
        return flow and redraw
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_seat_"))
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
