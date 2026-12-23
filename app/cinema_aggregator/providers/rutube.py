"""Rutube: поиск фильмов и сериалов и HLS-поток через открытый API rutube.ru.

Почему Rutube первым
--------------------
Сайт и CDN доступны из России без VPN и не требуют ни токенов, ни обхода
защиты: поиск отдаёт JSON, а поток — обычный ``.m3u8`` с балансера
``bl.rutube.ru``. Берём и фильмы, и сериалы (в том числе отдельные серии):
отсекаются только заведомый мусор в названии («трейлер», «обзор», «сборник»…),
а длительность ролика отдаётся карточке — её показывает интерфейс.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from ..errors import ProviderError
from ..net import fetch_json, http, text_of
from .common import (
    TTLCache,
    detect_kind,
    detect_voice,
    digits,
    episode_base_title,
    episode_number,
    hls_streams,
    kind_note,
    normalize_kind,
    pick_height,
    playlist_matches,
    playlist_note,
    playlist_season,
    quality_label,
    series_kind,
    series_key,
    unix_ts,
)

SOURCE_ID = "rutube"
TITLE = "Rutube"
NOTE = "фильмы и сериалы"

SEARCH_URL = "https://rutube.ru/api/search/video/"
OPTIONS_URL = "https://rutube.ru/api/play/options/{video}/"
# Подборки (плейлисты) канала: списка подборок в открытом API нет (проверено:
# /api/search/playlist/ и /api/search/playlists/ отвечают 404, а
# /api/playlist/custom/ — 405), зато страница профиля в разделе «Плейлисты» —
# готовый HTML со ссылками /plst/<id>/, а состав подборки отдаёт API.
PLAYLIST_PAGE_URL = "https://rutube.ru/video/person/{author}/playlists/"
PLAYLIST_API_URL = "https://rutube.ru/api/playlist/custom/{plst}/"
PLAYLIST_VIDEOS_URL = "https://rutube.ru/api/playlist/custom/{plst}/videos/"
# Сериал собирается по подборке автора ролика, а если подборки нет — по
# названию: ищется базовое имя и серии склеиваются в ряд.
EPISODE_SEARCH_LIMIT = 50
EPISODE_LIMIT = 60
# Подборок на странице профиля по 20: листаем не больше пяти страниц — дальше
# у канала сотни тематических подборок, и ради одного сериала это слишком долго.
PLAYLIST_PAGES = 5
# Страниц состава подборки (по 20 роликов): сериал в 60 серий — три страницы.
PLAYLIST_VIDEO_PAGES = 5
# Плейлист — это две серии и больше: одиночный ролик остаётся обычной карточкой.
PLAYLIST_MIN = 2
# Сколько групп-одиночек за поиск проверяем по названию: каждая проверка —
# отдельный запрос поиска серий, а выдача не должна ждать десяток таких.
PLAYLIST_CHECK_LIMIT = 2
# Идентификатор ролика Rutube — 32 шестнадцатеричных символа; проверка не даёт
# подставить в URL чужой путь (SSRF через id).
ID_RE = re.compile(r"^[0-9a-f]{32}$")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Пары «подборка — название» в HTML профиля: href="/plst/1652672/">Паук-Нуар …<.
# Пустая ссылка на превью названия не содержит и в пары не попадает.
PLAYLIST_PAIR_RE = re.compile(
    r'href="[^"]*/plst/(\d{1,12})/?"[^>]*>\s*([^<]{1,120}?)\s*<'
)
# Прямая ссылка на подборку: rutube.ru/plst/1652672/ (хвост ?…/#… не мешает).
PLAYLIST_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.)?rutube\.ru(?:/video)?/plst/(\d{1,12})/?(?:[?#].*)?$",
    re.IGNORECASE,
)
# id подборки и id автора (профиля) — числа; проверки не дают подставить в
# адрес чужой путь (SSRF через id).
PLAYLIST_ID_RE = re.compile(r"^\d{1,12}$")
AUTHOR_ID_RE = re.compile(r"^\d{1,15}$")
# Длительность полного фильма/серии — 40 минут: не фильтр, а подсказка
# (фильтр «Без трейлеров (> 40 мин)» включает сам зритель в окне каталога).
FULL_DURATION = 2400
# Порядок выдачи Rutube не сортирует: параметр sort в /api/search/video/
# площадка игнорирует (проверено живьём — date/views/rating дают одну и ту же
# выдачу), поэтому порядок задаёт каталог после сбора результатов.
SKIP_WORDS = (
    "трейлер",
    "тизер",
    "обзор",
    "реакция",
    "интервью",
    "сборник",
    "момент",
    "сцена",
    "фрагмент",
    "короткометраж",
    "документальн",
    "концерт",
    "клип",
)
STREAM_HEADERS = {"Referer": "https://rutube.ru/", "Origin": "https://rutube.ru"}

# --- Витрина каталога ------------------------------------------------------ #
# Разделы Rutube (id из ``https://rutube.ru/api/video/category/``): 4 —
# Фильмы, 5 — Сериалы, 7 — Мультфильмы, 41 — Аниме. Лента раздела (``/api/video/
# category/<id>/``) отдаёт свежие любительские ролики и шортсы (проверено
# живьём: на первой странице «Фильмов» полнометражных картин десяток на сотню
# записей), поэтому витрину собирает поиск по названию раздела: в выдаче —
# настоящие фильмы и сериалы с ``movie_meta`` (жанры), просмотрами и датой.
FEATURED_SHELVES: Dict[str, Tuple[int, str]] = {
    "movie": (4, "фильм"),
    "serial": (5, "сериал"),
    "cartoon": (7, "мультфильм"),
    "anime": (41, "аниме"),
}
# Пустой вид карточки в витрине значит «Фильмы»: полка по умолчанию.
FEATURED_DEFAULT_KIND = "movie"
# Десятилетия витрины: год начала → (первый год, последний год).
FEATURED_DECADES: Dict[str, Tuple[int, int]] = {
    "1980": (1980, 1989),
    "1990": (1990, 1999),
    "2000": (2000, 2009),
    "2010": (2010, 2019),
    "2020": (2020, 2029),
}
# Порог длительности витрины по полкам: полнометражный фильм — 40 минут,
# серия сериала, мультсериала или аниме — 10 минут. Шортсы и нарезки короче
# порога в витрину не попадают.
FEATURED_FLOOR: Dict[str, int] = {
    "movie": FULL_DURATION,
    "serial": 600,
    "cartoon": 600,
    "anime": 600,
}
# Потолок витрины: четыре полки дают до 357 уникальных карточек после склейки
# серий и плейлистов, поэтому больше 400 не просим — лишнее всё равно не
# набирается, а поиск Rutube отдаёт по 100 роликов на полку.
FEATURED_LIMIT_MAX = 400
# Год выпуска в скобках названия Rutube: «Троя (фильм, 2004)» → 2004. В
# названии бывает и другое четырёхзначное число («Бегущий по лезвию 2049»),
# поэтому сначала ищется год именно в скобках.
FEATURED_YEAR_RE = re.compile(r"\(\s*[^()]{0,40}?\b(19\d{2}|20\d{2})\s*\)")
# Кэш выдачи поиска раздела: ответ витрины сервис кэширует отдельно, а здесь
# лежат сырые результаты, чтобы фильтры по жанру и десятилетию не дёргали сеть.
_FEATURED_CACHE = TTLCache(ttl=900.0, limit=48)
# Адреса балансера живут несколько часов: держим их пять минут, чтобы
# открытие карточки (варианты) и запуск плеера не дёргали API дважды.
_STREAM_CACHE = TTLCache(ttl=300.0, limit=64)
# Найденные серии сериала (по id ролика): поиск по названию — сеть, а карточка
# и переключатель серий спрашивают варианты дважды.
_EPISODES_CACHE = TTLCache(ttl=600.0, limit=64)
# Подборки канала (по id автора): пары «id подборки — название» читаются из
# HTML профиля, а спрашиваются для каждой карточки сериала.
_PLAYLIST_CACHE = TTLCache(ttl=600.0, limit=32)
# Состав подборки (по id подборки): ролики сериала и их порядок.
_PLAYLIST_VIDEOS_CACHE = TTLCache(ttl=600.0, limit=32)


def _year(title: str) -> str:
    match = YEAR_RE.search(title or "")
    return match.group(1) if match else ""


def _overview(raw: Dict[str, Any]) -> str:
    """Описание ролика одной строкой (Rutube отдаёт готовый текст фильма)."""
    return " ".join(str(raw.get("description") or "").split())[:600]


def _genres(meta: Dict[str, Any]) -> str:
    """Жанры из ``movie_meta``: список или строка через запятую."""
    values = meta.get("genres")
    if isinstance(values, list):
        names = [str(value).strip() for value in values if str(value).strip()]
    else:
        names = [part.strip() for part in str(meta.get("genre") or "").split(",")]
    return ", ".join(name for name in names if name)


def _rating(meta: Dict[str, Any]) -> str:
    """Рейтинг Кинопоиска из ``movie_meta`` (8.5 → «8.5»)."""
    value = meta.get("kinopoisk_rating")
    if value in (None, "", 0):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{number:.1f}" if 0 < number <= 10 else ""


def _author_id(raw: Dict[str, Any]) -> str:
    """id автора ролика из ответа поиска или ``/api/play/options``."""
    author = raw.get("author") if isinstance(raw, dict) else None
    if not isinstance(author, dict):
        return ""
    value = str(author.get("id") or "").strip()
    return value if AUTHOR_ID_RE.match(value) else ""


def _item(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Строка каталога из результата поиска Rutube (сеть уже позади)."""
    video_id = str(raw.get("id") or "")
    title = str(raw.get("title") or "").strip()
    try:
        duration = int(raw.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    category = raw.get("category") if isinstance(raw.get("category"), dict) else {}
    category_id = digits(category.get("id"), 0)
    meta = raw.get("movie_meta") if isinstance(raw.get("movie_meta"), dict) else {}
    overview = _overview(raw)
    kind = detect_kind(title, overview, _genres(meta))
    # Просмотры Rutube отдаёт в `hits` (старые ответы — `view_count`).
    views = digits(raw.get("view_count"), 0) or digits(raw.get("hits"), 0)
    return {
        "source": SOURCE_ID,
        "id": video_id,
        "title": title,
        "year": _year(title),
        "note": "Rutube · " + kind_note(kind),
        "poster": str(raw.get("thumbnail_url") or ""),
        "duration": duration,
        "link": str(raw.get("video_url") or f"https://rutube.ru/video/{video_id}/"),
        # Описание и жанры Rutube отдаёт вместе с результатами поиска:
        # карточка каталога получает текст фильма без лишних запросов.
        "overview": overview,
        "genre": _genres(meta),
        "rating": _rating(meta),
        # Категория «Фильмы» (id 4) — небольшой бонус при сортировке.
        "category": category_id,
        # Метаданные карточки: вид, дата публикации, просмотры и озвучка.
        "kind": kind,
        # Rutube отдаёт дату ISO-строкой («2024-10-04T19:29:52») в `created_ts`:
        # unix_ts разбирает и её, и готовое число секунд.
        "published_ts": unix_ts(raw.get("publication_ts"))
        or unix_ts(raw.get("created_ts")),
        "views": views,
        "voice": detect_voice(title + " " + overview),
        # Автор ролика: по нему ищется подборка канала (нативный плейлист
        # Rutube), по ней сериал собирается целиком.
        "author_id": _author_id(raw),
    }


def _playlist_series(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Серии подборки: ``[{id, season, episode, title, duration}]``.

    Подборка сериала — нативный плейлист площадки: в ней лежат серии в
    порядке, который задал автор, и берётся весь состав целиком (в отличие от
    склейки по названию, где ролики разных каналов сравниваются ключами).
    Номер серии берётся из названия, а если его нет — порядковым номером
    ролика в подборке. Порядок серий — по ``(сезон, серия)``.
    """
    found: Dict[Tuple[int, int], Dict[str, Any]] = {}
    position = 0
    for row in rows:
        name = str(row.get("title") or "").strip()
        lowered = name.lower()
        if not name or any(word in lowered for word in SKIP_WORDS):
            continue
        ident = str(row.get("id") or "")
        if not ID_RE.match(ident):
            continue
        position += 1
        season, episode = episode_number(name)
        if episode <= 0:
            season, episode = 1, position
        key = (season or 1, episode)
        if key in found:
            continue
        found[key] = {
            "id": ident,
            "season": key[0],
            "episode": key[1],
            "title": name,
            "duration": digits(row.get("duration"), 0),
        }
    return [found[key] for key in sorted(found)][:EPISODE_LIMIT]


def _playlist_pairs(html: str) -> List[Tuple[str, str]]:
    """Пары «id подборки — название» из HTML страницы подборок канала."""
    pairs: List[Tuple[str, str]] = []
    for found in PLAYLIST_PAIR_RE.finditer(html or ""):
        ident = found.group(1)
        name = " ".join(found.group(2).split())
        if ident and name:
            pairs.append((ident, name))
    return pairs


def _channel_playlists(author_id: str) -> List[Tuple[str, str]]:
    """Подборки канала Rutube: ``[(id подборки, название), ...]`` (кэш 10 мин).

    Открытый API списка подборок не отдаёт, поэтому пары читаются из HTML
    профиля в разделе «Плейлисты» (страницы листаются по ``page-N``, но не
    больше :data:`PLAYLIST_PAGES`). Сбой сети — пустой список: сериал тогда
    собирается поиском по названию.
    """
    author = str(author_id or "").strip()
    if not AUTHOR_ID_RE.match(author):
        return []
    cached = _PLAYLIST_CACHE.get(author)
    if isinstance(cached, list):
        return cached
    base = PLAYLIST_PAGE_URL.format(author=author)
    pairs: List[Tuple[str, str]] = []
    seen = set()
    for page in range(1, PLAYLIST_PAGES + 1):
        url = base if page == 1 else f"{base}page-{page}/"
        try:
            status, _headers, body = http(url, timeout=15.0)
        except ProviderError:
            break
        if status != 200:
            break
        html = text_of(body)
        page_pairs = _playlist_pairs(html)
        if not page_pairs:
            break
        for ident, name in page_pairs:
            if ident in seen:
                continue
            seen.add(ident)
            pairs.append((ident, name))
        if not re.search(r"page-%d(?!\d)" % (page + 1), html):
            break
    if pairs:
        _PLAYLIST_CACHE.put(author, pairs)
    return pairs


def _playlist_videos(plst: str) -> List[Dict[str, Any]]:
    """Ролики подборки в порядке автора: ``[{id, title, duration}]`` (кэш 10 мин)."""
    ident = str(plst or "").strip()
    if not PLAYLIST_ID_RE.match(ident):
        return []
    cached = _PLAYLIST_VIDEOS_CACHE.get(ident)
    if isinstance(cached, list):
        return cached
    rows: List[Dict[str, Any]] = []
    for page in range(1, PLAYLIST_VIDEO_PAGES + 1):
        url = (
            f"{PLAYLIST_VIDEOS_URL.format(plst=ident)}?"
            + urlencode({"page": page, "format": "json"})
        )
        try:
            data = fetch_json(url, timeout=20.0, what="Rutube")
        except ProviderError:
            break
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list) or not results:
            break
        for raw in results:
            if not isinstance(raw, dict):
                continue
            row_id = str(raw.get("id") or "")
            name = str(raw.get("title") or "").strip()
            if not ID_RE.match(row_id) or not name:
                continue
            rows.append(
                {
                    "id": row_id,
                    "title": name,
                    "duration": digits(raw.get("duration"), 0),
                }
            )
        if len(rows) >= EPISODE_LIMIT or not data.get("has_next"):
            break
    rows = rows[:EPISODE_LIMIT]
    if rows:
        _PLAYLIST_VIDEOS_CACHE.put(ident, rows)
    return rows


def _playlist_for(author_id: str, title: str) -> str:
    """Подборка канала для ролика: id подборки с подходящим названием или ``""``.

    Название подборки («Экстраординарная (сериал, 2023)», «Кухня | 6 сезон»)
    сверяется с названием ролика без номера серии; если у подборки указан
    сезон, он должен совпадать с сезоном ролика.
    """
    season = episode_number(title)[0]
    for ident, name in _channel_playlists(author_id):
        if not playlist_matches(name, title):
            continue
        found = playlist_season(name)
        if found and season and found != season:
            continue
        return ident
    return ""


def _playlist_episodes(author_id: str, title: str) -> List[Dict[str, Any]]:
    """Серии из подборки канала автора ролика (нативный плейлист Rutube)."""
    plst = _playlist_for(author_id, title)
    if not plst:
        return []
    return _playlist_series(_playlist_videos(plst))


def _playlist_link(query: str) -> str:
    """``rutube.ru/plst/<id>/`` → id подборки; иначе пустая строка."""
    match = PLAYLIST_LINK_RE.match(str(query or "").strip())
    return match.group(1) if match else ""


def _playlist_card(plst: str) -> List[Dict[str, Any]]:
    """Карточка сериала по прямой ссылке ``rutube.ru/plst/<id>/``.

    Состав подборки запоминается под id первой серии: тогда карточка и
    переключатель серий получают весь ряд сразу, без разбора ссылки заново.
    """
    data = fetch_json(
        f"{PLAYLIST_API_URL.format(plst=plst)}?format=json", what="Rutube"
    )
    if not isinstance(data, dict) or not data.get("id"):
        raise ProviderError("Rutube не отдал подборку: ссылка устарела или закрыта")
    parts = _playlist_series(_playlist_videos(plst))
    if not parts:
        raise ProviderError("В подборке Rutube нет серий")
    first = parts[0]
    title = str(data.get("title") or "").strip() or first["title"]
    overview = " ".join(str(data.get("description") or "").split())[:600]
    card: Dict[str, Any] = {
        "source": SOURCE_ID,
        "id": first["id"],
        "title": title,
        "year": _year(title),
        "note": playlist_note(len(parts)),
        "poster": str(data.get("thumbnail_url") or ""),
        "duration": digits(first.get("duration"), 0),
        "link": f"https://rutube.ru/plst/{plst}/",
        "overview": overview,
        "genre": "",
        "rating": "",
        # Категория подборке неизвестна: бонус сортировки не даётся.
        "category": 0,
        "kind": series_kind(title, overview),
        "published_ts": 0,
        "views": 0,
        "voice": detect_voice(title + " " + overview),
        "playlist": True,
        "episodes": len(parts),
        "parts": parts,
    }
    _EPISODES_CACHE.put(first["id"], parts)
    return [card]


def _playlist_parts(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Серии ряда из выдачи: ``[{id, season, episode, title, duration}]``."""
    parts: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for item in rows:
        title = str(item.get("title") or "")
        season, episode = episode_number(title)
        if episode <= 0:
            continue
        key = (season or 1, episode)
        if key in parts:
            continue
        parts[key] = {
            "id": str(item.get("id") or ""),
            "season": key[0],
            "episode": key[1],
            "title": title,
            "duration": digits(item.get("duration"), 0),
        }
    return [parts[key] for key in sorted(parts)]


def _playlist_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Сворачивает серии одного ряда в карточку-плейлист.

    Ролик с номером серии остаётся в выдаче отдельной карточкой только тогда,
    когда он ни в один плейлист не попал. Серии одного ряда (две и больше)
    из выдачи убираются, а вместо них появляется одна карточка с ``playlist``,
    ``episodes``, ``parts`` и подписью «Плейлист · N серий».
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        title = str(item.get("title") or "")
        _season, episode = episode_number(title)
        if episode <= 0:
            continue
        base = episode_base_title(title)
        if len(base) < 3:
            continue
        groups.setdefault(base, []).append(item)
    hidden = set()
    cards: List[Dict[str, Any]] = []
    checked = 0
    for base in sorted(groups, key=lambda key: (-len(groups[key]), key)):
        rows = groups[base]
        if len(rows) < PLAYLIST_MIN:
            if checked >= PLAYLIST_CHECK_LIMIT:
                continue
            checked += 1
        rep = rows[0]
        episodes = _episodes(
            str(rep.get("id") or ""),
            str(rep.get("title") or ""),
            str(rep.get("author_id") or ""),
        )
        parts = episodes or _playlist_parts(rows)
        if len(parts) < PLAYLIST_MIN:
            continue
        hidden.update(str(row.get("id") or "") for row in rows)
        hidden.update(str(row.get("id") or "") for row in parts)
        card = dict(rep)
        card["kind"] = series_kind(
            str(rep.get("title") or ""),
            str(rep.get("overview") or ""),
            str(rep.get("genre") or ""),
        )
        card["playlist"] = True
        card["episodes"] = len(parts)
        card["note"] = playlist_note(len(parts))
        card["parts"] = parts[:EPISODE_LIMIT]
        cards.append(card)
    if not cards:
        return list(items)
    by_id = {str(card.get("id") or ""): card for card in cards}
    result: List[Dict[str, Any]] = []
    shown = set()
    for item in items:
        ident = str(item.get("id") or "")
        if ident not in hidden:
            result.append(item)
            continue
        card = by_id.get(ident)
        if card is not None and ident not in shown:
            shown.add(ident)
            result.append(card)
    for ident, card in by_id.items():
        if ident not in shown:
            result.append(card)
    return result


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Фильмы и сериалы Rutube по названию: без мусорных роликов в названии.

    Серии одного сериала сворачиваются в одну карточку-плейлист: отдельными
    карточками в выдаче остаются только ролики вне плейлиста. Порядок выдачи
    здесь не задаётся: параметр ``options`` нужен для общего интерфейса
    провайдеров, а сортирует каталог после сбора результатов.

    Вместо названия можно вставить ссылку на подборку Rutube
    (``rutube.ru/plst/<id>/``): тогда выдача — одна карточка сериала со всеми
    сериями подборки.
    """
    plst = _playlist_link(query)
    if plst:
        return _playlist_card(plst)
    params: Dict[str, Any] = {"content_type": "video", "query": query}
    data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", what="Rutube")
    results = data.get("results") if isinstance(data, dict) else None
    items: List[Dict[str, Any]] = []
    seen = set()
    for raw in results or []:
        if not isinstance(raw, dict):
            continue
        video_id = str(raw.get("id") or "")
        if not ID_RE.match(video_id) or video_id in seen:
            continue
        if raw.get("is_livestream") or raw.get("is_audio") or raw.get("is_deleted"):
            continue
        title = str(raw.get("title") or "").strip()
        lowered = title.lower()
        if not title or any(word in lowered for word in SKIP_WORDS):
            continue
        seen.add(video_id)
        items.append(_item(raw))
        if len(items) >= limit:
            break
    return _playlist_items(items)


def _card_year(title: str) -> str:
    """Год выпуска из названия Rutube: «Троя (фильм, 2004)» → «2004»."""
    match = FEATURED_YEAR_RE.search(str(title or ""))
    if match:
        return match.group(1)
    return _year(title)


def _genre_key(value: Any = "") -> str:
    """Жанр для сравнения: строчными, «ё» → «е», без лишних пробелов."""
    text = str(value or "").replace("ё", "е").replace("Ё", "Е")
    return " ".join(text.split()).lower()


def _genre_match(genres: Any, wanted: str) -> bool:
    """Есть ли жанр ``wanted`` среди жанров карточки («Боевик, Комедия»)."""
    key = _genre_key(wanted)
    if not key:
        return True
    names = [_genre_key(part) for part in str(genres or "").split(",")]
    return key in [name for name in names if name]


def _featured_rows(word: str, category: int) -> List[Dict[str, Any]]:
    """Сырые результаты поиска раздела Rutube (кэш 15 минут).

    Поиск по названию раздела (``query=фильм&category=4``) — единственный
    способ получить от Rutube настоящие фильмы и сериалы: лента раздела
    состоит из любительских роликов, а в выдаче поиска есть ``movie_meta``
    с жанрами, просмотры и дата публикации.
    """
    key = f"{category}|{word}"
    cached = _FEATURED_CACHE.get(key)
    if isinstance(cached, list):
        return cached
    params = {"content_type": "video", "query": word, "category": category}
    data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", what="Rutube")
    results = data.get("results") if isinstance(data, dict) else None
    rows = [raw for raw in results or [] if isinstance(raw, dict)]
    _FEATURED_CACHE.put(key, rows)
    return rows


def _featured_cards(word: str, category: int, kind: str) -> List[Dict[str, Any]]:
    """Карточки витрины одной полки: без мусора, шортсов и повторов.

    Вид карточки задаёт полка (в поиске по слову «фильм» попадаются и
    сериалы), рейтинг Кинопоиска в витрину не попадает, а повторы одного
    фильма у разных каналов склеиваются по «название без года + год».
    """
    floor = FEATURED_FLOOR.get(kind, 600)
    cards: List[Dict[str, Any]] = []
    seen = set()
    for raw in _featured_rows(word, category):
        video_id = str(raw.get("id") or "")
        if not ID_RE.match(video_id) or video_id in seen:
            continue
        if raw.get("is_livestream") or raw.get("is_audio") or raw.get("is_deleted"):
            continue
        if raw.get("is_adult"):
            continue
        title = str(raw.get("title") or "").strip()
        lowered = title.lower()
        if not title or any(skip in lowered for skip in SKIP_WORDS):
            continue
        if digits(raw.get("duration"), 0) < floor:
            continue
        # На полке фильмов не место сериям и выпускам шоу: «Камеди Клаб,
        # 11 сезон, 28 выпуск» поиск отдаёт по слову «фильм», но это не фильм.
        if kind == "movie" and episode_number(title)[1] > 0:
            continue
        item = _item(raw)
        item["kind"] = kind
        item["note"] = "Rutube · " + kind_note(kind)
        item["rating"] = ""
        item["year"] = _card_year(title) or str(item.get("year") or "")
        key = f"{episode_base_title(title)}|{item.get('year') or ''}"
        if key.strip("|") and key in seen:
            continue
        seen.add(key)
        seen.add(video_id)
        cards.append(item)
    return cards


def _featured_fold(cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Серии одного сериала из выдачи витрины → одна карточка-плейлист.

    Сетевых запросов здесь нет: в карточку попадают те серии, что уже пришли
    из поиска, — витрина не должна ждать подборки каналов.
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for card in cards:
        title = str(card.get("title") or "")
        _season, episode = episode_number(title)
        if episode <= 0:
            continue
        # Ключ — название сериала до номера серии: название эпизода в него не
        # входит («Джентльмены 1 сезон 1 серия «Изысканная агрессия»» и вторая
        # серия того же сериала дают один ключ «джентльмены»).
        base = series_key(title)
        if len(base) < 3:
            continue
        groups.setdefault(base, []).append(card)
    hidden = set()
    folded: Dict[str, Dict[str, Any]] = {}
    for base in sorted(groups):
        rows = groups[base]
        if len(rows) < PLAYLIST_MIN:
            continue
        parts = _playlist_parts(rows)
        if len(parts) < PLAYLIST_MIN:
            continue
        rep = max(rows, key=lambda row: digits(row.get("views"), 0))
        ident = str(rep.get("id") or "")
        card = dict(rep)
        card["kind"] = series_kind(
            str(rep.get("title") or ""),
            str(rep.get("overview") or ""),
            str(rep.get("genre") or ""),
        )
        card["playlist"] = True
        card["episodes"] = len(parts)
        card["note"] = playlist_note(len(parts))
        card["parts"] = parts[:EPISODE_LIMIT]
        folded[ident] = card
        hidden.update(str(row.get("id") or "") for row in rows)
    if not folded:
        return list(cards)
    result: List[Dict[str, Any]] = []
    shown = set()
    for card in cards:
        ident = str(card.get("id") or "")
        if ident not in hidden:
            result.append(card)
            continue
        if ident in folded and ident not in shown:
            shown.add(ident)
            result.append(folded[ident])
    return result


def featured(
    mode: str = "popular",
    decade: str = "",
    genre: str = "",
    kind: str = "",
    limit: int = 100,
    options: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Витрина Rutube: полки каталога с сортировкой по просмотрам или новизне.

    ``mode``: ``popular`` — по просмотрам (``hits``), ``new`` — по году
    выпуска; ``decade``: «1980»/«1990»/«2000»/«2010»/«2020» — уходит в запрос
    поиска («фильм 1990») и фильтром по году карточки; ``genre``: русское
    название жанра строчными («комедия», «боевик») — тоже слово запроса и
    уточняется по ``movie_meta.genres``; ``kind``: полка каталога
    (``movie``/``serial``/``cartoon``/``anime``), пусто — все полки сразу;
    ``limit``: сколько карточек вернуть (по умолчанию 100, потолок
    ``FEATURED_LIMIT_MAX`` — все четыре полки после склейки).

    Рейтинг Кинопоиска в карточку витрины не попадает: его площадка отдаёт
    только в ``movie_meta``, а в каталоге рейтингов нет.
    """
    order = str(mode or "").strip().lower()
    if order not in ("popular", "new"):
        order = "popular"
    shelf_kind = normalize_kind(kind)
    decade_key = str(decade or "").strip()
    decades = FEATURED_DECADES.get(decade_key)
    if not decades:
        decade_key = ""
    genre_key = _genre_key(genre)[:32]
    try:
        cap = max(1, min(int(limit or 100), FEATURED_LIMIT_MAX))
    except (TypeError, ValueError):
        cap = 100
    shelves = [shelf_kind] if shelf_kind else list(FEATURED_SHELVES)
    cards: List[Dict[str, Any]] = []
    for name in shelves:
        category, word = FEATURED_SHELVES[name]
        # Десятилетие уходит в запрос поиска («фильм 1990»): так Rutube отдаёт
        # фильмы 1990-х (проверено живьём — 73-89 карточек в декаде на сотню
        # результатов), а поиск по одному слову «фильм» — лишь 2-3.
        query_word = genre_key or word
        if decade_key:
            query_word = f"{query_word} {decade_key}"
        cards.extend(_featured_cards(query_word, category, name))
    if genre_key:
        cards = [card for card in cards if _genre_match(card.get("genre"), genre_key)]
    if decades:
        low, high = decades
        cards = [card for card in cards if low <= digits(card.get("year"), 0) <= high]
    cards = _featured_fold(cards)
    if order == "new":
        # Новинки: сначала свежие по году выпуска, а внутри года — популярные:
        # иначе верх витрины занимают свежезалитые серии с десятком просмотров.
        cards.sort(
            key=lambda card: (
                -digits(card.get("year"), 0),
                -digits(card.get("views"), 0),
                -digits(card.get("published_ts"), 0),
            )
        )
    else:
        cards.sort(
            key=lambda card: (
                -digits(card.get("views"), 0),
                -digits(card.get("year"), 0),
            )
        )
    return cards[:cap]


def _load_streams(video: str) -> Dict[str, Any]:
    """Потоки ролика: ``{master, streams, title}`` (кэш 5 минут).

    ``video_balancer.m3u8`` — мастер-плейлист Rutube: в нём перечислены
    дочерние потоки с ``RESOLUTION=WxH``. Разбор даёт выбор качества
    (1080p, 720p, 480p…), сам мастер остаётся вариантом «Авто».
    """
    cached = _STREAM_CACHE.get(video)
    if isinstance(cached, dict):
        return cached
    url = (
        OPTIONS_URL.format(video=video)
        + "?no_404=true&referer=&pver=v2&client=wdp"
    )
    data = fetch_json(
        url,
        headers={"Referer": f"https://rutube.ru/video/{video}/"},
        what="Rutube",
    )
    balancer = data.get("video_balancer") if isinstance(data, dict) else None
    if not isinstance(balancer, dict):
        raise ProviderError("Rutube не отдал поток: видео удалено или закрыто")
    master = str(balancer.get("m3u8") or balancer.get("default") or "").strip()
    if not master.startswith(("http://", "https://")):
        raise ProviderError("Rutube не отдал ссылку на поток")
    streams: List[Tuple[int, str]] = []
    try:
        status, _, body = http(master, headers=dict(STREAM_HEADERS), timeout=10)
        if status == 200:
            streams = hls_streams(text_of(body), master)
    except ProviderError:
        streams = []
    result = {
        "master": master,
        "streams": streams,
        "title": str(data.get("title") or ""),
        # Автор ролика: по нему ищется подборка канала (сериал целиком).
        "author_id": _author_id(data if isinstance(data, dict) else {}),
    }
    _STREAM_CACHE.put(video, result)
    return result


def _episodes(video: str, title: str, author_id: str = "") -> List[Dict[str, Any]]:
    """Серии сериала на Rutube: подборка автора, иначе поиск по базовому названию.

    Сначала берётся нативный плейлист Rutube — подборка канала автора ролика:
    подборка ищется по названию ролика, а её состав даёт весь ряд серий в
    порядке автора. Если подборки нет или серий в ней меньше двух, работает
    старый путь: поиск по базовому названию и склейка по номерам. Одна
    серия — не сериал.
    """
    base = episode_base_title(title)
    if len(base) < 3:
        return []
    cached = _EPISODES_CACHE.get(video)
    if isinstance(cached, list):
        return cached
    found = _playlist_episodes(author_id, title)
    if len(found) < 2:
        found = _search_episodes(base)
    if len(found) < 2:
        return []
    ordered = found[:EPISODE_LIMIT]
    _EPISODES_CACHE.put(video, ordered)
    return ordered


def _search_episodes(base: str) -> List[Dict[str, Any]]:
    """Запасной путь: серии ищутся по базовому названию и склеиваются по номерам.

    Ролики с тем же базовым названием сортируются по ``(сезон, серия)``;
    дубли одной серии с разных каналов отбрасываются.
    """
    params = {"query": base, "limit": EPISODE_SEARCH_LIMIT}
    try:
        data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", what="Rutube")
    except ProviderError:
        return []
    results = data.get("results") if isinstance(data, dict) else None
    found: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for raw in results if isinstance(results, list) else []:
        if not isinstance(raw, dict):
            continue
        ident = str(raw.get("id") or "")
        if not ID_RE.match(ident):
            continue
        if raw.get("is_livestream") or raw.get("is_audio") or raw.get("is_deleted"):
            continue
        name = str(raw.get("title") or "").strip()
        lowered = name.lower()
        if not name or any(word in lowered for word in SKIP_WORDS):
            continue
        if episode_base_title(name) != base:
            continue
        season, episode = episode_number(name)
        if episode <= 0:
            continue
        key = (season or 1, episode)
        if key in found:
            # Одна и та же серия у разных каналов: первую (лучше совпавшую
            # с запросом по длительности) оставляем, остальные не дублируем.
            continue
        found[key] = {
            "id": ident,
            "season": key[0],
            "episode": key[1],
            "title": name,
            "duration": digits(raw.get("duration"), 0),
        }
    return [found[key] for key in sorted(found)]


def _episode_qualities(episodes: List[Dict[str, Any]]) -> List[int]:
    """Разрешения серий сериала: ``[1080, 720, ...]`` (от большего к меньшему).

    Набор разрешений у серий одного сериала одинаковый, поэтому спрашиваем
    первую серию: один запрос к API и мастер-плейлисту (оба кэшируются), а не
    шесть десятков запросов на каждую серию — открытие карточки не ждёт сеть.
    Не удалось узнать — пустой список: у серий останется только «Авто».
    """
    for row in episodes[:1]:
        ident = str(row.get("id") or "")
        if not ID_RE.match(ident):
            return []
        try:
            data = _load_streams(ident)
        except ProviderError:
            return []
        return [
            height
            for height, _link in (data.get("streams") or [])
            if quality_label(height)
        ]
    return []


def _episode_rows(
    episodes: List[Dict[str, Any]], heights: Optional[List[int]] = None
) -> List[Dict[str, Any]]:
    """Строки вариантов для серий: серия × качество.

    На серию приходится строка «Авто» (мастер-плейлист, высота 0) и по строке
    на каждое разрешение мастера: селектор качества доступен и внутри сериала.
    Разрешения неизвестны (``heights`` пуст) — у серии только «Авто».
    """
    rows: List[Dict[str, Any]] = []
    for row in episodes:
        # e:сезон:серия:id_ролика:q:высота — высота 0 значит «Авто».
        base = f"e:{row['season']}:{row['episode']}:{row['id']}"
        title = str(row.get("title") or "")[:160]
        duration = digits(row.get("duration"), 0)
        rows.append(
            {
                "pick": f"{base}:q:0",
                "voice": "",
                "season": row["season"],
                "episode": row["episode"],
                "quality": "Авто",
                "kind": "hls",
                # Название и длительность серии — для списка серий в деталях.
                "title": title,
                "duration": duration,
            }
        )
        for height in heights or []:
            label = quality_label(height)
            if not label:
                continue
            rows.append(
                {
                    "pick": f"{base}:q:{height}",
                    "voice": "",
                    "season": row["season"],
                    "episode": row["episode"],
                    "quality": label,
                    "kind": "hls",
                    "title": title,
                    "duration": duration,
                }
            )
    return rows


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Rutube: серии сериала или качества ролика из мастер-плейлиста.

    Для сериала (ряд из двух и более серий) отдаётся список «серия × качество»:
    интерфейс показывает селектор серии и сам включает следующую по окончании,
    а качество выбирается и внутри сериала. Для одиночного ролика список —
    «Авто» и каждое разрешение мастера; если балансер отдаёт один поток,
    выбора нет и список пустой.
    """
    video = str(item_id or "").strip()
    if not ID_RE.match(video):
        raise ProviderError("Некорректная ссылка Rutube")
    data = _load_streams(video)
    episodes = _episodes(
        video,
        str(data.get("title") or ""),
        str(data.get("author_id") or ""),
    )
    if len(episodes) >= 2:
        return _episode_rows(episodes, _episode_qualities(episodes))
    streams = data.get("streams") or []
    if len(streams) < 2:
        return []
    rows: List[Dict[str, Any]] = [
        {
            "pick": "q:auto",
            "voice": "",
            "season": 0,
            "episode": 0,
            "quality": "Авто",
            "kind": "hls",
        }
    ]
    for height, _link in streams:
        label = quality_label(height)
        if not label:
            continue
        rows.append(
            {
                "pick": f"q:{height}",
                "voice": "",
                "season": 0,
                "episode": 0,
                "quality": label,
                "kind": "hls",
            }
        )
    return rows if len(rows) >= 2 else []


def _pick_video(pick: str) -> Tuple[str, str]:
    """Разбор выбора: ``e:сезон:серия:id:q:высота`` → ``(id, "q:высота")``.

    Пустая строка вместо id значит, что выбор не про серию: ролик берётся из
    ``item_id``, а качество — из самого выбора (``q:1080`` / ``q:auto``).
    """
    text = str(pick or "").strip()
    kind, _, rest = text.partition(":")
    if kind != "e":
        return "", text
    parts = rest.split(":")
    if len(parts) >= 3 and ID_RE.match(parts[2]):
        height = parts[4] if len(parts) > 4 and parts[3] == "q" else ""
        return parts[2], (f"q:{height}" if height else "")
    return "", ""


def play(
    item_id: str, options: Dict[str, Any], pick: str = "", quality: str = ""
) -> Dict[str, Any]:
    """Прямой HLS-поток ролика: серия из выбора, разрешение или мастер («Авто»)."""
    video = str(item_id or "").strip()
    wanted = str(pick or "")
    episode_video, quality_pick = _pick_video(wanted)
    if episode_video:
        video = episode_video
        wanted = quality_pick
    if not ID_RE.match(video):
        raise ProviderError("Некорректная ссылка Rutube")
    data = _load_streams(video)
    streams = data.get("streams") or []
    master = str(data.get("master") or "")
    height = pick_height(wanted, quality)
    url = master
    if height > 0 and streams:
        found = next((link for value, link in streams if value == height), "")
        if not found:
            # Выбранного разрешения нет — берём ближайшее не выше запрошенного.
            below = [row for row in streams if row[0] <= height]
            found = (below[0] if below else streams[0])[1]
        url = found
    if not url.startswith(("http://", "https://")):
        raise ProviderError("Rutube не отдал ссылку на поток")
    return {
        "url": url,
        "kind": "hls",
        "title": str(data.get("title") or ""),
        "headers": dict(STREAM_HEADERS),
    }
