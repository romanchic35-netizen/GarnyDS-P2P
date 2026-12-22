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
    pick_height,
    quality_label,
)

SOURCE_ID = "vk"
TITLE = "VK Видео"
NOTE = "фильмы и сериалы"

TOKEN_URL = "https://login.vk.com/?act=get_anonym_token"
SEARCH_URL = "https://api.vkvideo.ru/method/catalog.getVideoSearchWeb2"
VIDEO_URL = "https://api.vkvideo.ru/method/video.get"
API_VERSION = "5.264"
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
QUALITY_ORDER = ("mp4_1080", "mp4_720", "mp4_480", "mp4_360", "mp4_240", "mp4_144")
# Ключи качества в ``files``: ``mp4_1080`` (веб), ``url1080`` (старый API) и
# ``video_1080`` (приложение). Остальные поля (``hls``, ``dash_*``) — не разрешения.
QUALITY_KEY_RE = re.compile(r"^(?:mp4_|url|video_)(\d{3,4})$")
# Ссылки ``video.get`` живут двое суток, но зависят от IP: держим их пять минут,
# чтобы карточка фильма (варианты) и запуск плеера не запрашивали их дважды.
_VIDEO_CACHE = TTLCache(ttl=300.0, limit=64)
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
    kind = detect_kind(title, description)
    return {
        "source": SOURCE_ID,
        "id": f"{owner}_{vid}",
        "title": title,
        "year": _year(title),
        "note": "VK Видео · " + ("сериал" if kind == "serial" else "фильм"),
        "poster": _poster(video),
        "duration": duration,
        "link": str(video.get("share_url") or f"https://vk.com/video{owner}_{vid}"),
        "overview": overview,
        "genre": _vk_genre(description),
        # Метаданные карточки: вид, дата публикации, просмотры и озвучка.
        # VK отдаёт дату ролика в `date` (unix-время) и счётчик в `views`.
        "kind": kind,
        "published_ts": digits(video.get("date"), 0),
        "views": digits(video.get("views"), 0),
        "voice": detect_voice(title + " " + description),
    }


def _api_error(data: Any) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return ""
    return str(error.get("error_msg") or error.get("error_code") or "ошибка API")


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск фильмов и сериалов VK Видео: видео с готовым потоком."""
    form = urlencode(
        {
            "q": query,
            "access_token": _TOKENS.token(options),
            "screen_ref": "search_video_service",
            "count": "30",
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
    items: List[Dict[str, Any]] = []
    seen = set()
    for entry in entries or []:
        video = entry.get("video") if isinstance(entry, dict) else None
        item = _video_item(video)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
        if len(items) >= limit:
            break
    return items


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
    """Разрешения VK из ``files``: по варианту на каждое ``mp4_<качество>``.

    Если VK отдал один поток (или только HLS), выбора нет — список пустой,
    и интерфейс не показывает селектор качества.
    """
    ident = str(item_id or "").strip()
    if not ID_RE.match(ident):
        raise ProviderError("Некорректный идентификатор видео VK")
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

    Выбранное разрешение (``q:720`` / «720p») отдаёт mp4 этого качества;
    пустой выбор — лучший поток, как раньше.
    """
    ident = str(item_id or "").strip()
    if not ID_RE.match(ident):
        raise ProviderError("Некорректный идентификатор видео VK")
    video = _video(ident, options)
    files = video.get("files")
    height = pick_height(pick, quality)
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
