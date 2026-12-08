"""Проверка поля ввода ставки в покере: ползунок и число синхронизированы.

Проверяется:
  * рядом с ползунком «Рейз» есть числовое поле (input[type=number]) в той же капсуле;
  * ввод числа двигает ползунок, движение ползунка обновляет число;
  * ошибки: меньше минимума, больше стека, дробное и пустое значение — красная
    рамка и короткое сообщение, «Рейз» при ошибке ничего не отправляет;
  * Enter и потеря фокуса фиксируют корректное значение;
  * фокус в поле сохраняется после перерисовки панели (пришло состояние по WS);
  * «Рейз» отправляет ровно введённую сумму (в логе «рейз до N»);
  * на узком экране (420 px) поле и ползунок не выходят за панель действий.

Запуск: python tools/poker_raise_ui_check.py
Отчёт: tools/poker_raise_ui_report.txt
Скриншот: tools/poker_raise_ui.png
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

OUT = ROOT / "tools" / "poker_raise_ui_report.txt"
SHOT = ROOT / "tools" / "poker_raise_ui.png"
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
  const v = t.state || {};
  const q = (sel) => document.querySelector(sel);
  const box = (sel) => {
    const el = q(sel);
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
  };
  const wrap = q('#games-actions .poker-raise');
  const slider = q('#games-actions [data-gpraise]');
  const field = q('#games-actions [data-gpraise-input]');
  const error = q('#games-actions [data-gpraise-error]');
  return {
    canAct: !!v.canAct,
    canRaise: !!v.canRaise,
    canCheck: !!v.canCheck,
    minRaise: Number(v.minRaise || 0),
    maxRaise: Number(v.maxRaise || 0),
    currentBet: Number(v.currentBet || 0),
    pot: Number(v.pot || 0),
    street: String(v.street || ''),
    handNo: Number(v.handNo || 0),
    yourSeat: t.yourSeat,
    turn: v.turn,
    myTurn: Number(v.turn) === Number(t.yourSeat),
    finished: !!t.finished,
    handActive: !!v.handActive,
    bets: v.bets || [],
    log: (v.log || []).join(' | '),
    hasWrap: !!wrap,
    hasSlider: !!slider,
    hasField: !!field,
    fieldType: field ? String(field.type) : '',
    fieldValue: field ? String(field.value) : null,
    sliderValue: slider ? Number(slider.value) : null,
    allInWrap: !!(wrap && field && slider && wrap.contains(field) && wrap.contains(slider)),
    wrapBox: box('#games-actions .poker-raise'),
    sliderBox: box('#games-actions [data-gpraise]'),
    fieldBox: box('#games-actions [data-gpraise-input]'),
    actionsBox: box('#games-actions'),
    invalid: wrap ? wrap.classList.contains('is-invalid') : false,
    fieldInvalid: field ? field.classList.contains('is-invalid') : false,
    ariaInvalid: field ? String(field.getAttribute('aria-invalid') || '') : '',
    errorText: error ? String(error.textContent || '').trim() : '',
    errorHidden: error ? !!error.hidden : null,
    stateRaise: g.state.gameRaise,
    stateError: String(g.state.gameRaiseError || ''),
    focused: !!field && document.activeElement === field,
    raiseFocus: !!g.state.gameRaiseFocus,
    activeTag: document.activeElement ? String(document.activeElement.tagName) : '',
    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
})()"""


async def set_field(page: Page, text: str) -> bool:
    """Печатает в поле и отправляет событие input (как настоящая клавиатура)."""

    code = (
        "(() => { const el = document.querySelector('#games-actions [data-gpraise-input]');"
        " if (!el) { return false; } el.focus(); el.value = %s;"
        " el.dispatchEvent(new Event('input', { bubbles: true })); return true; })()"
        % json.dumps(text)
    )
    return bool(await page.eval(code))


async def press_enter(page: Page) -> bool:
    code = (
        "(() => { const el = document.querySelector('#games-actions [data-gpraise-input]');"
        " if (!el) { return false; }"
        " el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));"
        " return true; })()"
    )
    return bool(await page.eval(code))


async def blur_field(page: Page) -> bool:
    code = (
        "(() => { const el = document.querySelector('#games-actions [data-gpraise-input]');"
        " if (!el) { return false; } el.blur(); return true; })()"
    )
    return bool(await page.eval(code))


async def move_slider(page: Page, value: int) -> bool:
    code = (
        "(() => { const el = document.querySelector('#games-actions [data-gpraise]');"
        " if (!el) { return false; } el.value = %s;"
        " el.dispatchEvent(new Event('input', { bubbles: true }));"
        " el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"
        % json.dumps(str(value))
    )
    return bool(await page.eval(code))


async def rerender(page: Page) -> None:
    await page.eval("(() => { window.GarnyDS.renderGameTable(); return true; })()")


async def wait_my_raise(page: Page, timeout: float = 180.0):
    """Ждёт наш ход с доступным рейзом; чужие ходы и коллы прокручивает."""

    deadline = time.time() + timeout
    while time.time() < deadline:
        info = await page.eval(INFO_JS) or {}
        if info.get("canAct") and info.get("canRaise"):
            return info
        if info.get("finished"):
            report("партия завершилась до проверки поля ставки")
            return None
        try:
            if info.get("canAct"):
                if info.get("canCheck"):
                    await click(page, '[data-gpact="gp-check"]')
                else:
                    await click(page, '[data-gpact="gp-call"]')
        except Exception as exc:  # noqa: BLE001
            report("ожидание хода: клик не удался (%s)" % exc)
        await asyncio.sleep(1.0)
    return None


async def snap(page: Page, path: Path) -> None:
    """Снимок панели действий с полем ставки."""

    await page.eval(
        "document.querySelector('#games-actions .poker-raise')"
        ".scrollIntoView({ block: 'center' }); true"
    )
    await asyncio.sleep(0.4)
    area = await page.eval(
        "(() => { const el = document.querySelector('#games-actions .poker-raise');"
        " if (!el) { return null; } const r = el.getBoundingClientRect();"
        " const pad = 16; return { x: Math.max(0, r.x - pad), y: Math.max(0, r.y - pad),"
        " width: r.width + pad * 2, height: r.height + pad * 2 + 70 }; })()"
    ) or {}
    clip = {
        "x": float(area.get("x") or 0),
        "y": float(area.get("y") or 0),
        "width": float(area.get("width") or 720),
        "height": float(area.get("height") or 200),
        "scale": 1,
    }
    shot = await page.send(
        "Page.captureScreenshot", format="png", clip=clip, captureBeyondViewport=False
    )
    data = shot.get("data") or ""
    if not data:
        check(False, "скриншот поля ставки не получен")
        return
    path.write_bytes(base64.b64decode(data))
    report("скриншот: %s" % path)


async def check_raise_ui(page: Page) -> bool:
    ok = True
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(1.0)
    await click(page, '[data-game="poker"]')
    await asyncio.sleep(0.4)
    prepared = await page.eval(
        "(() => { const form = window.GarnyDS.state.gameForm; if (!form) { return false; }"
        " form.players = 3; form.bots = 2; form.options = { mode: 'holdem' }; return true; })()"
    )
    ok = check(bool(prepared), "выбран стол покера на 3 места (холдем)") and ok
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=20
    )
    ok = check(started, "стол покера создан") and ok
    if not started:
        return ok
    info = await wait_my_raise(page)
    ok = check(info is not None, "дождались своего хода с доступным рейзом") and ok
    if info is None:
        return ok
    min_raise = int(info.get("minRaise") or 0)
    max_raise = int(info.get("maxRaise") or 0)
    report(
        "ход: улица %s, раздача %s, банк %s, min %d, max %d"
        % (info.get("street"), info.get("handNo"), info.get("pot"), min_raise, max_raise)
    )
    ok = check(
        info.get("hasWrap") and info.get("hasSlider") and info.get("hasField"),
        "рядом с ползунком есть поле ставки",
    ) and ok
    ok = check(
        str(info.get("fieldType") or "") == "number",
        "поле ставки — input[type=number] (%r)" % info.get("fieldType"),
    ) and ok
    ok = check(bool(info.get("allInWrap")), "поле и ползунок лежат в одной капсуле") and ok
    ok = check(
        str(info.get("fieldValue")) == str(min_raise),
        "поле показывает минимальный рейз (%s при min %d)" % (info.get("fieldValue"), min_raise),
    ) and ok
    ok = check(
        int(info.get("sliderValue") or 0) == min_raise,
        "ползунок стоит на минимуме (%s)" % info.get("sliderValue"),
    ) and ok
    if not (info.get("hasField") and info.get("hasSlider")):
        return ok

    slider_target = min(min_raise + 30, max_raise)
    await move_slider(page, slider_target)
    await asyncio.sleep(0.25)
    after = await page.eval(INFO_JS) or {}
    ok = check(
        str(after.get("fieldValue")) == str(slider_target),
        "ползунок → поле: %s" % after.get("fieldValue"),
    ) and ok
    ok = check(
        int(after.get("stateRaise") or 0) == slider_target,
        "значение ползунка попало в состояние (%s)" % after.get("stateRaise"),
    ) and ok

    typed = min(min_raise + 20, max_raise)
    await set_field(page, str(typed))
    await asyncio.sleep(0.25)
    after = await page.eval(INFO_JS) or {}
    ok = check(
        int(after.get("sliderValue") or 0) == typed,
        "поле → ползунок: %s" % after.get("sliderValue"),
    ) and ok


    low = max(0, min_raise - 5)
    await set_field(page, str(low))
    await press_enter(page)
    await asyncio.sleep(0.3)
    err = await page.eval(INFO_JS) or {}
    ok = check(
        bool(err.get("invalid")) and bool(err.get("fieldInvalid")),
        "меньше минимума: поле подсвечено ошибкой",
    ) and ok
    ok = check(
        err.get("errorHidden") is False and "Минимальный рейз" in str(err.get("errorText") or ""),
        "сообщение об ошибке: %r" % err.get("errorText"),
    ) and ok
    ok = check(
        str(err.get("ariaInvalid")) == "true" and bool(err.get("stateError")),
        "ошибка помечена для скринридера и сохранена в состоянии",
    ) and ok

    await set_field(page, "12.5")
    await press_enter(page)
    await asyncio.sleep(0.3)
    err = await page.eval(INFO_JS) or {}
    ok = check(
        "целое" in str(err.get("errorText") or ""),
        "дробное значение отклонено: %r" % err.get("errorText"),
    ) and ok

    await set_field(page, "")
    await press_enter(page)
    await asyncio.sleep(0.3)
    err = await page.eval(INFO_JS) or {}
    ok = check(
        "Введите сумму" in str(err.get("errorText") or ""),
        "пустое поле отклонено: %r" % err.get("errorText"),
    ) and ok

    await set_field(page, str(max_raise + 500))
    await press_enter(page)
    await asyncio.sleep(0.3)
    err = await page.eval(INFO_JS) or {}
    ok = check(
        "Максимум" in str(err.get("errorText") or ""),
        "ставка больше стека отклонена: %r" % err.get("errorText"),
    ) and ok
    before_log = str(err.get("log") or "")
    await click(page, '[data-gpact="gp-raise"]')
    await asyncio.sleep(0.8)
    after_bad = await page.eval(INFO_JS) or {}
    ok = check(
        str(after_bad.get("log") or "") == before_log,
        "«Рейз» с некорректным числом ничего не отправил",
    ) and ok
    ok = check(bool(after_bad.get("invalid")), "после «Рейз» ошибка остаётся на виду") and ok

    await set_field(page, str(min_raise))
    await press_enter(page)
    await asyncio.sleep(0.3)
    good = await page.eval(INFO_JS) or {}
    ok = check(
        not bool(good.get("invalid")) and good.get("errorHidden") is True,
        "корректное значение снимает ошибку",
    ) and ok
    ok = check(
        int(good.get("stateRaise") or 0) == min_raise
        and str(good.get("fieldValue")) == str(min_raise),
        "Enter фиксирует ставку %d (в поле %s)" % (min_raise, good.get("fieldValue")),
    ) and ok

    blur_target = min(min_raise + 40, max_raise)
    await set_field(page, str(blur_target))
    await blur_field(page)
    await asyncio.sleep(0.35)
    blurred = await page.eval(INFO_JS) or {}
    ok = check(
        int(blurred.get("stateRaise") or 0) == blur_target,
        "потеря фокуса фиксирует значение (%s при вводе %d)"
        % (blurred.get("stateRaise"), blur_target),
    ) and ok

    focus_target = min(min_raise + 10, max_raise)
    await set_field(page, str(focus_target))
    await rerender(page)
    await asyncio.sleep(0.35)
    redrawn = await page.eval(INFO_JS) or {}
    report(
        "после перерисовки: focused=%s, флаг=%s, active=%s, поле=%s"
        % (
            redrawn.get("focused"),
            redrawn.get("raiseFocus"),
            redrawn.get("activeTag"),
            redrawn.get("fieldValue"),
        )
    )
    ok = check(bool(redrawn.get("focused")), "фокус в поле сохраняется после перерисовки") and ok
    ok = check(
        str(redrawn.get("fieldValue")) == str(focus_target),
        "введённое число не потерялось при перерисовке (%s)" % redrawn.get("fieldValue"),
    ) and ok


    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=420,
        height=820,
        deviceScaleFactor=1,
        mobile=False,
    )
    await asyncio.sleep(0.7)
    mobile = await page.eval(INFO_JS) or {}
    await snap(page, SHOT)
    wrap_box = mobile.get("wrapBox") or {}
    actions_box = mobile.get("actionsBox") or {}
    field_box = mobile.get("fieldBox") or {}
    ok = check(bool(wrap_box) and bool(field_box), "на 420 px капсула ставки отрисована") and ok
    if wrap_box and field_box:
        inside = (
            field_box["x"] >= wrap_box["x"] - 1
            and field_box["x"] + field_box["w"] <= wrap_box["x"] + wrap_box["w"] + 1
            and field_box["y"] >= wrap_box["y"] - 1
            and field_box["y"] + field_box["h"] <= wrap_box["y"] + wrap_box["h"] + 1
        )
        ok = check(
            inside, "на узком экране поле ввода внутри капсулы (%s / %s)" % (field_box, wrap_box)
        ) and ok
    if wrap_box and actions_box:
        ok = check(
            wrap_box["w"] <= actions_box["w"] + 1,
            "капсула ставки не шире панели действий (%s / %s)" % (wrap_box, actions_box),
        ) and ok
    ok = check(
        int(mobile.get("overflowX") or 0) <= 1,
        "на 420 px нет горизонтальной прокрутки (%s)" % mobile.get("overflowX"),
    ) and ok
    await page.send("Emulation.clearDeviceMetricsOverride")
    await asyncio.sleep(0.5)

    current = await page.eval(INFO_JS) or {}
    if not (current.get("canAct") and current.get("canRaise")):
        current = await wait_my_raise(page, timeout=120) or {}
    if current.get("canAct") and current.get("canRaise"):
        raise_to = int(current.get("minRaise") or 0)
        await set_field(page, str(raise_to))
        await click(page, '[data-gpact="gp-raise"]')
        raised = await wait_for(
            page,
            "(() => { const v = (window.GarnyDS.state.gameTable || {}).state || {};"
            " return (v.log || []).join(' ').indexOf('рейз до %d') >= 0; })()" % raise_to,
            timeout=10,
        )
        ok = check(bool(raised), "«Рейз» отправил ровно %d фишек" % raise_to) and ok
        final = await page.eval(INFO_JS) or {}
        ok = check(
            str(final.get("stateError") or "") == "",
            "после рейза ошибка сброшена (%r)" % final.get("stateError"),
        ) and ok
    else:
        ok = check(False, "не удалось выполнить пробный рейз: ход ушёл") and ok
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
        return await check_raise_ui(page)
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_poker_raise_"))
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

