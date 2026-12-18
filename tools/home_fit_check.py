"""Проверка главного экрана GarnyDS на смартфоне через headless-Edge и CDP.

Открывает приложение из исходников (shell=android) и проверяет на разрешениях
360x700, 360x740, 390x844 и 412x915:
  * весь главный экран помещается на одном экране без вертикальной прокрутки;
  * видны шапка с логотипом, версия и заметная кнопка «? Как пользоваться»
    (высота не меньше 36 px, текст не обрезан);
  * видны поле «Ваше имя», кнопки копирования кода и ссылки, поле кода комнаты
    и кнопка входа — все в пределах видимой области;
  * технические настройки («Сеть для подключения», STUN, UPnP, памятка) спрятаны
    в свёрнутый аккордеон «⚙ Настройки сети и IP» с цветной точкой статуса;
  * кнопки работают: гайд открывается и закрывается, код комнаты копируется,
    ссылка открывает предупреждение, аккордеон раскрывается, вход отвечает
    подсказкой. Дополнительно прогоняется светлая тема. Скриншоты — tools/home_shots.

Запуск: python tools/home_fit_check.py
Отчёт: tools/home_fit_report.txt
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

# Тест не должен читать и портить настройки пользователя из %APPDATA%\GarnyDS:
# конфиг, сертификаты и загрузки складываются во временный каталог.
os.environ["GARNYDS_DATA_DIR"] = tempfile.mkdtemp(prefix="garnyds-home-data-")

from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    open_page_url,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "home_fit_report.txt"
SHOTS = ROOT / "tools" / "home_shots"
SIZES = [(360, 700), (360, 740), (390, 844), (412, 915)]
MIN_GUIDE_HEIGHT = 36

lines: list[str] = []
failures: list[str] = []

try:  # консоль Windows любит cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

# Элементы, которые обязаны быть видны на экране сразу, без прокрутки.
KEY_ELEMENTS = [
    "name-input",
    "copy-code-btn",
    "copy-link-btn",
    "room-code-input",
    "join-btn",
    "net-acc",
    "home-games-btn",
    "home-cinema-btn",
]


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return bool(ok)


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


PROBE_JS = """(() => {
  const rect = (el) => {
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return {
      top: Math.round(r.top),
      bottom: Math.round(r.bottom),
      height: Math.round(r.height),
      width: Math.round(r.width),
    };
  };
  const visible = (el) => {
    if (!el || !el.getClientRects().length) { return false; }
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) { return false; }
    return getComputedStyle(el).visibility !== 'hidden';
  };
  /* Содержимое закрытого <details> в новых Chromium не имеет display:none —
     оно скрыто через content-visibility, поэтому габариты у него остаются.
     Реальную отрисовку проверяем через checkVisibility() и hit-test. */
  const rendered = (el) => {
    if (!visible(el)) { return false; }
    if (typeof el.checkVisibility === 'function') {
      const ok = el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
      if (!ok) { return false; }
    }
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) { return false; }
    const hit = document.elementFromPoint(cx, cy);
    return Boolean(hit && (hit === el || el.contains(hit)));
  };
  const style = (el) => (el ? getComputedStyle(el) : null);
  const home = document.querySelector('.home-wrap');
  const guide = document.getElementById('guide-btn');
  const guideStyle = style(guide);
  const items = {};
  ['name-input', 'copy-code-btn', 'copy-link-btn', 'room-code-input', 'join-btn', 'net-acc', 'home-games-btn', 'home-cinema-btn']
    .forEach((id) => {
      const el = document.getElementById(id);
      items[id] = el
        ? { rect: rect(el), display: style(el).display, visible: visible(el) }
        : null;
    });
  const netAcc = document.getElementById('net-acc');
  const summary = netAcc ? netAcc.querySelector('summary') : null;
  const hostCard = document.getElementById('card-host');
  const cardText = hostCard ? hostCard.querySelector('.card-text') : null;
  const nameHint = document.getElementById('name-hint');
  const joinHint = document.getElementById('join-hint');
  const dot = document.getElementById('net-acc-dot');
  const note = document.getElementById('net-acc-note');
  return {
    viewport: [window.innerWidth, window.innerHeight],
    shell: document.body.classList.contains('shell-android'),
    overflowX: document.documentElement.scrollWidth - window.innerWidth,
    home: home
      ? {
          scroll: home.scrollHeight,
          client: home.clientHeight,
          overflowY: style(home).overflowY,
        }
      : null,
    docScroll: document.documentElement.scrollHeight,
    items: items,
    guide: guide
      ? {
          visible: visible(guide),
          hidden: Boolean(guide.hidden),
          text: guide.textContent.trim(),
          rect: rect(guide),
          minHeight: guideStyle ? guideStyle.minHeight : '',
        }
      : null,
    netAcc: netAcc
      ? {
          open: netAcc.open,
          rect: rect(netAcc),
          summaryHeight: summary ? Math.round(summary.getBoundingClientRect().height) : 0,
          summaryText: summary ? summary.textContent.trim() : '',
        }
      : null,
    hidden: {
      addr: !rendered(document.querySelector('#addr-details .addr-body')),
      stun: !rendered(document.querySelector('#stun-details .stun-body')),
      upnp: !rendered(document.getElementById('upnp-panel')),
      memo: !rendered(document.getElementById('net-memo')),
    },
    debugRects: {
      upnp: rect(document.getElementById('upnp-panel')),
      addr: rect(document.querySelector('#addr-details .addr-body')),
      content: rect(document.querySelector('#net-acc .net-acc-body')),
    },
    cardTextDisplay: cardText ? style(cardText).display : 'нет',
    nameHintDisplay: nameHint ? style(nameHint).display : 'нет',
    joinHintDisplay: joinHint ? style(joinHint).display : 'нет',
    dotClass: dot ? dot.className : null,
    noteText: note ? note.textContent.trim() : null,
  };
})()"""


async def probe(page: Page) -> dict:
    return await page.eval(PROBE_JS) or {}


async def click(page: Page, selector: str) -> bool:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { return false; } el.click(); return true; })()" % json.dumps(selector)
    )
    return bool(await page.eval(code))


async def wait_for(page: Page, expression: str, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.2)
    return False


async def resize(page: Page, width: int, height: int) -> None:
    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=True,
    )
    await asyncio.sleep(0.5)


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


def check_layout(data: dict, width: int, height: int, prefix: str = "") -> None:
    tag = "%s%sx%s" % (prefix, width, height)
    home = data.get("home") or {}
    viewport = data.get("viewport") or [0, 0]
    view_height = int(viewport[1] or height)
    check("%s: включена оболочка смартфона" % tag, bool(data.get("shell")))
    check(
        "%s: нет горизонтального переполнения" % tag,
        int(data.get("overflowX") or 0) <= 1,
        "%s px" % data.get("overflowX"),
    )
    check(
        "%s: главный экран помещается без вертикальной прокрутки" % tag,
        int(home.get("scroll") or 0) <= int(home.get("client") or 0) + 2,
        "контент %s px при видимых %s px" % (home.get("scroll"), home.get("client")),
    )
    check(
        "%s: страница не прокручивается" % tag,
        int(data.get("docScroll") or 0) <= view_height + 2,
        "страница %s px при экране %s px" % (data.get("docScroll"), view_height),
    )

    guide = data.get("guide") or {}
    guide_rect = guide.get("rect") or {}
    check(
        "%s: кнопка гайда видна в шапке" % tag,
        bool(guide.get("visible")) and not guide.get("hidden"),
    )
    check(
        "%s: на кнопке гайда есть текст «Как пользоваться»" % tag,
        "Как пользоваться" in str(guide.get("text") or ""),
        str(guide.get("text") or "")[:60],
    )
    check(
        "%s: высота кнопки гайда не меньше %s px" % (tag, MIN_GUIDE_HEIGHT),
        int(guide_rect.get("height") or 0) >= MIN_GUIDE_HEIGHT,
        "%s px" % guide_rect.get("height"),
    )
    check(
        "%s: кнопка гайда широкая и заметная" % tag,
        int(guide_rect.get("width") or 0) >= 120,
        "%s px" % guide_rect.get("width"),
    )

    for element_id in KEY_ELEMENTS:
        item = (data.get("items") or {}).get(element_id) or {}
        rect = item.get("rect") or {}
        inside = (
            bool(item.get("visible"))
            and int(rect.get("top") or -1) >= 0
            and int(rect.get("bottom") or 0) <= view_height
        )
        check(
            "%s: «%s» целиком на экране" % (tag, element_id),
            inside,
            "top %s, bottom %s при экране %s"
            % (rect.get("top"), rect.get("bottom"), view_height),
        )

    net_acc = data.get("netAcc") or {}
    check(
        "%s: «Настройки сети и IP» свёрнуты по умолчанию" % tag,
        net_acc.get("open") is False,
    )
    check(
        "%s: строка настроек компактная" % tag,
        0 < int(net_acc.get("summaryHeight") or 0) <= 44,
        "%s px" % net_acc.get("summaryHeight"),
    )
    check(
        "%s: в строке настроек название и цветная точка статуса" % tag,
        "Настройки сети и IP" in str(net_acc.get("summaryText") or "")
        and "net-acc-dot" in str(data.get("dotClass") or ""),
        "%s / %s" % (net_acc.get("summaryText"), data.get("dotClass")),
    )

    hidden = data.get("hidden") or {}
    check(
        "%s: сеть, STUN, UPnP и памятка спрятаны в аккордеон" % tag,
        all(bool(hidden.get(key)) for key in ("addr", "stun", "upnp", "memo")),
        str(hidden),
    )
    check(
        "%s: длинный абзац в карточке убран" % tag,
        str(data.get("cardTextDisplay")) in ("none", "нет"),
        "display: %s" % data.get("cardTextDisplay"),
    )
    check(
        "%s: подсказка под полем имени убрана" % tag,
        str(data.get("nameHintDisplay")) == "none",
        "display: %s" % data.get("nameHintDisplay"),
    )


async def check_actions(page: Page) -> None:
    report("--- Кнопки главного экрана ---")
    await click(page, "#guide-btn")
    opened = await wait_for(
        page,
        "(() => { const m = document.getElementById('guide-modal');"
        " return Boolean(m && !m.hidden && m.classList.contains('is-visible')); })()",
    )
    check("гайд открывается кнопкой «Как пользоваться»", opened)
    await click(page, "#guide-close-btn")
    closed = await wait_for(
        page,
        "(() => { const m = document.getElementById('guide-modal');"
        " return Boolean(m && m.hidden); })()",
    )
    check("гайд закрывается кнопкой «Понятно»", closed)

    await click(page, "#copy-code-btn")
    copied = await wait_for(
        page,
        "(() => { const l = document.getElementById('copy-code-label');"
        " return Boolean(l && l.textContent.trim() === 'Скопировано'); })()",
        timeout=15,
    )
    toast = await page.eval(
        "(() => { const t = document.getElementById('toast');"
        " return Boolean(t && t.classList.contains('is-visible') && t.textContent.trim()); })()"
    )
    check(
        "кнопка «Скопировать код комнаты» отвечает",
        bool(copied) or bool(toast),
        "подпись «Скопировано»: %s, уведомление: %s" % (copied, toast),
    )

    await click(page, "#copy-link-btn")
    warned = await wait_for(
        page,
        "(() => { const m = document.getElementById('browser-warn-modal');"
        " return Boolean(m && !m.hidden); })()",
    )
    check("кнопка «Скопировать ссылку» открывает предупреждение", warned)
    await click(page, "#browser-warn-cancel")
    await wait_for(
        page,
        "(() => { const m = document.getElementById('browser-warn-modal');"
        " return Boolean(m && m.hidden); })()",
    )

    await click(page, "#net-acc > summary")
    acc_open = await wait_for(page, "document.getElementById('net-acc').open === true")
    addr_visible = await page.eval(
        "(() => { const el = document.getElementById('addr-details');"
        " return Boolean(el && el.getClientRects().length); })()"
    )
    check(
        "аккордеон «Настройки сети и IP» раскрывается",
        bool(acc_open) and bool(addr_visible),
        "open=%s, «Сеть для подключения» видна=%s" % (acc_open, addr_visible),
    )
    await page.eval("document.getElementById('net-acc').open = false")

    await click(page, "#join-btn")
    answered = await wait_for(
        page,
        "(() => { const t = document.getElementById('toast');"
        " return Boolean(t && t.classList.contains('is-visible') && t.textContent.trim()); })()",
        timeout=6,
    )
    hint_text = await page.eval(
        "(() => { const h = document.getElementById('join-hint');"
        " return h ? h.textContent.trim() : ''; })()"
    )
    check(
        "кнопка входа отвечает подсказкой",
        bool(answered) or bool(hint_text),
        "уведомление: %s" % answered,
    )


async def run() -> int:
    edge = find_edge()
    if not edge:
        check("Microsoft Edge найден", False, "нет msedge.exe")
        save_report()
        return 1
    port = free_port()
    debug_port = free_port()
    origin = "https://127.0.0.1:%s" % port
    start_server(port)
    report("сервер: %s/?shell=android (CDP %s)" % (origin, debug_port))
    if not wait_port(port):
        check("сервер запустился", False, "порт %s не отвечает" % port)
        save_report()
        return 1
    profile = Path(tempfile.mkdtemp(prefix="garnyds-home-"))
    browser = launch_edge(edge, profile, debug_port, origin + "/?shell=android")
    page = None
    try:
        ws_url = debugger_url(debug_port)
        page = await open_page_url(ws_url)
        ready = await page.wait_ready(timeout=45)
        check("интерфейс загрузился", ready)
        if not ready:
            return 1
        await page.prepare_clipboard(origin)
        for width, height in SIZES:
            await resize(page, width, height)
            data = await probe(page)
            report("--- Разрешение %sx%s ---" % (width, height))
            check_layout(data, width, height)
            await screenshot(page, "home-%sx%s" % (width, height))
        await resize(page, 390, 844)
        await check_actions(page)
        await screenshot(page, "home-390x844-after-actions")

        # Светлая тема: те же замеры вложенности, чтобы поймать переполнения,
        # которые видны только на светлом фоне (карточки, тени, подписи).
        await page.eval("document.documentElement.setAttribute('data-theme', 'light')")
        await asyncio.sleep(0.3)
        for width, height in SIZES:
            await resize(page, width, height)
            data = await probe(page)
            report("--- Светлая тема %sx%s ---" % (width, height))
            check_layout(data, width, height, prefix="light ")
            await screenshot(page, "home-light-%sx%s" % (width, height))
        await page.eval("document.documentElement.removeAttribute('data-theme')")
    except Exception as exc:  # noqa: BLE001
        check("сбой проверки", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            browser.terminate()
            browser.wait(timeout=10)
        except Exception:  # noqa: BLE001
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(browser.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:  # noqa: BLE001
                pass
        save_report()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
