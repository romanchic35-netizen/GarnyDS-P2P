"""VK Видео: анонимный токен, поиск фильмов и прямые mp4-ссылки.

VK не отдаёт каталог без токена, но для поиска и просмотра достаточно
анонимного токена приложения VK Видео (``act=get_anonym_token``): параметры
приложения те же, что использует lampac. Токен живёт около суток, поэтому его
держим в памяти процесса и обновляем заранее (за час до конца).

Важная особенность потока VK: ссылки ``mp4_*`` привязаны к IP зрителя
(``srcIp=...``) и живут около двух суток. Сервер комнаты раздаёт поток через
свой прокси, поэтому IP совпадает и подпись работает у всех участников.
Если поиск был давно, ``video.get`` заново запрашивает свежие ссылки по
идентификатору ``owner_id`` + ``video_id``.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from ..errors import ProviderError
from ..net import fetch_json
from .common import (
    TTLCache,
    detect_kind,
    detect_voice,
    digits,
    episode_base_title,
    episode_number,
    kind_note,
    pick_height,
    playlist_matches,
    playlist_note,
    playlist_season,
    quality_label,
    series_kind,
    unix_ts,
)

SOURCE_ID = "vk"
TITLE = "VK Видео"
NOTE = "фильмы и сериалы"

TOKEN_URL = "https://login.vk.com/?act=get_anonym_token"
SEARCH_URL = "https://api.vkvideo.ru/method/catalog.getVideoSearchWeb2"
VIDEO_URL = "https://api.vkvideo.ru/method/video.get"
ALBUMS_URL = "https://api.vkvideo.ru/method/video.getAlbums"
API_VERSION = "5.264"
# Сериал на VK — это альбом (плейлист) владельца: берём его ролики, а если
# альбома нет — ищем по базовому названию и склеиваем серии по номерам.
EPISODE_LIMIT = 60
EPISODE_SEARCH_COUNT = 50
# Сколько роликов просим у поиска VK: одна страница выдачи, а после отсева
# мусора и сворачивания серий в плейлисты карточек остаётся меньше, чем
# роликов (каталог показывает до 60 карточек на источник).
SEARCH_COUNT = 100
# Альбомы владельца отдаются по 100 за страницу: у больших каналов (у СТС их
# 479) альбом ищется перебором названий, поэтому страниц листаем не больше
# пяти — дальше поиск по названию быстрее.
ALBUM_PAGE_SIZE = 100
ALBUM_PAGES = 5
# Плейлист — это две серии и больше: одиночный ролик остаётся обычной карточкой.
PLAYLIST_MIN = 2
# Сколько групп-одиночек за поиск проверяем по названию: каждая проверка —
# это запрос video.get и поиска серий, а выдача не должна ждать десяток таких.
PLAYLIST_CHECK_LIMIT = 2
# Приложение VK Видео (веб): анонимный токен выдаётся без входа в аккаунт.
CLIENT_ID = "52461373"
CLIENT_SECRET = "o557NLIkAErNhakXrQ7A"
APP_ID = "6287487"
SCOPE = "audio,offline,direct,friends,groups,photos,status,video,wall,email,market"
PAGE_HEADERS = {
    "Origin": "https://vkvideo.ru",
    "Referer": "https://vkvideo.ru/",
    "Content-Type": "application/x-www-form-urlencoded",
}
STREAM_HEADERS = {"Referer": "https://vkvideo.ru/", "Origin": "https://vkvideo.ru"}
# Идентификатор каталога: «owner_id» + «_» + «video_id» (owner бывает < 0).
ID_RE = re.compile(r"^-?\d{1,20}_\d{1,20}$")
# Прямая ссылка на плейлист: vkvideo.ru/playlist/<owner>_<album> — так её
# отдаёт ``share_url`` альбома.
PLAYLIST_LINK_RE = re.compile(
    r"^(?:https?://)?(?:m\.)?(?:vkvideo\.ru|vk\.com|vk\.ru)/playlist/"
    r"(-?\d{1,20})_(\d{1,20})/?(?:[?#].*)?$",
    re.IGNORECASE,
)
QUALITY_ORDER = ("mp4_1080", "mp4_720", "mp4_480", "mp4_360", "mp4_240", "mp4_144")
# Ключи качества в ``files``: ``mp4_1080`` (веб), ``url1080`` (старый API) и
# ``video_1080`` (приложение). Остальные поля (``hls``, ``dash_*``) — не разрешения.
QUALITY_KEY_RE = re.compile(r"^(?:mp4_|url|video_)(\d{3,4})$")
# Ссылки ``video.get`` живут двое суток, но зависят от IP: держим их пять минут,
# чтобы карточка фильма (варианты) и запуск плеера не запрашивали их дважды.
_VIDEO_CACHE = TTLCache(ttl=300.0, limit=64)
# Ряды серий по id ролика: карточка и переключатель серий спрашивают варианты
# дважды, а поиск серий — это отдельные сетевые запросы.
_EPISODES_CACHE = TTLCache(ttl=600.0, limit=64)
# Альбомы владельца (по owner_id): список «id — название» — это до пяти
# запросов video.getAlbums, а нужен он каждой карточке сериала.
_ALBUMS_CACHE = TTLCache(ttl=600.0, limit=32)
# Длительность полного фильма/серии — 40 минут: подсказка для интерфейса,
# фильтр «Без трейлеров (> 40 мин)» включает сам зритель.
FULL_DURATION = 2400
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
    "клип",
)
POSTER_WIDTH = 400
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


class _TokenKeeper:
    """Анонимный токен VK: один на процесс, обновляется до истечения."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token = ""
        self._expires = 0.0

    def token(self, options: Dict[str, Any]) -> str:
        with self._lock:
            now = time.time()
            if self._token and now < self._expires:
                return self._token
            form = urlencode(
                {
                    "client_id": str(options.get("vk_client_id") or CLIENT_ID),
                    "client_secret": str(options.get("vk_client_secret") or CLIENT_SECRET),
                    "app_id": str(options.get("vk_app_id") or APP_ID),
                    "device_id": "1",
                    "scope": SCOPE,
                }
            ).encode("utf-8")
            data = fetch_json(
                TOKEN_URL,
                data=form,
                method="POST",
                headers=PAGE_HEADERS,
                what="VK Видео",
            )
            payload = data.get("data") if isinstance(data, dict) else None
            token = str((payload or {}).get("access_token") or "")
            if len(token) < 20:
                raise ProviderError("VK Видео не выдал анонимный токен")
            try:
                expires = float((payload or {}).get("expires") or 0)
            except (TypeError, ValueError):
                expires = 0.0
            if expires <= now:
                expires = now + 1800.0
            # Обновляем заранее: за час до конца токен уже не используем.
            self._token = token
            self._expires = max(now + 60.0, expires - 3600.0)
            return self._token


_TOKENS = _TokenKeeper()


def _year(title: str) -> str:
    match = YEAR_RE.search(title or "")
    return match.group(1) if match else ""


def _stream_from_files(files: Any) -> Tuple[str, str]:
    """Лучший поток из ``files``: сначала mp4 (его играет любое <video>)."""
    if not isinstance(files, dict):
        return "", ""
    for quality in QUALITY_ORDER:
        value = files.get(quality)
        if isinstance(value, dict):
            value = value.get("url")
        url = str(value or "").strip()
        if url.startswith(("http://", "https://")):
            return url, "video"
    for key in ("hls", "hls_fmp4"):
        value = files.get(key)
        if isinstance(value, dict):
            value = value.get("url")
        url = str(value or "").strip()
        if url.startswith(("http://", "https://")):
            return url, "hls"
    return "", ""


def _quality_urls(files: Any) -> List[Tuple[int, str]]:
    """mp4-потоки VK по разрешениям: ``[(1080, url), ...]`` от большего к меньшему.

    VK кладёт в ``files`` отдельные ссылки на каждое разрешение
    (``mp4_1080``, ``mp4_720``…), поэтому качество выбирается без HLS.
    """
    if not isinstance(files, dict):
        return []
    found: Dict[int, str] = {}
    for key, value in files.items():
        match = QUALITY_KEY_RE.match(str(key or "").strip().lower())
        if not match:
            continue
        if isinstance(value, dict):
            value = value.get("url")
        url = str(value or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        height = digits(match.group(1), 0)
        if height > 0 and height not in found:
            found[height] = url
    return sorted(found.items(), key=lambda row: -row[0])


def _poster(video: Dict[str, Any]) -> str:
    """Афиша, ближайшая к 400 px по ширине: превью 130 px в списке мылятся."""
    images = video.get("image")
    best = ""
    best_delta = None
    for image in images if isinstance(images, list) else []:
        if not isinstance(image, dict):
            continue
        url = str(image.get("url") or "")
        if not url.startswith(("http://", "https://")):
            continue
        try:
            width = int(image.get("width") or 0)
        except (TypeError, ValueError):
            width = 0
        delta = abs(width - POSTER_WIDTH) if width else POSTER_WIDTH
        if best_delta is None or delta < best_delta:
            best, best_delta = url, delta
    return best


# Описание ролика ВК — необязательное поле с «вики-разметкой» ссылок и
# рекламными призывами; разбираем его аккуратно, чтобы в карточку попал
# только текст фильма.
VK_LINK_RE = re.compile(r"\[([^\]|]+)\|([^\]]+)\]")
VK_GENRE_RE = re.compile(r"жанр[ы]?\s*[:\-–—]\s*([^\n]+)", re.IGNORECASE)
VK_DESCRIPTION_RE = re.compile(r"описание\s*[:\-–—]\s*(.+)", re.IGNORECASE | re.DOTALL)
VK_NOISE_WORDS = (
    "подписывайся",
    "подпишись",
    "ссылка на группу",
    "vk.com",
    "vkvideo",
    "смотреть онлайн",
)


def _vk_genre(text: str) -> str:
    """Жанр из описания ролика: «Жанр: фантастика, боевик»."""
    match = VK_GENRE_RE.search(text or "")
    if not match:
        return ""
    value = " ".join(match.group(1).split()).strip(" .,;:-–—")
    return value[:60]


def _vk_overview(text: str) -> str:
    """Описание фильма из описания ролика: после «Описание:» или остаток."""
    raw = VK_LINK_RE.sub(lambda found: found.group(2), str(text or ""))
    match = VK_DESCRIPTION_RE.search(raw)
    value = match.group(1) if match else raw
    lines = []
    for line in value.splitlines():
        clean = line.strip()
        if not clean:
            continue
        lowered = clean.lower()
        if any(word in lowered for word in VK_NOISE_WORDS):
            continue
        if lowered.startswith(("жанр", "год", "режисс", "в ролях", "страна")):
            continue
        lines.append(clean)
    joined = " ".join(" ".join(lines).split())
    if len(joined) <= 600:
        return joined
    cut = joined[:600]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: stop + 1] if stop >= 80 else cut.rstrip() + "…")


def _video_item(video: Any) -> Optional[Dict[str, Any]]:
    """Превращает объект video из ответа VK в строку каталога."""
    if not isinstance(video, dict):
        return None
    if str(video.get("type") or "video") != "video":
        return None
    if video.get("live") or video.get("is_ads"):
        return None
    try:
        duration = int(video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    stream, _kind = _stream_from_files(video.get("files"))
    if not stream:
        return None
    title = str(video.get("title") or "").strip()
    lowered = title.lower()
    if not title or any(word in lowered for word in SKIP_WORDS):
        return None
    owner = str(video.get("owner_id") or "").strip()
    vid = str(video.get("id") or "").strip()
    if not owner or not vid:
        return None
    description = str(video.get("description") or "")
    overview = _vk_overview(description)
    kind = detect_kind(title, description, _vk_genre(description))
    return {
        "source": SOURCE_ID,
        "id": f"{owner}_{vid}",
        "title": title,
        "year": _year(title),
        "note": "VK Видео · " + kind_note(kind),
        "poster": _poster(video),
        "duration": duration,
        "link": str(video.get("share_url") or f"https://vk.com/video{owner}_{vid}"),
        "overview": overview,
        "genre": _vk_genre(description),
        # Метаданные карточки: вид, дата публикации, просмотры и озвучка.
        # VK отдаёт дату ролика в `date` (unix-время) и счётчик в `views`;
        # unix_ts понимает и число секунд, и строку с ним.
        "kind": kind,
        "published_ts": unix_ts(video.get("date")),
        "views": digits(video.get("views"), 0),
        "voice": detect_voice(title + " " + description),
    }


def _api_error(data: Any) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return ""
    return str(error.get("error_msg") or error.get("error_code") or "ошибка API")


def _search_raw(
    query: str, options: Dict[str, Any], count: int = 30
) -> List[Dict[str, Any]]:
    """Сырые объекты video из поиска VK Видео (без фильтров каталога)."""
    form = urlencode(
        {
            "q": query,
            "access_token": _TOKENS.token(options),
            "screen_ref": "search_video_service",
            "count": str(max(1, int(count))),
        }
    ).encode("utf-8")
    client_id = str(options.get("vk_client_id") or CLIENT_ID)
    url = f"{SEARCH_URL}?v={API_VERSION}&client_id={client_id}"
    data = fetch_json(
        url, data=form, method="POST", headers=PAGE_HEADERS, timeout=20,
        what="VK Видео",
    )
    message = _api_error(data)
    if message:
        raise ProviderError(f"VK Видео: {message}")
    response = data.get("response") if isinstance(data, dict) else None
    entries = response.get("catalog_videos") if isinstance(response, dict) else None
    videos: List[Dict[str, Any]] = []
    for entry in entries or []:
        video = entry.get("video") if isinstance(entry, dict) else None
        if isinstance(video, dict):
            videos.append(video)
    return videos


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


def _playlist_items(
    items: List[Dict[str, Any]], options: Dict[str, Any]
) -> List[Dict[str, Any]]:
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
        try:
            episodes = _episodes(str(rep.get("id") or ""), options)
        except ProviderError:
            episodes = []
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
    """Поиск фильмов и сериалов VK Видео: видео с готовым потоком.

    Серии одного сериала сворачиваются в одну карточку-плейлист: отдельными
    карточками в выдаче остаются только ролики вне плейлиста.

    Вместо названия можно вставить ссылку на плейлист VK
    (``vkvideo.ru/playlist/<owner>_<album>``): тогда выдача — одна карточка
    сериала со всеми роликами плейлиста.
    """
    link = _playlist_link(query)
    if link:
        return _playlist_card(link[0], link[1], options)
    items: List[Dict[str, Any]] = []
    seen = set()
    for video in _search_raw(query, options, SEARCH_COUNT):
        item = _video_item(video)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
        if len(items) >= limit:
            break
    return _playlist_items(items, options)


def _albums(owner: str, options: Dict[str, Any]) -> List[Tuple[int, str]]:
    """Альбомы (плейлисты) владельца: ``[(id, название)]`` (кэш 10 минут).

    ``video.getAlbums`` отдаёт по :data:`ALBUM_PAGE_SIZE` альбомов за страницу:
    у больших каналов их сотни, поэтому листаем не больше :data:`ALBUM_PAGES`
    страниц. Сбой сети — пустой список: сериал тогда собирается поиском.
    """
    owner_id = str(owner or "").strip()
    if not owner_id:
        return []
    client_id = str(options.get("vk_client_id") or CLIENT_ID)
    cache_key = f"{client_id}|{owner_id}"
    cached = _ALBUMS_CACHE.get(cache_key)
    if isinstance(cached, list):
        return cached
    url = f"{ALBUMS_URL}?v={API_VERSION}&client_id={client_id}"
    albums: List[Tuple[int, str]] = []
    for page in range(ALBUM_PAGES):
        form = urlencode(
            {
                "owner_id": owner_id,
                "count": str(ALBUM_PAGE_SIZE),
                "offset": str(page * ALBUM_PAGE_SIZE),
                "extended": "1",
                "access_token": _TOKENS.token(options),
            }
        ).encode("utf-8")
        try:
            data = fetch_json(
                url, data=form, method="POST", headers=PAGE_HEADERS, timeout=20,
                what="VK Видео",
            )
        except ProviderError:
            break
        if _api_error(data):
            break
        response = data.get("response") if isinstance(data, dict) else None
        items = response.get("items") if isinstance(response, dict) else None
        if not isinstance(items, list) or not items:
            break
        for row in items:
            if not isinstance(row, dict):
                continue
            album = digits(row.get("id"), 0)
            name = str(row.get("title") or "").strip()
            if album > 0 and name:
                albums.append((album, name))
        total = digits(response.get("count") if isinstance(response, dict) else 0, 0)
        if len(albums) >= total or len(items) < ALBUM_PAGE_SIZE:
            break
    if albums:
        _ALBUMS_CACHE.put(cache_key, albums)
    return albums


def _playlist_link(query: str) -> Optional[Tuple[str, int]]:
    """``vkvideo.ru/playlist/<owner>_<album>`` → ``(owner, album)``; иначе ``None``."""
    match = PLAYLIST_LINK_RE.match(str(query or "").strip())
    if not match:
        return None
    album = digits(match.group(2), 0)
    if album <= 0:
        return None
    return match.group(1), album


def _playlist_card(owner: str, album: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Карточка сериала по прямой ссылке ``vkvideo.ru/playlist/<owner>_<album>``.

    Название альбома берётся из списка альбомов владельца, а если альбома там
    нет — из названия первого ролика. Состав запоминается под id первой серии:
    карточка и переключатель серий получат весь ряд сразу.
    """
    rows = _album_videos(owner, album, options)
    parts = _album_series(rows, owner)
    if not parts:
        raise ProviderError("В плейлисте VK нет видео: ссылка устарела или закрыта")
    title = ""
    for ident, name in _albums(owner, options):
        if ident == album:
            title = name
            break
    first = parts[0]
    title = title or first["title"]
    card: Dict[str, Any] = {
        "source": SOURCE_ID,
        "id": first["id"],
        "title": title,
        "year": _year(title),
        "note": playlist_note(len(parts)),
        "poster": _poster(rows[0]) if rows else "",
        "duration": digits(first.get("duration"), 0),
        "link": f"https://vkvideo.ru/playlist/{owner}_{album}",
        "overview": "",
        "genre": "",
        "kind": series_kind(title),
        "published_ts": 0,
        "views": 0,
        "voice": "",
        "playlist": True,
        "episodes": len(parts),
        "parts": parts,
    }
    _EPISODES_CACHE.put(first["id"], parts)
    return [card]


def _album_videos(
    owner: str, album: int, options: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Ролики альбома (плейлиста) VK: серии сериала лежат в нём по порядку."""
    if not owner or album <= 0:
        return []
    form = urlencode(
        {
            "owner_id": str(owner),
            "album_id": str(album),
            "count": "100",
            "access_token": _TOKENS.token(options),
        }
    ).encode("utf-8")
    client_id = str(options.get("vk_client_id") or CLIENT_ID)
    url = f"{VIDEO_URL}?v={API_VERSION}&client_id={client_id}"
    try:
        data = fetch_json(
            url, data=form, method="POST", headers=PAGE_HEADERS, timeout=20,
            what="VK Видео",
        )
    except ProviderError:
        return []
    if _api_error(data):
        return []
    response = data.get("response") if isinstance(data, dict) else None
    items = response.get("items") if isinstance(response, dict) else None
    if not isinstance(items, list):
        return []
    return [row for row in items if isinstance(row, dict)]


def _episodes(ident: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Серии сериала VK: альбом владельца, иначе поиск по базовому названию.

    Сначала берётся нативный плейлист VK — альбом владельца ролика: он ищется
    по названию среди альбомов владельца, а его ролики дают весь ряд серий.
    Если альбома нет или роликов в нём меньше двух — работает старый путь:
    поиск по базовому названию и склейка по номерам. Один ролик — не сериал:
    ряд короче двух серий не отдаётся.
    """
    cached = _EPISODES_CACHE.get(ident)
    if isinstance(cached, list):
        return cached
    video = _video(ident, options)
    title = str(video.get("title") or "").strip()
    base = episode_base_title(title)
    if len(base) < 3:
        return []
    owner = str(video.get("owner_id") or "").strip()
    found = _album_episodes(owner, title, options)
    if len(found) < 2:
        found = _search_episodes(base, options)
    if len(found) < 2:
        return []
    ordered = found[:EPISODE_LIMIT]
    _EPISODES_CACHE.put(ident, ordered)
    return ordered


def _album_episodes(
    owner: str, title: str, options: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Серии из альбома владельца ролика (нативный плейлист VK)."""
    album = _album_for(owner, title, options)
    if album <= 0:
        return []
    return _album_series(_album_videos(owner, album, options), owner)


def _album_for(owner: str, title: str, options: Dict[str, Any]) -> int:
    """Альбом владельца для ролика: ``0`` — подходящего альбома нет.

    ``video.get`` не отдаёт ``album_id`` (а ``video.getAlbumsByVideo`` отвечает
    ошибкой 10), поэтому альбом ищется по названию среди альбомов владельца
    ролика; сезон альбома, если он указан, должен совпадать с сезоном ролика.
    """
    season = episode_number(title)[0]
    for album, name in _albums(owner, options):
        if not playlist_matches(name, title):
            continue
        found = playlist_season(name)
        if found and season and found != season:
            continue
        return album
    return 0


def _album_series(rows: List[Dict[str, Any]], owner: str) -> List[Dict[str, Any]]:
    """Серии альбома VK: ``[{id, season, episode, title, duration}]``.

    Альбом — плейлист владельца: в нём лежат ролики сериала, и берётся весь
    состав целиком. Номер серии — из названия, а если номер не распознан —
    порядковым номером ролика в альбоме; порядок серий — по ``(сезон, серия)``.
    """
    found: Dict[Tuple[int, int], Dict[str, Any]] = {}
    position = 0
    for row in rows:
        if row.get("live") or row.get("is_ads"):
            continue
        name = str(row.get("title") or "").strip()
        lowered = name.lower()
        if not name or any(word in lowered for word in SKIP_WORDS):
            continue
        row_owner = str(row.get("owner_id") or owner).strip()
        row_id = str(row.get("id") or "").strip()
        if not row_owner or not row_id:
            continue
        row_ident = f"{row_owner}_{row_id}"
        if not ID_RE.match(row_ident):
            continue
        position += 1
        season, episode = episode_number(name)
        if episode <= 0:
            season, episode = 1, position
        key = (season or 1, episode)
        if key in found:
            continue
        found[key] = {
            "id": row_ident,
            "season": key[0],
            "episode": key[1],
            "title": name,
            "duration": digits(row.get("duration"), 0),
        }
    return [found[key] for key in sorted(found)][:EPISODE_LIMIT]


def _search_episodes(base: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Запасной путь: серии ищутся по базовому названию и склеиваются по номерам.

    Ролики с тем же базовым названием и распознанным номером серии
    сортируются по ``(сезон, серия)``; дубли одной серии отбрасываются.
    """
    try:
        rows = _search_raw(base, options, EPISODE_SEARCH_COUNT)
    except ProviderError:
        return []
    found: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for row in rows:
        if row.get("live") or row.get("is_ads"):
            continue
        name = str(row.get("title") or "").strip()
        lowered = name.lower()
        if not name or any(word in lowered for word in SKIP_WORDS):
            continue
        if episode_base_title(name) != base:
            continue
        season, episode = episode_number(name)
        if episode <= 0:
            continue
        row_owner = str(row.get("owner_id") or "").strip()
        row_id = str(row.get("id") or "").strip()
        if not row_owner or not row_id:
            continue
        row_ident = f"{row_owner}_{row_id}"
        if not ID_RE.match(row_ident):
            continue
        key = (season or 1, episode)
        if key in found:
            continue
        found[key] = {
            "id": row_ident,
            "season": key[0],
            "episode": key[1],
            "title": name,
            "duration": digits(row.get("duration"), 0),
        }
    return [found[key] for key in sorted(found)]


def _episode_qualities(
    episodes: List[Dict[str, Any]], options: Dict[str, Any]
) -> List[int]:
    """Разрешения серий VK: ``[1080, 720, ...]`` (от большего к меньшему).

    Набор ``mp4_*`` у серий одного сериала одинаковый, поэтому спрашиваем
    первую серию: один ``video.get`` (кэш 5 минут) вместо запроса на каждую
    из шести десятков серий. Не удалось узнать — пустой список: у серий
    останется только «Авто».
    """
    for row in episodes[:1]:
        ident = str(row.get("id") or "")
        if not ID_RE.match(ident):
            return []
        try:
            files = _video(ident, options).get("files")
        except ProviderError:
            return []
        return [
            height
            for height, _link in _quality_urls(files)
            if quality_label(height)
        ]
    return []


def _episode_rows(
    episodes: List[Dict[str, Any]], heights: Optional[List[int]] = None
) -> List[Dict[str, Any]]:
    """Строки вариантов для серий: серия × качество.

    На серию приходится строка «Авто» (лучший поток, высота 0) и по строке на
    каждое ``mp4_<качество>``: селектор качества доступен и внутри сериала.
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
                "kind": "video",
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
                    "kind": "video",
                    "title": title,
                    "duration": duration,
                }
            )
    return rows


def _pick_video(pick: str) -> Tuple[str, str]:
    """Разбор выбора: ``e:сезон:серия:id:q:высота`` → ``(id, "q:высота")``."""
    text = str(pick or "").strip()
    kind, _, rest = text.partition(":")
    if kind != "e":
        return "", text
    parts = rest.split(":")
    if len(parts) >= 3 and ID_RE.match(parts[2]):
        height = parts[4] if len(parts) > 4 and parts[3] == "q" else ""
        return parts[2], (f"q:{height}" if height else "")
    return "", ""


def _video(ident: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Объект video из ``video.get`` (кэш 5 минут): свежие ссылки по id."""
    cache_key = f"{str(options.get('vk_client_id') or CLIENT_ID)}|{ident}"
    cached = _VIDEO_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    form = urlencode({"videos": ident, "access_token": _TOKENS.token(options)}).encode(
        "utf-8"
    )
    client_id = str(options.get("vk_client_id") or CLIENT_ID)
    url = f"{VIDEO_URL}?v={API_VERSION}&client_id={client_id}"
    data = fetch_json(
        url, data=form, method="POST", headers=PAGE_HEADERS, timeout=20,
        what="VK Видео",
    )
    message = _api_error(data)
    if message:
        raise ProviderError(f"VK Видео: {message}")
    response = data.get("response") if isinstance(data, dict) else None
    items = response.get("items") if isinstance(response, dict) else None
    video = items[0] if isinstance(items, list) and items else None
    if not isinstance(video, dict):
        raise ProviderError("VK Видео не отдал видео: удалено или закрыто")
    _VIDEO_CACHE.put(cache_key, video)
    return video


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты VK: серии сериала или разрешения ролика из ``files``.

    Для сериала (ряд из двух и более серий) отдаётся список «серия × качество»:
    интерфейс показывает селектор серии и сам включает следующую, а качество
    выбирается и внутри сериала. Для одиночного ролика список — по варианту на
    каждое ``mp4_<качество>``; если VK отдал один поток (или только HLS),
    выбора нет и список пустой.
    """
    ident = str(item_id or "").strip()
    if not ID_RE.match(ident):
        raise ProviderError("Некорректный идентификатор видео VK")
    episodes = _episodes(ident, options)
    if len(episodes) >= 2:
        return _episode_rows(episodes, _episode_qualities(episodes, options))
    streams = _quality_urls(_video(ident, options).get("files"))
    if len(streams) < 2:
        return []
    rows: List[Dict[str, Any]] = []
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
                "kind": "video",
            }
        )
    return rows if len(rows) >= 2 else []


def play(
    item_id: str, options: Dict[str, Any], pick: str = "", quality: str = ""
) -> Dict[str, Any]:
    """Свежие ссылки на поток по идентификатору ролика (``video.get``).

    Выбор серии (``e:сезон:серия:id:q:высота``) переводит запуск на ролик этой
    серии. Выбранное разрешение (``q:720`` / «720p») отдаёт mp4 этого
    качества; пустой выбор — лучший поток, как раньше.
    """
    ident = str(item_id or "").strip()
    wanted = str(pick or "")
    episode_ident, quality_pick = _pick_video(wanted)
    if episode_ident:
        ident = episode_ident
        wanted = quality_pick
    if not ID_RE.match(ident):
        raise ProviderError("Некорректный идентификатор видео VK")
    video = _video(ident, options)
    files = video.get("files")
    height = pick_height(wanted, quality)
    stream, kind = "", ""
    if height > 0:
        streams = _quality_urls(files)
        if streams:
            found = next((link for value, link in streams if value == height), "")
            if not found:
                # Выбранного разрешения нет — берём ближайшее не выше запрошенного.
                below = [row for row in streams if row[0] <= height]
                found = (below[0] if below else streams[0])[1]
            stream, kind = found, "video"
    if not stream:
        stream, kind = _stream_from_files(files)
    if not stream:
        raise ProviderError("VK Видео не отдал поток (нужен вход в аккаунт)")
    return {
        "url": stream,
        "kind": kind,
        "title": str(video.get("title") or ""),
        "headers": dict(STREAM_HEADERS),
    }
