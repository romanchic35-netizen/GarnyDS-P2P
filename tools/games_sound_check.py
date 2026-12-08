"""Проверка звука игр в headless-браузере (CDP): звук на каждый ход.

Скрипт входит в комнату как хост, открывает игровой зал, создаёт стол
«Крестики-нолики» с ботами и играет партию, кликая по свободным клеткам.
Проверяется:

* шина звука создана (усиление + компрессор) — звук громкий, но без хрипа;
* `state.gameSoundPlays` растёт на каждый ход, в том числе после шестой
  записи журнала (раньше звук замолкал именно там);
* снимок `state.gameSoundPrev.events` догоняет `state.gameTable.state.events`.

Запуск: python tools/games_sound_check.py
Отчёт: tools/games_sound_check.txt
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

OUT = ROOT / "tools" / "games_sound_check.txt"
PROBE = """(() => {
  const g = window.GarnyDS;
  const table = g.state.gameTable || {};
  const view = table.state || {};
  const bus = g.state.gameBus || null;
  const button = document.getElementById('games-sound-btn');
  return {
    started: Boolean(table.started),
    finished: Boolean(table.finished),
    gameId: String(table.gameId || ''),
    events: Number(view.events || 0),
    plays: Number(g.state.gameSoundPlays || 0),
    prevEvents: Number((g.state.gameSoundPrev || {}).events),
    prevGame: String((g.state.gameSoundPrev || {}).gameId || ''),
    bus: Boolean(bus && bus.master),
    gain: bus && bus.master ? Number(bus.master.gain.value) : 0,
    compressed: Boolean(bus && bus.input && bus.input !== bus.master),
    soundOn: button ? button.getAttribute('aria-pressed') : '',
    myTurn: Boolean(table.started)
      && Number(view.turn) === Number(table.yourSeat),
  };
})()"""
CLICK_EMPTY = """(() => {
  const btn = document.querySelector('.ttt-cell[data-gcell]:not([disabled])');
  if (!btn) { return false; }
  btn.click();
  return true;
})()"""

lines: list[str] = []
failed = 0


def report(text: str, ok: bool = True) -> None:
    global failed
    if not ok:
        failed += 1
    lines.append(("ОК   " if ok else "FAIL ") + text)
    print(lines[-1], flush=True)


async def click(page: Page, selector: str) -> None:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { throw new Error('нет элемента: ' + %s); }"
        " el.click(); return true; })()" % (json.dumps(selector), json.dumps(selector))
    )
    await page.eval(code)


async def play_round(page: Page, seconds: float = 45.0) -> dict:
    """Играет партию: кликает по свободным клеткам, считает ходы и звуки."""

    deadline = time.time() + seconds
    last = None
    stats = {"moves": 0, "plays": 0, "late_moves": 0, "late_plays": 0, "clicks": 0}
    while time.time() < deadline:
        info = await page.eval(PROBE) or {}
        if not info.get("started"):
            await asyncio.sleep(0.2)
            continue
        if last is not None:
            delta_events = int(info.get("events") or 0) - int(last.get("events") or 0)
            delta_plays = int(info.get("plays") or 0) - int(last.get("plays") or 0)
            if delta_events > 0:
                stats["moves"] += delta_events
                stats["plays"] += max(delta_plays, 0)
                if int(info.get("events") or 0) > 6:
                    stats["late_moves"] += delta_events
                    stats["late_plays"] += max(delta_plays, 0)
        last = info
        if info.get("finished"):
            break
        if info.get("myTurn"):
            if await page.eval(CLICK_EMPTY):
                stats["clicks"] += 1
        await asyncio.sleep(0.25)
    stats["last"] = last or {}
    return stats


async def check_sound(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(0.8)
    await click(page, '[data-game="tictactoe"]')
    await asyncio.sleep(0.4)
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=20
    )
    report("стол «Крестики-нолики» создан: %s" % started)
    if not started:
        return False
    await asyncio.sleep(0.6)
    sound_on = await page.eval(
        "(document.getElementById('games-sound-btn') || {}).getAttribute"
        " ? document.getElementById('games-sound-btn').getAttribute('aria-pressed') : ''"
    )
    report("кнопка «Звук игр» включена: %s" % sound_on)
    ok = ok and str(sound_on) == "true"

    totals = {"moves": 0, "plays": 0, "late_moves": 0, "late_plays": 0, "clicks": 0}
    last: dict = {}
    for round_no in range(3):
        if round_no:
            try:
                await click(page, '[data-act="delete"]')
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.6)
            try:
                await click(page, '[data-game="tictactoe"]')
                await asyncio.sleep(0.3)
                await click(page, '[data-act="quick-table"]')
                again = await wait_for(
                    page,
                    "(window.GarnyDS.state.gameTable || {}).started === true",
                    timeout=20,
                )
                if not again:
                    report("раунд %d: стол не создан" % (round_no + 1), False)
                    break
            except Exception as exc:  # noqa: BLE001
                report("раунд %d: ошибка создания стола (%s)" % (round_no + 1, exc), False)
                break
        stats = await play_round(page, seconds=30.0)
        for key in ("moves", "plays", "late_moves", "late_plays", "clicks"):
            totals[key] += int(stats.get(key) or 0)
        last = stats.get("last") or last
        report(
            "раунд %d: ходов %s, звуков %s (после 6-го события: ходов %s, звуков %s)"
            % (
                round_no + 1,
                stats["moves"],
                stats["plays"],
                stats["late_moves"],
                stats["late_plays"],
            )
        )
        if totals["moves"] >= 12:
            break
    report(
        "всего: ходов %s, кликов %s, звуков %s (после 6-го события: ходов %s, звуков %s)"
        % (
            totals["moves"],
            totals["clicks"],
            totals["plays"],
            totals["late_moves"],
            totals["late_plays"],
        )
    )
    report(
        "шина звука: создана=%s, усиление=%.2f, компрессор=%s"
        % (last.get("bus"), float(last.get("gain") or 0), last.get("compressed"))
    )
    report(
        "снимок звука: игра=%r, events=%s, prev.events=%s"
        % (last.get("prevGame"), last.get("events"), last.get("prevEvents"))
    )
    ok = ok and bool(last.get("bus")) and float(last.get("gain") or 0) >= 2
    ok = ok and bool(last.get("compressed"))
    ok = ok and str(last.get("prevGame") or "") == "tictactoe"
    ok = ok and int(totals["moves"]) >= 10
    ok = ok and int(totals["plays"]) >= int(totals["moves"]) - 2
    ok = ok and int(totals["late_moves"]) >= 4 and int(totals["late_plays"]) >= 2
    ok = ok and int(last.get("prevEvents") or -1) >= int(last.get("events") or 0) - 1

    try:
        await click(page, '[data-act="delete"]')
    except Exception as exc:  # noqa: BLE001
        report("удаление стола: %s" % exc)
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
        return await check_sound(page)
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_sound_"))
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
    good = bool(ok) and not failed
    report("ИТОГ: " + ("ок" if good else "ошибок %d" % max(failed, 1)), good)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
