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
    pick_height,
    playlist_note,
    quality_label,
)

SOURCE_ID = "rutube"
TITLE = "Rutube"
NOTE = "фильмы и сериалы"

SEARCH_URL = "https://rutube.ru/api/search/video/"
OPTIONS_URL = "https://rutube.ru/api/play/options/{video}/"
# Плейлистов в открытом API Rutube нет (проверено: /api/search/playlist/ и
# /api/search/playlists/ отвечают 404, а /api/playlist/custom/ — 405), поэтому
# сериал собирается по названию: ищем базовое имя и склеиваем серии в ряд.
EPISODE_SEARCH_LIMIT = 50
EPISODE_LIMIT = 60
# Плейлист — это две серии и больше: одиночный ролик остаётся обычной карточкой.
PLAYLIST_MIN = 2
# Сколько групп-одиночек за поиск проверяем по названию: каждая проверка —
# отдельный запрос поиска серий, а выдача не должна ждать десяток таких.
PLAYLIST_CHECK_LIMIT = 2
# Идентификатор ролика Rutube — 32 шестнадцатеричных символа; проверка не даёт
# подставить в URL чужой путь (SSRF через id).
ID_RE = re.compile(r"^[0-9a-f]{32}$")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Длительность полного фильма/серии — 40 минут: не фильтр, а подсказка
# (фильтр «Без трейлеров (> 40 мин)» включает сам зритель в окне каталога).
FULL_DURATION = 2400
# Порядок выдачи Rutube (параметр sort в API): свежие и популярные.
SORT_API = {"fresh": "date", "views": "views"}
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
# Адреса балансера живут несколько часов: держим их пять минут, чтобы
# открытие карточки (варианты) и запуск плеера не дёргали API дважды.
_STREAM_CACHE = TTLCache(ttl=300.0, limit=64)
# Найденные серии сериала (по id ролика): поиск по названию — сеть, а карточка
# и переключатель серий спрашивают варианты дважды.
_EPISODES_CACHE = TTLCache(ttl=600.0, limit=64)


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
    kind = detect_kind(title, overview)
    # Просмотры Rutube отдаёт в `hits` (старые ответы — `view_count`).
    views = digits(raw.get("view_count"), 0) or digits(raw.get("hits"), 0)
    return {
        "source": SOURCE_ID,
        "id": video_id,
        "title": title,
        "year": _year(title),
        "note": "Rutube · " + ("сериал" if kind == "serial" else "фильм"),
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
        "published_ts": digits(raw.get("created_ts"), 0)
        or digits(raw.get("publication_ts"), 0),
        "views": views,
        "voice": detect_voice(title + " " + overview),
    }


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
        episodes = _episodes(str(rep.get("id") or ""), str(rep.get("title") or ""))
        parts = episodes or _playlist_parts(rows)
        if len(parts) < PLAYLIST_MIN:
            continue
        hidden.update(str(row.get("id") or "") for row in rows)
        hidden.update(str(row.get("id") or "") for row in parts)
        card = dict(rep)
        card["kind"] = "serial"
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
    карточками в выдаче остаются только ролики вне плейлиста.
    """
    cfg = options if isinstance(options, dict) else {}
    params: Dict[str, Any] = {"content_type": "video", "query": query}
    order = str(cfg.get("sort") or "").strip().lower()
    if order in SORT_API:
        params["sort"] = SORT_API[order]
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
    }
    _STREAM_CACHE.put(video, result)
    return result


def _episodes(video: str, title: str) -> List[Dict[str, Any]]:
    """Серии сериала на Rutube: поиск по базовому названию и порядок по номерам.

    Открытый API Rutube не отдаёт ни плейлистов, ни привязки ролика к сериалу,
    поэтому ряд серий собирается по названию: от названия отрезаются сезон,
    номер серии, год и служебные слова, а найденные ролики с тем же ключом
    сортируются по ``(сезон, серия)``. Одна серия — не сериал: ряд из одного
    ролика и дубли одной серии с разных каналов отбрасываются.
    """
    base = episode_base_title(title)
    if len(base) < 3:
        return []
    cached = _EPISODES_CACHE.get(video)
    if isinstance(cached, list):
        return cached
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
    if len(found) < 2:
        return []
    ordered = [found[key] for key in sorted(found)][:EPISODE_LIMIT]
    _EPISODES_CACHE.put(video, ordered)
    return ordered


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
    episodes = _episodes(video, str(data.get("title") or ""))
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
