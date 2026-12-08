"""Визуальная проверка стола «Дурак»: колода, козырь, отбой и подсказки.

Дополнительно проверяется кнопка «Перевод» в переводном режиме: она видна, когда
вы отбиваетесь, объясняет причину отказа и реально переводит ход.

Запуск: python tools/durak_ui_check.py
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

OUT = ROOT / "tools" / "durak_ui_report.txt"
SHOT = ROOT / "tools" / "durak_ui.png"
SHOT_DISCARD = ROOT / "tools" / "durak_ui_discard.png"
lines: list[str] = []
problems: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(ok: bool, message: str) -> bool:
    report(("ОК   " if ok else "ОШИБКА ") + message)
    if not ok:
        problems.append(message)
    return ok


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


INFO_JS = """(() => {
  const g = window.GarnyDS;
  const t = g.state.gameTable || {};
  const view = t.state || {};
  const box = (selector) => {
    const el = document.querySelector(selector);
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
  };
  const hints = Array.from(document.querySelectorAll('#games-actions p.games-hint'))
    .map((el) => (el.textContent || '').trim());
  return {
    hand: view.hand || [],
    deck: view.deck,
    discard: view.discard,
    trump: view.trump || '',
    trumpCard: view.trumpCard || '',
    counts: view.counts || [],
    maxPairs: view.maxPairs,
    table: view.table || [],
    hints: hints,
    canTake: !!view.canTake,
    canPass: !!view.canPass,
    turn: view.turn,
    yourSeat: t.yourSeat,
    myTurn: Number(view.turn) === Number(t.yourSeat),
    discardBox: box('.durak-discard'),
    discardBadge: (document.querySelector('.durak-discard .durak-deck-badge') || {}).textContent || '',
    field: box('.durak-field'),
    piles: box('.durak-piles'),
    deckBox: box('.durak-deck'),
    deckCard: box('.durak-deck-trump .gcard'),
    tableBox: box('.durak-table'),
    handBox: box('.durak-hand'),
    badge: (document.querySelector('.durak-deck-badge') || {}).textContent || '',
    badgeVisible: (() => {
      const el = document.querySelector('.durak-deck-badge');
      if (!el) { return false; }
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    })(),
    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
})()"""


TRANSFER_JS = """(() => {
  const g = window.GarnyDS;
  const t = g.state.gameTable || {};
  const view = t.state || {};
  const btn = document.querySelector('#games-actions [data-gact="durak-transfer"]');
  const hints = Array.from(document.querySelectorAll('#games-actions p.games-hint'))
    .map((el) => (el.textContent || '').trim());
  return {
    mode: String(view.mode || ''),
    transfer: view.transfer || null,
    turn: view.turn,
    attacker: view.attacker,
    defender: view.defender,
    yourSeat: t.yourSeat,
    myTurn: view.turn === t.yourSeat,
    finished: !!t.finished,
    table: view.table || [],
    hand: view.hand || [],
    canTake: !!view.canTake,
    canPass: !!view.canPass,
    button: btn
      ? { text: (btn.textContent || '').trim(), disabled: !!btn.disabled, title: btn.title || '' }
      : null,
    toggle: !!g.state.gameTransfer,
    highlighted: document.querySelectorAll('.gcard-btn.is-transfer').length,
    log: (view.log || []).join(' | '),
    hints: hints,
  };
})()"""


async def check_transfer_ui(page: Page) -> bool:
    """Кнопка «Перевод» в переводном режиме: видна, объясняет причину и работает."""

    ok = True
    if await page.eval("!!document.querySelector('[data-act=\"close-table\"]')"):
        await click(page, '[data-act="close-table"]')
        await asyncio.sleep(0.5)
    prepared = await page.eval(
        "(() => { const form = window.GarnyDS.state.gameForm; if (!form) { return false; }"
        " form.players = 2; form.bots = 1; form.options = { mode: 'transfer' }; return true; })()"
    )
    ok = check(bool(prepared), "переводной стол: выбраны 2 места и режим transfer") and ok
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page,
        "(() => { const t = window.GarnyDS.state.gameTable || {};"
        " const v = t.state || {};"
        " return t.started === true && String(v.mode || '') === 'transfer'; })()",
        timeout=20,
    )
    ok = check(started, "переводной стол создан") and ok
    if not started:
        return ok
    deadline = time.time() + 120
    seen_disabled = None
    seen_allowed = None
    steps = 0
    while time.time() < deadline:
        info = await page.eval(TRANSFER_JS) or {}
        if info.get("button"):
            transfer = info.get("transfer") or {}
            if transfer.get("allowed"):
                seen_allowed = info
                break
            if seen_disabled is None:
                seen_disabled = info
        if info.get("finished"):
            report("переводной стол: партия завершилась до проверки кнопки")
            break
        try:
            if info.get("myTurn") and int(info.get("turn")) == int(info.get("attacker")):
                await click(page, '[data-gplay]')
            elif info.get("canPass"):
                await click(page, '[data-gact="durak-pass"]')
            elif info.get("canTake"):
                await click(page, '[data-gact="durak-take"]')
        except Exception as exc:  # noqa: BLE001
            report("шаг %d: клик не удался (%s)" % (steps + 1, exc))
        steps += 1
        if steps % 5 == 0:
            report(
                "шаг %d: ход=%s (ваш=%s), атака=%s, защита=%s, стол=%s, рука=%s"
                % (
                    steps,
                    info.get("turn"),
                    info.get("yourSeat"),
                    info.get("attacker"),
                    info.get("defender"),
                    len(info.get("table") or []),
                    len(info.get("hand") or []),
                )
            )
        await asyncio.sleep(1.0)
    ok = check(
        seen_disabled is not None or seen_allowed is not None,
        "кнопка «Перевод» видна, когда отбиваемся (шагов: %d)" % steps,
    ) and ok
    if seen_disabled is None and seen_allowed is None:
        return ok
    sample = seen_allowed or seen_disabled
    button = sample.get("button") or {}
    ok = check(
        str(button.get("text") or "").startswith("Перевод"),
        "подпись кнопки: %r" % button.get("text"),
    ) and ok
    hints_text = " ".join(sample.get("hints") or [])
    ok = check("еревод" in hints_text, "подсказка про перевод в панели действий") and ok
    if seen_disabled is not None:
        blocked = seen_disabled.get("button") or {}
        blocked_info = seen_disabled.get("transfer") or {}
        ok = check(bool(blocked.get("disabled")), "недоступный перевод: кнопка неактивна") and ok
        ok = check(
            "Перевести на" not in str(blocked.get("title") or ""),
            "недоступный перевод: подсказка не обещает адресата (%r)" % blocked.get("title"),
        ) and ok
        ok = check(
            bool(str(blocked_info.get("reason") or "").strip()),
            "причина отказа передана в UI: %r" % blocked_info.get("reason"),
        ) and ok
    ok = check(seen_allowed is not None, "перевод становится доступен: кнопка активна") and ok
    if seen_allowed is None:
        return ok
    transfer = seen_allowed.get("transfer") or {}
    ok = check(
        "Перевести на" in str(button.get("title") or ""),
        "подсказка называет адресата: %r" % button.get("title"),
    ) and ok
    ok = check(
        len(transfer.get("cards") or []) > 0,
        "движок отдал карты для перевода: %s" % (transfer.get("cards"),),
    ) and ok
    await click(page, '[data-gact="durak-transfer"]')
    await asyncio.sleep(0.5)
    toggled = await page.eval(TRANSFER_JS) or {}
    ok = check(bool(toggled.get("toggle")), "кнопка включает режим перевода") and ok
    ok = check(int(toggled.get("highlighted") or 0) > 0, "карты для перевода подсвечены") and ok
    target = transfer.get("target")
    await click(page, ".gcard-btn.is-transfer")
    moved = await wait_for(
        page,
        "(() => { const t = window.GarnyDS.state.gameTable || {};"
        " const v = t.state || {};"
        " return String((v.log || []).join(' ')).indexOf('переводит') >= 0; })()",
        timeout=6,
    )
    ok = check(bool(moved), "клик по подсвеченной карте переводит ход") and ok
    after = await page.eval(TRANSFER_JS) or {}
    if moved and target is not None:
        report(
            "после перевода: атакует %s, отбивается %s (ждали %s)"
            % (after.get("attacker"), after.get("defender"), target)
        )
    ok = check(not bool(after.get("toggle")), "режим перевода сбрасывается после хода") and ok
    return ok


async def snap(page: Page, path: Path, ok: bool = True) -> bool:
    """Снимок игровой области (козыри, стол, рука) в файл."""

    await page.eval("document.querySelector('.durak-field').scrollIntoView({block: 'center'}); true")
    await asyncio.sleep(0.5)
    area = await page.eval(
        "(() => { const a = document.querySelector('.durak-meta').getBoundingClientRect();"
        " const b = document.querySelector('.durak-hand').getBoundingClientRect();"
        " const pad = 12; return { x: Math.max(0, a.x - pad), y: Math.max(0, a.y - pad),"
        " width: Math.min(window.innerWidth, Math.max(a.width, b.width) + pad * 2),"
        " height: b.bottom - a.top + pad * 2 }; })()"
    ) or {}
    clip = {
        "x": float(area.get("x") or 0),
        "y": float(area.get("y") or 0),
        "width": float(area.get("width") or 800),
        "height": float(area.get("height") or 600),
        "scale": 1,
    }
    shot = await page.send(
        "Page.captureScreenshot", format="png", clip=clip, captureBeyondViewport=False
    )
    data = shot.get("data") or ""
    if not data:
        return check(False, "скриншот не получен: %s" % path.name) and ok
    path.write_bytes(base64.b64decode(data))
    report("скриншот: %s" % path)
    return ok


async def grow_discard(page: Page, steps: int = 40):
    """Простые ходы, пока в отбое не появятся карты.

    Боты могут несколько конов подряд забирать карты (тогда отбой остаётся
    пустым), а на столе из шести мест ход игрока выпадает реже, чем на
    маленьком. Поэтому шагов с запасом: 40 ходов примерно на 8–10 конов.
    """

    trace = []
    for index in range(steps):
        info = await page.eval(INFO_JS) or {}
        if int(info.get("discard") or 0) > 0:
            return info
        trace.append(
            "шаг %d: отбой=%s, ход=%s (ваш=%s), рука=%s, стол=%s, взять=%s, бито=%s"
            % (
                index + 1,
                info.get("discard"),
                info.get("turn"),
                info.get("yourSeat"),
                len(info.get("hand") or []),
                len(info.get("table") or []),
                info.get("canTake"),
                info.get("canPass"),
            )
        )
        try:
            if info.get("canTake"):
                await click(page, '[data-gact="durak-take"]')
            elif info.get("canPass"):
                await click(page, '[data-gact="durak-pass"]')
            elif info.get("myTurn"):
                await click(page, '[data-gplay]')
        except Exception as exc:  # noqa: BLE001
            trace.append("шаг %d: клик не удался (%s)" % (index + 1, exc))
        await asyncio.sleep(1.0)
    info = await page.eval(INFO_JS) or {}
    if int(info.get("discard") or 0) > 0:
        return info
    for line in trace[-4:]:
        report(line)
    return None


async def check_durak(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(1.0)
    await click(page, '[data-game="durak"]')
    await asyncio.sleep(0.4)
    player_options = await page.eval(
        "(() => { const el = document.querySelector('#games-create [data-field=\"players\"]');"
        " return el ? Array.from(el.options || []).map((option) => option.value) : null; })()"
    )
    report("варианты числа игроков: %s" % (player_options,))
    ok = check(player_options == ["2", "3", "4", "5", "6"], "в форме 2–6 игроков") and ok
    # Стол на максимальные шесть мест: колода должна стать полной (52 карты).
    queued = await page.eval(
        "(() => { const form = window.GarnyDS.state.gameForm;"
        " if (!form) { return false; } form.players = 6; form.bots = 5; return true; })()"
    )
    ok = check(bool(queued), "выбрано шесть мест для стола") and ok
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(page, "(window.GarnyDS.state.gameTable || {}).started === true", 15)
    ok = check(started, "стол «Дурака» создан") and ok
    await asyncio.sleep(1.2)
    info = await page.eval(INFO_JS) or {}
    seats = len(info.get("counts") or [])
    report(
        "места: %d, карт в колоде: %s, козырь: %s (%s), в руке: %d, лимит отбоя: %s"
        % (
            seats,
            info.get("deck"),
            info.get("trumpCard"),
            info.get("trump"),
            len(info.get("hand") or []),
            info.get("maxPairs"),
        )
    )
    ok = check(seats == 6, "в столе шесть мест (получилось %d)" % seats) and ok
    ok = check(len(info.get("hand") or []) == 6, "в руке шесть карт") and ok
    deck_total = 52 if seats > 4 else 36
    table_cards = len(info.get("table") or []) + sum(
        1 for pair in info.get("table") or [] if pair.get("defend")
    )
    known = (
        int(info.get("deck") or 0)
        + int(info.get("discard") or 0)
        + sum(int(count) for count in info.get("counts") or [])
        + table_cards
    )
    ok = check(
        known == deck_total,
        "в игре %d карт из %d (колода %s + отбой %s + руки %s + стол %d)"
        % (known, deck_total, info.get("deck"), info.get("discard"), info.get("counts"), table_cards),
    ) and ok
    ok = check(
        int(info.get("deck") or 0) <= deck_total - 6 * seats,
        "колода не больше %d карт" % (deck_total - 6 * seats),
    ) and ok
    ok = check(
        str(info.get("trumpCard") or "") not in [str(card) for card in info.get("hand") or []],
        "козырная карта не попала в руку",
    ) and ok
    ok = check(
        bool(info.get("deckBox")) and bool(info.get("deckCard")),
        "колода и открытый козырь отрисованы",
    ) and ok
    ok = check(bool(info.get("badgeVisible")), "счётчик карт колоды виден") and ok
    ok = check(
        str(info.get("badge") or "").strip() == str(info.get("deck") or ""),
        "счётчик колоды совпадает с состоянием (%s)" % info.get("badge"),
    ) and ok
    deck_box = info.get("deckBox") or {}
    card_box = info.get("deckCard") or {}
    if deck_box and card_box:
        inside = (
            card_box["x"] >= deck_box["x"] - 4
            and card_box["y"] >= deck_box["y"] - 4
            and card_box["x"] + card_box["w"] <= deck_box["x"] + deck_box["w"] + 4
            and card_box["y"] + card_box["h"] <= deck_box["y"] + deck_box["h"] + 4
        )
        ok = check(inside, "козырь лежит внутри блока колоды") and ok
    ok = check(len(info.get("hints") or []) == 1, "подсказка ровно одна") and ok
    if info.get("hints"):
        report("подсказка: " + str(info["hints"][0]))
    ok = check(int(info.get("overflowX") or 0) <= 1, "нет горизонтальной прокрутки") and ok
    await snap(page, SHOT, ok)
    discard_info = await grow_discard(page)
    if discard_info is None:
        ok = check(False, "не удалось получить непустой отбой") and ok
    else:
        ok = check(bool(discard_info.get("discardBox")), "блок отбоя отрисован") and ok
        ok = check(
            str(discard_info.get("discardBadge") or "").strip() == str(discard_info.get("discard") or ""),
            "счётчик отбоя совпадает с состоянием (%s)" % discard_info.get("discardBadge"),
        ) and ok
        report("отбой: %s карт" % discard_info.get("discard"))
        await snap(page, SHOT_DISCARD, ok)
    ok = await check_transfer_ui(page) and ok
    return ok


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        if not await page.wait_ready():
            report("страница не готова")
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
        return await check_durak(page)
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
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся")
        return 1
    report("сервер поднят на порту %s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_durak_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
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
    report("ИТОГ: " + ("ок" if ok and not problems else "проблемы: %d" % len(problems)))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok and not problems else 1


if __name__ == "__main__":
    sys.exit(main())
