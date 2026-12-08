"""Проверка приглашения по чистой ссылке (гость во внешнем браузере) через CDP.

Хост открывается на 127.0.0.1: проверяется ссылка `https://<адрес>:<порт>/`
без параметров, модалка приглашения и копирование. Гость открывается по тому
же адресу с сетевого интерфейса (не loopback) и получает автозаполнение
адреса, скрытую карточку хоста и рабочее подключение к комнате.

Запуск: python tools/invite_check.py
Отчёт:  tools/invite_report.txt
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    new_tab,
    open_page_url,
    wait_port,
)

OUT = ROOT / "tools" / "invite_report.txt"
SHOT = ROOT / "tools" / "invite_ui.png"
WARN_SHOT = ROOT / "tools" / "browser_warn_ui.png"
GUEST_STORE = "garnyds.guest.v1"
# Код комнаты: 15 символов Base62 для IPv4 и 31 для IPv6, без префикса и
# без открытого адреса.
ROOM_CODE_RE = re.compile(r"[0-9A-Za-z]{15}")
ROOM_CODE_RE_V6 = re.compile(r"[0-9A-Za-z]{31}")
# На экране не должно быть ни одного IPv4-адреса: только код комнаты.
IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def is_room_code(text: str) -> bool:
    """Код комнаты любого формата: 15 символов (IPv4) или 31 (IPv6)."""
    value = str(text or "").strip()
    return bool(ROOM_CODE_RE.fullmatch(value) or ROOM_CODE_RE_V6.fullmatch(value))


def lan_ip() -> str:
    """Возвращает адрес интерфейса, по которому гость откроет страницу хоста."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return str(probe.getsockname()[0])
    except OSError:
        return ""
    finally:
        probe.close()


def start_server_on(port: int, host: str) -> uvicorn.Server:
    """Поднимает сервер на всех интерфейсах: гостю нужен адрес не из 127.0.0.1."""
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


STATE_JS = """(() => {
  const g = window.GarnyDS;
  const text = (id) => {
    const node = document.getElementById(id);
    return node && node.textContent ? node.textContent.trim() : '';
  };
  const value = (id) => {
    const node = document.getElementById(id);
    return node ? node.value : '';
  };
  const modal = document.getElementById('invite-modal');
  const warn = document.getElementById('browser-warn-modal');
  const hostCard = document.getElementById('card-host');
  const note = document.getElementById('guest-mode-note');
  const linkBtn = document.getElementById('browser-link-btn');
  const home = document.getElementById('home-screen');
  const inviteCard = document.querySelector('#invite-modal .invite-card');
  return {
    ready: !!g,
    guestView: g ? !!g.state.guestView : null,
    inviteHandled: g ? !!g.state.inviteHandled : null,
    link: g ? g.inviteLink() : '',
    hostCardDisplay: hostCard ? getComputedStyle(hostCard).display : null,
    hasInviteBtn: !!document.getElementById('invite-btn'),
    hasCopyLinkBtn: !!document.getElementById('copy-link-btn'),
    copyLinkText: text('copy-link-label'),
    copyLinkHidden: (() => {
      const node = document.getElementById('copy-link-btn');
      return node ? node.hidden : true;
    })(),
    copyLinkV6Hidden: (() => {
      const node = document.getElementById('copy-link-v6-btn');
      return node ? node.hidden : true;
    })(),
    copyLinkV6Text: text('copy-link-v6-label'),
    ipv6HintText: text('ipv6-hint'),
    ipv6HintHidden: (() => {
      const node = document.getElementById('ipv6-hint');
      return node ? node.hidden : true;
    })(),
    ipv6Available: g ? !!(g.state.network && g.state.network.ipv6) : false,
    ipv6Link: g ? g.ipv6Link() : '',
    inviteLinksHidden: (() => {
      const node = document.getElementById('invite-links');
      return node ? node.hidden : true;
    })(),
    hasCopyCodeBtn: !!document.getElementById('copy-code-btn'),
    hasBrowserLinkBtn: !!linkBtn,
    browserLinkHidden: linkBtn ? linkBtn.hidden : null,
    browserLinkDisplay: linkBtn ? getComputedStyle(linkBtn).display : null,
    browserLinkText: linkBtn ? linkBtn.textContent.trim() : '',
    browserLinkFontSize: linkBtn
      ? parseFloat(getComputedStyle(linkBtn).fontSize || '0')
      : null,
    homeText: home ? home.innerText : '',
    inviteCardText: inviteCard ? inviteCard.innerText : '',
    codeValue: value('invite-code'),
    copyCodeLabel: text('copy-code-label'),
    toast: text('toast'),
    modalHidden: modal ? modal.hidden : true,
    modalDisplay: modal ? getComputedStyle(modal).display : 'none',
    warnHidden: warn ? warn.hidden : true,
    warnDisplay: warn ? getComputedStyle(warn).display : 'none',
    warnTitle: text('browser-warn-title'),
    warnText: text('browser-warn-text'),
    warnUrl: value('browser-warn-url'),
    warnFormHidden: (() => {
      const node = document.getElementById('browser-warn-form');
      return node ? node.hidden : true;
    })(),
    joinHint: text('join-hint'),
    codeInputValue: value('room-code-input'),
    pendingJoin:
      g && g.state.pendingJoin
        ? { ip: g.state.pendingJoin.ip, port: g.state.pendingJoin.port }
        : null,
    nameValue: value('name-input'),
    passwordValue: value('join-password-input'),
    search: window.location.search,
    guestNote: note ? { hidden: note.hidden, text: note.textContent.trim() } : null,
    inCall: g ? !!g.state.inCall : null,
    status: g && g.ui.statusText ? g.ui.statusText.textContent.trim() : '',
    stored: (() => {
      try {
        return window.localStorage.getItem('%s');
      } catch (error) {
        return null;
      }
    })(),
    configCalls: performance
      .getEntriesByType('resource')
      .filter((entry) => entry.name.indexOf('/api/config') >= 0).length,
  };
})()""" % GUEST_STORE


async def state_of(page: Page) -> dict:
    return await page.eval(STATE_JS) or {}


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


async def check_host(page: Page, port: int) -> bool:
    """Хост: только код комнаты на экране, ссылка — за предупреждением."""
    ok = True
    await page.prepare_clipboard("https://127.0.0.1:%s" % port)
    ready = await wait_for(page, "!!window.GarnyDS && !!window.GarnyDS.state.network", 30)
    ok = check(ready, "хост: страница и сеть готовы") and ok
    if not ready:
        return False

    state = await state_of(page)
    ok = check(state.get("guestView") is False, "хост: обычный режим", str(state.get("guestView"))) and ok
    ok = check(
        state.get("hostCardDisplay") not in (None, "none"),
        "хост: карточка хоста видна",
        str(state.get("hostCardDisplay")),
    ) and ok
    ok = check(
        bool(state.get("hasInviteBtn")) and bool(state.get("hasCopyCodeBtn")),
        "хост: кнопки приглашения и кода на месте",
        "пригласить=%s, код=%s"
        % (state.get("hasInviteBtn"), state.get("hasCopyCodeBtn")),
    ) and ok

    home_text = str(state.get("homeText") or "")
    home_ip = IPV4_RE.search(home_text)
    ok = check(
        home_ip is None,
        "хост: на главном экране нет IP-адреса",
        home_ip.group(0) if home_ip else "чисто",
    ) and ok
    ok = check(
        bool(state.get("hasCopyLinkBtn")) and not state.get("copyLinkHidden"),
        "хост: кнопка копирования ссылки на главной есть",
        str(state.get("copyLinkText")),
    ) and ok
    copy_link_text = str(state.get("copyLinkText") or "")
    ok = check(
        "браузер" in copy_link_text.lower(),
        "хост: кнопка ссылки подписана назначением (вход через браузер)",
        copy_link_text or "пусто",
    ) and ok
    ipv6 = bool(state.get("ipv6Available"))
    ok = check(
        bool(state.get("copyLinkV6Hidden")) == (not ipv6),
        "хост: вторая кнопка ссылки только при IPv6",
        "IPv6=%s, hidden=%s" % (ipv6, state.get("copyLinkV6Hidden")),
    ) and ok
    ok = check(
        bool(state.get("inviteLinksHidden")) == (not ipv6),
        "хост: блок ссылок приглашения только при IPv6",
        "IPv6=%s, hidden=%s" % (ipv6, state.get("inviteLinksHidden")),
    ) and ok

    ok = check(
        bool(state.get("hasBrowserLinkBtn"))
        and "браузер" in str(state.get("browserLinkText") or "").lower(),
        "хост: кнопка «Вход через браузер» осталась в разметке",
        str(state.get("browserLinkText")),
    ) and ok
    ok = check(
        str(state.get("browserLinkDisplay") or "") == "none",
        "хост: кнопка «Вход через браузер» скрыта на главной",
        "display=%s" % state.get("browserLinkDisplay"),
    ) and ok

    await click(page, "#copy-link-btn")
    await asyncio.sleep(0.8)
    warn = await state_of(page)
    ok = check(
        not warn.get("warnHidden") and warn.get("warnDisplay") == "flex",
        "хост: открылось предупреждение о раскрытии IP",
        "hidden=%s, display=%s" % (warn.get("warnHidden"), warn.get("warnDisplay")),
    ) and ok
    warn_text = "%s %s" % (warn.get("warnTitle") or "", warn.get("warnText") or "")
    ok = check(
        "IP" in warn_text.upper(),
        "хост: предупреждение говорит про IP-адрес",
        warn_text[:90] or "пусто",
    ) and ok
    ok = check(
        not str(warn.get("warnUrl") or "") and bool(warn.get("warnFormHidden")),
        "хост: до согласия ссылка скрыта",
        "url=%r, formHidden=%s" % (warn.get("warnUrl"), warn.get("warnFormHidden")),
    ) and ok

    warn_shot = await page.send("Page.captureScreenshot", format="png")
    warn_data = warn_shot.get("data") or ""
    if warn_data:
        WARN_SHOT.write_bytes(base64.b64decode(warn_data))
        report("скриншот предупреждения: %s" % WARN_SHOT)

    await click(page, "#browser-warn-continue")
    await asyncio.sleep(0.7)
    shown = await state_of(page)
    link = str(shown.get("warnUrl") or "")
    ok = check(
        link.startswith("https://") and link.endswith(":%s/" % port) and "?" not in link,
        "хост: после согласия ссылка с адресом и портом",
        link or "пусто",
    ) and ok
    ok = check(
        bool(IPV4_RE.search(link)),
        "хост: ссылка действительно содержит IP-адрес",
        link or "пусто",
    ) and ok
    ok = check(
        bool(shown.get("link")) and shown.get("link") == link,
        "хост: внутренняя ссылка совпадает с показанной",
        str(shown.get("link")),
    ) and ok

    await click(page, "#browser-warn-copy")
    await asyncio.sleep(0.9)
    copied = await state_of(page)
    ok = check(
        "скопирована" in str(copied.get("toast") or "").lower(),
        "хост: ссылка копируется по кнопке",
        str(copied.get("toast"))[:90] or "тоста нет",
    ) and ok

    await click(page, "#browser-warn-cancel")
    await asyncio.sleep(0.5)
    closed_warn = await state_of(page)
    ok = check(
        bool(closed_warn.get("warnHidden")),
        "хост: предупреждение закрывается",
        str(closed_warn.get("warnHidden")),
    ) and ok

    # В комнате «Пригласить» копирует код сразу, без лишнего окна.
    await click(page, "#invite-btn")
    await asyncio.sleep(1.2)
    invited = await state_of(page)
    ok = check(
        bool(invited.get("modalHidden")),
        "хост: «Пригласить» не открывает модалку",
        "hidden=%s" % invited.get("modalHidden"),
    ) and ok
    invite_toast = str(invited.get("toast") or "")
    ok = check(
        "код" in invite_toast.lower(),
        "хост: «Пригласить» сообщает о копировании кода",
        invite_toast[:90] or "тоста нет",
    ) and ok

    # Модалка осталась запасным вариантом для ручного копирования.
    await page.eval("window.GarnyDS.showInviteModal(); true")
    await asyncio.sleep(1.0)
    modal = await state_of(page)
    ok = check(
        not modal.get("modalHidden") and modal.get("modalDisplay") == "flex",
        "хост: модалка приглашения открылась",
        "hidden=%s, display=%s" % (modal.get("modalHidden"), modal.get("modalDisplay")),
    ) and ok
    code = str(modal.get("codeValue") or "")
    ok = check(
        is_room_code(code),
        "хост: в модалке код комнаты (15 или 31 символ)",
        code or "пусто",
    ) and ok
    ok = check(
        "GARNY" not in code.upper() and "." not in code and ":" not in code,
        "хост: в коде нет префикса и открытого адреса",
        code or "пусто",
    ) and ok
    invite_text = str(modal.get("inviteCardText") or "")
    invite_ip = IPV4_RE.search(invite_text)
    ok = check(
        invite_ip is None,
        "хост: в окне приглашения нет IP-адреса",
        invite_ip.group(0) if invite_ip else "чисто",
    ) and ok

    await click(page, "#invite-code-copy")
    await asyncio.sleep(0.9)
    code_copy = await state_of(page)
    ok = check(
        not code_copy.get("modalHidden")
        and is_room_code(str(code_copy.get("codeValue") or "")),
        "хост: модалка с кодом не сломалась после копирования",
        str(code_copy.get("codeValue")),
    ) and ok

    shot = await page.send("Page.captureScreenshot", format="png")
    data = shot.get("data") or ""
    if data:
        SHOT.write_bytes(base64.b64decode(data))
        report("скриншот модалки: %s" % SHOT)

    await click(page, "#invite-close-btn")
    await asyncio.sleep(0.4)
    closed = await state_of(page)
    ok = check(bool(closed.get("modalHidden")), "хост: модалка закрывается", str(closed.get("modalHidden"))) and ok

    await click(page, "#copy-code-btn")
    await asyncio.sleep(0.9)
    code_home = await state_of(page)
    ok = check(
        code_home.get("copyCodeLabel") == "Скопировано",
        "хост: копирование кода с главной",
        str(code_home.get("copyCodeLabel")),
    ) and ok
    return ok


async def check_guest(page: Page, host_ip: str, host_port: int) -> bool:
    """Гость по ссылке: адрес известен, но на экране только код комнаты."""
    if not await page.wait_ready():
        return check(False, "гость: страница загрузилась")

    ok = True
    handled = await wait_for(page, "window.GarnyDS.state.inviteHandled === true", 30)
    await asyncio.sleep(0.8)
    state = await state_of(page)
    ok = check(handled, "гость: приглашение применено") and ok
    ok = check(state.get("guestView") is True, "гость: гостевой режим", str(state.get("guestView"))) and ok
    ok = check(
        state.get("hostCardDisplay") == "none",
        "гость: карточка хоста скрыта",
        str(state.get("hostCardDisplay")),
    ) and ok
    ok = check(
        state.get("browserLinkHidden") is True
        and state.get("browserLinkDisplay") == "none",
        "гость: вход через браузер скрыт",
        "hidden=%s, display=%s"
        % (state.get("browserLinkHidden"), state.get("browserLinkDisplay")),
    ) and ok
    pending = state.get("pendingJoin") or {}
    ok = check(
        pending.get("ip") == host_ip and str(pending.get("port")) == str(host_port),
        "гость: адрес известен из ссылки",
        "%s:%s" % (pending.get("ip"), pending.get("port")),
    ) and ok
    ok = check(
        not str(state.get("codeInputValue") or ""),
        "гость: поле кода комнаты пустое",
        str(state.get("codeInputValue")),
    ) and ok
    home_text = str(state.get("homeText") or "")
    home_ip = IPV4_RE.search(home_text)
    ok = check(
        home_ip is None,
        "гость: на экране нет IP-адреса",
        home_ip.group(0) if home_ip else "чисто",
    ) and ok
    ok = check(
        not str(state.get("nameValue") or "") and not str(state.get("passwordValue") or ""),
        "гость: ник и пароль пустые",
        "ник=%r, пароль=%r" % (state.get("nameValue"), state.get("passwordValue")),
    ) and ok
    ok = check(
        not str(state.get("search") or ""),
        "гость: в адресной строке нет параметров",
        str(state.get("search")),
    ) and ok
    note = state.get("guestNote") or {}
    ok = check(
        not note.get("hidden") and host_ip not in str(note.get("text") or ""),
        "гость: подсказка без адреса",
        str(note.get("text"))[:80],
    ) and ok
    ok = check(
        int(state.get("configCalls") or 0) == 0,
        "гость: конфиг хоста не запрашивался",
        "configCalls=%s" % state.get("configCalls"),
    ) and ok

    await page.eval(
        "(() => {"
        " const node = document.querySelector('#name-input');"
        " node.value = 'Гость';"
        " node.dispatchEvent(new Event('input', { bubbles: true }));"
        "})()"
    )
    await asyncio.sleep(0.8)
    await page.eval("window.GarnyDS.startCall({ mode: 'guest' }); true")
    joined = await wait_for(page, "window.GarnyDS.state.inCall === true", 45)
    await asyncio.sleep(1.5)
    after = await state_of(page)
    ok = check(joined, "гость: подключился к комнате", str(after.get("status"))) and ok
    ok = check(
        "Гость" in str(after.get("stored") or ""),
        "гость: ник сохранён только локально",
        str(after.get("stored")),
    ) and ok
    ok = check(
        int(after.get("configCalls") or 0) == 0,
        "гость: настройки не ушли на сервер хоста",
        "configCalls=%s" % after.get("configCalls"),
    ) and ok
    await page.eval("window.GarnyDS.endCall(); true")
    await asyncio.sleep(0.5)
    return ok


async def drive(host_ws: str, debug_port: int, host_ip: str, host_port: int) -> bool:
    """Хост на 127.0.0.1 и гость по чистому адресу интерфейса."""
    host = await open_page_url(host_ws)
    try:
        host_ok = await check_host(host, host_port)
    finally:
        await host.close()

    guest_url = "https://%s:%s/" % (host_ip, host_port)
    guest = await open_page_url(new_tab(debug_port, guest_url))
    try:
        report("гость открыт по чистой ссылке: %s" % guest_url)
        guest_ok = await check_guest(guest, host_ip, host_port)
    finally:
        await guest.close()
    return host_ok and guest_ok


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

    host_ip = lan_ip()
    if not host_ip or host_ip == "127.0.0.1":
        report("пропуск: нет внешнего IP интерфейса для гостевой ссылки")
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1

    port = free_port()
    server = start_server_on(port, "0.0.0.0")
    if not wait_port(port):
        report("сервер не поднялся на порту %s" % port)
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    report("сервер поднят на порту %s, адрес гостя: https://%s:%s/" % (port, host_ip, port))

    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_invite_"))
    process = launch_edge(edge, profile / "browser", debug_port, "https://127.0.0.1:%s/" % port)
    ok = False
    try:
        ok = asyncio.run(
            asyncio.wait_for(drive(debugger_url(debug_port), debug_port, host_ip, port), timeout=300)
        )
    except Exception as exc:  # noqa: BLE001
        report("сбой: %s: %s" % (type(exc).__name__, exc))
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True  # type: ignore[attr-defined]
        time.sleep(0.4)

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
