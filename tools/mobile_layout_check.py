"""Проверка мобильной комнаты GarnyDS в headless-Edge через CDP.

Телефонный user-agent, три разрешения (360x740, 390x844, 412x915).
Проверяется: отсутствие техно-плашек «комната»/«файлы», скрытый выбор камеры,
UPnP только у ведущего, встроенный (не выдвижной) чат между сеткой участников и
панелью управления, компактная шапка кинозала с видео 16/9, адаптивные поля
всех девяти настольных игр, а также окно «Выбор фильма»: безопасный отступ
сверху, лента чипов источников в одну строку, «Назад к поиску» в одну
строку, необрезанное описание и всегда видимая кнопка «Включить для всех».
Скриншоты складываются в tools/mobile_shots.

Запуск: python tools/mobile_layout_check.py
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

REPORT = ROOT / "tools" / "mobile_layout_report.txt"
SHOTS = ROOT / "tools" / "mobile_shots"
SIZES = [(360, 740), (390, 844), (412, 915)]
GAMES = [
    "tictactoe",
    "chess",
    "checkers",
    "backgammon",
    "battleship",
    "durak",
    "cvetosbros",
    "kozel",
    "poker",
]
SHOT_GAMES = ["tictactoe", "chess", "battleship", "backgammon", "durak", "poker"]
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
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


async def probe(page: Page, script: str) -> dict:
    return await page.eval(script) or {}


async def wait_for(page: Page, expression: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.3)
    return False


async def click(page: Page, selector: str) -> bool:
    code = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) { return false; } el.click(); return true; })()"
        % json.dumps(selector)
    )
    return bool(await page.eval(code))


async def resize(page: Page, width: int, height: int) -> None:
    await page.send(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=True,
    )
    await asyncio.sleep(0.4)


async def shot(page: Page, name: str) -> bool:
    SHOTS.mkdir(parents=True, exist_ok=True)
    result = await page.send("Page.captureScreenshot", format="png")
    data = result.get("data") or ""
    if not data:
        return False
    (SHOTS / name).write_bytes(base64.b64decode(data))
    return True


BOX_JS = """
  const box = (node) => {
    if (!node) { return null; }
    const r = node.getBoundingClientRect();
    return {
      top: Math.round(r.top), bottom: Math.round(r.bottom),
      left: Math.round(r.left), right: Math.round(r.right),
      width: Math.round(r.width), height: Math.round(r.height),
    };
  };
  const css = (node, prop) => (node ? getComputedStyle(node)[prop] : null);
"""

ROOM_JS = """(() => {
%s
  const screen = document.getElementById('call-screen');
  const body = document.querySelector('.call-body');
  const main = document.querySelector('.call-main');
  const room = document.querySelector('.room-bar');
  const grid = document.querySelector('.peer-grid');
  const chat = document.getElementById('chat-panel');
  const bar = document.querySelector('.control-bar');
  const upnp = document.getElementById('upnp-pill');
  return {
    width: window.innerWidth,
    height: window.innerHeight,
    scrollWidth: document.documentElement.scrollWidth,
    bodyScrollWidth: body ? body.scrollWidth : null,
    chatClosed: screen ? screen.classList.contains('chat-closed') : null,
    bodyDirection: css(body, 'flexDirection'),
    mainDisplay: css(main, 'display'),
    roomOrder: css(room, 'order'),
    gridOrder: css(grid, 'order'),
    chatOrder: css(chat, 'order'),
    barOrder: css(bar, 'order'),
    chatDisplay: css(chat, 'display'),
    chatPosition: css(chat, 'position'),
    chatBox: box(chat),
    gridBox: box(grid),
    roomBox: box(room),
    barBox: box(bar),
    roomPill: !!document.getElementById('room-pill'),
    sharePill: !!document.getElementById('share-pill'),
    upnpPill: !!upnp,
    upnpHidden: upnp ? !!upnp.hidden : null,
    camGroupDisplay: css(document.getElementById('cam-group'), 'display'),
  };
})()""" % BOX_JS

CINEMA_JS = """(() => {
%s
  const main = document.querySelector('.call-main');
  const room = document.querySelector('.room-bar');
  const grid = document.querySelector('.peer-grid');
  const panel = document.getElementById('cinema-panel');
  const head = document.querySelector('.cinema-head');
  const stage = document.getElementById('cinema-stage');
  const source = document.querySelector('.cinema-source');
  const bar = document.querySelector('.control-bar');
  const chat = document.getElementById('chat-panel');
  const pill = document.querySelector('.room-bar .pill');
  const height = (node) => (node ? Math.round(node.getBoundingClientRect().height) : 0);
  return {
    width: window.innerWidth,
    height: window.innerHeight,
    scrollWidth: document.documentElement.scrollWidth,
    isCinema: main ? main.classList.contains('is-cinema') : false,
    panelOpen: panel ? panel.classList.contains('is-open') : false,
    roomPaddingTop: css(room, 'paddingTop'),
    roomHeight: height(room),
    bearDisplay: css(document.querySelector('.room-bear'), 'display'),
    pillFont: css(pill, 'fontSize'),
    gridBox: box(grid),
    gridOverflowX: css(grid, 'overflowX'),
    panelBox: box(panel),
    headBox: box(head),
    stageBox: box(stage),
    sourceBox: box(source),
    sourceWrap: css(source, 'flexWrap'),
    footDisplay: css(document.querySelector('.cinema-foot'), 'display'),
    nowDisplay: css(document.getElementById('cinema-now'), 'display'),
    barBox: box(bar),
    chatBox: box(chat),
    chatDisplay: css(chat, 'display'),
  };
})()""" % BOX_JS

GAMES_JS = """(() => {
%s
  const win = document.getElementById('games-window');
  const lobby = document.querySelector('.games-lobby');
  const area = document.querySelector('.games-board-area');
  const board = document.getElementById('games-board');
  const view = document.getElementById('games-table-view');
  const catalog = document.getElementById('games-catalog');
  const head = document.querySelector('.games-head');
  const headActions = document.querySelector('.games-head-actions');
  const picker = document.querySelector('.games-picker');
  const summary = document.querySelector('.games-picker-summary');
  const card = document.querySelector('.game-card');
  const tables = document.getElementById('games-tables');
  const placeholder = document.getElementById('games-placeholder');
  const escLabel = document.querySelector('#games-close-btn .games-esc');
  const buttons = headActions ? headActions.querySelectorAll('.btn') : [];
  return {
    width: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    hasTable: win ? win.classList.contains('has-table') : false,
    winBox: box(win),
    lobbyDisplay: css(lobby, 'display'),
    viewHidden: view ? !!view.hidden : null,
    areaClient: area ? area.clientWidth : 0,
    areaScroll: area ? area.scrollWidth : 0,
    boardClient: board ? board.clientWidth : 0,
    boardScroll: board ? board.scrollWidth : 0,
    boardBox: box(board),
    headBox: box(head),
    headButtons: Array.prototype.map.call(buttons, (el) => box(el)),
    catalogDisplay: css(catalog, 'display'),
    catalogColumns: css(catalog, 'gridTemplateColumns'),
    catalogClient: catalog ? catalog.clientWidth : 0,
    catalogScroll: catalog ? catalog.scrollWidth : 0,
    cardBox: box(card),
    cardCount: document.querySelectorAll('.game-card').length,
    pickerOpen: picker ? picker.hasAttribute('open') : null,
    summaryDisplay: css(summary, 'display'),
    escDisplay: css(escLabel, 'display'),
    tablesBox: box(tables),
    placeholderDisplay: css(placeholder, 'display'),
    tableError: (window.GarnyDS.state.gameTable || {}).error || '',
    tableStarted: !!(window.GarnyDS.state.gameTable || {}).started,
  };
})()""" % BOX_JS

CATALOG_JS = """(() => {
%s
  const modal = document.getElementById('cinema-catalog');
  const win = document.getElementById('cinema-catalog-window');
  const head = document.querySelector('.cinema-catalog-head');
  const chips = document.getElementById('cinema-catalog-chips');
  const grid = document.getElementById('cinema-catalog-grid');
  return {
    width: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    open: Boolean(window.GarnyDS.state.cinemaCatalogOpen),
    modalHidden: modal ? modal.hidden : null,
    modalPaddingTop: Math.round(parseFloat(css(modal, 'paddingTop')) || 0),
    modalBox: box(modal),
    winBox: box(win),
    winClient: win ? win.clientWidth : 0,
    winScroll: win ? win.scrollWidth : 0,
    headBox: box(head),
    chipsOverflowX: css(chips, 'overflowX'),
    chipsWrap: css(chips, 'flexWrap'),
    chipsClient: chips ? chips.clientWidth : 0,
    chipsScroll: chips ? chips.scrollWidth : 0,
    chipsBox: box(chips),
    gridBox: box(grid),
  };
})()""" % BOX_JS

CATALOG_DETAILS_JS = """(() => {
%s
  const win = document.getElementById('cinema-catalog-window');
  const details = document.getElementById('cinema-details');
  const head = document.querySelector('.cinema-details-head');
  const back = document.getElementById('cinema-details-back');
  const title = document.getElementById('cinema-details-title');
  const overview = document.getElementById('cinema-details-overview');
  const play = document.getElementById('cinema-details-play');
  const actions = document.querySelector('.cinema-details-actions');
  return {
    width: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    hidden: details ? details.hidden : null,
    winBox: box(win),
    headBox: box(head),
    detailsBox: box(details),
    backBox: box(back),
    backWhiteSpace: css(back, 'whiteSpace'),
    backFont: css(back, 'fontSize'),
    titleBox: box(title),
    titleNowrap: css(title, 'whiteSpace'),
    titleClipped: title ? title.scrollWidth > title.clientWidth + 1 : null,
    overviewMaxHeight: css(overview, 'maxHeight'),
    overviewBox: box(overview),
    overviewScroll: overview ? overview.scrollHeight : 0,
    overviewClient: overview ? overview.clientHeight : 0,
    detailsOverflowY: css(details, 'overflowY'),
    detailsClient: details ? details.clientHeight : 0,
    detailsScroll: details ? details.scrollHeight : 0,
    detailsScrollTop: details ? Math.round(details.scrollTop) : 0,
    actionsPosition: css(actions, 'position'),
    actionsBox: box(actions),
    playBox: box(play),
  };
})()""" % BOX_JS

# Заглушка каталога: длинное название (проверяем многоточие) и длинный
# синопсис (проверяем, что детали прокручиваются, а кнопка остаётся видна).
CATALOG_STUB_JS = """(() => {
  const real = window.fetch.bind(window);
  window.__mlRealFetch = window.__mlRealFetch || real;
  const reply = (body) => Promise.resolve(new Response(JSON.stringify(body), {
    status: 200, headers: { 'Content-Type': 'application/json' }
  }));
  const SYNOPSIS = 'Нео узнаёт, что мир вокруг — симуляция. Он выбирает красную'
    + ' таблетку и оказывается в реальности, где люди порабощены машинами.'
    + ' Морфеус верит, что Нео — Избранный, способный изменить правила системы.'
    + ' Агент Смит преследует героев, а Тринити помогает пройти через все'
    + ' ловушки Матрицы.';
  window.fetch = (input, init) => {
    const url = String(input && input.url ? input.url : input);
    if (url.indexOf('/api/cinema/catalog/featured') >= 0) {
      return reply({ ok: true, mode: 'popular', decade: '', genre: '',
        kind: '', errors: {}, items: [
        { source: 'kodik', id: 'k1', title: 'Матрица', year: '1999',
          note: 'Kodik', poster: 'https://st.kp.yandex.net/p.jpg',
          link: 'https://kodikplayer.com/k1', overview: 'Нео узнаёт правду.',
          genre: 'фантастика', rating: '8.5', kind: 'movie',
          duration: 0, published_ts: 0, views: 0 }
      ] });
    }
    if (url.indexOf('/api/cinema/catalog/search') >= 0) {
      return reply({ ok: true, errors: {}, items: [
        { source: 'rutube', id: 'abc123',
          title: '[18-2] / Кинотест: очень длинное название фильма',
          year: '2024', note: 'Rutube · фильм',
          poster: 'https://st.kp.yandex.net/p.jpg',
          link: 'https://rutube.ru/video/abc123/',
          overview: new Array(7).fill(SYNOPSIS).join(' '),
          genre: 'Фантастика', rating: '8.5', kind: 'movie',
          duration: 5520, published_ts: 1700000000, views: 1250000,
          voice: 'Дубляж' },
        { source: 'hdvb', id: 'e0809274b7f26da3f11813965d873a09',
          title: 'Второй сериал', year: '2021', note: 'HDVB · Дубляж',
          poster: '', link: '', kind: 'serial', duration: 0,
          published_ts: 0, views: 0, voice: 'Дубляж' }
      ] });
    }
    if (url.indexOf('/api/cinema/catalog/variants') >= 0) {
      return reply({ ok: true, source: 'rutube', notice: '', variants: [
        { pick: 'v1|0|0|1080p', voice: 'Дубляж', season: 0, episode: 0,
          quality: '1080p', kind: 'movie' },
        { pick: 'v2|0|0|720p', voice: 'Оригинал', season: 0, episode: 0,
          quality: '720p', kind: 'movie' }
      ] });
    }
    return real(input, init);
  };
  return true;
})()"""


async def open_room(page: Page, width: int, height: int) -> bool:
    """Телефонный режим и вход в комнату ведущим."""
    await page.send("Emulation.setUserAgentOverride", userAgent=MOBILE_UA)
    await page.send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
    await resize(page, width, height)
    await page.send("Page.reload", ignoreCache=True)
    await asyncio.sleep(1.2)
    if not await page.wait_ready():
        return False
    await asyncio.sleep(0.6)
    joined = await page.eval(
        "(() => { const el = document.getElementById('name-input');"
        " if (el) { el.value = 'Хост'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
        " return window.GarnyDS.startCall({ mode: 'host' })"
        "  .then(() => 'ok').catch((e) => 'err: ' + (e && e.message)); })()"
    )
    report("вход в комнату: %s" % joined)
    if not str(joined).startswith("ok"):
        return False
    for _ in range(40):
        if await page.eval(
            "!!(window.GarnyDS.state.ws && window.GarnyDS.state.ws.readyState === 1)"
        ):
            return True
        await asyncio.sleep(0.4)
    report("WebSocket комнаты не открылся")
    return False


async def check_room(page: Page, width: int, height: int) -> None:
    """Плашки, выбор камеры и встроенный чат на телефоне."""
    tag = "%sx%s" % (width, height)
    await resize(page, width, height)
    data = await probe(page, ROOM_JS)
    check(
        "%s: нет техно-плашки «комната»" % tag,
        data.get("roomPill") is False,
        "room-pill=%s" % data.get("roomPill"),
    )
    check(
        "%s: нет техно-плашки «файлы: порт»" % tag,
        data.get("sharePill") is False,
        "share-pill=%s" % data.get("sharePill"),
    )
    check(
        "%s: выбор камеры скрыт" % tag,
        data.get("camGroupDisplay") == "none",
        str(data.get("camGroupDisplay")),
    )
    check(
        "%s: нет горизонтального скролла" % tag,
        int(data.get("scrollWidth") or 0) <= width + 1,
        "scrollWidth=%s" % data.get("scrollWidth"),
    )
    room = data.get("roomBox") or {}
    check(
        "%s: шапка комнаты в одну строку" % tag,
        int(room.get("height") or 0) <= 44,
        "height=%s" % room.get("height"),
    )

    if data.get("chatDisplay") == "none":
        await page.eval("window.GarnyDS.toggleChatPanel()")
        await asyncio.sleep(0.5)
        data = await probe(page, ROOM_JS)
    check(
        "%s: чат открыт" % tag,
        data.get("chatDisplay") not in (None, "none"),
        str(data.get("chatDisplay")),
    )
    check(
        "%s: чат встроен в комнату (static)" % tag,
        data.get("chatPosition") == "static",
        str(data.get("chatPosition")),
    )
    check(
        "%s: блоки комнаты в один столбец" % tag,
        data.get("bodyDirection") == "column" and data.get("mainDisplay") == "contents",
        "direction=%s, main=%s" % (data.get("bodyDirection"), data.get("mainDisplay")),
    )
    orders = [
        data.get("roomOrder"),
        data.get("gridOrder"),
        data.get("chatOrder"),
        data.get("barOrder"),
    ]
    check(
        "%s: порядок комната → участники → чат → пульт" % tag,
        orders == ["1", "2", "4", "5"],
        str(orders),
    )

    chat = data.get("chatBox") or {}
    grid = data.get("gridBox") or {}
    bar = data.get("barBox") or {}
    check(
        "%s: чат под сеткой участников" % tag,
        int(chat.get("top") or 0) >= int(grid.get("bottom") or 0) - 2,
        "chatTop=%s, gridBottom=%s" % (chat.get("top"), grid.get("bottom")),
    )
    check(
        "%s: чат не залезает на пульт" % tag,
        int(chat.get("bottom") or 0) <= int(bar.get("top") or 0) + 2,
        "chatBottom=%s, barTop=%s" % (chat.get("bottom"), bar.get("top")),
    )
    check(
        "%s: чат в пределах экрана" % tag,
        int(chat.get("bottom") or 0) <= height + 1
        and int(chat.get("right") or 0) <= width + 1,
        "bottom=%s, right=%s" % (chat.get("bottom"), chat.get("right")),
    )
    check(
        "%s: чат достаточно высокий" % tag,
        int(chat.get("height") or 0) >= 120,
        "height=%s" % chat.get("height"),
    )
    check(
        "%s: чат во всю ширину экрана" % tag,
        int(chat.get("width") or 0) >= width - 40,
        "width=%s" % chat.get("width"),
    )
    await shot(page, "room-chat-%s.png" % tag)




async def check_chat_toggle(page: Page, width: int, height: int) -> None:
    """Закрытие чата возвращает сетку на место."""
    await resize(page, width, height)
    await page.eval("document.getElementById('chat-close-btn').click()")
    await asyncio.sleep(0.4)
    data = await probe(page, ROOM_JS)
    check(
        "закрытый чат не занимает место",
        data.get("chatDisplay") == "none" and data.get("mainDisplay") == "flex",
        "chat=%s, main=%s" % (data.get("chatDisplay"), data.get("mainDisplay")),
    )
    check(
        "закрытый чат: нет горизонтального скролла",
        int(data.get("scrollWidth") or 0) <= width + 1,
        "scrollWidth=%s" % data.get("scrollWidth"),
    )
    await shot(page, "room-no-chat-%s.png" % width)
    await page.eval("window.GarnyDS.toggleChatPanel()")
    await asyncio.sleep(0.4)


async def check_upnp(page: Page) -> None:
    """Плашка UPnP остаётся только у ведущего в комнате."""
    data = await probe(page, ROOM_JS)
    check(
        "UPnP: плашка есть в разметке",
        data.get("upnpPill") is True,
        str(data.get("upnpPill")),
    )
    result = await page.eval(
        "(() => { const g = window.GarnyDS;"
        " g.state.ipStatus = { checked: Date.now(), kind: 'grey', message: 'вирт. сеть' };"
        " g.state.ipPending = false; g.state.inCall = true;"
        " g.state.isHost = true; g.updateUpnpUi();"
        " const hostHidden = document.getElementById('upnp-pill').hidden;"
        " g.state.isHost = false; g.updateUpnpUi();"
        " const guestHidden = document.getElementById('upnp-pill').hidden;"
        " g.state.isHost = true; g.updateUpnpUi();"
        " return { hostHidden: hostHidden, guestHidden: guestHidden };"
        "})()"
    ) or {}
    check(
        "UPnP: у ведущего плашка видна",
        result.get("hostHidden") is False,
        "hidden=%s" % result.get("hostHidden"),
    )
    check(
        "UPnP: у гостя в комнате плашка скрыта",
        result.get("guestHidden") is True,
        "hidden=%s" % result.get("guestHidden"),
    )


async def check_cinema(page: Page, width: int, height: int) -> None:
    """Компактный кинозал: тонкая шапка, полоса участников, видео 16/9."""
    tag = "%sx%s" % (width, height)
    await resize(page, width, height)
    await page.eval("window.GarnyDS.openCinema()")
    await asyncio.sleep(0.7)
    data = await probe(page, CINEMA_JS)
    check("%s: кинозал открыт" % tag, data.get("panelOpen") is True, str(data.get("panelOpen")))
    check("%s: режим кинозала" % tag, data.get("isCinema") is True, str(data.get("isCinema")))
    check(
        "%s: шапка комнаты тонкая" % tag,
        data.get("roomPaddingTop") == "4px" and int(data.get("roomHeight") or 0) <= 44,
        "padding=%s, height=%s" % (data.get("roomPaddingTop"), data.get("roomHeight")),
    )
    check(
        "%s: логотип в шапке скрыт" % tag,
        data.get("bearDisplay") == "none",
        str(data.get("bearDisplay")),
    )
    grid = data.get("gridBox") or {}
    check(
        "%s: участники — полоса до 50px" % tag,
        int(grid.get("height") or 0) <= 50 and data.get("gridOverflowX") == "auto",
        "height=%s, overflowX=%s" % (grid.get("height"), data.get("gridOverflowX")),
    )
    head = data.get("headBox") or {}
    check(
        "%s: заголовок кинозала в одну строку" % tag,
        int(head.get("height") or 0) <= 44,
        "height=%s" % head.get("height"),
    )
    check(
        "%s: подпись источника скрыта" % tag,
        data.get("nowDisplay") == "none",
        str(data.get("nowDisplay")),
    )
    check(
        "%s: нижняя строка кинозала скрыта" % tag,
        data.get("footDisplay") == "none",
        str(data.get("footDisplay")),
    )
    source = data.get("sourceBox") or {}
    check(
        "%s: строка ссылки в одну линию" % tag,
        data.get("sourceWrap") == "nowrap" and int(source.get("height") or 0) <= 46,
        "wrap=%s, height=%s" % (data.get("sourceWrap"), source.get("height")),
    )
    stage = data.get("stageBox") or {}
    stage_w = float(stage.get("width") or 0)
    stage_h = float(stage.get("height") or 1)
    ratio = stage_w / stage_h if stage_h else 0
    check(
        "%s: видео держит 16/9" % tag,
        abs(ratio - 16 / 9) <= 0.35,
        "ratio=%.2f (%sx%s)" % (ratio, stage.get("width"), stage.get("height")),
    )
    check(
        "%s: видео не выше трети экрана" % tag,
        int(stage.get("height") or 0) <= int(height * 0.34) + 2,
        "height=%s из %s" % (stage.get("height"), height),
    )
    bar = data.get("barBox") or {}
    check(
        "%s: видео не закрывает пульт" % tag,
        int(stage.get("bottom") or 0) <= int(bar.get("top") or 0) + 2,
        "stageBottom=%s, barTop=%s" % (stage.get("bottom"), bar.get("top")),
    )
    chat = data.get("chatBox") or {}
    check(
        "%s: чат под кинозалом" % tag,
        data.get("chatDisplay") == "none"
        or int(chat.get("top") or 0) >= int(stage.get("bottom") or 0) - 2,
        "chatTop=%s, stageBottom=%s" % (chat.get("top"), stage.get("bottom")),
    )
    check(
        "%s: кинозал без горизонтального скролла" % tag,
        int(data.get("scrollWidth") or 0) <= width + 1,
        "scrollWidth=%s" % data.get("scrollWidth"),
    )
    await shot(page, "cinema-%s.png" % tag)
    await page.eval("window.GarnyDS.closeCinema()")
    await asyncio.sleep(0.5)


async def check_catalog(page: Page, width: int, height: int) -> None:
    """Окно «Выбор фильма» на телефоне: безопасный отступ, чипы и детали."""
    tag = "%sx%s" % (width, height)
    await resize(page, width, height)
    # Заглушка сети — до открытия: окно каталога сразу грузит витрину Kodik.
    await page.eval(CATALOG_STUB_JS)
    opened = await page.eval("window.GarnyDS.cinemaCatalogOpen()")
    await wait_for(page, "document.querySelectorAll('.cinema-chip').length >= 4", 8.0)
    # Дальше проверяем обычную выдачу поиска: чипы источников, сетка, детали.
    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-input').value = 'Кино';"
        " return window.GarnyDS.cinemaCatalogSearch();"
        "})()"
    )
    await wait_for(
        page,
        "document.querySelectorAll('#cinema-catalog-grid .cinema-card').length >= 1",
        8.0,
    )
    await asyncio.sleep(0.3)
    data = await probe(page, CATALOG_JS)
    check(
        "%s: окно «Выбор фильма» открыто" % tag,
        bool(opened) and data.get("open") is True and data.get("modalHidden") is False,
        "open=%s, hidden=%s" % (data.get("open"), data.get("modalHidden")),
    )
    win = data.get("winBox") or {}
    report(
        "   %s: каталог padding-top=%s, окно top=%s, размер окна=%sx%s"
        % (tag, data.get("modalPaddingTop"), win.get("top"), win.get("width"), win.get("height"))
    )
    check(
        "%s: шапка каталога не под системной панелью" % tag,
        int(data.get("modalPaddingTop") or 0) >= 16
        and int(win.get("top") or 0) >= int(data.get("modalPaddingTop") or 0) - 1,
        "padding-top=%s, окно top=%s" % (data.get("modalPaddingTop"), win.get("top")),
    )
    check(
        "%s: каталог без горизонтального скролла" % tag,
        int(data.get("scrollWidth") or 0) <= width + 1
        and int(win.get("right") or 0) <= width + 1
        and int(data.get("winScroll") or 0) <= int(data.get("winClient") or 0) + 1,
        "scrollWidth=%s, окно right=%s, окно scroll=%s/%s"
        % (
            data.get("scrollWidth"),
            win.get("right"),
            data.get("winScroll"),
            data.get("winClient"),
        ),
    )
    chips_scrollable = int(data.get("chipsScroll") or 0) > int(data.get("chipsClient") or 0)
    chip_box = data.get("chipsBox") or {}
    check(
        "%s: чипы источников в одну строку и не вылезают за окно" % tag,
        data.get("chipsOverflowX") == "auto"
        and data.get("chipsWrap") == "nowrap"
        and int(chip_box.get("right") or 0) <= width + 1,
        "overflowX=%s, wrap=%s, scroll=%s/%s, right=%s"
        % (
            data.get("chipsOverflowX"),
            data.get("chipsWrap"),
            data.get("chipsScroll"),
            data.get("chipsClient"),
            chip_box.get("right"),
        ),
    )
    await page.eval(
        "(() => { const chips = document.getElementById('cinema-catalog-chips');"
        " if (chips) { chips.scrollLeft = 80; } return true; })()"
    )
    await asyncio.sleep(0.3)
    chip_scroll = await page.eval(
        "(document.getElementById('cinema-catalog-chips') || {}).scrollLeft || 0"
    )
    check(
        "%s: лента чипов листается, если все источники не влезли" % tag,
        (not chips_scrollable) or float(chip_scroll or 0) > 0,
        "влезли=%s, scrollLeft=%s" % (not chips_scrollable, chip_scroll),
    )
    await shot(page, "catalog-%s.png" % tag)
    clicked = await page.eval(
        "(() => {"
        " const first = document.querySelector('#cinema-catalog-grid .cinema-card');"
        " if (!first) { return false; } first.click(); return true;"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.4)
    details = await probe(page, CATALOG_DETAILS_JS)
    check(
        "%s: детали фильма открылись" % tag,
        bool(clicked) and details.get("hidden") is False,
        "hidden=%s" % details.get("hidden"),
    )
    back = details.get("backBox") or {}
    head = details.get("headBox") or {}
    check(
        "%s: «Назад к поиску» в одну строку" % tag,
        details.get("backWhiteSpace") == "nowrap"
        and int(back.get("height") or 0) <= 34
        and int(head.get("height") or 0) <= 40,
        "nowrap=%s, кнопка height=%s, шапка height=%s"
        % (details.get("backWhiteSpace"), back.get("height"), head.get("height")),
    )
    dwin = details.get("winBox") or {}
    title = details.get("titleBox") or {}
    check(
        "%s: длинное название обрезано, а не вылезает за окно" % tag,
        details.get("titleNowrap") == "nowrap"
        and int(title.get("right") or 0) <= int(dwin.get("right") or 0) - 4,
        "title right=%s, окно right=%s, обрезано=%s"
        % (title.get("right"), dwin.get("right"), details.get("titleClipped")),
    )
    check(
        "%s: описание не обрезано по высоте" % tag,
        details.get("overviewMaxHeight") == "none"
        and int(details.get("overviewScroll") or 0)
        <= int(details.get("overviewClient") or 0) + 2,
        "max-height=%s, описание scroll=%s/%s"
        % (
            details.get("overviewMaxHeight"),
            details.get("overviewScroll"),
            details.get("overviewClient"),
        ),
    )
    check(
        "%s: описание и поля прокручиваются в окне деталей" % tag,
        details.get("detailsOverflowY") == "auto"
        and int(details.get("detailsScroll") or 0) > int(details.get("detailsClient") or 0) + 4,
        "overflowY=%s, детали scroll=%s/%s"
        % (
            details.get("detailsOverflowY"),
            details.get("detailsScroll"),
            details.get("detailsClient"),
        ),
    )
    dbox = details.get("detailsBox") or {}
    play = details.get("playBox") or {}
    check(
        "%s: «Включить для всех» видна в окне деталей" % tag,
        details.get("actionsPosition") == "sticky"
        and int(play.get("bottom") or 0) <= int(dbox.get("bottom") or 0) + 1
        and int(play.get("top") or 0) >= int(dbox.get("top") or 0) - 1,
        "position=%s, кнопка=%s..%s, окно=%s..%s"
        % (
            details.get("actionsPosition"),
            play.get("top"),
            play.get("bottom"),
            dbox.get("top"),
            dbox.get("bottom"),
        ),
    )
    await page.eval(
        "(() => { const d = document.getElementById('cinema-details');"
        " if (d) { d.scrollTop = d.scrollHeight; } return true; })()"
    )
    await asyncio.sleep(0.4)
    scrolled = await probe(page, CATALOG_DETAILS_JS)
    sbox = scrolled.get("detailsBox") or {}
    splay = scrolled.get("playBox") or {}
    check(
        "%s: после прокрутки описания кнопка запуска на месте" % tag,
        int(scrolled.get("detailsScrollTop") or 0) > 0
        and int(splay.get("bottom") or 0) <= int(sbox.get("bottom") or 0) + 1
        and int(splay.get("top") or 0) >= int(sbox.get("top") or 0) - 1,
        "прокрутка=%s, кнопка=%s..%s, окно=%s..%s"
        % (
            scrolled.get("detailsScrollTop"),
            splay.get("top"),
            splay.get("bottom"),
            sbox.get("top"),
            sbox.get("bottom"),
        ),
    )
    check(
        "%s: детали без горизонтального скролла" % tag,
        int(details.get("scrollWidth") or 0) <= width + 1,
        "scrollWidth=%s" % details.get("scrollWidth"),
    )
    await shot(page, "catalog-details-%s.png" % tag)

    await page.eval("document.getElementById('cinema-details-back').click(); true")
    await asyncio.sleep(0.3)
    back_to = await page.eval(
        "(() => ({"
        " details: document.getElementById('cinema-details').hidden,"
        " grid: document.getElementById('cinema-catalog-grid').hidden"
        "}))()"
    ) or {}
    check(
        "%s: «Назад к поиску» возвращает к выдаче" % tag,
        back_to.get("details") is True and back_to.get("grid") is False,
        "details=%s, grid=%s" % (back_to.get("details"), back_to.get("grid")),
    )
    await page.eval(
        "(() => {"
        " if (window.__mlRealFetch) { window.fetch = window.__mlRealFetch; }"
        " window.GarnyDS.cinemaCatalogClose();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.4)


async def drop_table(page: Page) -> None:
    if await click(page, '[data-act="delete"]'):
        await wait_for(page, "!window.GarnyDS.state.gameTable", timeout=8)


async def check_games(page: Page, width: int, height: int) -> None:
    """Каждый стол умещается в ширину телефона, список игр уступает место."""
    tag = "%sx%s" % (width, height)
    await resize(page, width, height)
    if not await click(page, "#games-toggle-btn"):
        check("%s: игровой зал открывается" % tag, False, "нет кнопки")
        return
    await asyncio.sleep(0.8)
    opened = await probe(page, GAMES_JS)
    win = opened.get("winBox") or {}
    check(
        "%s: игровое окно на весь экран" % tag,
        int(win.get("right") or 0) <= width + 1
        and int(win.get("width") or 0) >= width - 16,
        "width=%s, right=%s" % (win.get("width"), win.get("right")),
    )
    head = opened.get("headBox") or {}
    check(
        "%s: компактная шапка зала" % tag,
        int(head.get("height") or 0) <= 40,
        "height=%s" % head.get("height"),
    )
    tops = [int((item or {}).get("top") or 0) for item in (opened.get("headButtons") or [])]
    check(
        "%s: кнопки шапки в одну строку" % tag,
        len(tops) >= 2 and max(tops) - min(tops) <= 2,
        "tops=%s" % tops,
    )
    check(
        "%s: подпись «(Esc)» на телефоне скрыта" % tag,
        opened.get("escDisplay") == "none",
        str(opened.get("escDisplay")),
    )
    check(
        "%s: заголовок «Выбор игры» скрыт, каталог раскрыт" % tag,
        opened.get("summaryDisplay") == "none" and opened.get("pickerOpen") is True,
        "summary=%s, open=%s" % (opened.get("summaryDisplay"), opened.get("pickerOpen")),
    )
    card_box = opened.get("cardBox") or {}
    columns = [part for part in str(opened.get("catalogColumns") or "").split() if part]
    check(
        "%s: каталог — сетка 3×3 без горизонтальной прокрутки" % tag,
        opened.get("catalogDisplay") == "grid"
        and len(columns) == 3
        and int(opened.get("catalogScroll") or 0)
        <= int(opened.get("catalogClient") or 0) + 1
        and 40 <= int(card_box.get("height") or 0) <= 84
        and int(opened.get("cardCount") or 0) == len(GAMES),
        "display=%s, columns=%s, scroll=%s/%s, card=%s, cards=%s"
        % (
            opened.get("catalogDisplay"),
            len(columns),
            opened.get("catalogScroll"),
            opened.get("catalogClient"),
            card_box.get("height"),
            opened.get("cardCount"),
        ),
    )
    check(
        "%s: дублирующий плейсхолдер доски скрыт" % tag,
        opened.get("placeholderDisplay") == "none",
        str(opened.get("placeholderDisplay")),
    )
    tables_box = opened.get("tablesBox") or {}
    check(
        "%s: блок «Столы» видим под карточкой создания" % tag,
        int(tables_box.get("height") or 0) > 0,
        "height=%s, top=%s" % (tables_box.get("height"), tables_box.get("top")),
    )
    check(
        "%s: лобби видно до создания стола" % tag,
        opened.get("lobbyDisplay") not in (None, "none"),
        str(opened.get("lobbyDisplay")),
    )
    await shot(page, "games-lobby-%s.png" % tag)

    for game_id in GAMES:
        if not await click(page, '[data-game="%s"]' % game_id):
            check("%s/%s: выбор игры" % (tag, game_id), False, "нет карточки")
            continue
        await asyncio.sleep(0.3)
        if not await click(page, '[data-act="quick-table"]'):
            check("%s/%s: создание стола" % (tag, game_id), False, "нет кнопки")
            continue
        started = await wait_for(
            page, "(window.GarnyDS.state.gameTable || {}).started === true", timeout=15
        )
        await asyncio.sleep(0.6)
        data = await probe(page, GAMES_JS)
        area_client = int(data.get("areaClient") or 0)
        area_scroll = int(data.get("areaScroll") or 0)
        board_client = int(data.get("boardClient") or 0)
        board_scroll = int(data.get("boardScroll") or 0)
        board_box = data.get("boardBox") or {}
        report(
            "   %s: старт=%s, стол=%s, поле %sx%s, область %s/%s, доска %s/%s"
            % (
                game_id,
                started,
                data.get("hasTable"),
                board_box.get("width"),
                board_box.get("height"),
                area_client,
                area_scroll,
                board_client,
                board_scroll,
            )
        )
        ok = (
            bool(started)
            and data.get("hasTable") is True
            and data.get("lobbyDisplay") == "none"
            and not data.get("tableError")
            and area_scroll <= area_client + 2
            and board_scroll <= board_client + 2
            and int(board_box.get("width") or 0) <= width
        )
        check(
            "%s/%s: стол умещается по ширине" % (tag, game_id),
            ok,
            str(data.get("tableError")),
        )
        if game_id in SHOT_GAMES:
            await shot(page, "game-%s-%s.png" % (game_id, tag))
        await drop_table(page)

    if not await click(page, "#games-close-btn"):
        await click(page, "#games-toggle-btn")
    await asyncio.sleep(0.5)


async def drive(page: Page) -> None:
    """Полный проход: комната с чатом, кинозал, все девять игр и каталог."""
    width, height = SIZES[0]
    entered = await open_room(page, width, height)
    check("вход в комнату", entered)
    if not entered:
        return
    await check_upnp(page)
    for size in SIZES:
        await check_room(page, size[0], size[1])
    await check_chat_toggle(page, SIZES[0][0], SIZES[0][1])
    for size in SIZES:
        await check_cinema(page, size[0], size[1])
    for size in SIZES:
        await check_games(page, size[0], size[1])
    for size in SIZES:
        await check_catalog(page, size[0], size[1])


def main() -> int:
    edge = find_edge()
    if edge is None:
        report("Microsoft Edge не найден — проверка мобильной вёрстки пропущена")
        save_report()
        return 1
    report("браузер: %s" % edge)
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("локальный сервер не поднялся")
        save_report()
        return 1
    report("сервер приложения: https://127.0.0.1:%s" % port)
    try:
        SHOTS.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_mobile_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    ws_url = ""
    deadline = time.time() + 25
    while time.time() < deadline and not ws_url:
        try:
            with urllib.request.urlopen(
                "http://127.0.0.1:%s/json/list" % debug_port, timeout=2
            ) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                ws_url = str(target["webSocketDebuggerUrl"])
                break
        if not ws_url:
            time.sleep(0.4)
    ok = False
    try:
        if not ws_url:
            raise RuntimeError("DevTools не отвечает")
        asyncio.run(asyncio.wait_for(run_page(ws_url), timeout=900))
        ok = not failures
    except Exception as exc:  # noqa: BLE001
        report("сбой: %s: %s" % (type(exc).__name__, exc))
        failures.append("%s: %s" % (type(exc).__name__, exc))
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.4)
        save_report()
    return 0 if ok else 1


async def run_page(ws_url: str) -> None:
    from websockets.asyncio.client import connect

    ws = await connect(ws_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        if not await page.wait_ready():
            check("страница загрузилась", False)
            return
        await drive(page)
    finally:
        await page.close()


if __name__ == "__main__":
    sys.exit(main())
