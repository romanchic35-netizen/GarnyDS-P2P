"""Проверка адаптива интерфейса: окна ПК, мобильный режим и гостевой вход.

Запускает локальный сервер, открывает страницу в headless-Edge через CDP,
эмулирует разные размеры окна и мобильное устройство, проверяет отсутствие
горизонтального переполнения, скрытие демонстрации экрана на телефоне,
встроенный в комнату чат, чистую ссылку-приглашение и режим «только подключение»
(гость во внешнем браузере не видит карточку хоста и не шлёт конфиг).
"""

from __future__ import annotations

import asyncio
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    new_tab,
    open_page_url,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "responsive_report.txt"
WINDOWS = [(1366, 768), (1024, 700), (800, 600)]
GUEST_STORE = "garnyds.guest.v1"
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 6) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)

lines: list[str] = []
failures: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = f" — {detail}" if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(f"{name}{suffix}")
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else f"провалов {len(failures)}"))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def lan_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return str(probe.getsockname()[0])
    except OSError:
        return ""
    finally:
        probe.close()


def start_server_on(port: int, host: str) -> uvicorn.Server:
    """Поднимает сервер на всех интерфейсах: нужен адрес не из 127.0.0.1."""
    app = app_main.create_app(host_port=port, host_mode=True)
    options: dict = {
        "app": app,
        "host": host,
        "port": port,
        "log_level": "warning",
        "access_log": False,
        "ws": "websockets-sansio",
        "loop": "asyncio",
        "lifespan": "on",
    }
    certificates = app_main.ensure_certificates()
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    server = uvicorn.Server(uvicorn.Config(**options))
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    threading.Thread(target=server.run, daemon=True).start()
    return server


PROBE_JS = """(() => {
  const g = window.GarnyDS;
  const doc = document.documentElement;
  const card = document.querySelector('#card-guest');
  const hostCard = document.querySelector('#card-host');
  const chat = document.querySelector('#chat-panel');
  const note = document.querySelector('#guest-mode-note');
  const rect = card ? card.getBoundingClientRect() : null;
  const chatRect = chat ? chat.getBoundingClientRect() : null;
  const value = (selector) => {
    const node = document.querySelector(selector);
    return node ? node.value : null;
  };
  return {
    ready: !!g,
    width: window.innerWidth,
    height: window.innerHeight,
    scrollWidth: doc.scrollWidth,
    cardRight: rect ? Math.round(rect.right) : null,
    cardWidth: rect ? Math.round(rect.width) : null,
    hostCardDisplay: hostCard ? getComputedStyle(hostCard).display : null,
    cssRadius: (() => {
      const node = document.querySelector('.card');
      return node ? getComputedStyle(node).borderRadius : null;
    })(),
    hasViewport: !!document.querySelector('meta[name="viewport"]'),
    guestView: g ? !!g.state.guestView : null,
    mobile: g ? !!g.state.mobile : null,
    screenHidden: g && g.ui.screenBtn ? !!g.ui.screenBtn.hidden : null,
    chatOpen: g ? !!g.state.chatOpen : null,
    chatDisplay: chat ? getComputedStyle(chat).display : null,
    chatPosition: chat ? getComputedStyle(chat).position : null,
    chatWidth: chatRect ? Math.round(chatRect.width) : null,
    inviteLink: g ? g.inviteLink() : null,
    ipv6Link: g ? g.ipv6Link() : null,
    ipv6Available: g ? !!(g.state.network && g.state.network.ipv6) : false,
    copyLinkText: (() => {
      const node = document.querySelector('#copy-link-label');
      return node ? node.textContent.trim() : null;
    })(),
    copyLinkHidden: (() => {
      const node = document.querySelector('#copy-link-btn');
      return node ? node.hidden : null;
    })(),
    copyLinkV6Hidden: (() => {
      const node = document.querySelector('#copy-link-v6-btn');
      return node ? node.hidden : null;
    })(),
    ipv6HintHidden: (() => {
      const node = document.querySelector('#ipv6-hint');
      return node ? node.hidden : null;
    })(),
    inviteLinksHidden: (() => {
      const node = document.querySelector('#invite-links');
      return node ? node.hidden : null;
    })(),
    codeMaxLength: (() => {
      const node = document.querySelector('#room-code-input');
      return node ? node.maxLength : null;
    })(),
    guestNote: note ? { hidden: note.hidden, text: note.textContent.trim() } : null,
    hasCodeInput: !!document.querySelector('#room-code-input'),
    codeValue: value('#room-code-input'),
    addrSummary: (() => {
      const node = document.querySelector('#addr-details .addr-summary');
      return node ? node.textContent.trim() : null;
    })(),
    pendingJoin:
      g && g.state.pendingJoin
        ? { ip: g.state.pendingJoin.ip, port: g.state.pendingJoin.port }
        : null,
    nameValue: value('#name-input'),
    passwordValue: value('#join-password-input'),
    search: window.location.search,
    micGroupDisplay: (() => {
      const node = document.querySelector('#mic-group');
      return node ? getComputedStyle(node).display : null;
    })(),
    keepAlivePresent: !!document.querySelector('#keep-alive-audio'),
    cinemaSource: (() => {
      const node = document.querySelector('.cinema-source');
      return node
        ? { hidden: !!node.hidden, display: getComputedStyle(node).display }
        : null;
    })(),
    cinemaButtonsHidden: (() => {
      const ids = ['#cinema-load-btn', '#cinema-file-btn', '#cinema-stop-btn'];
      return ids.map((id) => {
        const node = document.querySelector(id);
        return node ? !!node.hidden : null;
      });
    })(),
    configCalls: performance
      .getEntriesByType('resource')
      .filter((entry) => entry.name.indexOf('/api/config') >= 0).length,
    stored: (() => {
      try {
        return window.localStorage.getItem('%s');
      } catch (error) {
        return null;
      }
    })(),
    toast: (() => {
      const node = document.querySelector('#toast');
      return node ? node.textContent.trim() : '';
    })(),
  };
})()""" % GUEST_STORE


async def probe(page) -> dict:
    return await page.eval(PROBE_JS) or {}


async def resize(page, width: int, height: int, mobile: bool = False) -> None:
    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=mobile,
    )
    await asyncio.sleep(0.35)


async def check_window(page, width: int, height: int) -> None:
    """Оконный режим ПК: ничего не вылезает за края и не сжимается в точку."""
    await resize(page, width, height)
    data = await probe(page)
    tag = f"{width}x{height}"
    check(
        f"{tag}: нет горизонтального скролла",
        int(data.get("scrollWidth") or 0) <= width + 1,
        f"scrollWidth={data.get('scrollWidth')}",
    )
    check(
        f"{tag}: карточка гостя в пределах окна",
        int(data.get("cardRight") or 0) <= width + 1,
        f"cardRight={data.get('cardRight')}",
    )
    check(
        f"{tag}: карточка не сжата",
        int(data.get("cardWidth") or 0) >= 230,
        f"cardWidth={data.get('cardWidth')}",
    )
    check(
        f"{tag}: карточка хоста на месте",
        data.get("hostCardDisplay") not in (None, "none"),
        str(data.get("hostCardDisplay")),
    )
    check(
        f"{tag}: стили применились",
        bool(data.get("cssRadius")) and data.get("cssRadius") != "0px",
        str(data.get("cssRadius")),
    )
    check(f"{tag}: viewport-мета есть", bool(data.get("hasViewport")))
    check(
        f"{tag}: ошибок инициализации нет",
        "Не удалось инициализировать" not in str(data.get("toast") or ""),
        str(data.get("toast") or ""),
    )
    if width > 768:
        ping_display = await page.eval(
            "(() => {"
            " const node = document.createElement('span');"
            " node.className = 'participant-ping';"
            " node.textContent = '13мс';"
            " document.body.appendChild(node);"
            " const display = getComputedStyle(node).display;"
            " node.remove();"
            " return display;"
            "})()"
        )
        check(f"{tag}: пинг под именем виден", ping_display != "none", str(ping_display))
        check(
            f"{tag}: выбор микрофона доступен",
            data.get("micGroupDisplay") not in (None, "none"),
            str(data.get("micGroupDisplay")),
        )
        if width >= 1200:
            await check_guide_pc(page)


GUIDE_TEXT_JS = """(() => {
  const modal = document.getElementById('guide-modal');
  if (!modal) return '';
  return String(modal.innerText || '').replace(/\\s+/g, ' ').trim();
})()"""

GUIDE_PHRASES = (
    ("вступление про комнату без серверов", "Никакой регистрации и серверов"),
    ("шаг 1 «Откройте комнату»", "Откройте комнату"),
    ("шаг 2 «Пригласите друга»", "Пригласите друга"),
    ("шаг 3 «Друг подключается»", "Друг подключается"),
    ("блок «Что нужно для работы»", "Что нужно для работы"),
    ("блок «Если не подключается»", "Если не подключается"),
    ("подсказка про перезагрузку роутера", "Перезагрузите домашний роутер"),
    ("роутер выключают на 10–15 секунд", "10–15 секунд"),
    ("совет про сертификат в браузере", "Перейти на сайт"),
)


async def check_guide_pc(page) -> None:
    """Гайд «Как создать комнату и подключиться» доступен и на компьютере."""
    visible = await page.eval(
        "(() => {"
        " const btn = document.getElementById('guide-btn');"
        " if (!btn) return false;"
        " const rect = btn.getBoundingClientRect();"
        " const style = getComputedStyle(btn);"
        " return !btn.hidden && style.display !== 'none'"
        " && rect.width > 40 && rect.height > 20;"
        "})()"
    )
    check("ПК: кнопка «Как пользоваться» видна", bool(visible))
    if not visible:
        return
    geometry = await page.eval(
        "(() => {"
        " const btn = document.getElementById('guide-btn');"
        " const rect = btn.getBoundingClientRect();"
        " return {"
        "  left: Math.round(rect.left), right: Math.round(rect.right),"
        "  top: Math.round(rect.top), bottom: Math.round(rect.bottom),"
        "  width: window.innerWidth, height: window.innerHeight"
        " };"
        "})()"
    ) or {}
    check(
        "ПК: кнопка гайда целиком в пределах окна",
        int(geometry.get("left") or 0) >= 0
        and int(geometry.get("right") or 0) <= int(geometry.get("width") or 0) + 1
        and int(geometry.get("top") or 0) >= 0
        and int(geometry.get("bottom") or 0) <= int(geometry.get("height") or 0) + 1,
        f"left={geometry.get('left')}, right={geometry.get('right')}, "
        f"bottom={geometry.get('bottom')} из {geometry.get('height')}",
    )
    await page.eval("document.getElementById('guide-btn').click()")
    await asyncio.sleep(0.3)
    opened = await page.eval(
        "(() => {"
        " const m = document.getElementById('guide-modal');"
        " return Boolean(m && !m.hidden && m.classList.contains('is-visible'));"
        "})()"
    )
    check("ПК: гайд открывается кнопкой «Как пользоваться»", bool(opened))
    text = str(await page.eval(GUIDE_TEXT_JS) or "")
    for title, phrase in GUIDE_PHRASES:
        check(f"ПК: гайд — {title}", phrase in text, phrase)
    check(
        "ПК: в гайде одна версия текста (нет пометок про телефон)",
        "только для телефона" not in text.lower(),
    )
    await page.eval("document.getElementById('guide-close-btn').click()")
    await asyncio.sleep(0.3)
    closed = await page.eval(
        "(() => { const m = document.getElementById('guide-modal'); return Boolean(m && m.hidden); })()"
    )
    check("ПК: гайд закрывается кнопкой «Понятно»", bool(closed))


async def check_mobile(page) -> None:
    """Телефон: скрытая демонстрация экрана и выдвижной чат."""
    await page.send("Emulation.setUserAgentOverride", userAgent=MOBILE_UA)
    await page.send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
    await resize(page, 390, 844, mobile=True)
    await page.send("Page.reload", ignoreCache=True)
    await asyncio.sleep(1.2)
    if not await page.wait_ready():
        check("мобильный: страница загрузилась", False)
        return
    await asyncio.sleep(0.6)
    data = await probe(page)
    check("мобильный: режим определён", data.get("mobile") is True, str(data.get("mobile")))
    check(
        "мобильный: нет горизонтального скролла",
        int(data.get("scrollWidth") or 0) <= 391,
        f"scrollWidth={data.get('scrollWidth')}",
    )
    check(
        "мобильный: карточка на всю ширину",
        int(data.get("cardWidth") or 0) >= 300,
        f"cardWidth={data.get('cardWidth')}",
    )
    check(
        "мобильный: демонстрация экрана скрыта",
        data.get("screenHidden") is True,
        str(data.get("screenHidden")),
    )
    check("мобильный: чат изначально закрыт", data.get("chatOpen") is False, str(data.get("chatOpen")))
    check(
        "мобильный: панель чата не занимает место",
        data.get("chatDisplay") == "none",
        str(data.get("chatDisplay")),
    )
    check(
        "мобильный: выбор микрофона скрыт",
        data.get("micGroupDisplay") == "none",
        str(data.get("micGroupDisplay")),
    )
    ping_display = await page.eval(
        "(() => {"
        " const node = document.createElement('span');"
        " node.className = 'participant-ping';"
        " node.textContent = '13мс';"
        " document.body.appendChild(node);"
        " const display = getComputedStyle(node).display;"
        " node.remove();"
        " return display;"
        "})()"
    )
    check("мобильный: пинг под именем скрыт", ping_display == "none", str(ping_display))
    check(
        "мобильный: тихая дорожка keep-alive в разметке",
        data.get("keepAlivePresent") is True,
        str(data.get("keepAlivePresent")),
    )
    guide_mobile = await page.eval(
        "(() => {"
        " const btn = document.getElementById('guide-btn');"
        " if (!btn) return false;"
        " const rect = btn.getBoundingClientRect();"
        " const style = getComputedStyle(btn);"
        " return !btn.hidden && style.display !== 'none'"
        " && rect.width > 40 && rect.height > 20;"
        "})()"
    )
    check("мобильный: кнопка «Как пользоваться» видна", bool(guide_mobile))

    # Чат живёт внутри экрана звонка — показываем его, иначе геометрия нулевая.
    await page.eval(
        "(() => {"
        " const home = document.querySelector('#home-screen');"
        " const call = document.querySelector('#call-screen');"
        " if (home) { home.classList.remove('is-active'); }"
        " if (call) { call.classList.add('is-active'); }"
        "})()"
    )
    await asyncio.sleep(0.3)

    await page.eval("window.GarnyDS.toggleChatPanel()")
    await asyncio.sleep(0.4)
    opened = await probe(page)
    check(
        "мобильный: чат открывается поверх",
        opened.get("chatDisplay") != "none",
        str(opened.get("chatDisplay")),
    )
    check(
        "мобильный: чат встроен в комнату (static)",
        opened.get("chatPosition") == "static",
        str(opened.get("chatPosition")),
    )
    check(
        "мобильный: чат занимает экран по ширине",
        int(opened.get("chatWidth") or 0) >= 200,
        f"chatWidth={opened.get('chatWidth')}",
    )
    check(
        "мобильный: чат не шире экрана",
        int(opened.get("chatWidth") or 0) <= 390,
        f"chatWidth={opened.get('chatWidth')}",
    )

    await page.eval("document.querySelector('#chat-close-btn').click()")
    await asyncio.sleep(0.3)
    closed = await probe(page)
    check(
        "мобильный: кнопка закрывает чат",
        closed.get("chatDisplay") == "none",
        str(closed.get("chatDisplay")),
    )
    await page.eval(
        "(() => {"
        " const home = document.querySelector('#home-screen');"
        " const call = document.querySelector('#call-screen');"
        " if (call) { call.classList.remove('is-active'); }"
        " if (home) { home.classList.add('is-active'); }"
        "})()"
    )

    await page.send("Emulation.setTouchEmulationEnabled", enabled=False)
    try:
        await page.send("Emulation.setUserAgentOverride", userAgent="")
    except Exception:  # noqa: BLE001
        pass
    await page.send("Emulation.clearDeviceMetricsOverride")


async def check_guest(page, host_ip: str, host_port: int) -> None:
    """Гость во внешнем браузере: только вход, без данных хоста."""
    if not await page.wait_ready():
        check("гость: страница загрузилась", False)
        return
    await asyncio.sleep(0.8)
    data = await probe(page)
    check("гость: определён гостевой режим", data.get("guestView") is True, str(data.get("guestView")))
    check(
        "гость: карточка хоста скрыта",
        data.get("hostCardDisplay") == "none",
        str(data.get("hostCardDisplay")),
    )
    pending = data.get("pendingJoin") or {}
    check(
        "гость: адрес известен из ссылки",
        pending.get("ip") == host_ip,
        str(pending.get("ip")),
    )
    check(
        "гость: порт известен из ссылки",
        str(pending.get("port")) == str(host_port),
        str(pending.get("port")),
    )
    check(
        "гость: поле кода комнаты пустое",
        not str(data.get("codeValue") or ""),
        str(data.get("codeValue")),
    )
    check("гость: ник пустой", not str(data.get("nameValue") or ""), str(data.get("nameValue")))
    check(
        "гость: пароль пустой",
        not str(data.get("passwordValue") or ""),
        str(data.get("passwordValue")),
    )
    check("гость: адресная строка очищена", not str(data.get("search") or ""), str(data.get("search")))
    note = data.get("guestNote") or {}
    check(
        "гость: подсказка без адреса",
        not note.get("hidden") and host_ip not in str(note.get("text")),
        str(note.get("text"))[:60],
    )
    check(
        "гость: конфиг хоста не запрашивался",
        int(data.get("configCalls") or 0) == 0,
        f"configCalls={data.get('configCalls')}",
    )
    link = str(data.get("inviteLink") or "")
    check("гость: ссылка без параметров", bool(link) and "?" not in link, link)
    source = data.get("cinemaSource") or {}
    check(
        "гость: строка источника кинозала скрыта",
        source.get("hidden") is True and source.get("display") == "none",
        str(source),
    )
    buttons = data.get("cinemaButtonsHidden") or []
    check(
        "гость: кнопки управления фильмом скрыты",
        bool(buttons) and all(item is True for item in buttons),
        str(buttons),
    )
    check(
        "гость: видео кинозала без своих контролов",
        await page.eval("!!document.querySelector('#cinema-video').controls") is False,
        "controls",
    )
    check(
        "гость: кнопка гайда скрыта (гость сразу в комнате)",
        await page.eval(
            "(() => {"
            " const btn = document.getElementById('guide-btn');"
            " if (!btn) return true;"
            " return btn.hidden || getComputedStyle(btn).display === 'none';"
            "})()"
        )
        is True,
        "hidden",
    )

    await page.eval(
        "(() => {"
        " const node = document.querySelector('#name-input');"
        " node.value = 'Гость';"
        " node.dispatchEvent(new Event('input', { bubbles: true }));"
        "})()"
    )
    await asyncio.sleep(0.9)
    after = await probe(page)
    check(
        "гость: ник сохранён локально",
        "Гость" in str(after.get("stored") or ""),
        str(after.get("stored")),
    )
    check(
        "гость: на сервер хоста ничего не ушло",
        int(after.get("configCalls") or 0) == 0,
        f"configCalls={after.get('configCalls')}",
    )

    await resize(page, 1280, 800)




async def drive(ws_url: str, debug_port: int, guest_base: str) -> None:
    page = await open_page_url(ws_url)
    try:
        if not await page.wait_ready():
            check("страница загрузилась", False)
            return
        check("приложение инициализировано", bool(await page.eval("!!window.GarnyDS.state")))
        first = await probe(page)
        check("окно приложения: режим хоста", first.get("guestView") is False, str(first.get("guestView")))
        check(
            "окно приложения: карточка хоста видна",
            first.get("hostCardDisplay") not in (None, "none"),
            str(first.get("hostCardDisplay")),
        )
        check(
            "окно приложения: поле кода комнаты на месте",
            first.get("hasCodeInput") is True,
            str(first.get("hasCodeInput")),
        )
        check(
            "окно приложения: спойлер сети без адреса",
            bool(first.get("addrSummary")) and not re.search(r"\d+\.\d+\.\d+\.\d+", str(first.get("addrSummary"))),
            str(first.get("addrSummary")),
        )

        for width, height in WINDOWS:
            await check_window(page, width, height)

        link = str(await page.eval("window.GarnyDS.inviteLink()") or "")
        check("ссылка приглашения чистая", bool(link) and "?" not in link, link)
        check("ссылка приглашения с адресом и портом", link.startswith("https://") and ":" in link, link)

        extra = await probe(page)
        copy_text = str(extra.get("copyLinkText") or "")
        check(
            "кнопка ссылки подписана назначением (вход через браузер)",
            "браузер" in copy_text.lower(),
            copy_text,
        )
        ipv6 = bool(extra.get("ipv6Available"))
        check(
            "вторая кнопка ссылки только при IPv6",
            bool(extra.get("copyLinkV6Hidden")) == (not ipv6),
            f"IPv6={ipv6}, hidden={extra.get('copyLinkV6Hidden')}",
        )
        check(
            "блок ссылок приглашения только при IPv6",
            bool(extra.get("inviteLinksHidden")) == (not ipv6),
            f"IPv6={ipv6}, hidden={extra.get('inviteLinksHidden')}",
        )
        check(
            "поле кода принимает 31 символ",
            int(extra.get("codeMaxLength") or 0) == 31,
            str(extra.get("codeMaxLength")),
        )
        if ipv6:
            v6_link = str(extra.get("ipv6Link") or "")
            check("ссылка IPv6 с квадратными скобками", v6_link.startswith("https://["), v6_link)

        await check_mobile(page)

        if guest_base:
            parsed = urllib.parse.urlsplit(guest_base)
            guest_ws = new_tab(debug_port, guest_base)
            guest = await open_page_url(guest_ws)
            try:
                await check_guest(guest, parsed.hostname or "", parsed.port or 0)
            finally:
                await guest.close()
        else:
            report("пропуск: гостевой вход недоступен без внешнего IP интерфейса")
    finally:
        await page.close()



def main() -> int:
    edge = find_edge()
    if edge is None:
        report("Microsoft Edge не найден — проверка адаптива пропущена")
        save_report()
        return 1

    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("локальный сервер не поднялся")
        save_report()
        return 1
    report(f"сервер приложения: https://127.0.0.1:{port}")

    guest_server = None
    guest_base = ""
    address = lan_ip()
    if address and address != "127.0.0.1":
        guest_port = free_port()
        guest_server = start_server_on(guest_port, "0.0.0.0")
        if wait_port(guest_port):
            guest_base = f"https://{address}:{guest_port}/"
            report(f"гостевой адрес: {guest_base}")
        else:
            guest_server.should_exit = True
            guest_server = None
    if not guest_base:
        report("гостевой вход пропущен: внешний IP интерфейса не найден")

    profile_root = Path(tempfile.mkdtemp(prefix="garnyds_responsive_"))
    debug_port = free_port()
    processes: list[subprocess.Popen] = []
    try:
        base = f"https://127.0.0.1:{port}/"
        processes.append(launch_edge(edge, profile_root / "browser", debug_port, base))
        ws_url = debugger_url(debug_port)
        asyncio.run(asyncio.wait_for(drive(ws_url, debug_port, guest_base), timeout=300))
    except Exception as exc:  # noqa: BLE001
        report(f"сбой: {type(exc).__name__}: {exc}")
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        for process in processes:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=app_main.CREATE_NO_WINDOW,
            )
        if guest_server is not None:
            guest_server.should_exit = True
        server.should_exit = True
        time.sleep(0.5)
        save_report()

    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
