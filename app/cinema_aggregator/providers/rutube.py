"""Rutube: поиск фильмов и HLS-поток через открытый API rutube.ru.

Почему Rutube первым
--------------------
Сайт и CDN доступны из России без VPN и не требуют ни токенов, ни обхода
защиты: поиск отдаёт JSON, а поток — обычный ``.m3u8`` с балансера
``bl.rutube.ru``. Как и в lampac, берём только полные фильмы: сериалы и
ролики отсекаются по длительности (меньше 40 минут — не фильм) и по словам
в названии («трейлер», «серия», «сборник»…).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple
from urllib.parse import urlencode

from ..errors import ProviderError
from ..net import fetch_json, http, text_of
from .common import TTLCache, hls_streams, pick_height, quality_label

SOURCE_ID = "rutube"
TITLE = "Rutube"
NOTE = "фильмы, без сериалов"
NEEDS_TOKEN = False
TOKEN_HINT = ""
HELP_URL = ""
GUIDE = ()
FILMS_ONLY = True

SEARCH_URL = "https://rutube.ru/api/search/video/"
OPTIONS_URL = "https://rutube.ru/api/play/options/{video}/"
# Идентификатор ролика Rutube — 32 шестнадцатеричных символа; проверка не даёт
# подставить в URL чужой путь (SSRF через id).
ID_RE = re.compile(r"^[0-9a-f]{32}$")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Минимальная длительность фильма: 40 минут (ролики и серии короче).
MIN_DURATION = 2400
SKIP_WORDS = (
    "трейлер",
    "тизер",
    "обзор",
    "реакция",
    "интервью",
    "сериал",
    "серия",
    "серии",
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


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Фильмы Rutube по названию: длительность, категория и слова-фильтры."""
    params = urlencode({"content_type": "video", "duration": "movie", "query": query})
    data = fetch_json(f"{SEARCH_URL}?{params}", what="Rutube")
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
        try:
            duration = int(raw.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        if duration < MIN_DURATION:
            continue
        title = str(raw.get("title") or "").strip()
        lowered = title.lower()
        if not title or any(word in lowered for word in SKIP_WORDS):
            continue
        category = raw.get("category") if isinstance(raw.get("category"), dict) else {}
        category_id = 0
        try:
            category_id = int(category.get("id") or 0)
        except (TypeError, ValueError):
            category_id = 0
        seen.add(video_id)
        meta = raw.get("movie_meta") if isinstance(raw.get("movie_meta"), dict) else {}
        items.append(
            {
                "source": SOURCE_ID,
                "id": video_id,
                "title": title,
                "year": _year(title),
                "note": "Rutube · фильм",
                "poster": str(raw.get("thumbnail_url") or ""),
                "duration": duration,
                "link": str(
                    raw.get("video_url") or f"https://rutube.ru/video/{video_id}/"
                ),
                # Описание и жанры Rutube отдаёт вместе с результатами поиска:
                # карточка каталога получает текст фильма без лишних запросов.
                "overview": _overview(raw),
                "genre": _genres(meta),
                "rating": _rating(meta),
                # Категория «Фильмы» (id 4) — небольшой бонус при сортировке.
                "category": category_id,
            }
        )
        if len(items) >= limit:
            break
    return items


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


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Качества Rutube из мастер-плейлиста: «Авто» и каждое разрешение.

    Если балансер отдаёт один поток (или мастер без ``RESOLUTION``), выбора
    нет — список пустой, и интерфейс не показывает селектор качества.
    """
    video = str(item_id or "").strip()
    if not ID_RE.match(video):
        raise ProviderError("Некорректная ссылка Rutube")
    streams = _load_streams(video).get("streams") or []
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


def play(
    item_id: str, options: Dict[str, Any], pick: str = "", quality: str = ""
) -> Dict[str, Any]:
    """Прямой HLS-поток ролика: выбранное разрешение или мастер («Авто»)."""
    video = str(item_id or "").strip()
    if not ID_RE.match(video):
        raise ProviderError("Некорректная ссылка Rutube")
    data = _load_streams(video)
    streams = data.get("streams") or []
    master = str(data.get("master") or "")
    height = pick_height(pick, quality)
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
