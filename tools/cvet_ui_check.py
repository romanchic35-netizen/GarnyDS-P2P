"""Проверка стола «Цветосброс» в headless-браузере через CDP.

Страница входит в комнату хостом, открывает игровой зал, создаёт стол
«Цветосброс» с ботом и проверяет дизайн карт (74x112 в руке, 88x132 в сбросе,
белая рамка 4px, наклонный овал, рубашка с «G», четырёхцветные «+4»), подсветку
играбельных карт, кольцо активного цвета, добор кликом по колоде и адаптивную
раскладку 380x740. Скриншоты: tools/cvet_ui.png и tools/cvet_ui_narrow.png.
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

OUT = ROOT / "tools" / "cvet_ui_report.txt"
SHOT_WIDE = ROOT / "tools" / "cvet_ui.png"
SHOT_NARROW = ROOT / "tools" / "cvet_ui_narrow.png"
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


async def shot(page: Page, path: Path) -> bool:
    data = (await page.send("Page.captureScreenshot", format="png")).get("data") or ""
    if not data:
        report("скриншот не получен: %s" % path.name)
        return False
    path.write_bytes(base64.b64decode(data))
    report("скриншот: %s" % path.name)
    return True


CSS_PROBE = """(() => {
  const out = { oval: '', wild: '', back: '', narrow: '' };
  for (const sheet of Array.from(document.styleSheets)) {
    let rules = [];
    try { rules = Array.from(sheet.cssRules || []); } catch (error) { continue; }
    for (const rule of rules) {
      const selector = rule.selectorText || '';
      const text = rule.cssText || '';
      if (selector === '.cvet-oval') { out.oval = text; }
      if (selector === '.cvet-oval--wild') { out.wild = text; }
      if (selector === '.cvet-card') { out.back = out.back || text; }
      if (rule.conditionText && rule.conditionText.indexOf('560px') >= 0) {
        out.narrow = out.narrow || text.slice(0, 400);
      }
    }
  }
  return out;
})()"""

CARD_PROBE = """(() => {
  const size = (el) => {
    if (!el) { return null; }
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return {
      width: style.width,
      height: style.height,
      border: style.borderTopWidth,
      radius: style.borderTopLeftRadius,
      px: Math.round(rect.width) + 'x' + Math.round(rect.height),
    };
  };
  const hand = document.querySelector('.cvet-hand');
  const discard = document.querySelector('.cvet-discard');
  const back = document.querySelector('.cvet-card--back');
  return {
    table: document.querySelectorAll('.cvet-table').length,
    handCards: hand ? hand.querySelectorAll('.cvet-card').length : 0,
    hand: size(hand ? hand.querySelector('.cvet-card') : null),
    discard: size(discard ? discard.querySelector('.cvet-card--lg') : null),
    playable: document.querySelectorAll('.cvet-hand .cvet-card.is-playable').length,
    dim: document.querySelectorAll('.cvet-hand .cvet-card.is-dim').length,
    corners: document.querySelectorAll('.cvet-hand .cvet-card .cvet-corner').length,
    ovals: document.querySelectorAll('.cvet-hand .cvet-card .cvet-oval').length,
    ringClass: discard ? discard.className : '',
    ringShadow: discard ? getComputedStyle(discard).boxShadow : '',
    backMark: back ? ((back.querySelector('.cvet-back-mark') || {}).textContent || '') : '',
    backBg: back ? getComputedStyle(back).backgroundColor : '',
    deckButton: document.querySelectorAll('.cvet-deck [data-gact="cvet-draw"]').length,
    actions: ((document.getElementById('games-actions') || {}).textContent || '').trim(),
    title: ((document.getElementById('games-table-sub') || {}).textContent || '').trim(),
  };
})()"""


async def open_table(page: Page) -> bool:
    await page.eval("document.getElementById('games-toggle-btn').click(); true")
    await asyncio.sleep(1.0)
    card = await page.eval(
        "(() => { const el = document.querySelector('[data-game=\\\"cvetosbros\\\"]');"
        " return el ? (el.textContent || '').trim() : ''; })()"
    )
    report("карточка игры в каталоге: %s" % card)
    ok = "Цветосброс" in str(card or "")
    await click(page, '[data-game="cvetosbros"]')
    await asyncio.sleep(0.4)
    await page.eval(
        "(() => { const sel = document.querySelector('[data-field=\\\"players\\\"]');"
        " if (!sel) { return false; } sel.value = '2';"
        " sel.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"
    )
    await asyncio.sleep(0.3)
    await click(page, '[data-act="quick-table"]')
    started = await wait_for(
        page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=20
    )
    report("партия началась сразу: %s" % started)
    if not started:
        for action in ("join", "start"):
            try:
                await click(page, '[data-act="%s"]' % action)
                await asyncio.sleep(0.6)
            except Exception as exc:  # noqa: BLE001
                report("   действие «%s»: %s" % (action, exc))
        started = await wait_for(
            page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=20
        )
        report("партия началась после ручного старта: %s" % started)
    title = await page.eval(
        "((document.getElementById('games-table-sub') || {}).textContent || '').trim()"
    )
    report("заголовок стола: %s" % title)
    return ok and bool(started)

async def check_cards(page: Page) -> bool:
    ok = True
    info = await page.eval(CARD_PROBE) or {}
    hand = info.get("hand") or {}
    discard = info.get("discard") or {}
    report("таблиц .cvet-table: %s, карт в руке: %s" % (info.get("table"), info.get("handCards")))
    report(
        "карта в руке: %s (рамка %s, радиус %s), карта в сбросе: %s"
        % (hand.get("px"), hand.get("border"), hand.get("radius"), discard.get("px"))
    )
    ok = ok and int(info.get("table") or 0) == 1
    ok = ok and int(info.get("handCards") or 0) >= 1
    ok = ok and hand.get("width") == "74px" and hand.get("height") == "112px"
    ok = ok and hand.get("border") == "4px"
    ok = ok and discard.get("width") == "88px" and discard.get("height") == "132px"
    report(
        "уголков: %s, овалов: %s, играбельных: %s, приглушённых: %s"
        % (info.get("corners"), info.get("ovals"), info.get("playable"), info.get("dim"))
    )
    ok = ok and int(info.get("corners") or 0) >= 2 * int(info.get("handCards") or 0)
    ok = ok and int(info.get("ovals") or 0) == int(info.get("handCards") or 0)
    ok = ok and int(info.get("playable") or 0) + int(info.get("dim") or 0) >= 1
    report("рубашка: метка «%s», фон %s" % (info.get("backMark"), info.get("backBg")))
    ok = ok and str(info.get("backMark") or "") == "G"
    ring_class = str(info.get("ringClass") or "")
    ring_shadow = str(info.get("ringShadow") or "none")
    report("кольцо активного цвета: класс «%s», тень «%s»" % (ring_class, ring_shadow))
    ok = ok and "cvet-tone--" in ring_class and ring_shadow != "none"
    report("действия стола: %s" % info.get("actions"))
    ok = ok and "Цветосброс" in str(info.get("title") or "")

    css = await page.eval(CSS_PROBE) or {}
    oval = str(css.get("oval") or "")
    wild = str(css.get("wild") or "")
    narrow_css = str(css.get("narrow") or "")
    report("CSS овал: %s" % ("наклон -28°" if "rotate(-28deg)" in oval else "нет наклона"))
    report("CSS «+4»: %s" % ("четыре сектора" if "conic-gradient" in wild else "нет секторов"))
    report("CSS ширина ≤560px: %s" % ("описана" if narrow_css else "нет"))
    ok = ok and "rotate(-28deg)" in oval and "conic-gradient" in wild and bool(narrow_css)

    ok = ok and await shot(page, SHOT_WIDE)

    can_draw = await wait_for(
        page, "!!(((window.GarnyDS.state.gameTable || {}).state) || {}).canDraw", timeout=40
    )
    report("мой ход с возможностью добора: %s" % can_draw)
    hand_js = "((((window.GarnyDS.state.gameTable || {}).state) || {}).hand || []).length"
    drew = False
    if can_draw:
        before = int(await page.eval(hand_js) or 0)
        try:
            await click(page, '.cvet-deck [data-gact="cvet-draw"]')
        except Exception as exc:  # noqa: BLE001
            report("клик по колоде: %s" % exc)
        for _ in range(30):
            await asyncio.sleep(0.4)
            now = int(await page.eval(hand_js) or 0)
            if now != before:
                drew = True
                report("добор кликом по колоде: карт в руке %s -> %s" % (before, now))
                break
        if not drew:
            report("добор кликом по колоде: рука не изменилась")
    ok = ok and drew

    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=380,
        height=740,
        deviceScaleFactor=1,
        mobile=False,
    )
    await asyncio.sleep(1.2)
    narrow = await page.eval(CARD_PROBE) or {}
    narrow_hand = narrow.get("hand") or {}
    narrow_discard = narrow.get("discard") or {}
    report(
        "узкий экран 380x740: карта в руке %s, сброс %s"
        % (narrow_hand.get("px"), narrow_discard.get("px"))
    )
    ok = ok and narrow_hand.get("width") == "56px" and narrow_hand.get("height") == "84px"
    ok = ok and await shot(page, SHOT_NARROW)
    await page.send("Emulation.clearDeviceMetricsOverride")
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
        if not await open_table(page):
            return False
        return await check_cards(page)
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cvet_"))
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

