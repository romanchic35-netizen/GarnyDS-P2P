"""Проверка кнопки «Кинозал» в главном меню GarnyDS (вид приложения для Windows).

Открывает приложение из исходников в headless-Edge как обычное окно 1200x820
(без смартфонной оболочки, body без класса shell-android) и проверяет:
  * блок .home-quick с кнопкой «Кинозал» виден без APK; на ПК он один —
    «Игры без комнаты» скрыта, блок в одну колонку, подсказка убрана;
  * в смартфонной оболочке (?shell=android, 360x740) обе кнопки на месте;
  * кнопка «Кинозал» целиком в пределах окна и не перекрыта (hit-test по центру);
  * клик открывает автономный кинозал: state.cinemaSolo, state.cinemaOpen,
    панель #cinema-panel.is-open, кнопка «В комнату», state.inCall = false;
  * «Свернуть» возвращает на главный экран, кнопка «В комнату» снова скрыта;
  * повторный клик снова открывает кинозал;
  * нет горизонтального переполнения.
Скриншоты — tools/home_shots/pc-home-1200x820.png и pc-cinema-solo-1200x820.png.

Запуск: python tools/home_cinema_btn_check.py
Отчёт: tools/home_cinema_btn_report.txt
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

# Тест не должен читать и портить настройки пользователя из %APPDATA%\GarnyDS:
# конфиг, сертификаты и загрузки складываются во временный каталог.
os.environ["GARNYDS_DATA_DIR"] = tempfile.mkdtemp(prefix="garnyds-home-data-")

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "home_cinema_btn_report.txt"
SHOTS = ROOT / "tools" / "home_shots"
SIZE = (1200, 820)
MOBILE_SIZE = (360, 740)
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 6) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
lines: list[str] = []
failed = 0

try:  # консоль и пайп Windows любят cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    # Строки пишутся в отчёт сразу: прогон долгий, и по файлу виден прогресс.
    try:
        with REPORT.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    if ok is False:
        failed += 1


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
        await asyncio.sleep(0.2)
    return False


async def screenshot(page: Page, name: str) -> None:
    try:
        result = await page.send("Page.captureScreenshot", format="png")
        data = result.get("data") or ""
        if not data:
            return
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / (name + ".png")).write_bytes(base64.b64decode(data))
    except Exception as exc:  # noqa: BLE001
        report("скриншот %s не сохранён: %s" % (name, exc))


async def click(page: Page, element_id: str) -> bool:
    code = (
        "(() => { const el = document.getElementById(%s);"
        " if (!el) { return false; } el.click(); return true; })()" % json.dumps(element_id)
    )
    return bool(await page.eval(code))



PROBE_HOME_JS = """(() => {
  const rect = (el) => {
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return {
      top: Math.round(r.top),
      bottom: Math.round(r.bottom),
      left: Math.round(r.left),
      right: Math.round(r.right),
      height: Math.round(r.height),
      width: Math.round(r.width),
    };
  };
  const visible = (el) => {
    if (!el || !el.getClientRects().length) { return false; }
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) { return false; }
    const css = getComputedStyle(el);
    return css.visibility !== 'hidden' && css.display !== 'none';
  };
  const hit = (el) => {
    if (!visible(el)) { return false; }
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) { return false; }
    const found = document.elementFromPoint(cx, cy);
    return Boolean(found && (found === el || el.contains(found)));
  };
  const wrap = document.querySelector('.home-wrap');
  const cinema = document.getElementById('home-cinema-btn');
  const games = document.getElementById('home-games-btn');
  const hint = document.getElementById('home-games-hint');
  const quick = document.querySelector('.home-quick');
  return {
    viewport: [window.innerWidth, window.innerHeight],
    androidShell: document.body.classList.contains('shell-android'),
    guestView: document.body.classList.contains('is-guest-view'),
    overflowX: document.documentElement.scrollWidth - window.innerWidth,
    home: wrap ? { scroll: wrap.scrollHeight, client: wrap.clientHeight } : null,
    quick: quick
      ? {
          display: getComputedStyle(quick).display,
          columns: getComputedStyle(quick).gridTemplateColumns,
          single: quick.classList.contains('is-single'),
          rect: rect(quick),
        }
      : null,
    cinema: cinema
      ? {
          text: cinema.textContent.trim(),
          display: getComputedStyle(cinema).display,
          rect: rect(cinema),
          visible: visible(cinema),
          hit: hit(cinema),
        }
      : null,
    games: games
      ? {
          text: games.textContent.trim(),
          hidden: Boolean(games.hidden),
          rect: rect(games),
          visible: visible(games),
          hit: hit(games),
        }
      : null,
    hint: hint ? { display: getComputedStyle(hint).display, visible: visible(hint) } : null,
    homeActive: document.getElementById('home-screen').classList.contains('is-active'),
  };
})()"""

PROBE_SOLO_JS = """(() => {
  const rect = (el) => {
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return {
      top: Math.round(r.top),
      bottom: Math.round(r.bottom),
      left: Math.round(r.left),
      right: Math.round(r.right),
      height: Math.round(r.height),
      width: Math.round(r.width),
    };
  };
  const visible = (el) => {
    if (!el || el.hidden || !el.getClientRects().length) { return false; }
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) { return false; }
    const css = getComputedStyle(el);
    return css.visibility !== 'hidden' && css.display !== 'none';
  };
  const panel = document.getElementById('cinema-panel');
  const roomBtn = document.getElementById('cinema-solo-room-btn');
  const closeBtn = document.getElementById('cinema-close-btn');
  const state = (window.GarnyDS && window.GarnyDS.state) || {};
  return {
    cinemaSolo: Boolean(state.cinemaSolo),
    inCall: Boolean(state.inCall),
    cinemaOpen: Boolean(state.cinemaOpen),
    bodySolo: document.body.classList.contains('is-cinema-solo'),
    homeActive: document.getElementById('home-screen').classList.contains('is-active'),
    callActive: document.getElementById('call-screen').classList.contains('is-active'),
    panelOpen: panel ? panel.classList.contains('is-open') : false,
    panelRect: rect(panel),
    panelVisible: visible(panel),
    roomBtnVisible: visible(roomBtn),
    roomBtnText: roomBtn ? roomBtn.textContent.trim() : '',
    roomBtnRect: rect(roomBtn),
    closeBtnVisible: visible(closeBtn),
    closeBtnRect: rect(closeBtn),
    overflowX: document.documentElement.scrollWidth - window.innerWidth,
  };
})()"""


def check_home(data: dict) -> None:
    viewport = data.get("viewport") or [0, 0]
    width, height = int(viewport[0] or 0), int(viewport[1] or 0)
    report(
        "окно %sx%s (получено %sx%s)" % (SIZE[0], SIZE[1], width, height),
        width == SIZE[0] and height == SIZE[1],
    )
    report(
        "главный экран без смартфонной оболочки (shell-android выключен)",
        not data.get("androidShell"),
    )
    report(
        "гостевой вид выключен (локальный адрес приложения)",
        not data.get("guestView"),
    )
    report(
        "нет горизонтального переполнения главного экрана — %s px" % data.get("overflowX"),
        int(data.get("overflowX") or 0) <= 1,
    )
    quick = data.get("quick") or {}
    report(
        "блок .home-quick показан (display: %s)" % quick.get("display"),
        str(quick.get("display")) in ("grid", "flex"),
    )
    home = data.get("home") or {}
    report(
        "главный экран помещается в окно по высоте — контент %s px при видимых %s px"
        % (home.get("scroll"), home.get("client")),
        int(home.get("scroll") or 0) <= int(home.get("client") or 0) + 2,
    )
    cinema = data.get("cinema") or {}
    rect = cinema.get("rect") or {}
    report(
        "кнопка «Кинозал» есть в главном меню",
        "Кинозал" in str(cinema.get("text") or ""),
    )
    report(
        "кнопка «Кинозал» видима (display: %s, %sx%s)"
        % (cinema.get("display"), rect.get("width"), rect.get("height")),
        bool(cinema.get("visible")),
    )
    report(
        "кнопка «Кинозал» целиком в пределах окна: top %s, bottom %s при высоте %s"
        % (rect.get("top"), rect.get("bottom"), height),
        bool(cinema.get("visible"))
        and int(rect.get("top") or -1) >= 0
        and int(rect.get("bottom") or 0) <= height
        and int(rect.get("left") or -1) >= 0
        and int(rect.get("right") or 0) <= width,
    )
    report("кнопка «Кинозал» не перекрыта другими элементами", bool(cinema.get("hit")))
    games = data.get("games") or {}
    report(
        "кнопка «Игры без комнаты» убрана из главного меню ПК (hidden: %s)"
        % games.get("hidden"),
        bool(games.get("hidden")) and not bool(games.get("visible")),
    )
    report(
        "блок .home-quick в одну колонку (is-single: %s, колонки: %s)"
        % (quick.get("single"), quick.get("columns")),
        bool(quick.get("single"))
        and len(str(quick.get("columns") or "").split()) == 1,
    )
    hint = data.get("hint") or {}
    report(
        "подсказка под кнопками скрыта на ПК (display: %s)" % hint.get("display"),
        not bool(hint.get("visible")),
    )
    report("главный экран активен до нажатия", bool(data.get("homeActive")))



async def check_mobile_shell(page: Page, port: int) -> None:
    """Смартфонная оболочка (?shell=android): «Игры без комнаты» остаются."""
    await page.send("Emulation.setUserAgentOverride", userAgent=MOBILE_UA)
    await page.send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=MOBILE_SIZE[0],
        height=MOBILE_SIZE[1],
        deviceScaleFactor=1,
        mobile=True,
    )
    target = "https://127.0.0.1:%s/?shell=android" % port
    try:
        await page.eval(
            "(() => { window.location.href = %s; return true; })()" % json.dumps(target)
        )
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(2.0)
    ready = await wait_for(
        page,
        "!!(window.GarnyDS && window.GarnyDS.state"
        " && document.body.classList.contains('shell-android'))",
        timeout=25,
    )
    report("смартфонная оболочка (?shell=android) загрузилась", ready)
    if not ready:
        return
    await asyncio.sleep(0.8)
    data = await page.eval(PROBE_HOME_JS) or {}
    games = data.get("games") or {}
    quick = data.get("quick") or {}
    cinema = data.get("cinema") or {}
    report("shell-android распознан приложением", bool(data.get("androidShell")))
    report(
        "на смартфоне «Игры без комнаты» видны и кликабельны (visible: %s, hit: %s)"
        % (games.get("visible"), games.get("hit")),
        "Игры без комнаты" in str(games.get("text") or "")
        and bool(games.get("visible"))
        and bool(games.get("hit")),
    )
    report(
        "на смартфоне блок .home-quick в две колонки (is-single: %s, колонки: %s)"
        % (quick.get("single"), quick.get("columns")),
        not bool(quick.get("single"))
        and len(str(quick.get("columns") or "").split()) == 2,
    )
    report(
        "на смартфоне «Кинозал» тоже видим (visible: %s)" % cinema.get("visible"),
        bool(cinema.get("visible")),
    )
    report(
        "на смартфоне нет горизонтального переполнения — %s px" % data.get("overflowX"),
        int(data.get("overflowX") or 0) <= 1,
    )


async def check_ui(page: Page, port: int) -> None:
    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=SIZE[0],
        height=SIZE[1],
        deviceScaleFactor=1,
        mobile=False,
    )
    try:
        await page.send("Emulation.setFocusEmulationEnabled", enabled=True)
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(0.6)
    ready = await wait_for(
        page,
        "!!(window.GarnyDS && window.GarnyDS.state && document.getElementById('home-cinema-btn'))",
    )
    report("страница приложения инициализирована", ready)
    if not ready:
        return

    home = await page.eval(PROBE_HOME_JS) or {}
    check_home(home)
    await screenshot(page, "pc-home-1200x820")

    # Клик по «Кинозал»: открывается автономный кинозал.
    clicked = await click(page, "home-cinema-btn")
    report("клик по кнопке «Кинозал» выполнен", clicked)
    opened = await wait_for(
        page,
        "window.GarnyDS.state.cinemaOpen === true"
        " && document.getElementById('cinema-panel').classList.contains('is-open')",
    )
    report("кинозал открылся после клика", opened)
    await asyncio.sleep(1.0)
    solo = await page.eval(PROBE_SOLO_JS) or {}
    report("state.cinemaSolo = true", bool(solo.get("cinemaSolo")))
    report("state.inCall = false (без комнаты)", not bool(solo.get("inCall")))
    report("панель #cinema-panel открыта", bool(solo.get("panelOpen")))
    panel_rect = solo.get("panelRect") or {}
    report(
        "панель кинозала видна: %sx%s" % (panel_rect.get("width"), panel_rect.get("height")),
        bool(solo.get("panelVisible"))
        and int(panel_rect.get("width") or 0) > 0
        and int(panel_rect.get("height") or 0) > 0,
    )
    report(
        "экран звонка активен вместо главного",
        bool(solo.get("callActive")) and not bool(solo.get("homeActive")),
    )
    report(
        "кнопка «В комнату» видна в автономном кинозале: «%s»" % solo.get("roomBtnText"),
        bool(solo.get("roomBtnVisible")) and "В комнату" in str(solo.get("roomBtnText") or ""),
    )
    report("кнопка «Свернуть» видна", bool(solo.get("closeBtnVisible")))
    report(
        "нет горизонтального переполнения в кинозале — %s px" % solo.get("overflowX"),
        int(solo.get("overflowX") or 0) <= 1,
    )
    await screenshot(page, "pc-cinema-solo-1200x820")



    # «Свернуть» возвращает на главный экран.
    closed_click = await click(page, "cinema-close-btn")
    report("клик по кнопке «Свернуть» выполнен", closed_click)
    closed = await wait_for(
        page,
        "window.GarnyDS.state.cinemaOpen === false"
        " && document.getElementById('home-screen').classList.contains('is-active')",
    )
    report("после «Свернуть» снова главный экран", closed)
    await asyncio.sleep(0.4)
    back = await page.eval(PROBE_SOLO_JS) or {}
    report("после «Свернуть» панель кинозала закрыта", not bool(back.get("panelOpen")))
    report("после «Свернуть» кнопка «В комнату» скрыта", not bool(back.get("roomBtnVisible")))
    report("после «Свернуть» главный экран активен", bool(back.get("homeActive")))

    # Повторный клик снова открывает кинозал.
    again_click = await click(page, "home-cinema-btn")
    report("повторный клик по «Кинозал» выполнен", again_click)
    again = await wait_for(
        page,
        "window.GarnyDS.state.cinemaOpen === true"
        " && document.getElementById('cinema-panel').classList.contains('is-open')",
    )
    report("кинозал открывается повторно", again)
    await asyncio.sleep(0.5)
    solo2 = await page.eval(PROBE_SOLO_JS) or {}
    report(
        "повторно: state.cinemaSolo = true и inCall = false",
        bool(solo2.get("cinemaSolo")) and not bool(solo2.get("inCall")),
    )
    report("повторно: кнопка «В комнату» снова видна", bool(solo2.get("roomBtnVisible")))

    # Закрываем кинозал, чтобы не оставлять его открытым.
    await click(page, "cinema-close-btn")
    await wait_for(
        page,
        "window.GarnyDS.state.cinemaOpen === false"
        " && document.getElementById('home-screen').classList.contains('is-active')",
    )

    # Смартфонная ветка не должна пострадать: в ?shell=android обе кнопки на месте.
    await check_mobile_shell(page, port)


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена")
    ws = await connect(socket_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        ready = await page.wait_ready()
        if not ready:
            report("страница не готова", False)
            return False
        hook = await page.eval("typeof window.GarnyDS")
        if hook != "object":
            report("window.GarnyDS: %s" % hook, False)
            return False
        await check_ui(page, port)
    finally:
        await page.close()
    return failed == 0



def main() -> int:
    try:
        REPORT.unlink()
    except OSError:
        pass
    edge = find_edge()
    if edge is None:
        report("Edge не найден", False)
        return 1
    report("браузер: %s" % edge)
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся", False)
        return 1
    report("сервер поднят на порту %s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_home_cinema_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    report("браузер запущен, отладка на порту %s" % debug_port)
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        report("ошибка: %s: %s" % (type(exc).__name__, exc), False)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
    report("ИТОГ: " + ("ок" if ok else "ошибка"), ok)
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

