"""Визуальная проверка стола «Козёл»: козырь, колода, пары на столе и «глазки».

Запуск: python tools/kozel_ui_check.py
Отчёт: tools/kozel_ui_report.txt
Скриншот: tools/kozel_ui.png
"""

from __future__ import annotations

import asyncio
import base64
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
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)
from games_ui_check import page_socket, wait_for  # noqa: E402

OUT = ROOT / "tools" / "kozel_ui_report.txt"
SHOT = ROOT / "tools" / "kozel_ui.png"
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
  const hintEl = document.querySelector('.kozel-hint');
  const btns = Array.from(document.querySelectorAll('.kozel-hand .gcard-btn'));
  const chips = Array.from(document.querySelectorAll('.kozel-table-head .durak-chip'))
    .map((el) => String(el.textContent || '').trim());
  return {
    started: !!t.started,
    finished: !!t.finished,
    yourSeat: t.yourSeat,
    error: t.error || '',
    phase: view.phase || '',
    round: view.round,
    trickNumber: view.trickNumber,
    trump: view.trump || '',
    trumpCard: view.trumpCard || '',
    trumpChanged: !!view.trumpChanged,
    deckLeft: view.deckLeft,
    handLimit: view.handLimit,
    hand: view.hand || [],
    playable: view.playable || [],
    covers: view.covers || {},
    transferCards: view.transferCards || [],
    canTake: !!view.canTake,
    attack: view.attack || [],
    defense: view.defense || [],
    points: view.points || [],
    piles: view.piles || [],
    eyes: view.eyes || [],
    target: view.target,
    stake: view.stake,
    restriction: view.restriction || {},
    turn: view.turn,
    hint: hintEl ? String(hintEl.textContent || '').trim() : null,
    chips: chips,
    status: (document.getElementById('games-status') || {}).textContent || '',
    handButtons: btns.length,
    handDisabled: btns.filter((el) => el.disabled).length,
    handPlayable: btns.filter((el) => el.classList.contains('is-playable')).length,
    handBlocked: btns.filter((el) => el.classList.contains('is-blocked')).length,
    jokers: document.querySelectorAll('.kozel-hand .gcard.is-joker').length,
    seats: document.querySelectorAll('.kozel-seat').length,
    scoreItems: document.querySelectorAll('.kozel-score-item').length,
    scoreDanger: document.querySelectorAll('.kozel-score-item.is-danger').length,
    pairs: document.querySelectorAll('.kozel-pair').length,
    trickCards: document.querySelectorAll('.kozel-trick-card').length,
    targets: document.querySelectorAll('.kozel-trick-card.is-target').length,
    covered: document.querySelectorAll('.kozel-trick-card.is-cover:not(.is-empty)').length,
    emptyCovers: document.querySelectorAll('.kozel-trick-card.is-cover.is-empty').length,
    note: document.querySelectorAll('.kozel-note').length,
    takeBtn: document.querySelectorAll('[data-gact="kozel-take"]').length,
    deckBox: box('.kozel-deck'),
    deckTrump: box('.kozel-deck-trump .gcard'),
    trumpBadge: box('.kozel-trump-badge'),
    tableBox: box('.kozel-table'),
    handBox: box('.kozel-hand'),
    trickBox: box('.kozel-trick'),
    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
})()"""


async def snap(page: Page, path: Path, ok: bool = True) -> bool:
    """Снимок области стола «Козёл» в файл."""

    await page.eval("document.querySelector('.kozel-table').scrollIntoView({block: 'center'}); true")
    await asyncio.sleep(0.5)
    area = await page.eval(
        "(() => { const a = document.querySelector('.kozel-table').getBoundingClientRect();"
        " const b = document.querySelector('.kozel-hand').getBoundingClientRect();"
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


async def check_form(page: Page) -> bool:
    form = await page.eval(
        """(() => {
  const read = (selector) => {
    const el = document.querySelector(selector);
    if (!el) { return null; }
    return { value: el.value, values: Array.from(el.options || []).map((option) => option.value) };
  };
  return {
    target: read('#games-create [data-option="target"]'),
    jokerTrump: read('#games-create [data-option="jokerTrump"]'),
    players: read('#games-create [data-field="players"]'),
  };
})()"""
    ) or {}
    target = form.get("target") or {}
    joker = form.get("jokerTrump") or {}
    report("варианты числа игроков: %s" % ((form.get("players") or {}).get("values"),))
    report("варианты «Игра до»: %s" % (target.get("values"),))
    report("варианты «Джокер в козыре»: %s" % (joker.get("values"),))
    ok = check(
        target.get("values") == ["8", "12", "16"] and target.get("value") == "12",
        "в форме порог штрафов 8/12/16, выбран 12: %s" % (target.get("values"),),
    )
    ok = check(
        joker.get("values") == ["color", "next"] and joker.get("value") == "color",
        "в форме два режима джокера, выбран «цвет»: %s" % (joker.get("values"),),
    ) and ok
    return ok


async def set_form(page: Page, players: int, target: str = "12", joker: str = "color") -> bool:
    return bool(
        await page.eval(
            """(() => {
  const g = window.GarnyDS;
  const form = g.state.gameForm;
  if (!form) { return false; }
  form.players = %d;
  form.bots = %d;
  form.options = Object.assign({}, form.options, { target: %s, jokerTrump: %s });
  return true;
})()"""
            % (players, max(0, players - 1), json.dumps(target), json.dumps(joker))
        )
    )


async def wait_my_turn(page: Page, timeout: float = 25.0) -> bool:
    return await wait_for(
        page,
        "(() => { const t = window.GarnyDS.state.gameTable || {};"
        " const v = t.state || {};"
        " return !!t.started && !t.finished && Number(v.turn) === Number(t.yourSeat); })()",
        timeout,
    )


async def play_move(page: Page):
    """Клик по первой разрешённой карте; возвращает её код или None."""

    before = (await page.eval(INFO_JS) or {}).get("hand") or []
    card = await page.eval(
        "(() => { const btn = document.querySelector('.kozel-hand .gcard-btn:not([disabled])');"
        " if (!btn) { return null; }"
        " const code = btn.getAttribute('data-gkozel'); btn.click(); return code; })()"
    )
    if not card:
        return None
    left = max(0, len(before) - 1)
    await wait_for(
        page,
        "(() => { const v = (window.GarnyDS.state.gameTable || {}).state || {};"
        " return (v.hand || []).length <= %d || (v.attack || []).length >= 1; })()" % left,
        10,
    )
    return card


async def click_take(page: Page) -> bool:
    """Жмёт «Взять взятку», если кнопка доступна."""

    has = await page.eval("!!document.querySelector('[data-gact=\"kozel-take\"]')")
    if not has:
        return False
    await click(page, '[data-gact="kozel-take"]')
    await asyncio.sleep(1.0)
    return True
async def check_table(
    page: Page,
    title: str,
    seats: int,
    deck_left: int,
    shot: Path | None = None,
    play_round: bool = True,
) -> bool:
    ok = await wait_for(page, "(window.GarnyDS.state.gameTable || {}).started === true", 15)
    ok = check(ok, "стол «Козла» (%s) создан" % title) and ok
    await asyncio.sleep(0.8)
    info = await page.eval(INFO_JS) or {}
    report(
        "стол: мест=%s, козырь=%r (%r), колода=%s, лимит руки=%s, штрафы до %s, ставка %s"
        % (
            info.get("seats"),
            info.get("trumpCard"),
            info.get("trump"),
            info.get("deckLeft"),
            info.get("handLimit"),
            info.get("target"),
            info.get("stake"),
        )
    )
    report("чипы стола: %s" % (info.get("chips"),))
    report("строка состояния: %r" % (str(info.get("status") or "")[:160],))
    ok = check(int(info.get("seats") or 0) == seats, "мест на столе: %s" % info.get("seats")) and ok
    ok = check(
        int(info.get("scoreItems") or 0) == seats,
        "плиток счёта по числу мест: %s" % info.get("scoreItems"),
    ) and ok
    ok = check(int(info.get("handLimit") or 0) == 6, "лимит руки: %s" % info.get("handLimit")) and ok
    ok = check(bool(info.get("tableBox")), "стол отрисован") and ok
    ok = check(bool(info.get("trumpBadge")), "знак козыря виден") and ok
    ok = check(bool(info.get("deckBox")), "колода отрисована") and ok
    if deck_left:
        ok = check(bool(info.get("deckTrump")), "открытая карта колоды отрисована") and ok
        ok = check(
            int(info.get("deckLeft") or 0) == deck_left,
            "в колоде %s карт (ожидали %d)" % (info.get("deckLeft"), deck_left),
        ) and ok
    hand = info.get("hand") or []
    ok = check(int(info.get("handButtons") or 0) == len(hand), "в руке %d карт" % len(hand)) and ok
    ok = check(
        bool(str(info.get("hint") or "").strip()),
        "подсказка не пуста: %r" % info.get("hint"),
    ) and ok
    ok = check(int(info.get("overflowX") or 0) <= 1, "нет горизонтальной прокрутки") and ok
    eyes = info.get("eyes") or []
    ok = check(
        len(eyes) == seats and not any(eyes),
        "глазки на старте нулевые: %s" % (eyes,),
    ) and ok

    my = await wait_my_turn(page, 25)
    ok = check(my, "дождались хода игрока") and ok
    info = await page.eval(INFO_JS) or {}
    if not my:
        report(
            "диагностика: ход=%r, ваш=%r, ошибка стола=%r, статус=%r"
            % (info.get("turn"), info.get("yourSeat"), info.get("error"), info.get("status"))
        )
        if shot is not None:
            ok = await snap(page, shot, ok) and ok
        return ok
    hand = info.get("hand") or []
    playable = info.get("playable") or []
    report("карты: рука=%s, разрешено=%s" % (hand, playable))
    report(
        "джокеров в руке: %s, пар на столе: %s, взятка №%s, фаза %s"
        % (info.get("jokers"), info.get("pairs"), info.get("trickNumber"), info.get("phase"))
    )
    ok = check(bool(playable), "есть разрешённые карты для хода") and ok
    ok = check(
        int(info.get("handPlayable") or 0) == len(playable),
        "подсвечено ровно %d карт" % len(playable),
    ) and ok
    ok = check(
        int(info.get("handDisabled") or 0) == len(hand) - len(playable),
        "заблокировано кнопок: %s" % info.get("handDisabled"),
    ) and ok
    ok = check(
        int(info.get("handBlocked") or 0) == len(hand) - len(playable),
        "класс is-blocked у %s карт" % info.get("handBlocked"),
    ) and ok
    expected = str((info.get("restriction") or {}).get("text") or "").strip()
    ok = check(
        str(info.get("hint") or "").strip() == expected,
        "подсказка совпадает с требованием хода: %r" % expected,
    ) and ok
    if info.get("phase") == "defend":
        report("отбой: %s, перевод: %s" % (info.get("covers"), info.get("transferCards")))
        ok = check(
            bool(info.get("canTake")) and int(info.get("takeBtn") or 0) == 1,
            "в защите доступна кнопка «Взять взятку»",
        ) and ok
    if shot is not None:
        ok = await snap(page, shot, ok) and ok
    if not play_round:
        return ok

    card = await play_move(page)
    ok = check(bool(card), "клик по разрешённой карте делает ход: %s" % card) and ok
    await asyncio.sleep(1.2)
    after = await page.eval(INFO_JS) or {}
    ok = check(
        bool(card) and card not in (after.get("hand") or []),
        "сыгранная карта ушла из руки",
    ) and ok
    # Боты могут успеть закрыть взятку — тогда стол уже пуст, это не ошибка.
    next_trick = int(after.get("trickNumber") or 0) != int(info.get("trickNumber") or 0)
    table_empty = not (after.get("attack") or []) and not (after.get("defense") or [])
    ok = check(
        int(after.get("pairs") or 0) >= 1 or next_trick or table_empty,
        "стол собран парами «карта → отбой»: %s (взятка %s→%s)"
        % (after.get("pairs"), info.get("trickNumber"), after.get("trickNumber")),
    ) and ok
    if after.get("phase") == "defend" and not table_empty:
        ok = check(
            int(after.get("emptyCovers") or 0) >= 1,
            "непобитая карта помечена «не побита»: %s" % after.get("emptyCovers"),
        ) and ok
    rest = len(after.get("hand") or [])
    limit_now = int(after.get("handLimit") or 6)
    ok = check(
        rest <= limit_now,
        "рука после добора не больше лимита: %d из %d" % (rest, limit_now),
    ) and ok
    took = await click_take(page)
    if took:
        ok = check(True, "кнопка «Взять взятку» сработала без ошибки") and ok
    else:
        report("кнопка «Взять взятку» в этот момент недоступна — пропускаем")
    err = str((await page.eval(INFO_JS) or {}).get("error") or "")
    ok = check(not err, "стол без ошибок: %r" % err) and ok
    return ok


async def check_kozel(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(1.0)
    await click(page, '[data-game="kozel"]')
    await asyncio.sleep(0.4)
    ok = await check_form(page) and ok

    # Двое: 54 − 12 = 42 карты в колоде вместе с открытой.
    ok = await set_form(page, 2, "12", "color") and ok
    await click(page, '[data-act="quick-table"]')
    ok = await check_table(page, "Двое, до 12", 2, 42, SHOT) and ok

    await click(page, '[data-act="close-table"]')
    await asyncio.sleep(0.4)
    await click(page, '[data-game="kozel"]')
    await asyncio.sleep(0.4)
    # Четверо: 54 − 24 = 30 карт, порог штрафов 8.
    ok = await set_form(page, 4, "8", "next") and ok
    await click(page, '[data-act="quick-table"]')
    ok = await check_table(page, "Четверо, до 8", 4, 30, None, False) and ok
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
        ok = check(ws_ready, "WebSocket комнаты открыт")
        if not ws_ready:
            return False
        return await check_kozel(page) and ok
    finally:
        await page.close()


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_kozel_"))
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
    if ok and not problems:
        report("ИТОГ: ок")
    elif problems:
        report("ИТОГ: проблемы: %d" % len(problems))
    else:
        report("ИТОГ: сбой выполнения без замечаний")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok and not problems else 1


if __name__ == "__main__":
    sys.exit(main())
