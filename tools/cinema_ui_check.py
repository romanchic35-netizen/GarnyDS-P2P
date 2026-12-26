"""Проверка интерфейса «Кинозала» в headless Edge через CDP.

Сценарий: заходим в комнату (inCall), открываем кинозал, проверяем компактную
ленту участников, панель источника, разбор ссылок VK/Rutube/YouTube/HLS,
загрузку прямого видео через прокси и горячую клавишу K.

Запуск: python tools/cinema_ui_check.py
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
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

OUT = ROOT / "tools" / "cinema_ui_report.txt"
SHOT = ROOT / "tools" / "cinema_ui.png"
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
        await asyncio.sleep(0.35)
    return False


CATALOG_STUB_JS = """(() => {
  const real = window.fetch.bind(window);
  window.__cgRealFetch = window.__cgRealFetch || real;
  const reply = (body) => Promise.resolve(new Response(JSON.stringify(body), {
    status: 200, headers: { 'Content-Type': 'application/json' }
  }));
  window.fetch = (input, init) => {
    const url = String(input && input.url ? input.url : input);
    if (url.indexOf('/api/cinema/catalog/featured') >= 0) {
      window.__cgLastFeatured = url;
      const asked = Number((url.match(/[?&]limit=(\\d+)/) || [])[1] || 0);
      const items = [
        { source: 'rutube', id: 'k1', title: 'Матрица (фильм, 1999)', year: '1999',
          note: 'Rutube · фильм', poster: 'https://rtbcdn.ru/p.jpg',
          link: 'https://rutube.ru/video/k1/',
          overview: 'Нео узнаёт правду о своём мире.',
          genre: 'Фантастика, Боевик', rating: '', kind: 'movie',
          duration: 8160, published_ts: 1700000000, views: 12500 },
        { source: 'rutube', id: 'k2', title: 'Наруто (аниме, 2002)', year: '2002',
          note: 'Rutube · аниме', poster: '', link: 'https://rutube.ru/video/k2/',
          overview: 'Аниме о ниндзя.', genre: 'Аниме', rating: '',
          kind: 'anime', duration: 1440, published_ts: 1700000000, views: 900 }
      ];
      // Всего сервер собрал три карточки: первые 100 показываются сразу,
      // «Показать ещё» просит следующую сотню и получает третью.
      if (asked > 100) {
        items.push({ source: 'rutube', id: 'k3', title: 'Третий (фильм, 2010)',
          year: '2010', note: 'Rutube · фильм', poster: '',
          link: 'https://rutube.ru/video/k3/', overview: 'Третий фильм витрины.',
          genre: 'Драма', rating: '', kind: 'movie', duration: 6000,
          published_ts: 1700000000, views: 800 });
      }
      return reply({ ok: true, mode: 'popular', decade: '', genre: '',
        kind: '', limit: asked || 100, total: 3, errors: {}, items: items });
    }
    if (url.indexOf('/api/cinema/catalog/search') >= 0) {
      window.__cgLastSearch = url;
      return reply({ ok: true, errors: {}, items: [
        { source: 'rutube', id: 'abc123', title: '[18-2] / Кинотест', year: '2024',
          note: 'Rutube · фильм', poster: 'https://st.kp.yandex.net/p.jpg',
          link: 'https://rutube.ru/video/abc123/',
          overview: 'Нео узнаёт, что мир вокруг — симуляция.',
          genre: 'Фантастика', rating: '8.5',
          kind: 'movie', duration: 5520, published_ts: 1700000000,
          views: 12500, voice: 'Дубляж' },
        { source: 'hdvb', id: 'e0809274b7f26da3f11813965d873a09',
          title: 'Второй сериал', year: '2021', note: 'Плейлист · 4 серии',
          poster: '', link: '', kind: 'serial', duration: 0,
          published_ts: 0, views: 0, voice: 'Дубляж',
          playlist: true, episodes: 4 }
      ] });
    }
    if (url.indexOf('/api/cinema/catalog/variants') >= 0) {
      window.__cgLastVariants = url;
      // Источник без вариантов (как Kodik в витрине): проверяем фолбэк на
      // поиск по названию.
      if (window.__cgVariantsEmpty) {
        return reply({ ok: true, source: 'rutube', notice: '', variants: [] });
      }
      if (url.indexOf('source=hdvb') >= 0) {
        return reply({ ok: true, source: 'hdvb', notice: '', variants: [
          { pick: 's1e1|1|1|720p', voice: 'Дубляж', season: 1, episode: 1,
            quality: '720p', kind: 'serial',
            title: 'Второй сериал — серия 1', duration: 614 },
          { pick: 's1e2|1|2|720p', voice: 'Дубляж', season: 1, episode: 2,
            quality: '720p', kind: 'serial',
            title: 'Второй сериал — серия 2', duration: 625 },
          { pick: 's2e1|2|1|720p', voice: 'Дубляж', season: 2, episode: 1,
            quality: '720p', kind: 'serial',
            title: 'Второй сериал — серия 1 (сезон 2)', duration: 630 },
          { pick: 's2e3|2|3|1080p', voice: 'Дубляж', season: 2, episode: 3,
            quality: '1080p', kind: 'serial',
            title: 'Второй сериал — серия 3', duration: 640 }
        ] });
      }
      return reply({ ok: true, source: 'rutube', notice: '', variants: [
        { pick: 'v1|0|0|1080p', voice: 'Дубляж', season: 0, episode: 0,
          quality: '1080p', kind: 'movie' },
        { pick: 'v1|0|0|720p', voice: 'Дубляж', season: 0, episode: 0,
          quality: '720p', kind: 'movie' },
        { pick: 'v2|0|0|720p', voice: 'Оригинал', season: 0, episode: 0,
          quality: '720p', kind: 'movie' }
      ] });
    }
    if (url.indexOf('/api/cinema/favorites') >= 0) {
      // Избранное: GET отдаёт сохранённый список, POST заменяет его целиком —
      // ровно как сервер приложения, но без записи в файл на диске.
      const body = String((init && init.body) || '');
      let items = window.__cgFavorites || [];
      if (body) {
        try { items = (JSON.parse(body).items || []); } catch (error) { items = []; }
      }
      window.__cgFavorites = items;
      window.__cgLastFavorites = body;
      return reply({ ok: true, items: items, total: items.length });
    }
    if (url.indexOf('/api/cinema/catalog/play') >= 0) {
      const body = String((init && init.body) || '');
      window.__cgLastPlay = body;
      if (body.indexOf('"source":"hdvb"') >= 0) {
        return reply({ ok: true, url: 'https://cdn.example.com/serial.mp4',
          kind: 'video', provider: 'internet', source: 'hdvb',
          title: 'Второй сериал' });
      }
      return reply({ ok: true, url: 'https://cdn.example.com/movie.mp4',
        kind: 'video', provider: 'internet', source: 'rutube',
        title: 'Кинотест' });
    }
    return real(input, init);
  };
  return true;
})()"""


async def check_catalog(page: Page) -> None:
    """Онлайн-каталог: окно, поиск, компактные карточки, детали и запуск."""
    # Подменяем сеть до открытия: окно каталога сразу грузит витрину Kodik.
    await page.eval(CATALOG_STUB_JS)
    opened = await page.eval("window.GarnyDS.cinemaCatalogOpen()")
    await wait_for(
        page,
        "document.querySelectorAll('#cinema-catalog-chips .cinema-chip').length >= 4",
        8.0,
    )
    await wait_for(
        page,
        "document.querySelectorAll('#cinema-catalog-grid .cinema-card').length >= 2",
        8.0,
    )
    await asyncio.sleep(0.3)
    showcase = await page.eval(
        "(() => {"
        " const win = document.getElementById('cinema-catalog-window');"
        " const nodes = (id) => Array.from("
        "   document.querySelectorAll('#' + id + ' .cinema-chip'));"
        " const grid = Array.from("
        "   document.querySelectorAll('#cinema-catalog-grid .cinema-card'));"
        " const shown = (id) => {"
        "   const el = document.getElementById(id);"
        "   return Boolean(el && !el.hidden"
        "     && getComputedStyle(el).display !== 'none');"
        " };"
        " const modes = nodes('cinema-catalog-modes');"
        " return {"
        "   featured: Boolean(window.GarnyDS.state.cinemaCatalogFeatured),"
        "   isFeatured: Boolean(win && win.classList.contains('is-featured')),"
        "   modes: modes.map((node) => node.textContent),"
        "   modeActive: (modes.find((node) =>"
        "     node.classList.contains('is-active')) || {}).textContent || '',"
        "   kinds: nodes('cinema-catalog-kinds')"
        "     .map((node) => node.textContent),"
        "   modesShown: shown('cinema-catalog-modes'),"
        "   kindsShown: shown('cinema-catalog-kinds'),"
        "   yearShown: shown('cinema-catalog-year-wrap'),"
        "   genreShown: shown('cinema-catalog-genre-wrap'),"
        "   sortShown: shown('cinema-catalog-sort-wrap'),"
        "   sourcesShown: shown('cinema-catalog-chips'),"
        "   titles: grid.map((node) =>"
        "     (node.querySelector('.cinema-card-title') || {}).textContent || ''),"
        "   badges: grid.map((node) =>"
        "     (node.querySelector('.cinema-card-kind') || {}).textContent || ''),"
        "   badgeClasses: grid.map((node) =>"
        "     (node.querySelector('.cinema-card-kind') || {}).className || ''),"
        "   url: String(window.__cgLastFeatured || ''),"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || '',"
        " };"
        "})()"
    ) or {}
    report(
        "витрина каталога: режимы=%s (%s), виды=%s, год=%s, жанр=%s, сортировка=%s, "
        "источники=%s, карточек=%s, бейджи=%s, статус=%s"
        % (
            ",".join(showcase.get("modes") or []),
            showcase.get("modeActive"),
            ",".join(showcase.get("kinds") or []),
            showcase.get("yearShown"),
            showcase.get("genreShown"),
            showcase.get("sortShown"),
            showcase.get("sourcesShown"),
            len(showcase.get("titles") or []),
            ",".join(showcase.get("badges") or []),
            str(showcase.get("status") or "")[:40],
        ),
        showcase.get("featured") is True
        and showcase.get("isFeatured") is True
        and showcase.get("modes") == ["Популярное", "Новинки"]
        and showcase.get("modeActive") == "Популярное"
        and showcase.get("kinds")
        == ["Все", "Фильмы", "Сериалы", "Мультфильмы", "Аниме"]
        and showcase.get("modesShown") is True
        and showcase.get("kindsShown") is True
        and showcase.get("yearShown") is True
        and showcase.get("genreShown") is True
        # В витрине порядок задаёт режим Rutube: сортировка и источники скрыты.
        and showcase.get("sortShown") is False
        and showcase.get("sourcesShown") is False
        and showcase.get("titles")
        == ["Матрица (фильм, 1999)", "Наруто (аниме, 2002)"]
        and showcase.get("badges") == ["Фильм", "Аниме"]
        and "is-movie" in str((showcase.get("badgeClasses") or [""])[0])
        and "is-anime" in str((showcase.get("badgeClasses") or ["", ""])[1])
        and "mode=popular" in str(showcase.get("url") or "")
        and "kind=" in str(showcase.get("url") or "")
        # Витрина просит 100 карточек и знает, сколько всего собрал сервер:
        # статус показывает «показано из всего», а не только число на экране.
        and "limit=100" in str(showcase.get("url") or "")
        and str(showcase.get("status") or "") == "Витрина Rutube: 2 из 3",
    )
    # Кнопка «Показать ещё»: показывается, когда сервер собрал больше карточек,
    # чем уже на экране; клик просит следующую сотню и добирает остаток.
    more = await page.eval(
        "(() => {"
        " const wrap = document.getElementById('cinema-catalog-more');"
        " const btn = document.getElementById('cinema-catalog-more-btn');"
        " const count = document.getElementById('cinema-catalog-more-count');"
        " return {"
        "   shown: Boolean(wrap && !wrap.hidden"
        "     && getComputedStyle(wrap).display !== 'none'),"
        "   label: btn ? btn.textContent : '',"
        "   count: count ? count.textContent : '',"
        "   disabled: btn ? Boolean(btn.disabled) : null"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: кнопка «Показать ещё» — видна=%s, подпись=%s, счётчик=%s"
        % (more.get("shown"), more.get("label"), more.get("count")),
        more.get("shown") is True
        and str(more.get("label") or "") == "Показать ещё"
        and str(more.get("count") or "") == "Показано 2 из 3"
        and more.get("disabled") is False,
    )
    if more.get("shown") is True:
        await page.eval(
            "(() => {"
            " const btn = document.getElementById('cinema-catalog-more-btn');"
            " if (btn) { btn.click(); }"
            " return true;"
            "})()"
        )
        await wait_for(
            page,
            "document.querySelectorAll('#cinema-catalog-grid .cinema-card').length >= 3",
            8.0,
        )
        await asyncio.sleep(0.3)
    more_after = await page.eval(
        "(() => {"
        " const wrap = document.getElementById('cinema-catalog-more');"
        " const nodes = document.querySelectorAll('#cinema-catalog-grid .cinema-card');"
        " return {"
        "   cards: nodes.length,"
        "   hidden: Boolean(wrap && wrap.hidden),"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || '',"
        "   url: String(window.__cgLastFeatured || '')"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: догрузка — карточек=%s, кнопка скрыта=%s, статус=%s, url=%s"
        % (
            more_after.get("cards"),
            more_after.get("hidden"),
            str(more_after.get("status") or "")[:40],
            str(more_after.get("url") or "")[-24:],
        ),
        more_after.get("cards") == 3
        and more_after.get("hidden") is True
        and "limit=200" in str(more_after.get("url") or "")
        and str(more_after.get("status") or "") == "Витрина Rutube: 3",
    )
    # Карточка витрины: клик открывает сам фильм по источнику и id (детали с
    # вариантами), а лупа в уголке отправляет название в поиск.
    lupa = await page.eval(
        "(() => {"
        " const nodes = Array.from("
        "   document.querySelectorAll('#cinema-catalog-grid .cinema-card'));"
        " const card = nodes.find((node) => node.dataset.id === 'k1');"
        " const lupas = Array.from("
        "   document.querySelectorAll('#cinema-catalog-grid .cinema-card-search'));"
        " const fav = card ? card.querySelector('.cinema-card-fav') : null;"
        " const button = card ? card.querySelector('.cinema-card-search') : null;"
        " const use = button ? button.querySelector('use') : null;"
        " const box = card ? card.getBoundingClientRect() : null;"
        " const lbox = button ? button.getBoundingClientRect() : null;"
        " const fbox = fav ? fav.getBoundingClientRect() : null;"
        " return {"
        "   cards: nodes.length,"
        "   lupas: lupas.length,"
        "   title: button ? String(button.getAttribute('title') || '') : '',"
        "   label: button ? String(button.getAttribute('aria-label') || '') : '',"
        "   href: use ? String(use.getAttribute('href') || '') : '',"
        "   icon: button ? button.querySelectorAll('svg.icon').length : 0,"
        "   size: lbox ? Math.round(lbox.width) + 'x' + Math.round(lbox.height) : '',"
        "   inside: Boolean(box && lbox && lbox.left >= box.left"
        "     && lbox.right <= box.right && lbox.top >= box.top"
        "     && lbox.bottom <= box.bottom),"
        "   gapLeft: box && fbox ? Math.round(fbox.left - box.left) : -1,"
        "   gapRight: box && lbox ? Math.round(box.right - lbox.right) : -1,"
        "   gapTop: box && lbox ? Math.round(lbox.top - box.top) : -1,"
        "   favGapTop: box && fbox ? Math.round(fbox.top - box.top) : -1"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: лупа на карточке — кнопок=%s из %s, подсказка=«%s», иконка=%s, "
        "размер=%s, внутри=%s, отступы слева/справа=%s/%s, сверху=%s/%s"
        % (
            lupa.get("lupas"),
            lupa.get("cards"),
            lupa.get("title"),
            lupa.get("href"),
            lupa.get("size"),
            lupa.get("inside"),
            lupa.get("gapLeft"),
            lupa.get("gapRight"),
            lupa.get("gapTop"),
            lupa.get("favGapTop"),
        ),
        lupa.get("cards") == 3
        and lupa.get("lupas") == 3
        and str(lupa.get("title") or "") == "Искать по названию"
        and str(lupa.get("label") or "") == "Искать по названию"
        and str(lupa.get("href") or "") == "#i-search"
        and lupa.get("icon") == 1
        and str(lupa.get("size") or "") == "22x22"
        and lupa.get("inside") is True
        # Лупа стоит в правом верхнем углу — зеркально закладке слева.
        and abs(int(lupa.get("gapLeft") or 0) - int(lupa.get("gapRight") or 0)) <= 2
        and int(lupa.get("gapTop") or 0) == int(lupa.get("favGapTop") or 0),
    )
    # Клик по карточке витрины открывает детали фильма по источнику и id:
    # сервер отдаёт варианты, поток включается кнопкой «Включить для всех».
    await page.eval(
        "(() => {"
        " const card = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'k1');"
        " if (card) { card.click(); }"
        " return Boolean(card);"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    showcase_details = await page.eval(
        "(() => {"
        " const pick = window.GarnyDS.state.cinemaCatalogPick || {};"
        " const details = document.getElementById('cinema-details');"
        " const play = document.getElementById('cinema-details-play');"
        " const url = String(window.__cgLastVariants || '');"
        " return {"
        "   hidden: details ? details.hidden : null,"
        "   gridHidden: document.getElementById('cinema-catalog-grid').hidden,"
        "   id: String((pick.item || {}).id || ''),"
        "   source: String((pick.item || {}).source || ''),"
        "   variants: (pick.variants || []).length,"
        "   showcase: Boolean(pick.showcase),"
        "   url: url.split('?').slice(-1)[0],"
        "   play: play ? play.textContent.replace(/\\s+/g, ' ').trim() : '',"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || ''"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: клик по карточке — детали=%s, сетка скрыта=%s, фильм=%s/%s, "
        "вариантов=%s, флаг витрины=%s, запрос=%s, кнопка=«%s»"
        % (
            showcase_details.get("hidden"),
            showcase_details.get("gridHidden"),
            showcase_details.get("source"),
            showcase_details.get("id"),
            showcase_details.get("variants"),
            showcase_details.get("showcase"),
            str(showcase_details.get("url") or "")[:60],
            str(showcase_details.get("play") or "")[:40],
        ),
        showcase_details.get("hidden") is False
        and showcase_details.get("gridHidden") is True
        and str(showcase_details.get("source") or "") == "rutube"
        and str(showcase_details.get("id") or "") == "k1"
        and showcase_details.get("variants") == 3
        and showcase_details.get("showcase") is True
        and str(showcase_details.get("url") or "") == "source=rutube&id=k1"
        and "Включить для всех" in str(showcase_details.get("play") or ""),
    )
    # «Назад к поиску» возвращает сетку витрины с теми же карточками.
    await page.eval(
        "(() => {"
        " const back = document.getElementById('cinema-details-back');"
        " if (back) { back.click(); }"
        " return Boolean(back);"
        "})()"
    )
    await asyncio.sleep(0.4)
    back_state = await page.eval(
        "(() => {"
        " const details = document.getElementById('cinema-details');"
        " return {"
        "   hidden: details ? details.hidden : null,"
        "   gridHidden: document.getElementById('cinema-catalog-grid').hidden,"
        "   pick: window.GarnyDS.state.cinemaCatalogPick === null,"
        "   featured: Boolean(window.GarnyDS.state.cinemaCatalogFeatured),"
        "   cards: document.querySelectorAll('#cinema-catalog-grid .cinema-card')"
        "     .length"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: возврат из деталей — детали скрыты=%s, сетка=%s, карточек=%s, "
        "витрина=%s"
        % (
            back_state.get("hidden"),
            back_state.get("gridHidden"),
            back_state.get("cards"),
            back_state.get("featured"),
        ),
        back_state.get("hidden") is True
        and back_state.get("gridHidden") is False
        and back_state.get("pick") is True
        and back_state.get("featured") is True
        and back_state.get("cards") == 3,
    )
    # Лупа: название уходит в поиск по всем источникам, детали не открываются.
    await page.eval(
        "(() => {"
        " const card = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'k1');"
        " const button = card ? card.querySelector('.cinema-card-search') : null;"
        " if (button) { button.click(); }"
        " return Boolean(button);"
        "})()"
    )
    await asyncio.sleep(0.5)
    lupa_search = await page.eval(
        "(() => {"
        " const pick = window.GarnyDS.state.cinemaCatalogPick;"
        " const input = document.getElementById('cinema-catalog-input');"
        " return {"
        "   pick: pick === null,"
        "   featured: Boolean(window.GarnyDS.state.cinemaCatalogFeatured),"
        "   query: String(window.GarnyDS.state.cinemaCatalogQuery || ''),"
        "   input: input ? String(input.value || '') : '',"
        "   url: String(window.__cgLastSearch || '').split('?').slice(-1)[0],"
        "   titles: Array.from("
        "     document.querySelectorAll('#cinema-catalog-grid .cinema-card'))"
        "     .map((node) =>"
        "       ((node.querySelector('.cinema-card-title') || {}).textContent"
        "         || ''))"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: лупа отправляет название в поиск — детали=%s, витрина=%s, "
        "поле=«%s», запрос=%s, карточек=%s (%s)"
        % (
            lupa_search.get("pick"),
            lupa_search.get("featured"),
            lupa_search.get("input"),
            str(lupa_search.get("url") or "")[:60],
            len(lupa_search.get("titles") or []),
            ", ".join(lupa_search.get("titles") or []),
        ),
        lupa_search.get("pick") is True
        and lupa_search.get("featured") is False
        and str(lupa_search.get("input") or "") == "Матрица (фильм, 1999)"
        and str(lupa_search.get("query") or "") == "Матрица (фильм, 1999)"
        and "q=" in str(lupa_search.get("url") or "")
        and len(lupa_search.get("titles") or []) == 2,
    )
    # Источник не отдал варианты (как Kodik в витрине): карточка витрины не
    # открывает пустые детали, а ищет то же название по всем источникам.
    await page.eval(
        "(() => {"
        " window.__cgVariantsEmpty = true;"
        " window.__cgLastVariants = '';"
        " window.__cgLastSearch = '';"
        " const input = document.getElementById('cinema-catalog-input');"
        " if (!input) { return false; }"
        " input.value = '';"
        " input.dispatchEvent(new Event('input', { bubbles: true }));"
        " return true;"
        "})()"
    )
    await wait_for(
        page,
        "window.GarnyDS.state.cinemaCatalogFeatured === true"
        " && document.querySelectorAll('#cinema-catalog-grid .cinema-card')"
        "   .length >= 2",
        8.0,
    )
    await asyncio.sleep(0.3)
    await page.eval(
        "(() => {"
        " const card = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'k1');"
        " if (card) { card.click(); }"
        " return Boolean(card);"
        "})()"
    )
    await asyncio.sleep(0.5)
    fallback = await page.eval(
        "(() => {"
        " const pick = window.GarnyDS.state.cinemaCatalogPick;"
        " const details = document.getElementById('cinema-details');"
        " const input = document.getElementById('cinema-catalog-input');"
        " const toast = document.getElementById('toast');"
        " return {"
        "   variantsUrl: String(window.__cgLastVariants || '')"
        "     .split('?').slice(-1)[0],"
        "   details: details ? details.hidden : null,"
        "   pick: pick === null,"
        "   featured: Boolean(window.GarnyDS.state.cinemaCatalogFeatured),"
        "   input: input ? String(input.value || '') : '',"
        "   url: String(window.__cgLastSearch || '').split('?').slice(-1)[0],"
        "   titles: Array.from("
        "     document.querySelectorAll('#cinema-catalog-grid .cinema-card'))"
        "     .map((node) =>"
        "       ((node.querySelector('.cinema-card-title') || {}).textContent"
        "         || '')),"
        "   toast: toast ? String(toast.textContent || '') : ''"
        " };"
        "})()"
    ) or {}
    report(
        "витрина: источник без вариантов — детали скрыты=%s, деталей нет=%s, "
        "поле=«%s», запрос=%s, карточек=%s, тост=«%s»"
        % (
            fallback.get("details"),
            fallback.get("pick"),
            fallback.get("input"),
            str(fallback.get("url") or "")[:60],
            len(fallback.get("titles") or []),
            str(fallback.get("toast") or "")[:60],
        ),
        str(fallback.get("variantsUrl") or "") == "source=rutube&id=k1"
        and fallback.get("details") is True
        and fallback.get("pick") is True
        and fallback.get("featured") is False
        and str(fallback.get("input") or "") == "Матрица (фильм, 1999)"
        and "q=" in str(fallback.get("url") or "")
        and len(fallback.get("titles") or []) == 2
        and "ищу по названию" in str(fallback.get("toast") or ""),
    )
    # Снимаем фолбэк-флаг: дальше идут обычные проверки поиска и выдачи.
    await page.eval(
        "(() => {"
        " window.__cgVariantsEmpty = false;"
        " return true;"
        "})()"
    )
    state = await page.eval(
        "(() => {"
        " const el = document.getElementById('cinema-catalog');"
        " return {"
        "   hidden: el ? el.hidden : null,"
        "   modal: el ? getComputedStyle(el).position : '',"
        "   window: !!document.querySelector('#cinema-catalog .cinema-catalog-window'),"
        "   sources: (window.GarnyDS.state.cinemaCatalogSources || []).length,"
        "   chips: Array.from("
        "     document.querySelectorAll('#cinema-catalog-chips .cinema-chip'))"
        "     .map((node) => node.textContent),"
        "   filters: document.querySelectorAll('#cinema-catalog-controls').length,"
        " };"
        "})()"
    ) or {}
    report(
        "каталог открыт окном: панель=%s, позиция=%s, окно=%s, источников=%s, чипов=%s"
        % (
            opened,
            state.get("modal"),
            state.get("window"),
            state.get("sources"),
            len(state.get("chips") or []),
        ),
        bool(opened)
        and state.get("hidden") is False
        and state.get("modal") == "fixed"
        and state.get("window") is True
        and int(state.get("sources") or 0) >= 3
        and len(state.get("chips") or []) == int(state.get("sources") or 0) + 1
        and state.get("filters") == 1
        and "Все источники" in (state.get("chips") or []),
    )

    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-input').value = 'Кино';"
        " return window.GarnyDS.cinemaCatalogSearch();"
        "})()"
    )
    await asyncio.sleep(0.5)
    cards = await page.eval(
        "(() => {"
        " const nodes = Array.from("
        "   document.querySelectorAll('#cinema-catalog-grid .cinema-card'));"
        " const first = nodes[0];"
        " const movie = nodes.find((node) => node.dataset.id === 'abc123') || first;"
        " const img = movie ? movie.querySelector('img.cinema-card-poster') : null;"
        " const box = img ? img.getBoundingClientRect() : null;"
        " const cardBox = movie ? movie.getBoundingClientRect() : null;"
        " return {"
        "   count: nodes.length,"
        "   titles: nodes.map((node) =>"
        "     (node.querySelector('.cinema-card-title') || {}).textContent || ''),"
        "   poster: img ? String(img.getAttribute('src') || '') : '',"
        "   posterWidth: box ? box.width : 0,"
        "   posterHeight: box ? box.height : 0,"
        "   cardHeight: cardBox ? cardBox.height : 0,"
        "   row: first ? getComputedStyle(first).flexDirection : '',"
        "   overview: document.querySelectorAll('.cinema-card-overview').length,"
        "   meta: movie"
        "     ? ((movie.querySelector('.cinema-card-meta') || {}).textContent || '')"
        "     : '',"
        "   badge: first"
        "     ? ((first.querySelector('.cinema-card-badge') || {}).textContent || '')"
        "     : '',"
        "   movieBadge: movie"
        "     ? ((movie.querySelector('.cinema-card-badge') || {}).textContent || '')"
        "     : '',"
        "   kinds: nodes.map((node) =>"
        "     ((node.querySelector('.cinema-card-kind') || {}).textContent || '')),"
        "   playlists: nodes.map((node) =>"
        "     ((node.querySelector('.cinema-card-playlist') || {}).textContent || '')),"
        "   facts: movie"
        "     ? ((movie.querySelector('.cinema-card-facts') || {}).textContent || '')"
        "     : '',"
        "   firstFacts: first"
        "     ? ((first.querySelector('.cinema-card-facts') || {}).textContent || '')"
        "     : '',"
        "   voices: nodes.map((node) =>"
        "     ((node.querySelector('.cinema-card-voice') || {}).textContent || '')),"
        "   clean: nodes.every((node) => {"
        "     const t = (node.querySelector('.cinema-card-title') || {}).textContent || '';"
        "     return !t.includes('[18-2]');"
        "   }),"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || '',"
        " };"
        "})()"
    ) or {}
    report(
        "поиск по каталогу: карточек=%s, статус=%s, постер=%sx%s, "
        "карточка=%s, ряд=%s, описание в выдаче=%s, виды=%s, плейлисты=%s, "
        "бейджи=%s/%s, факты=%s, озвучки=%s"
        % (
            cards.get("count"),
            str(cards.get("status") or "")[:60],
            cards.get("posterWidth"),
            cards.get("posterHeight"),
            cards.get("cardHeight"),
            cards.get("row"),
            cards.get("overview"),
            ",".join(cards.get("kinds") or []),
            " | ".join(cards.get("playlists") or []),
            str(cards.get("badge") or ""),
            str(cards.get("movieBadge") or ""),
            str(cards.get("facts") or ""),
            ",".join(cards.get("voices") or []),
        ),
        cards.get("count") == 2
        and str(cards.get("status") or "") == "Найдено фильмов: 2"
        # Плейлист (сериал, собранный из серий) поднимается над одиночным
        # фильмом: выдача показывает сначала «Второй сериал», потом «Кинотест».
        and list(cards.get("titles") or [])[:2] == ["Второй сериал", "Кинотест"]
        and bool(cards.get("clean"))
        and str(cards.get("badge") or "") == "HDVB"
        and str(cards.get("movieBadge") or "") == "Rutube"
        and cards.get("kinds") == ["Сериал", "Фильм"]
        and cards.get("playlists") == ["Плейлист · 4 серии", ""]
        and "/api/cinema/poster?url=" in str(cards.get("poster") or "")
        and 0 < float(cards.get("posterWidth") or 0) <= 72
        and 0 < float(cards.get("posterHeight") or 0) <= 104
        # Карточка выше постера (96) на рамку и отступы: постер больше не
        # обрезается по высоте, а строка фактов добавляет четвёртую строку.
        and 0 < float(cards.get("cardHeight") or 0) <= 118
        and cards.get("row") == "row"
        and cards.get("overview") == 0
        and "Фантастика" in str(cards.get("meta") or "")
        and "8.5" in str(cards.get("meta") or "")
        and "1 ч 32 мин" in str(cards.get("meta") or "")
        # Факты карточки: дата заливки на сайт и просмотры на сайте. У HDVB
        # этих полей нет — строка фактов не показывается вовсе.
        and "залито" in str(cards.get("facts") or "")
        and re.search(r"\d\d\.\d\d\.\d{4}", str(cards.get("facts") or ""))
        and "13 тыс. просм." in str(cards.get("facts") or "")
        and str(cards.get("firstFacts") or "") == ""
        and cards.get("voices") == ["Дубляж", "Дубляж"],
    )

    # Панель выдачи: сортировка и фильтр «Без трейлеров (> 40 мин)».
    controls = await page.eval(
        "(() => {"
        " const select = document.getElementById('cinema-catalog-sort');"
        " const filter = document.getElementById('cinema-catalog-no-trailers');"
        " const wrap = document.getElementById('cinema-catalog-controls');"
        " const options = select"
        "   ? Array.from(select.options).map((o) => o.value) : [];"
        " if (select) {"
        "   select.value = 'views';"
        "   select.dispatchEvent(new Event('change', { bubbles: true }));"
        " }"
        " if (filter) { filter.click(); }"
        " return {"
        "   options: options,"
        "   sort: String(window.GarnyDS.state.cinemaCatalogSort || ''),"
        "   filter: Boolean(window.GarnyDS.state.cinemaCatalogNoTrailers),"
        "   active: Boolean(filter && filter.classList.contains('is-active')),"
        "   pressed: filter ? String(filter.getAttribute('aria-pressed') || '') : '',"
        "   label: filter ? filter.textContent.trim() : '',"
        "   visible: wrap ? getComputedStyle(wrap).display !== 'none' : false,"
        "   url: String(window.__cgLastSearch || ''),"
        " };"
        "})()"
    ) or {}
    await asyncio.sleep(0.5)
    report(
        "сортировка и фильтр каталога: порядки=%s, выбран=%s, фильтр=%s/%s, "
        "запрос=%s"
        % (
            ",".join(controls.get("options") or []),
            controls.get("sort"),
            controls.get("filter"),
            controls.get("pressed"),
            str(controls.get("url") or "").split("?")[-1][:90],
        ),
        controls.get("options")
        == ["fresh", "published_ts", "views", "duration", "title"]
        and controls.get("sort") == "views"
        and controls.get("filter") is True
        and controls.get("active") is True
        and controls.get("pressed") == "true"
        and "Без трейлеров" in str(controls.get("label") or "")
        and controls.get("visible") is True
        and "sort=views" in str(controls.get("url") or "")
        and "min_duration=2400" in str(controls.get("url") or ""),
    )
    # Возвращаем значения по умолчанию: дальше проверки идут с обычным поиском.
    await page.eval(
        "(() => {"
        " const select = document.getElementById('cinema-catalog-sort');"
        " const filter = document.getElementById('cinema-catalog-no-trailers');"
        " if (select) {"
        "   select.value = 'fresh';"
        "   select.dispatchEvent(new Event('change', { bubbles: true }));"
        " }"
        " if (filter && filter.classList.contains('is-active')) { filter.click(); }"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.5)

    await page.eval(
        "(() => {"
        " const chip = document.querySelector('.cinema-chip[data-source=\"vk\"]');"
        " if (!chip) { return false; }"
        " chip.click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.5)
    switched = await page.eval(
        "(() => ({"
        " source: window.GarnyDS.state.cinemaCatalogSource,"
        " active: (document.querySelector("
        "   '#cinema-catalog-chips .cinema-chip.is-active') || {})"
        "   .textContent || '',"
        "}))()"
    ) or {}
    report(
        "чип источника переключает поиск: %s" % switched.get("active"),
        switched.get("source") == "vk" and switched.get("active") == "VK Видео",
    )

    clicked = await page.eval(
        "(() => {"
        " const first = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'abc123');"
        " if (!first) { return false; }"
        " first.click();"
        " return true;"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    details = await page.eval(
        "(() => {"
        " const d = document.getElementById('cinema-details');"
        " const win = document.getElementById('cinema-catalog-window');"
        " const poster = document.getElementById('cinema-details-poster');"
        " const options = (id) => Array.from("
        "   document.querySelectorAll('#' + id + ' option')).map((o) => o.value);"
        " const shown = (id) => {"
        "   const wrap = document.getElementById(id);"
        "   return Boolean(wrap && !wrap.hidden);"
        " };"
        " return {"
        "   hidden: d ? d.hidden : null,"
        "   isDetails: Boolean(win && win.classList.contains('is-details')),"
        "   gridHidden: document.getElementById('cinema-catalog-grid').hidden,"
        "   searchDisplay: getComputedStyle("
        "     document.querySelector('.cinema-catalog-bar')).display,"
        "   chipsDisplay: getComputedStyle("
        "     document.querySelector('.cinema-catalog-chips')).display,"
        "   title: (document.getElementById('cinema-details-title') || {})"
        "     .textContent || '',"
        "   poster: poster ? String(poster.getAttribute('src') || '') : '',"
        "   posterHidden: poster ? poster.hidden : null,"
        "   meta: (document.getElementById('cinema-details-meta') || {})"
        "     .textContent || '',"
        "   overview: (document.getElementById('cinema-details-overview') || {})"
        "     .textContent || '',"
        "   voices: options('cinema-details-voice'),"
        "   voiceShown: shown('cinema-details-voice-wrap'),"
        "   qualities: options('cinema-details-quality'),"
        "   qualityShown: shown('cinema-details-quality-wrap'),"
        "   play: (document.getElementById('cinema-details-play') || {})"
        "     .textContent.replace(/\\s+/g, ' ').trim(),"
        "   catalogOpen: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        "   kind: ((document.getElementById('cinema-details-kind') || {})"
        "     .textContent || '').trim(),"
        "   kindSerial: Boolean("
        "     document.getElementById('cinema-details-kind')"
        "     && document.getElementById('cinema-details-kind')"
        "       .classList.contains('is-serial')),"
        "   facts: Array.from("
        "     document.querySelectorAll('#cinema-details-facts .cinema-fact'))"
        "     .map((node) => (node.textContent || '').trim()),"
        "   factsHidden: (document.getElementById('cinema-details-facts') || {})"
        "     .hidden,"

        "   provider: (window.GarnyDS.state.cinemaSource || {}).provider || '',"
        " };"
        "})()"
    ) or {}
    report(
        "клик по карточке открывает детали: details=%s, окно=%s, сетка скрыта=%s, "
        "поиск=%s, чипы=%s, название=%s, вид=%s, постер=%s, мета=%s, синопсис=%s, "
        "факты=%s, озвучки=%s, качества=%s, кнопка=%s"
        % (
            details.get("hidden"),
            details.get("isDetails"),
            details.get("gridHidden"),
            details.get("searchDisplay"),
            details.get("chipsDisplay"),
            details.get("title"),
            details.get("kind"),
            "есть" if details.get("poster") else "нет",
            str(details.get("meta") or "")[:50],
            str(details.get("overview") or "")[:40],
            " | ".join(str(row) for row in (details.get("facts") or []))[:80],
            ",".join(details.get("voices") or []),
            ",".join(details.get("qualities") or []),
            str(details.get("play") or "")[:40],
        ),
        bool(clicked)
        and details.get("hidden") is False
        and details.get("isDetails") is True
        and details.get("gridHidden") is True
        and details.get("searchDisplay") == "none"
        and details.get("chipsDisplay") == "none"
        and details.get("title") == "Кинотест"
        and details.get("kind") == "Фильм"
        and details.get("kindSerial") is False
        and details.get("factsHidden") is False
        and any(
            "Дубляж" in str(row) for row in (details.get("facts") or [])
        )
        and any(
            "1 ч 32 мин" in str(row) for row in (details.get("facts") or [])
        )
        and any(
            "13 тыс. просмотров" in str(row) for row in (details.get("facts") or [])
        )
        and any(
            re.match(r"\d\d\.\d\d\.\d{4}", str(row))
            for row in (details.get("facts") or [])
        )
        and "/api/cinema/poster?url=" in str(details.get("poster") or "")
        and details.get("posterHidden") is False
        and "2024" in str(details.get("meta") or "")
        and "Фантастика" in str(details.get("meta") or "")
        and "Нео" in str(details.get("overview") or "")
        and details.get("voices") == ["Дубляж", "Оригинал"]
        and details.get("voiceShown") is True
        and details.get("qualities") == ["1080p", "720p"]
        and details.get("qualityShown") is True
        and "Включить для всех" in str(details.get("play") or "")
        and details.get("catalogOpen") is True
        and details.get("provider") != "internet",
    )
    await page.eval("document.getElementById('cinema-details-back').click(); true")
    await asyncio.sleep(0.3)
    back = await page.eval(
        "(() => ({"
        " details: document.getElementById('cinema-details').hidden,"
        " grid: document.getElementById('cinema-catalog-grid').hidden,"
        " isDetails: document.getElementById('cinema-catalog-window')"
        "   .classList.contains('is-details'),"
        " pick: window.GarnyDS.state.cinemaCatalogPick,"
        "}))()"
    ) or {}
    report(
        "«Назад к поиску» возвращает к выдаче: details=%s, сетка=%s, окно=%s"
        % (back.get("details"), back.get("grid"), back.get("isDetails")),
        back.get("details") is True
        and back.get("grid") is False
        and back.get("isDetails") is False
        and back.get("pick") is None,
    )

    await page.eval(
        "(() => {"
        " const first = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'abc123');"
        " if (first) { first.click(); }"
        " return Boolean(first);"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    await page.eval(
        "document.dispatchEvent("
        " new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true"
    )
    await asyncio.sleep(0.3)
    escaped = await page.eval(
        "(() => ({"
        " pick: window.GarnyDS.state.cinemaCatalogPick,"
        " open: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        " hidden: document.getElementById('cinema-catalog').hidden,"
        " grid: document.getElementById('cinema-catalog-grid').hidden,"
        "}))()"
    ) or {}
    report(
        "Esc из деталей возвращает к выдаче, окно каталога остаётся открытым",
        escaped.get("pick") is None
        and escaped.get("open") is True
        and escaped.get("hidden") is False
        and escaped.get("grid") is False,
    )

    await page.eval(
        "(() => {"
        " const first = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'abc123');"
        " if (first) { first.click(); }"
        " return Boolean(first);"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    chosen = await page.eval(
        "(() => {"
        " const pick = (id, value) => {"
        "   const select = document.getElementById(id);"
        "   if (!select) { return ''; }"
        "   select.value = value;"
        "   select.dispatchEvent(new Event('change', { bubbles: true }));"
        "   return select.value;"
        " };"
        " const voice = pick('cinema-details-voice', 'Оригинал');"
        " const quality = pick('cinema-details-quality', '720p');"
        " const choice = (window.GarnyDS.state.cinemaCatalogPick || {}).choice"
        "   || {};"
        " return { voice: voice, quality: quality,"
        "   pickedVoice: choice.voice || '', pickedQuality: choice.quality || '',"
        "   pick: choice.pick || '' };"
        "})()"
    ) or {}
    report(
        "в деталях выбирается озвучка и качество: озвучка=%s/%s, качество=%s/%s, "
        "вариант=%s"
        % (
            chosen.get("voice"),
            chosen.get("pickedVoice"),
            chosen.get("quality"),
            chosen.get("pickedQuality"),
            chosen.get("pick"),
        ),
        chosen.get("voice") == "Оригинал"
        and chosen.get("pickedVoice") == "Оригинал"
        and chosen.get("quality") == "720p"
        and chosen.get("pickedQuality") == "720p"
        and chosen.get("pick") == "v2|0|0|720p",
    )
    pressed = await page.eval(
        "(() => {"
        " const button = document.getElementById('cinema-details-play');"
        " if (!button) { return false; }"
        " button.click();"
        " return true;"
        "})()"
    )
    await wait_for(
        page,
        "(() => { const s = window.GarnyDS.state.cinemaSource || {};"
        " return s.resolved === true && s.provider === 'internet'; })()",
        8.0,
    )
    await asyncio.sleep(0.6)
    started = await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state.cinemaSource || {};"
        " const panel = document.getElementById('cinema-panel');"
        " return {"
        "   kind: s.kind || '', url: s.url || '', title: s.title || '',"
        "   provider: s.provider || '', resolved: Boolean(s.resolved),"
        "   waiting: document.getElementById('cinema-waiting').hidden,"
        "   toast: (document.getElementById('toast') || {}).textContent || '',"
        "   catalogHidden: document.getElementById('cinema-catalog').hidden,"
        "   catalogOpen: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        "   cinemaOpen: Boolean(panel && panel.classList.contains('is-open')),"
        " };"
        "})()"
    ) or {}
    report(
        "кнопка «Включить для всех» запускает фильм: %s (%s), вид=%s, провайдер=%s, "
        "ожидание скрыто=%s, окно каталога скрыто=%s, кинозал открыт=%s, тост=%s"
        % (
            started.get("title"),
            str(started.get("url") or "")[:48],
            started.get("kind"),
            started.get("provider"),
            started.get("waiting"),
            started.get("catalogHidden"),
            started.get("cinemaOpen"),
            str(started.get("toast") or "")[:40],
        ),
        bool(pressed)
        and started.get("kind") == "video"
        and started.get("provider") == "internet"
        and started.get("url") == "https://cdn.example.com/movie.mp4"
        and started.get("title") == "Кинотест"
        and started.get("waiting") is True
        and started.get("catalogHidden") is True
        and started.get("catalogOpen") is False
        and started.get("cinemaOpen") is True
        and "Кинотест" in str(started.get("toast") or ""),
    )

    await page.eval(
        "(() => {"
        " if (window.__cgRealFetch) { window.fetch = window.__cgRealFetch; }"
        " window.GarnyDS.cinemaCatalogClose();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)
    closed = await page.eval(
        "!window.GarnyDS.state.cinemaCatalogOpen"
        " && document.getElementById('cinema-catalog').hidden === true"
    )
    report("каталог закрывается", bool(closed))

    # Сериал из выдачи: детали показывают «Сериал», сезон и серии, а кнопка
    # «Включить для всех» отправляет на сервер выбранную серию.
    # Фильм уже включён, поэтому клиент считает себя ведущим своего потока:
    # без этого окно каталога и карточки были бы заблокированы как зрителю.
    await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " s.peerId = s.peerId || 'host-1';"
        " s.cinemaLeaderId = s.cinemaLeaderId || s.peerId;"
        " return true;"
        "})()"
    )
    await page.eval(CATALOG_STUB_JS)
    await page.eval("window.GarnyDS.cinemaCatalogOpen(); true")
    await asyncio.sleep(0.4)
    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-input').value = 'Кино';"
        " return window.GarnyDS.cinemaCatalogSearch();"
        "})()"
    )
    await wait_for(
        page,
        "document.querySelectorAll('#cinema-catalog-grid .cinema-card').length >= 2",
        8.0,
    )
    await asyncio.sleep(0.3)
    serial_clicked = await page.eval(
        "(() => {"
        " const card = document.querySelector('.cinema-card[data-source=\"hdvb\"]');"
        " if (!card) { return false; }"
        " card.click();"
        " return true;"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    serial = await page.eval(
        "(() => {"
        " const options = (id) => Array.from("
        "   document.querySelectorAll('#' + id + ' option')).map((o) => o.value);"
        " const shown = (id) => {"
        "   const wrap = document.getElementById(id);"
        "   return Boolean(wrap && !wrap.hidden);"
        " };"
        " return {"
        "   kind: ((document.getElementById('cinema-details-kind') || {})"
        "     .textContent || '').trim(),"
        "   serial: Boolean(document.getElementById('cinema-details-kind')"
        "     && document.getElementById('cinema-details-kind')"
        "       .classList.contains('is-serial')),"
        "   seasons: options('cinema-details-season'),"
        "   seasonShown: shown('cinema-details-season-wrap'),"
        "   episodes: options('cinema-details-episode'),"
        "   episodeShown: shown('cinema-details-episode-wrap'),"
        "   title: (document.getElementById('cinema-details-title') || {})"
        "     .textContent || '',"
        "   choice: (window.GarnyDS.state.cinemaCatalogPick || {}).choice || {},"
        " };"
        "})()"
    ) or {}
    report(
        "сериал открывается в деталях: название=%s, вид=%s/%s, сезоны=%s (%s), "
        "серии=%s (%s), выбор=%s"
        % (
            serial.get("title"),
            serial.get("kind"),
            serial.get("serial"),
            ",".join(serial.get("seasons") or []),
            serial.get("seasonShown"),
            ",".join(serial.get("episodes") or []),
            serial.get("episodeShown"),
            (serial.get("choice") or {}).get("pick"),
        ),
        bool(serial_clicked)
        and serial.get("title") == "Второй сериал"
        and serial.get("kind") == "Сериал"
        and serial.get("serial") is True
        and serial.get("seasons") == ["1", "2"]
        and serial.get("seasonShown") is True
        and serial.get("episodes") == ["1", "2"]
        and serial.get("episodeShown") is True
        and (serial.get("choice") or {}).get("pick") == "s1e1|1|1|720p",
    )
    # Список серий в деталях: кнопка на серию, текущая подсвечена, клик
    # выбирает серию (как селектор «Серия»).
    episodes_panel = await page.eval(
        "(() => {"
        " const box = document.getElementById('cinema-details-episodes');"
        " const list = document.getElementById('cinema-details-episodes-list');"
        " const buttons = list ? Array.from("
        "   list.querySelectorAll('.cinema-episode')) : [];"
        " return {"
        "   hidden: box ? box.hidden : null,"
        "   title: (document.getElementById('cinema-details-episodes-title') || {})"
        "     .textContent || '',"
        "   count: buttons.length,"
        "   labels: buttons.map((node) => Array.from(node.children)"
        "     .map((child) => (child.textContent || '').trim())"
        "     .join(' | ')),"
        "   active: buttons.filter((node) =>"
        "     node.classList.contains('is-active')).map((node) =>"
        "       String(node.dataset.episode || '')),"
        " };"
        "})()"
    ) or {}
    report(
        "список серий плейлиста в деталях: скрыт=%s, заголовок=%s, кнопок=%s, "
        "активна=%s, первая=%s"
        % (
            episodes_panel.get("hidden"),
            episodes_panel.get("title"),
            episodes_panel.get("count"),
            ",".join(episodes_panel.get("active") or []),
            (episodes_panel.get("labels") or [""])[0],
        ),
        episodes_panel.get("hidden") is False
        and episodes_panel.get("title") == "Серии · 2"
        and episodes_panel.get("count") == 2
        and episodes_panel.get("active") == ["1"]
        and str((episodes_panel.get("labels") or [""])[0])
        == "Серия 1 | Второй сериал — серия 1 | 10:14",
    )
    episode_clicked = await page.eval(
        "(() => {"
        " const button = document.querySelector("
        "   '#cinema-details-episodes-list .cinema-episode[data-episode=\"2\"]');"
        " if (!button) { return false; }"
        " button.click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)
    episode_picked = await page.eval(
        "(() => {"
        " const picked = window.GarnyDS.state.cinemaCatalogPick || {};"
        " const choice = picked.choice || {};"
        " const active = Array.from("
        "   document.querySelectorAll('#cinema-details-episodes-list"
        " .cinema-episode.is-active')).map((node) =>"
        "   String(node.dataset.episode || ''));"
        " return {"
        "   pick: choice.pick || '',"
        "   episode: Number(choice.episode) || 0,"
        "   selected: ((document.getElementById('cinema-details-episode') || {})"
        "     .value) || '',"
        "   active: active,"
        " };"
        "})()"
    ) or {}
    report(
        "клик по серии в списке выбирает её: вариант=%s, серия=%s, "
        "селектор=%s, активна=%s"
        % (
            episode_picked.get("pick"),
            episode_picked.get("episode"),
            episode_picked.get("selected"),
            ",".join(episode_picked.get("active") or []),
        ),
        bool(episode_clicked)
        and episode_picked.get("pick") == "s1e2|1|2|720p"
        and episode_picked.get("episode") == 2
        and episode_picked.get("selected") == "2"
        and episode_picked.get("active") == ["2"],
    )
    serial_chosen = await page.eval(
        "(() => {"
        " const pick = (id, value) => {"
        "   const select = document.getElementById(id);"
        "   if (!select) { return ''; }"
        "   select.value = value;"
        "   select.dispatchEvent(new Event('change', { bubbles: true }));"
        "   return select.value;"
        " };"
        " const season = pick('cinema-details-season', '2');"
        " const episodes = Array.from("
        "   document.querySelectorAll('#cinema-details-episode option'))"
        "   .map((o) => o.value);"
        " const episode = pick('cinema-details-episode', '3');"
        " const choice = (window.GarnyDS.state.cinemaCatalogPick || {}).choice"
        "   || {};"
        " return {"
        "   season: season,"
        "   episodes: episodes,"
        "   episode: episode,"
        "   pick: choice.pick || '',"
        "   voice: choice.voice || '',"
        " };"
        "})()"
    ) or {}
    report(
        "выбор сезона меняет список серий: сезон=%s, серии=%s, выбрана=%s, "
        "вариант=%s (%s)"
        % (
            serial_chosen.get("season"),
            ",".join(serial_chosen.get("episodes") or []),
            serial_chosen.get("episode"),
            serial_chosen.get("pick"),
            serial_chosen.get("voice"),
        ),
        serial_chosen.get("season") == "2"
        and serial_chosen.get("episodes") == ["1", "3"]
        and serial_chosen.get("episode") == "3"
        and serial_chosen.get("pick") == "s2e3|2|3|1080p",
    )
    await page.eval(
        "(() => {"
        " const button = document.getElementById('cinema-details-play');"
        " if (!button) { return false; }"
        " window.__cgLastPlay = '';"
        " button.click();"
        " return true;"
        "})()"
    )
    await wait_for(page, "String(window.__cgLastPlay || '').length > 0", 8.0)
    await asyncio.sleep(0.5)
    serial_started = await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state.cinemaSource || {};"
        " return {"
        "   body: String(window.__cgLastPlay || ''),"
        "   title: s.title || '',"
        "   url: s.url || '',"
        "   kind: s.kind || '',"
        "   catalogHidden: document.getElementById('cinema-catalog').hidden,"
        " };"
        "})()"
    ) or {}
    report(
        "«Включить для всех» для сериала отправляет выбранную серию: %s, "
        "поток=%s, окно каталога скрыто=%s"
        % (
            str(serial_started.get("body") or "")[:120],
            str(serial_started.get("url") or "")[:48],
            serial_started.get("catalogHidden"),
        ),
        '"pick":"s2e3|2|3|1080p"' in str(serial_started.get("body") or "")
        and '"source":"hdvb"' in str(serial_started.get("body") or "")
        and serial_started.get("kind") == "video"
        and serial_started.get("url") == "https://cdn.example.com/serial.mp4"
        and serial_started.get("catalogHidden") is True,
    )
    # Возвращаем историю просмотров к состоянию после фильма: проверка истории
    # ниже ждёт первым «Кинотест» с озвучкой «Оригинал» и качеством 720p.
    # Запись появляется только после загрузки потока — ждём её.
    await wait_for(
        page,
        "(window.GarnyDS.state.cinemaWatchHistory || []).some("
        " (row) => String((row || {}).source || '') === 'hdvb')",
        20.0,
    )
    await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " s.cinemaWatchHistory = (s.cinemaWatchHistory || []).filter("
        "   (row) => String((row || {}).source || '') !== 'hdvb');"
        " try {"
        "   localStorage.setItem('cinema-watch-history',"
        "     JSON.stringify(s.cinemaWatchHistory));"
        " } catch (error) {}"
        " return true;"
        "})()"
    )
    # История поиска: проверка ниже ждёт ровно один запрос «Кино» — убираем
    # название, которое отправила в поиск лупа карточки витрины.
    await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " s.cinemaSearchHistory = (s.cinemaSearchHistory || []).filter("
        "   (row) => String(row || '') === 'Кино');"
        " try {"
        "   localStorage.setItem('cinema-search-history',"
        "     JSON.stringify(s.cinemaSearchHistory));"
        " } catch (error) {}"
        " return true;"
        "})()"
    )



async def check_history(page: Page) -> None:
    """История поиска и просмотров в окне каталога."""
    await page.eval(CATALOG_STUB_JS)
    # В живой комнате у клиента всегда есть peerId и он же ведущий своего
    # интернет-потока. Без этого зритель считался бы «ведомым» и окно каталога
    # с деталями блокировалось бы после запуска фильма.
    await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " s.peerId = s.peerId || 'host-1';"
        " s.cinemaLeaderId = s.cinemaLeaderId || s.peerId;"
        " return true;"
        "})()"
    )
    await page.eval("window.GarnyDS.cinemaCatalogOpen(); true")
    await asyncio.sleep(0.4)

    async def open_history() -> bool:
        clicked = await page.eval(
            "(() => {"
            " const btn = document.getElementById('cinema-history-btn');"
            " if (!btn) { return false; }"
            " btn.click();"
            " return true;"
            "})()"
        )
        await asyncio.sleep(0.3)
        return bool(clicked)

    opened = await open_history()
    panel = await page.eval(
        "(() => {"
        " const wrap = document.getElementById('cinema-history');"
        " const win = document.getElementById('cinema-catalog-window');"
        " const btn = document.getElementById('cinema-history-btn');"
        " const list = (id) => Array.from("
        "   document.querySelectorAll('#' + id + ' .cinema-history-chip'))"
        "   .map((node) => node.textContent);"
        " const titles = (id) => Array.from("
        "   document.querySelectorAll('#' + id + ' .cinema-history-chip'))"
        "   .map((node) => node.title || '');"
        " const stored = (key) => {"
        "   try { return localStorage.getItem(key) || ''; }"
        "   catch (error) { return ''; }"
        " };"
        " return {"
        "   hidden: wrap ? wrap.hidden : null,"
        "   isHistory: Boolean(win && win.classList.contains('is-history')),"
        "   active: Boolean(btn && btn.classList.contains('is-active')),"
        "   pressed: btn ? String(btn.getAttribute('aria-pressed') || '') : '',"
        "   bar: getComputedStyle("
        "     document.querySelector('.cinema-catalog-bar')).display,"
        "   grid: getComputedStyle("
        "     document.getElementById('cinema-catalog-grid')).display,"
        "   search: list('cinema-search-history'),"
        "   watch: list('cinema-watch-history'),"
        "   watchTitles: titles('cinema-watch-history'),"
        "   searchStored: stored('cinema-search-history'),"
        "   watchStored: stored('cinema-watch-history'),"
        " };"
        "})()"
    ) or {}
    report(
        "история открывается в окне каталога: панель=%s, окно=%s, кнопка=%s/%s, "
        "поиск=%s, сетка=%s, запросы=%s, просмотры=%s"
        % (
            panel.get("hidden"),
            panel.get("isHistory"),
            panel.get("active"),
            panel.get("pressed"),
            panel.get("bar"),
            panel.get("grid"),
            panel.get("search"),
            panel.get("watch"),
        ),
        opened
        and panel.get("hidden") is False
        and panel.get("isHistory") is True
        and panel.get("active") is True
        and panel.get("pressed") == "true"
        and panel.get("bar") == "none"
        and panel.get("grid") == "none"
        and panel.get("search") == ["Кино"]
        and any("Кинотест" in str(row) for row in (panel.get("watch") or []))
        and "Кино" in str(panel.get("searchStored") or "")
        and "Кинотест" in str(panel.get("watchStored") or ""),
    )
    report(
        "подсказка чипа просмотра помнит озвучку и качество: %s"
        % " | ".join(str(row) for row in (panel.get("watchTitles") or [])),
        any(
            "Продолжить" in str(row)
            and "Оригинал" in str(row)
            and "720p" in str(row)
            for row in (panel.get("watchTitles") or [])
        ),
    )

    # Место просмотра: запись истории хранит секунду и длительность, чип
    # показывает «12:34 / 45:00» и полосу прогресса, а кнопка «Продолжить»
    # в шапке каталога — название и сохранённую секунду.
    await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " const rows = Array.isArray(s.cinemaWatchHistory)"
        "   ? s.cinemaWatchHistory : [];"
        " if (!rows.length) { return false; }"
        " rows[0] = Object.assign({}, rows[0], { time: 1234, duration: 5520 });"
        " s.cinemaWatchHistory = rows;"
        " try {"
        "   localStorage.setItem('cinema-watch-history', JSON.stringify(rows));"
        " } catch (error) {}"
        " window.GarnyDS.cinemaCatalogClose();"
        " window.GarnyDS.cinemaCatalogOpen();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.4)
    await open_history()
    resume_chip = await page.eval(
        "(() => {"
        " const chip = document.querySelector("
        "   '#cinema-watch-history .cinema-history-chip');"
        " const place = chip ? chip.querySelector('.cinema-history-place') : null;"
        " const btn = document.getElementById('cinema-resume-btn');"
        " const label = document.getElementById('cinema-resume-label');"
        " const stored = (() => {"
        "   try { return JSON.parse(localStorage.getItem("
        "     'cinema-watch-history') || '[]'); } catch (error) { return []; }"
        " })();"
        " return {"
        "   place: place ? place.textContent.trim() : '',"
        "   progress: chip ? Boolean(chip.classList.contains('has-progress')) : false,"
        "   bar: chip ? String(chip.style.getPropertyValue('--cinema-progress') || '') : '',"
        "   resumeHidden: btn ? Boolean(btn.hidden) : null,"
        "   resumeLabel: label ? label.textContent.trim() : '',"
        "   storedTime: Number((stored[0] || {}).time) || 0,"
        "   storedDuration: Number((stored[0] || {}).duration) || 0,"
        " };"
        "})()"
    ) or {}
    report(
        "место просмотра в истории: чип=%s, полоса=%s (%s), кнопка скрыта=%s "
        "«%s», в хранилище=%s/%s"
        % (
            resume_chip.get("place"),
            resume_chip.get("progress"),
            resume_chip.get("bar"),
            resume_chip.get("resumeHidden"),
            str(resume_chip.get("resumeLabel") or "")[:60],
            resume_chip.get("storedTime"),
            resume_chip.get("storedDuration"),
        ),
        resume_chip.get("place") == "20:34 / 1:32:00"
        and resume_chip.get("progress") is True
        and resume_chip.get("bar") == "22%"
        and resume_chip.get("resumeHidden") is False
        and "Продолжить: Кинотест" in str(resume_chip.get("resumeLabel") or "")
        and "20:34" in str(resume_chip.get("resumeLabel") or "")
        and resume_chip.get("storedTime") == 1234
        and resume_chip.get("storedDuration") == 5520,
    )

    await page.eval("document.getElementById('cinema-resume-btn').click(); true")
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    resume_details = await page.eval(
        "(() => {"
        " const picked = window.GarnyDS.state.cinemaCatalogPick || {};"
        " const choice = picked.choice || {};"
        " const details = document.getElementById('cinema-details');"
        " return {"
        "   time: Number(picked.time) || 0,"
        "   pick: choice.pick || '',"
        "   voice: choice.voice || '',"
        "   title: ((document.getElementById('cinema-details-title') || {})"
        "     .textContent || '').trim(),"
        "   hidden: details ? details.hidden : null,"
        " };"
        "})()"
    ) or {}
    report(
        "кнопка «Продолжить» открывает детали с сохранённого места: время=%s, "
        "вариант=%s, озвучка=%s, название=%s"
        % (
            resume_details.get("time"),
            resume_details.get("pick"),
            resume_details.get("voice"),
            resume_details.get("title"),
        ),
        resume_details.get("hidden") is False
        and resume_details.get("time") == 1234
        and resume_details.get("pick") == "v2|0|0|720p"
        and resume_details.get("voice") == "Оригинал"
        and resume_details.get("title") == "Кинотест",
    )
    await page.eval("document.getElementById('cinema-details-back').click(); true")
    await asyncio.sleep(0.3)

    await page.eval(
        "(() => {"
        " const chip = document.querySelector("
        "   '#cinema-search-history .cinema-history-chip');"
        " if (!chip) { return false; }"
        " chip.click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.6)
    rerun = await page.eval(
        "(() => {"
        " const wrap = document.getElementById('cinema-history');"
        " const input = document.getElementById('cinema-catalog-input');"
        " const grid = document.getElementById('cinema-catalog-grid');"
        " const status = document.getElementById('cinema-catalog-status');"
        " const win = document.getElementById('cinema-catalog-window');"
        " return {"
        "   hidden: wrap ? wrap.hidden : null,"
        "   isHistory: Boolean(win && win.classList.contains('is-history')),"
        "   query: input ? input.value : '',"
        "   cards: document.querySelectorAll('#cinema-catalog-grid .cinema-card').length,"
        "   status: status ? status.textContent : '',"
        "   grid: grid ? getComputedStyle(grid).display : '',"
        " };"
        "})()"
    ) or {}
    report(
        "чип истории запускает поиск заново: запрос=%s, карточек=%s, статус=%s"
        % (rerun.get("query"), rerun.get("cards"), str(rerun.get("status") or "")[:40]),
        rerun.get("hidden") is True
        and rerun.get("isHistory") is False
        and rerun.get("query") == "Кино"
        and rerun.get("cards") == 2
        and rerun.get("status") == "Найдено фильмов: 2"
        and rerun.get("grid") != "none",
    )

    await open_history()
    await page.eval(
        "(() => {"
        " const chip = document.querySelector("
        "   '#cinema-watch-history .cinema-history-chip');"
        " if (!chip) { return false; }"
        " chip.click();"
        " return true;"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    again = await page.eval(
        "(() => {"
        " const d = document.getElementById('cinema-details');"
        " const win = document.getElementById('cinema-catalog-window');"
        " const wrap = document.getElementById('cinema-history');"
        " const value = (id) => {"
        "   const select = document.getElementById(id);"
        "   return select ? select.value : '';"
        " };"
        " const choice = (window.GarnyDS.state.cinemaCatalogPick || {}).choice"
        "   || {};"
        " return {"
        "   hidden: d ? d.hidden : null,"
        "   isDetails: Boolean(win && win.classList.contains('is-details')),"
        "   isHistory: Boolean(win && win.classList.contains('is-history')),"
        "   panel: wrap ? wrap.hidden : null,"
        "   title: (document.getElementById('cinema-details-title') || {})"
        "     .textContent || '',"
        "   voice: value('cinema-details-voice'),"
        "   quality: value('cinema-details-quality'),"
        "   pickedVoice: choice.voice || '',"
        "   pickedQuality: choice.quality || '',"
        " };"
        "})()"
    ) or {}
    report(
        "чип просмотра открывает детали фильма: details=%s, окно=%s, история=%s/%s, "
        "название=%s, озвучка=%s, качество=%s"
        % (
            again.get("hidden"),
            again.get("isDetails"),
            again.get("isHistory"),
            again.get("panel"),
            again.get("title"),
            again.get("voice"),
            again.get("quality"),
        ),
        again.get("hidden") is False
        and again.get("isDetails") is True
        and again.get("isHistory") is False
        and again.get("panel") is True
        and again.get("title") == "Кинотест",
    )
    report(
        "«Продолжить» восстанавливает озвучку и качество: озвучка=%s/%s, качество=%s/%s"
        % (
            again.get("voice"),
            again.get("pickedVoice"),
            again.get("quality"),
            again.get("pickedQuality"),
        ),
        again.get("voice") == "Оригинал"
        and again.get("pickedVoice") == "Оригинал"
        and again.get("quality") == "720p"
        and again.get("pickedQuality") == "720p",
    )

    await page.eval("document.getElementById('cinema-details-back').click(); true")
    await asyncio.sleep(0.3)
    await open_history()
    await page.eval(
        "document.dispatchEvent("
        " new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true"
    )
    await asyncio.sleep(0.3)
    escaped = await page.eval(
        "(() => ({"
        " history: Boolean(window.GarnyDS.state.cinemaHistoryOpen),"
        " catalog: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        " panel: document.getElementById('cinema-history').hidden,"
        " isHistory: document.getElementById('cinema-catalog-window')"
        "   .classList.contains('is-history'),"
        "}))()"
    ) or {}
    report(
        "Esc при открытой истории закрывает только её: история=%s, каталог=%s"
        % (escaped.get("history"), escaped.get("catalog")),
        escaped.get("history") is False
        and escaped.get("catalog") is True
        and escaped.get("panel") is True
        and escaped.get("isHistory") is False,
    )

    await open_history()
    cleared = await page.eval(
        "(() => {"
        " const chips = (id) => document.querySelectorAll("
        "   '#' + id + ' .cinema-history-chip').length;"
        " const text = (id) => (document.getElementById(id).textContent || '').trim();"
        " const stored = (key) => {"
        "   try { return localStorage.getItem(key) || ''; }"
        "   catch (error) { return ''; }"
        " };"
        " document.getElementById('cinema-search-history-clear').click();"
        " const searchChips = chips('cinema-search-history');"
        " const searchText = text('cinema-search-history');"
        " const watchLeft = chips('cinema-watch-history');"
        " const searchStored = stored('cinema-search-history');"
        " document.getElementById('cinema-watch-history-clear').click();"
        " return {"
        "   searchChips: searchChips, searchText: searchText,"
        "   watchLeft: watchLeft, searchStored: searchStored,"
        "   watchChips: chips('cinema-watch-history'),"
        "   watchText: text('cinema-watch-history'),"
        "   watchStored: stored('cinema-watch-history'),"
        "   historyOpen: Boolean(window.GarnyDS.state.cinemaHistoryOpen),"
        "   resumeHidden: (() => {"
        "     const btn = document.getElementById('cinema-resume-btn');"
        "     return btn ? Boolean(btn.hidden) : null;"
        "   })(),"
        " };"
        "})()"
    ) or {}
    report(
        "кнопки «Очистить» сбрасывают историю: поиск=%s (%s), просмотры=%s (%s), "
        "было просмотров=%s, панель открыта=%s, stored=%s/%s, кнопка скрыта=%s"
        % (
            cleared.get("searchChips"),
            str(cleared.get("searchText") or "")[:30],
            cleared.get("watchChips"),
            str(cleared.get("watchText") or "")[:30],
            cleared.get("watchLeft"),
            cleared.get("historyOpen"),
            cleared.get("searchStored"),
            cleared.get("watchStored"),
            cleared.get("resumeHidden"),
        ),
        cleared.get("searchChips") == 0
        and cleared.get("searchText") == "Запросов пока нет"
        and cleared.get("watchLeft") == 1
        and cleared.get("searchStored") == "[]"
        and cleared.get("watchChips") == 0
        and cleared.get("watchText") == "Просмотров пока нет"
        and cleared.get("watchStored") == "[]"
        and cleared.get("historyOpen") is True
        and cleared.get("resumeHidden") is True,
    )

    await page.eval(
        "(() => {"
        " if (window.__cgRealFetch) { window.fetch = window.__cgRealFetch; }"
        " window.GarnyDS.cinemaCatalogClose();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)


async def check_favorites(page: Page) -> None:
    """Избранное каталога: закладка на карточке, вкладка и сохранение списка."""
    await page.eval(CATALOG_STUB_JS)
    await page.eval(
        "(() => {"
        " window.__cgFavorites = [];"
        " const s = window.GarnyDS.state;"
        " s.cinemaFavorites = [];"
        " s.cinemaFavoritesOpen = false;"
        " try { localStorage.removeItem('cinema-favorites'); } catch (error) {}"
        " s.peerId = s.peerId || 'host-1';"
        " s.cinemaLeaderId = s.cinemaLeaderId || s.peerId;"
        " return true;"
        "})()"
    )
    await page.eval("window.GarnyDS.cinemaCatalogOpen(); true")
    await asyncio.sleep(0.5)
    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-input').value = 'Кино';"
        " return window.GarnyDS.cinemaCatalogSearch();"
        "})()"
    )
    await wait_for(
        page,
        "document.querySelectorAll('#cinema-catalog-grid .cinema-card').length >= 2",
        8.0,
    )
    await asyncio.sleep(0.3)
    chip = await page.eval(
        "(() => {"
        " const chip = document.getElementById('cinema-catalog-favorite-chip');"
        " const bar = document.getElementById('cinema-catalog-favbar');"
        " return {"
        "   exists: Boolean(chip),"
        "   label: chip ? chip.textContent.replace(/\\s+/g, ' ').trim() : '',"
        "   shown: Boolean(bar && !bar.hidden"
        "     && getComputedStyle(bar).display !== 'none'),"
        "   icons: document.querySelectorAll('#cinema-catalog-grid .cinema-card-fav')"
        "     .length"
        " };"
        "})()"
    ) or {}
    report(
        "избранное: чип вкладки=%s («%s»), строка видна=%s, закладок на карточках=%s"
        % (
            chip.get("exists"),
            chip.get("label"),
            chip.get("shown"),
            chip.get("icons"),
        ),
        chip.get("exists") is True
        and "Избранное" in str(chip.get("label") or "")
        and chip.get("shown") is True
        and chip.get("icons") == 2,
    )
    # Закладка на карточке: фильм уходит в избранное, счётчик и запись в
    # localStorage обновляются, на сервер уходит тот же список.
    favorited = await page.eval(
        "(() => {"
        " const card = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'abc123');"
        " const fav = card ? card.querySelector('.cinema-card-fav') : null;"
        " if (!fav) { return { clicked: false }; }"
        " fav.click();"
        " return { clicked: true,"
        "   count: ((document.getElementById('cinema-catalog-favorite-count') || {})"
        "     .textContent || '').trim(),"
        "   total: (window.GarnyDS.state.cinemaFavorites || []).length };"
        "})()"
    ) or {}
    await asyncio.sleep(0.4)
    favorited_after = await page.eval(
        "(() => {"
        " const card = Array.from(document.querySelectorAll('.cinema-card'))"
        "   .find((node) => node.dataset.id === 'abc123');"
        " const fav = card ? card.querySelector('.cinema-card-fav') : null;"
        " const stored = (() => {"
        "   try { return localStorage.getItem('cinema-favorites') || ''; }"
        "   catch (error) { return ''; }"
        " })();"
        " return {"
        "   active: Boolean(fav && fav.classList.contains('is-active')),"
        "   pressed: fav ? String(fav.getAttribute('aria-pressed') || '') : '',"
        "   stored: stored,"
        "   sent: String(window.__cgLastFavorites || ''),"
        "   open: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        "   pick: window.GarnyDS.state.cinemaCatalogPick"
        " };"
        "})()"
    ) or {}
    report(
        "закладка на карточке добавляет фильм: всего=%s, счётчик=%s, активна=%s, "
        "в localStorage=%s, на сервер=%s"
        % (
            favorited.get("total"),
            favorited.get("count"),
            favorited_after.get("active"),
            "да" if "abc123" in str(favorited_after.get("stored") or "") else "нет",
            "да" if "rutube" in str(favorited_after.get("sent") or "") else "нет",
        ),
        favorited.get("clicked") is True
        and favorited.get("total") == 1
        and favorited.get("count") == "1"
        and favorited_after.get("active") is True
        and favorited_after.get("pressed") == "true"
        and "abc123" in str(favorited_after.get("stored") or "")
        and "rutube" in str(favorited_after.get("sent") or "")
        # Клик по закладке не открывает детали фильма.
        and favorited_after.get("open") is True
        and favorited_after.get("pick") is None,
    )


    # Вкладка «Избранное»: сетка показывает только сохранённый фильм, чипы
    # источников и сортировка ей уступают место.
    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-favorite-chip').click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.4)
    tab = await page.eval(
        "(() => {"
        " const win = document.getElementById('cinema-catalog-window');"
        " const chips = document.getElementById('cinema-catalog-chips');"
        " const controls = document.getElementById('cinema-catalog-controls');"
        " const more = document.getElementById('cinema-catalog-more');"
        " const cards = Array.from("
        "   document.querySelectorAll('#cinema-catalog-grid .cinema-card'));"
        " const chip = document.getElementById('cinema-catalog-favorite-chip');"
        " return {"
        "   isFavorites: Boolean(win && win.classList.contains('is-favorites')),"
        "   open: Boolean(window.GarnyDS.state.cinemaFavoritesOpen),"
        "   active: Boolean(chip && chip.classList.contains('is-active')),"
        "   chips: chips ? getComputedStyle(chips).display : '',"
        "   controls: controls ? getComputedStyle(controls).display : '',"
        "   more: more ? getComputedStyle(more).display : '',"
        "   cards: cards.length,"
        "   titles: cards.map((node) =>"
        "     (node.querySelector('.cinema-card-title') || {}).textContent || ''),"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || ''"
        " };"
        "})()"
    ) or {}
    report(
        "вкладка «Избранное»: окно=%s, чипы=%s, сортировка=%s, карточек=%s (%s), "
        "статус=%s"
        % (
            tab.get("isFavorites"),
            tab.get("chips"),
            tab.get("controls"),
            tab.get("cards"),
            ",".join(tab.get("titles") or []),
            tab.get("status"),
        ),
        tab.get("open") is True
        and tab.get("isFavorites") is True
        and tab.get("active") is True
        and tab.get("chips") == "none"
        and tab.get("controls") == "none"
        and tab.get("more") == "none"
        and tab.get("cards") == 1
        and tab.get("titles") == ["Кинотест"]
        and tab.get("status") == "В избранном: 1",
    )
    # Карточка вкладки открывает детали, а закладка в шапке деталей убирает
    # фильм из избранного.
    await page.eval(
        "(() => {"
        " const card = document.querySelector('#cinema-catalog-grid .cinema-card');"
        " if (card) { card.click(); }"
        " return Boolean(card);"
        "})()"
    )
    await wait_for(page, "window.GarnyDS.state.cinemaCatalogPick !== null", 8.0)
    await asyncio.sleep(0.3)
    details = await page.eval(
        "(() => {"
        " const fav = document.getElementById('cinema-details-fav');"
        " return {"
        "   exists: Boolean(fav),"
        "   active: Boolean(fav && fav.classList.contains('is-active')),"
        "   pressed: fav ? String(fav.getAttribute('aria-pressed') || '') : '',"
        "   title: fav ? String(fav.getAttribute('title') || '') : '',"
        "   tabOpen: Boolean(window.GarnyDS.state.cinemaFavoritesOpen)"
        " };"
        "})()"
    ) or {}
    report(
        "закладка в деталях фильма: есть=%s, активна=%s/%s, подсказка=%s, "
        "вкладка закрыта=%s"
        % (
            details.get("exists"),
            details.get("active"),
            details.get("pressed"),
            details.get("title"),
            details.get("tabOpen") is False,
        ),
        details.get("exists") is True
        and details.get("active") is True
        and details.get("pressed") == "true"
        and details.get("title") == "Убрать из избранного"
        and details.get("tabOpen") is False,
    )
    await page.eval("document.getElementById('cinema-details-fav').click(); true")
    await asyncio.sleep(0.4)
    removed = await page.eval(
        "(() => {"
        " const fav = document.getElementById('cinema-details-fav');"
        " const stored = (() => {"
        "   try { return localStorage.getItem('cinema-favorites') || ''; }"
        "   catch (error) { return ''; }"
        " })();"
        " const toast = (document.getElementById('toast') || {}).textContent || '';"
        " return {"
        "   active: Boolean(fav && fav.classList.contains('is-active')),"
        "   pressed: fav ? String(fav.getAttribute('aria-pressed') || '') : '',"
        "   title: fav ? String(fav.getAttribute('title') || '') : '',"
        "   total: (window.GarnyDS.state.cinemaFavorites || []).length,"
        "   count: ((document.getElementById('cinema-catalog-favorite-count') || {})"
        "     .textContent || '').trim(),"
        "   stored: stored,"
        "   toast: toast"
        " };"
        "})()"
    ) or {}
    report(
        "закладка в деталях убирает фильм: всего=%s, счётчик=«%s», активна=%s, "
        "подсказка=%s, тост=%s"
        % (
            removed.get("total"),
            removed.get("count"),
            removed.get("active"),
            removed.get("title"),
            str(removed.get("toast") or "")[:40],
        ),
        removed.get("active") is False
        and removed.get("pressed") == "false"
        and removed.get("title") == "В избранное"
        and removed.get("total") == 0
        and removed.get("count") == ""
        and str(removed.get("stored") or "") == "[]"
        and "Убрано из избранного" in str(removed.get("toast") or ""),
    )


    # Пустая вкладка «Избранное» объясняет, как добавить фильм.
    await page.eval("document.getElementById('cinema-details-back').click(); true")
    await asyncio.sleep(0.3)
    await page.eval(
        "(() => {"
        " document.getElementById('cinema-catalog-favorite-chip').click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.4)
    empty = await page.eval(
        "(() => {"
        " const box = document.querySelector("
        "   '#cinema-catalog-grid .cinema-favorites-empty');"
        " return {"
        "   open: Boolean(window.GarnyDS.state.cinemaFavoritesOpen),"
        "   empty: Boolean(box),"
        "   title: box"
        "     ? ((box.querySelector('.cinema-favorites-empty-title') || {})"
        "       .textContent || '')"
        "     : '',"
        "   cards: document.querySelectorAll('#cinema-catalog-grid .cinema-card')"
        "     .length,"
        "   status: (document.getElementById('cinema-catalog-status') || {})"
        "     .textContent || ''"
        " };"
        "})()"
    ) or {}
    report(
        "пустое избранное: вкладка=%s, подсказка=«%s», карточек=%s, статус=%s"
        % (
            empty.get("open"),
            empty.get("title"),
            empty.get("cards"),
            empty.get("status"),
        ),
        empty.get("open") is True
        and empty.get("empty") is True
        and empty.get("title") == "Здесь появятся избранные фильмы"
        and empty.get("cards") == 0
        and empty.get("status") == "В избранном пока пусто",
    )
    # Esc закрывает только вкладку «Избранное», окно каталога остаётся.
    await page.eval(
        "document.dispatchEvent("
        " new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true"
    )
    await asyncio.sleep(0.3)
    escaped = await page.eval(
        "(() => ({"
        " tab: Boolean(window.GarnyDS.state.cinemaFavoritesOpen),"
        " catalog: Boolean(window.GarnyDS.state.cinemaCatalogOpen),"
        " isFavorites: document.getElementById('cinema-catalog-window')"
        "   .classList.contains('is-favorites')"
        "}))()"
    ) or {}
    report(
        "Esc закрывает вкладку «Избранное»: вкладка=%s, каталог=%s, окно=%s"
        % (escaped.get("tab"), escaped.get("catalog"), escaped.get("isFavorites")),
        escaped.get("tab") is False
        and escaped.get("catalog") is True
        and escaped.get("isFavorites") is False,
    )

    await page.eval(
        "(() => {"
        " if (window.__cgRealFetch) { window.fetch = window.__cgRealFetch; }"
        " window.GarnyDS.cinemaCatalogClose();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)


async def check_ui(page: Page) -> None:
    await page.eval(
        "window.GarnyDS.state.inCall = true;"
        "window.GarnyDS.state.mode = 'host';"
        "document.getElementById('home-screen').classList.remove('is-active');"
        "document.getElementById('call-screen').classList.add('is-active'); true"
    )
    await page.eval("window.GarnyDS.openCinema(); true")
    await asyncio.sleep(0.5)

    opened = await page.eval(
        "document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    compact = await page.eval(
        "document.querySelector('.call-main').classList.contains('is-cinema')"
    )
    display = await page.eval(
        "getComputedStyle(document.getElementById('cinema-panel')).display"
    )
    flow = await page.eval(
        "getComputedStyle(document.getElementById('peer-grid')).gridAutoFlow"
    )
    active = await page.eval(
        "document.getElementById('cinema-toggle-btn').classList.contains('is-active')"
    )
    report(
        "кинозал открыт: панель=%s, display=%s, компактная лента=%s, кнопка активна=%s"
        % (opened, display, compact, active),
        bool(opened) and display == "flex" and bool(compact) and bool(active),
    )
    report("карточки участников выстроены в строку: grid-auto-flow=%s" % flow,
           flow == "column")

    controls = await page.eval(
        "(() => {"
        " const ids = ['cinema-url-input','cinema-load-btn','cinema-stop-btn',"
        " 'cinema-file-btn','cinema-pip-btn','cinema-close-btn','cinema-video'];"
        " return ids.every((id) => !!document.getElementById(id));"
        "})()"
    )
    report("все элементы панели источника на месте", bool(controls))
    report(
        "подсказка про прямые ссылки содержит .m3u8",
        bool(await page.eval(
            "(document.getElementById('cinema-url-input').placeholder || '').includes('.m3u8')"
        )),
    )

    header = await page.eval(
        "(() => {"
        " const box = document.querySelector('.cinema-head-actions');"
        " if (!box) { return null; }"
        " const labels = Array.from(box.querySelectorAll('button'))"
        "   .map((el) => (el.textContent || '').trim());"
        " return {"
        "   labels: labels,"
        "   fullscreenBtn: !!document.getElementById('cinema-fullscreen-btn'),"
        "   fullscreenLabel: !!document.getElementById('cinema-fullscreen-label'),"
        "   hasText: labels.some((text) => text.indexOf('На весь экран') >= 0),"
        "   pip: !!document.getElementById('cinema-pip-btn'),"
        "   close: !!document.getElementById('cinema-close-btn')"
        " };"
        "})()"
    ) or {}
    report(
        "в шапке кинозала нет кнопки «На весь экран» (кнопки: %s)"
        % ", ".join(header.get("labels") or []),
        header.get("fullscreenBtn") is False
        and header.get("fullscreenLabel") is False
        and header.get("hasText") is False
        and header.get("pip") is True
        and header.get("close") is True,
    )

    # Десктоп (pywebview): кнопка полного экрана в самом плеере разворачивает
    # окно Windows через set_fullscreen, а выход из fullscreen возвращает окно.
    await page.eval(
        "(() => {"
        " window.__fsCalls = [];"
        " window.__fsSaved = ('pywebview' in window) ? window.pywebview : undefined;"
        " window.pywebview = { api: { set_fullscreen: (on) => {"
        "   window.__fsCalls.push(Boolean(on));"
        "   return Promise.resolve(Boolean(on));"
        " } } };"
        " return true;"
        "})()"
    )
    await page.eval("window.GarnyDS.toggleCinemaFullscreen().then(() => true)")
    await asyncio.sleep(0.4)
    entered = await page.eval("Boolean(window.GarnyDS.state.cinemaFullscreen)")
    await page.eval("document.dispatchEvent(new Event('fullscreenchange')); true")
    await asyncio.sleep(0.4)
    exited = await page.eval("Boolean(window.GarnyDS.state.cinemaFullscreen)")
    calls = await page.eval("window.__fsCalls.slice()") or []
    await page.eval(
        "(() => {"
        " if (window.__fsSaved === undefined) { delete window.pywebview; }"
        " else { window.pywebview = window.__fsSaved; }"
        " window.GarnyDS.state.cinemaFullscreen = false;"
        " const panel = document.getElementById('cinema-panel');"
        " if (panel) { panel.classList.remove('is-fullscreen'); }"
        " if (document.body) {"
        "   document.body.classList.remove('is-cinema-fullscreen');"
        " }"
        " return true;"
        "})()"
    )
    report(
        "полный экран кинозала в десктопе: окно Windows разворачивается и "
        "возвращается (вызовы=%s, вход=%s, выход=%s)"
        % (calls, entered, exited),
        entered is True and exited is False and calls == [True, False],
    )

    kinds = await page.eval(
        "(() => {"
        " const d = window.GarnyDS.detectCinemaSource;"
        " const out = {};"
        " out.mp4 = d('https://cdn.example.com/movie.mp4');"
        " out.token = d('https://cdn.example.com/stream?token=abc&expires=1');"
        " out.hls = d('https://cdn.example.com/live/index.m3u8?token=1');"
        " out.youtube = d('https://www.youtube.com/watch?v=dQw4w9WgXcQ');"
        " out.youtu = d('https://youtu.be/dQw4w9WgXcQ');"
        " out.rutube = d('https://rutube.ru/video/1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d/');"
        " out.vk = d('https://vk.com/video-220754053_456239017');"
        " return out;"
        "})()"
    ) or {}
    report("прямая ссылка .mp4 -> native video",
           (kinds.get("mp4") or {}).get("kind") == "video"
           and (kinds.get("mp4") or {}).get("provider") == "internet")
    report("поток без расширения с токеном -> native video",
           (kinds.get("token") or {}).get("kind") == "video"
           and "token=abc" in (kinds.get("token") or {}).get("url", ""))
    report("m3u8 -> hls",
           (kinds.get("hls") or {}).get("kind") == "hls")
    report("YouTube watch -> серверный разбор",
           (kinds.get("youtube") or {}).get("kind") == "video"
           and (kinds.get("youtube") or {}).get("provider") == "internet"
           and (kinds.get("youtube") or {}).get("title") == "YouTube")
    report("youtu.be -> серверный разбор",
           (kinds.get("youtu") or {}).get("kind") == "video"
           and (kinds.get("youtu") or {}).get("provider") == "internet")
    report("Rutube -> серверный разбор",
           (kinds.get("rutube") or {}).get("kind") == "video"
           and (kinds.get("rutube") or {}).get("provider") == "internet"
           and (kinds.get("rutube") or {}).get("title") == "Rutube")
    report("VK Видео -> серверный разбор",
           (kinds.get("vk") or {}).get("kind") == "video"
           and (kinds.get("vk") or {}).get("provider") == "internet"
           and (kinds.get("vk") or {}).get("title") == "VK Видео")

    target = "http://127.0.0.1:8001/movie.mp4"
    loaded = await page.eval(
        "window.GarnyDS.loadCinemaSource("
        "{kind:'video', provider:'local', url:%s, title:'Проверка'}, {})"
        % json.dumps(target)
    )
    await asyncio.sleep(0.6)
    video = await page.eval(
        "(() => { const v = document.getElementById('cinema-video');"
        " const src = window.GarnyDS.state.cinemaSource || {};"
        " return { hidden: v.hidden, attr: v.getAttribute('src') || '',"
        " kind: src.kind || '', url: src.url || '', title: src.title || '' }; })()"
    ) or {}
    report(
        "прямое http-видео открыто в <video> через прокси: src=%s"
        % (video.get("attr") or "-")[:70],
        bool(loaded)
        and video.get("hidden") is False
        and video.get("kind") == "video"
        and video.get("url") == target
        and "/api/media/proxy?src=" in (video.get("attr") or ""),
    )
    report(
        "название источника показано в шапке: %s"
        % (await page.eval("document.getElementById('cinema-now').textContent") or ""),
        (await page.eval("document.getElementById('cinema-now').textContent") or "")
        == "Проверка",
    )

    # Автозапуск со звуком запрещён: Chromium и WebView2 внутри приложения
    # разрешают play() со звуком только сразу после действия пользователя.
    # Кинозал обязан показать кнопку «Включить звук» и не обнулять громкость.
    await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " if (!window.__garnyRealPlay) { window.__garnyRealPlay = v.play.bind(v); }"
        " v.play = () => Promise.reject("
        "   Object.assign(new Error('blocked'), { name: 'NotAllowedError' }));"
        " window.GarnyDS.state.cinemaVolume = 0.7;"
        " window.GarnyDS.state.cinemaSource = {"
        "   kind: 'video', provider: 'local', fileId: '',"
        "   url: 'http://127.0.0.1:8001/movie.mp4', link: '', localUrl: '',"
        "   title: 'Проверка', transcode: false, duration: 0 };"
        " window.GarnyDS.tryPlayRemote(v);"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.7)
    blocked = await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " const button = document.getElementById('cinema-sound-btn');"
        " return { hidden: button.hidden, blocked: window.GarnyDS.cinemaSoundBlocked(),"
        "   volume: window.GarnyDS.state.cinemaVolume, muted: v.muted,"
        "   slider: document.getElementById('cinema-volume').value };"
        "})()"
    ) or {}
    report(
        "автозапуск без звука: кнопка видна, громкость цела "
        "(muted=%s, volume=%s, slider=%s)"
        % (blocked.get("muted"), blocked.get("volume"), blocked.get("slider")),
        blocked.get("hidden") is False
        and blocked.get("blocked") is True
        and blocked.get("muted") is True
        and abs(float(blocked.get("volume") or 0) - 0.7) < 0.01
        and abs(float(blocked.get("slider") or 0) - 0.7) < 0.01,
    )
    await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " if (window.__garnyRealPlay) { v.play = window.__garnyRealPlay; }"
        " document.getElementById('cinema-sound-btn').click();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.6)
    enabled = await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " return { muted: v.muted, volume: v.volume,"
        "   hidden: document.getElementById('cinema-sound-btn').hidden,"
        "   blocked: window.GarnyDS.cinemaSoundBlocked() };"
        "})()"
    ) or {}
    report(
        "клик по кнопке вернул звук (muted=%s, volume=%s)"
        % (enabled.get("muted"), enabled.get("volume")),
        enabled.get("muted") is False
        and abs(float(enabled.get("volume") or 0) - 0.7) < 0.01
        and enabled.get("hidden") is True
        and enabled.get("blocked") is False,
    )

    await page.eval(
        "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', bubbles: true})); true"
    )
    await asyncio.sleep(0.4)
    closed = await page.eval(
        "!document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    await page.eval(
        "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', bubbles: true})); true"
    )
    await asyncio.sleep(0.4)
    reopened = await page.eval(
        "document.getElementById('cinema-panel').classList.contains('is-open')"
    )
    report("горячая клавиша K сворачивает и открывает кинозал",
           bool(closed) and bool(reopened))

    await check_keys(page)

    await check_catalog(page)

    await check_history(page)

    await check_favorites(page)

    await check_tracks(page)

    shot = await page.send("Page.captureScreenshot", format="png")
    data = (shot or {}).get("data") or ""
    if data:
        SHOT.write_bytes(base64.b64decode(data))
        report("скриншот: %s" % SHOT, True)
    else:
        report("скриншот не получен", False)


TRACKS_STATE_JS = """(() => {
  const s = window.GarnyDS.state;
  s.peerId = 'host-1';
  s.cinemaLeaderId = 'host-1';
  s.cinemaSubtitles = -1;
  s.cinemaSource = {
    kind: 'video', provider: 'room', fileId: 'abcdef1234567890',
    url: 'http://127.0.0.1:9/api/files/abcdef1234567890/stream',
    link: '', localUrl: '', title: 'Многодорожечный',
    transcode: true, duration: 120, audio: 0,
    audioTracks: [
      { index: 0, codec: 'aac', channels: 2, language: 'rus',
        title: 'Русский', supported: true },
      { index: 1, codec: 'aac', channels: 2, language: 'eng',
        title: 'English', supported: true }
    ],
    subtitleTracks: [
      { index: 0, codec: 'subrip', language: 'rus',
        title: 'Русские', supported: true }
    ]
  };
  window.GarnyDS.renderCinemaTracks();
  return true;
})()"""

TRACKS_READ_JS = """(() => {
  const box = document.getElementById('cinema-tracks');
  const audio = document.getElementById('cinema-audio-select');
  const subs = document.getElementById('cinema-subtitles-select');
  const options = (select) => Array.from(select ? select.options : [])
    .map((item) => item.value + ':' + item.textContent);
  const video = document.getElementById('cinema-video');
  return {
    hidden: box ? box.hidden : null,
    audioHidden: document.getElementById('cinema-audio-wrap').hidden,
    subsHidden: document.getElementById('cinema-subtitles-wrap').hidden,
    audioOptions: options(audio),
    subsOptions: options(subs),
    audioValue: audio ? audio.value : '',
    subsValue: subs ? subs.value : '',
    audioDisabled: audio ? audio.disabled : null,
    audioTitle: audio ? audio.title : '',
    subsDisabled: subs ? subs.disabled : null,
    audioIndex: Number((window.GarnyDS.state.cinemaSource || {}).audio || 0),
    subtitles: Number(window.GarnyDS.state.cinemaSubtitles),
    src: video ? String(video.getAttribute('src') || '') : '',
    tracks: video
      ? Array.from(video.querySelectorAll('track[data-cinema]'))
          .map((node) => node.dataset.cinema + ':' + node.getAttribute('src'))
      : []
  };
})()"""


async def check_tracks(page: Page) -> None:
    """Дорожки фильма с диска: звук у ведущего, субтитры у каждого зрителя."""
    await page.eval(TRACKS_STATE_JS)
    await asyncio.sleep(0.3)
    leader = await page.eval(TRACKS_READ_JS) or {}
    report(
        "панель дорожек у ведущего: скрыта=%s, звук=%s, субтитры=%s, "
        "опции звука=%s, опции субтитров=%s, звук выключен=%s"
        % (
            leader.get("hidden"),
            leader.get("audioHidden"),
            leader.get("subsHidden"),
            leader.get("audioOptions"),
            leader.get("subsOptions"),
            leader.get("audioDisabled"),
        ),
        leader.get("hidden") is False
        and leader.get("audioHidden") is False
        and leader.get("subsHidden") is False
        and leader.get("audioOptions") == ["0:Русский", "1:English"]
        and leader.get("subsOptions") == ["-1:Выкл.", "0:Русские · Русский"]
        and leader.get("audioValue") == "0"
        and leader.get("subsValue") == "-1"
        and leader.get("audioDisabled") is False,
    )

    switched = await page.eval(
        "(() => {"
        " const ok = window.GarnyDS.cinemaSelectAudio('1');"
        " const select = document.getElementById('cinema-audio-select');"
        " return { ok: Boolean(ok), value: select.value,"
        "   audio: Number((window.GarnyDS.state.cinemaSource || {}).audio || 0),"
        "   src: String(document.getElementById('cinema-video')"
        "     .getAttribute('src') || '') };"
        "})()"
    ) or {}
    report(
        "ведущий переключил звук: audio=%s, селект=%s, поток=%s"
        % (
            switched.get("audio"),
            switched.get("value"),
            str(switched.get("src") or "")[-42:],
        ),
        bool(switched.get("ok"))
        and switched.get("audio") == 1
        and switched.get("value") == "1"
        and "audio=1" in str(switched.get("src") or ""),
    )


    viewer = await page.eval(
        "(() => {"
        " const s = window.GarnyDS.state;"
        " s.peerId = 'guest-1';"
        " s.cinemaLeaderId = 'host-1';"
        " window.GarnyDS.renderCinemaTracks();"
        " const select = document.getElementById('cinema-audio-select');"
        " const before = Number((s.cinemaSource || {}).audio || 0);"
        " const ok = window.GarnyDS.cinemaSelectAudio('0');"
        " return { disabled: select.disabled, title: select.title,"
        "   before: before, ok: Boolean(ok),"
        "   after: Number((s.cinemaSource || {}).audio || 0) };"
        "})()"
    ) or {}
    report(
        "у зрителя звук только для чтения: выключен=%s, подсказка=%s, "
        "audio=%s -> %s"
        % (
            viewer.get("disabled"),
            str(viewer.get("title") or "")[:40],
            viewer.get("before"),
            viewer.get("after"),
        ),
        viewer.get("disabled") is True
        and bool(viewer.get("title"))
        and viewer.get("before") == 1
        and viewer.get("after") == 1
        and viewer.get("ok") is False,
    )

    subs = await page.eval(
        "(() => {"
        " const on = window.GarnyDS.cinemaSelectSubtitles('0');"
        " const video = document.getElementById('cinema-video');"
        " const shown = Array.from(video.querySelectorAll('track[data-cinema]'))"
        "   .map((node) => ({ index: node.dataset.cinema,"
        "     src: node.getAttribute('src') || '',"
        "     lang: node.getAttribute('srclang') || '' }));"
        " const off = window.GarnyDS.cinemaSelectSubtitles('-1');"
        " const left = video.querySelectorAll('track[data-cinema]').length;"
        " return { on: on, off: off, shown: shown, left: left,"
        "   stored: Number(window.GarnyDS.state.cinemaSubtitles),"
        "   value: document.getElementById('cinema-subtitles-select').value };"
        "})()"
    ) or {}
    shown = (subs.get("shown") or [{}])[0]
    report(
        "субтитры зрителя: включены=%s, выключены=%s, дорожка=%s (%s), "
        "осталось=%s, селект=%s"
        % (
            subs.get("on"),
            subs.get("off"),
            shown.get("index"),
            str(shown.get("src") or "")[:56],
            subs.get("left"),
            subs.get("value"),
        ),
        subs.get("on") == 0
        and subs.get("off") == -1
        and shown.get("index") == "0"
        and "/api/cinema/subtitles?fileId=abcdef1234567890&track=0"
        in str(shown.get("src") or "")
        and shown.get("lang") == "rus"
        and subs.get("left") == 0
        and subs.get("stored") == -1
        and subs.get("value") == "-1",
    )


VIEWER_LOCAL_JS = """(() => {
  const ds = window.GarnyDS;
  const s = ds.state;
  // Гость комнаты: roomHost() === false, автономного кинозала нет.
  s.guestView = true;
  s.cinemaSolo = false;
  s.inCall = true;
  s.cinemaOpen = true;
  s.peerId = 'guest-1';
  s.cinemaLeaderId = 'host-1';
  s.cinemaTranscode = { active: false, sid: '', offset: 0, duration: 0 };
  s.cinemaSource = {
    kind: 'video', provider: 'room', fileId: 'abcdef1234567890',
    url: 'http://127.0.0.1:9/api/files/abcdef1234567890/stream',
    link: '', localUrl: '', ctx: '', title: 'Фильм с диска',
    transcode: false, duration: 3600, audio: 0,
    audioTracks: [], subtitleTracks: []
  };
  const video = ds.ui.cinemaVideo;
  window.__barPos = 900;
  Object.defineProperty(video, 'currentTime', {
    configurable: true,
    get: () => window.__barPos,
    set: (value) => { window.__barPos = Number(value) || 0; }
  });
  ds.updateCinemaRoleUi();
  ds.updateCinemaSeekUi();
  return true;
})()"""

BAR_READ_JS = """(() => {
  const wrap = document.getElementById('cinema-seek-wrap');
  const seek = document.getElementById('cinema-seek');
  const time = document.getElementById('cinema-time');
  const video = document.getElementById('cinema-video');
  return {
    hidden: wrap.hidden,
    display: getComputedStyle(wrap).display,
    disabled: seek.disabled,
    value: seek.value,
    max: seek.max,
    text: time.textContent,
    controls: video.controls
  };
})()"""


async def check_viewer_bar(page: Page) -> None:
    """Зритель видит полосу прогресса, но перемотка остаётся у ведущего."""
    await page.eval(VIEWER_LOCAL_JS)
    await asyncio.sleep(0.3)
    guest = await page.eval(BAR_READ_JS) or {}
    report(
        "гость (файл с диска) видит полосу: скрыта=%s, display=%s, "
        "выключена=%s, value=%s, max=%s, время=%s, контролы=%s"
        % (
            guest.get("hidden"),
            guest.get("display"),
            guest.get("disabled"),
            guest.get("value"),
            guest.get("max"),
            guest.get("text"),
            guest.get("controls"),
        ),
        guest.get("hidden") is False
        and guest.get("display") != "none"
        and guest.get("disabled") is True
        and guest.get("value") == "900"
        and guest.get("max") == "3600"
        and guest.get("text") == "15:00 / 1:00:00"
        and guest.get("controls") is False,
    )

    # Часы полосы идут сами: позиция выросла — значение ползунка догнало её.
    await page.eval("window.__barPos = 1200; true")
    await asyncio.sleep(0.8)
    moved = await page.eval(BAR_READ_JS) or {}
    report(
        "часы полосы у гостя идут: value=%s, время=%s"
        % (moved.get("value"), moved.get("text")),
        moved.get("value") == "1200" and moved.get("text") == "20:00 / 1:00:00",
    )

    # Ссылка на видео: длительность приходит с сервера (resolve/duration).
    await page.eval(
        "(() => {"
        " const ds = window.GarnyDS;"
        " ds.state.cinemaSource = { kind: 'video', provider: 'internet',"
        "   fileId: '', url: 'http://127.0.0.1:9/api/cinema/proxy?url=x',"
        "   link: 'https://example.com/film', localUrl: '', ctx: '',"
        "   title: 'Видео по ссылке', transcode: false, duration: 5400,"
        "   audio: 0, audioTracks: [], subtitleTracks: [] };"
        " window.__barPos = 60;"
        " ds.updateCinemaRoleUi(); ds.updateCinemaSeekUi();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)
    link = await page.eval(BAR_READ_JS) or {}
    report(
        "гость (ссылка) видит полосу: скрыта=%s, выключена=%s, max=%s, время=%s"
        % (
            link.get("hidden"),
            link.get("disabled"),
            link.get("max"),
            link.get("text"),
        ),
        link.get("hidden") is False
        and link.get("disabled") is True
        and link.get("max") == "5400"
        and link.get("text") == "1:00 / 1:30:00",
    )

    # Ведущий комнаты: свои контролы плеера, без транскода полоса не нужна.
    host = await page.eval(
        "(() => {"
        " const ds = window.GarnyDS;"
        " ds.state.guestView = false;"
        " ds.state.isHost = true;"
        " ds.state.peerId = 'host-1';"
        " ds.state.cinemaLeaderId = 'host-1';"
        " ds.state.cinemaSource = { kind: 'video', provider: 'room',"
        "   fileId: 'abcdef1234567890',"
        "   url: 'http://127.0.0.1:9/api/files/abcdef1234567890/stream',"
        "   link: '', localUrl: '', ctx: '', title: 'Фильм с диска',"
        "   transcode: false, duration: 3600, audio: 0,"
        "   audioTracks: [], subtitleTracks: [] };"
        " ds.updateCinemaRoleUi(); ds.updateCinemaSeekUi();"
        " return true;"
        "})()"
    )
    host_direct = await page.eval(BAR_READ_JS) or {}
    report(
        "ведущий без транскода полосу не видит: скрыта=%s, контролы=%s"
        % (host_direct.get("hidden"), host_direct.get("controls")),
        bool(host)
        and host_direct.get("hidden") is True
        and host_direct.get("controls") is True,
    )

    # Ведущий при перекодировании: полоса по-прежнему рабочая (не выключена).
    await page.eval(
        "(() => {"
        " const ds = window.GarnyDS;"
        " ds.state.cinemaTranscode = { active: true, sid: 'sid-1',"
        "   offset: 300, duration: 3600 };"
        " ds.state.cinemaSource.transcode = true;"
        " window.__barPos = 100;"
        " ds.updateCinemaRoleUi(); ds.updateCinemaSeekUi();"
        " return true;"
        "})()"
    )
    await asyncio.sleep(0.3)
    host_tc = await page.eval(BAR_READ_JS) or {}
    report(
        "ведущий при транскоде: скрыта=%s, выключена=%s, value=%s, время=%s"
        % (
            host_tc.get("hidden"),
            host_tc.get("disabled"),
            host_tc.get("value"),
            host_tc.get("text"),
        ),
        host_tc.get("hidden") is False
        and host_tc.get("disabled") is False
        and host_tc.get("value") == "400"
        and host_tc.get("text") == "6:40 / 1:00:00",
    )

    # Возвращаем страницу в исходное состояние: тест больше не смотрит фильм.
    await page.eval(
        "(() => {"
        " const ds = window.GarnyDS;"
        " ds.state.cinemaTranscode = { active: false, sid: '', offset: 0, duration: 0 };"
        " ds.state.cinemaSource = { kind: '', provider: '', fileId: '', url: '',"
        "   link: '', ctx: '', title: '', transcode: false, duration: 0,"
        "   audio: 0, audioTracks: [], subtitleTracks: [] };"
        " ds.state.guestView = false;"
        " try { delete ds.ui.cinemaVideo.currentTime; } catch (error) {}"
        " ds.updateCinemaRoleUi(); ds.updateCinemaSeekUi();"
        " return true;"
        "})()"
    )


async def check_keys(page: Page) -> None:
    """Горячие клавиши плеера: пробел, стрелки, M и медиа-клавиши клавиатуры.

    Видео подменяется счётчиками play/pause: так видно каждое переключение
    паузы, а нативные контролы <video> проверке не мешают.
    """
    ready = await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " if (!v) { return ''; }"
        " window.__keys = { play: 0, pause: 0 };"
        " window.__fakePaused = true;"
        " Object.defineProperty(v, 'paused', { configurable: true,"
        "   get: () => window.__fakePaused });"
        " v.play = () => { window.__keys.play += 1; window.__fakePaused = false;"
        "   return Promise.resolve(); };"
        " v.pause = () => { window.__keys.pause += 1; window.__fakePaused = true; };"
        " window.__press = (id, init) => {"
        "   const node = typeof id === 'string' ? document.getElementById(id) : id;"
        "   if (!node) { return null; }"
        "   if (node.focus) { node.focus(); }"
        "   window.__keys.play = 0;"
        "   window.__keys.pause = 0;"
        "   const event = new KeyboardEvent('keydown', Object.assign("
        "     { bubbles: true, cancelable: true }, init));"
        "   node.dispatchEvent(event);"
        "   return { play: window.__keys.play, pause: window.__keys.pause,"
        "     prevented: event.defaultPrevented,"
        "     toggles: window.__keys.play + window.__keys.pause,"
        "     active: (document.activeElement || {}).id || '' };"
        " };"
        " return 'ok';"
        "})()"
    )
    report("клавиши кинозала: стенд готов", ready == "ok")
    if ready != "ok":
        return

    async def press(target: str, init: dict) -> dict:
        result = await page.eval(
            "window.__press(%s, %s)" % (json.dumps(target), json.dumps(init))
        )
        await asyncio.sleep(0.25)
        return result or {}

    # 1. Пробел при фокусе на самом плеере: нативные контролы не перехватывают.
    space_video = await press("cinema-video", {"key": " ", "code": "Space"})
    report(
        "пробел при фокусе на плеере включает просмотр (play=%s, pause=%s, focus=%s)"
        % (
            space_video.get("play"),
            space_video.get("pause"),
            space_video.get("active"),
        ),
        space_video.get("toggles") == 1
        and space_video.get("play") == 1
        and space_video.get("prevented") is True,
    )
    space_again = await press("cinema-video", {"key": " ", "code": "Space"})
    report(
        "второй пробел ставит паузу (pause=%s)" % space_again.get("pause"),
        space_again.get("toggles") == 1 and space_again.get("pause") == 1,
    )

    # 2. Пробел при фокусе на ползунке перемотки: пауза, а не сдвиг ползунка.
    seek_before = await page.eval("document.getElementById('cinema-seek').value")
    space_seek = await press("cinema-seek", {"key": " ", "code": "Space"})
    seek_after = await page.eval("document.getElementById('cinema-seek').value")
    report(
        "пробел при фокусе на ползунке перемотки — пауза фильма (toggles=%s)"
        % space_seek.get("toggles"),
        space_seek.get("toggles") == 1 and seek_before == seek_after,
    )

    # 3. В поле ссылки пробел печатает пробел, а не управляет фильмом.
    space_input = await press("cinema-url-input", {"key": " ", "code": "Space"})
    report(
        "в поле ссылки пробел не переключает фильм",
        space_input.get("toggles") == 0 and space_input.get("prevented") is False,
    )

    # 4. Медиа-клавиши клавиатуры работают даже при курсоре в поле ввода.
    media_toggle = await press(
        "cinema-url-input", {"key": "MediaPlayPause", "code": "MediaPlayPause"}
    )
    report(
        "медиа-клавиша Play/Pause работает при курсоре в поле ввода (toggles=%s)"
        % media_toggle.get("toggles"),
        media_toggle.get("toggles") == 1 and media_toggle.get("prevented") is True,
    )

    # Перемотка медиа-клавишами: смотрим подсказку кинозала, её пишет сама
    # перемотка (часы в это же время может сверять ведущий).
    await page.eval("document.getElementById('cinema-flash').textContent = ''; true")
    await press("cinema-url-input", {"key": "MediaTrackNext", "code": "MediaTrackNext"})
    flash_next = await page.eval(
        "document.getElementById('cinema-flash').textContent || ''"
    )
    report(
        "медиа-клавиша Next перематывает на +30 с (подсказка=%s)" % flash_next,
        "+30" in str(flash_next or ""),
    )
    await page.eval("document.getElementById('cinema-flash').textContent = ''; true")
    await press(
        "cinema-url-input", {"key": "MediaTrackPrevious", "code": "MediaTrackPrevious"}
    )
    flash_prev = await page.eval(
        "document.getElementById('cinema-flash').textContent || ''"
    )
    report(
        "медиа-клавиша Previous перематывает на −30 с (подсказка=%s)" % flash_prev,
        "\u221230" in str(flash_prev or ""),
    )

    # 5. Удержание пробела не дёргает паузу туда-сюда.
    repeat = await press("cinema-video", {"key": " ", "code": "Space", "repeat": True})
    report(
        "удержание пробела не переключает паузу (toggles=%s)" % repeat.get("toggles"),
        repeat.get("toggles") == 0 and repeat.get("prevented") is True,
    )

    # 6. Полноэкранный просмотр не отбирает пробел у кинозала.
    await page.eval("window.GarnyDS.state.cinemaFullscreen = true; true")
    full_space = await press("cinema-video", {"key": " ", "code": "Space"})
    await page.eval("window.GarnyDS.state.cinemaFullscreen = false; true")
    report(
        "пробел в полном экране переключает паузу (toggles=%s)"
        % full_space.get("toggles"),
        full_space.get("toggles") == 1,
    )

    # 7. Клавиша M глушит фильм, а не микрофон звонка.
    await page.eval("document.getElementById('cinema-video').muted = false; true")
    await press("cinema-video", {"key": "m", "code": "KeyM"})
    muted = await page.eval("document.getElementById('cinema-video').muted")
    report("M глушит фильм (muted=%s)" % muted, muted is True)
    await press("cinema-video", {"key": "m", "code": "KeyM"})
    unmuted = await page.eval("document.getElementById('cinema-video').muted")
    report("повторное M возвращает звук фильма (muted=%s)" % unmuted, unmuted is False)

    # 8. Стрелки на ползунке громкости меняют громкость фильма.
    await page.eval("window.GarnyDS.state.cinemaVolume = 0.5; true")
    await press("cinema-volume", {"key": "ArrowUp", "code": "ArrowUp"})
    volume = await page.eval("window.GarnyDS.state.cinemaVolume")
    report(
        "стрелка вверх на ползунке громкости поднимает звук фильма (%.2f)"
        % float(volume or 0),
        abs(float(volume or 0) - 0.55) < 0.011,
    )

    # Возвращаем плееру настоящие play/pause: дальше проверки идут как раньше.
    await page.eval(
        "(() => {"
        " const v = document.getElementById('cinema-video');"
        " delete v.paused;"
        " delete v.play;"
        " delete v.pause;"
        " window.__fakePaused = undefined;"
        " return true;"
        "})()"
    )


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_url = page_socket(debug_port, port)
    report("цель CDP найдена")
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
        await check_ui(page)
        await check_viewer_bar(page)
    finally:
        await page.close()
    return failed == 0


def main() -> int:
    try:
        OUT.unlink()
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cinema_"))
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
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
