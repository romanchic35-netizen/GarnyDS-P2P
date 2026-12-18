"""VideoHUB (cdnvideohub): фильмы и сериалы по kinopoisk_id без ключей.

API (по модулю CDNvideohub из lampac):

1. Плейлист: ``GET /api/v1/player/sv/playlist?pub=270&aggr=kp&id=<kinopoisk>
   &inct=true`` → ``{isSerial, vt, items[{season, episode, voiceStudio,
   voiceType, vkId}]}``. ``vt`` — короткоживущий токен (2 минуты), поэтому
   при запуске плейлист запрашивается заново.
2. Поток: ``GET /api/v1/player/sv/video/<vkId>?vt=<vt>`` → ``sources.hlsUrl``.
3. API ждёт ``Origin/Referer: https://lostfilm5.org``, а CDN — от
   ``https://player.cdnvideohub.com``.

Каталог ищет по названию: ``kinopoisk_id`` находится через открытый API
Kodik (:func:`common.kinopoisk_lookup`).
"""

from __future__ import annotations

from typing import Any, Dict, List
from urllib.parse import quote

from ..errors import ProviderError
from .common import (
    TTLCache,
    clean_url,
    digits,
    get_json,
    kinopoisk_lookup,
    year_of,
)

SOURCE_ID = "cdnvideohub"
TITLE = "VideoHUB"
NOTE = "фильмы и сериалы без ключей (по Кинопоиску)"
NEEDS_TOKEN = False
TOKEN_HINT = ""
HELP_URL = ""
GUIDE = (
    "Ключ не нужен: VideoHUB берёт фильмы по Кинопоиску.",
    "Kinopoisk id находится автоматически через открытый API Kodik.",
)

HOST_DEFAULT = "https://plapi.cdnvideohub.com"
PUB_DEFAULT = 270
API_HEADERS = {
    "accept": "application/json",
    "origin": "https://lostfilm5.org",
    "referer": "https://lostfilm5.org/",
}
STREAM_HEADERS = {
    "Origin": "https://player.cdnvideohub.com",
    "Referer": "https://player.cdnvideohub.com/",
}
_LIST_CACHE = TTLCache(ttl=300.0, limit=64)


def _host(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("cdnvideohub_host") or HOST_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else HOST_DEFAULT


def _pub(options: Any) -> int:
    cfg = options if isinstance(options, dict) else {}
    return digits(cfg.get("cdnvideohub_pub"), PUB_DEFAULT) or PUB_DEFAULT


def _playlist(kp: str, options: Any, fresh: bool = False) -> Dict[str, Any]:
    """Плейлист VideoHUB по kinopoisk_id (``fresh`` — мимо кэша токена vt)."""
    host = _host(options)
    pub = _pub(options)
    key = f"{host}|{pub}|{kp}"
    if not fresh:
        cached = _LIST_CACHE.get(key)
        if isinstance(cached, dict):
            return cached
    url = (
        f"{host}/api/v1/player/sv/playlist?pub={pub}&aggr=kp"
        f"&id={quote(str(kp), safe='')}&inct=true"
    )
    data = get_json(url, headers=API_HEADERS, timeout=15, what="VideoHUB")
    if not isinstance(data, dict):
        raise ProviderError("VideoHUB вернул непонятный ответ")
    if not fresh:
        _LIST_CACHE.put(key, data)
    return data


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск VideoHUB: kinopoisk_id через Kodik, затем проверка плейлиста."""
    meta = kinopoisk_lookup(query, options)
    if not meta:
        return []
    ident = str(meta.get("kinopoisk") or "").strip()
    if not ident.isdigit():
        return []
    try:
        playlist = _playlist(ident, options)
    except ProviderError:
        return []
    items = playlist.get("items")
    if not isinstance(items, list) or not items:
        return []
    title = str(meta.get("title") or query).strip()
    kind = "сериал" if playlist.get("isSerial") else "фильм"
    return [
        {
            "source": SOURCE_ID,
            "id": f"kp:{ident}",
            "title": title,
            "year": str(meta.get("year") or year_of("", title)),
            "note": f"VideoHUB · {kind}",
            "poster": clean_url(meta.get("poster")),
            "duration": 0,
            "link": f"https://www.kinopoisk.ru/film/{ident}/",
            "overview": "",
            "genre": "",
        }
    ][: max(1, limit)]


def _split_id(item_id: str) -> str:
    """kinopoisk_id из ``kp:<id>`` (или просто число)."""
    text = str(item_id or "").strip()
    if text.startswith("kp:"):
        text = text[3:]
    if not text.isdigit():
        raise ProviderError("Некорректный идентификатор VideoHUB")
    return text


def _voice(row: Dict[str, Any]) -> str:
    return (
        str(row.get("voiceStudio") or row.get("voiceType") or "Озвучка").strip()
        or "Озвучка"
    )


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты VideoHUB: озвучки фильма или серии сериала."""
    ident = _split_id(item_id)
    playlist = _playlist(ident, options)
    rows = [row for row in (playlist.get("items") or []) if isinstance(row, dict)]
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        vk_id = str(row.get("vkId") or "").strip()
        if not vk_id:
            continue
        if playlist.get("isSerial"):
            season = digits(row.get("season"), 0)
            episode = digits(row.get("episode"), 0)
            key = (vk_id, season, episode, _voice(row))
            pick = f"s:{vk_id}|{ident}"
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "pick": pick,
                    "voice": _voice(row),
                    "season": season,
                    "episode": episode,
                    "quality": "",
                    "kind": "hls",
                }
            )
            continue
        if vk_id in seen:
            continue
        seen.add(vk_id)
        out.append(
            {
                "pick": f"m:{vk_id}|{ident}",
                "voice": _voice(row),
                "season": 0,
                "episode": 0,
                "quality": "",
                "kind": "hls",
            }
        )
    return out[:800]


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток VideoHUB: свежий ``vt`` + ``/video/<vkId>`` → ``sources.hlsUrl``."""
    ident = _split_id(item_id)
    _kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split("|") if rest else []
    vk_id = parts[0] if parts else ""
    playlist = _playlist(ident, options, fresh=True)
    rows = [row for row in (playlist.get("items") or []) if isinstance(row, dict)]
    if not rows:
        raise ProviderError("VideoHUB не отдал видео этого фильма")
    if not vk_id:
        vk_id = str(rows[0].get("vkId") or "").strip()
    if not vk_id:
        raise ProviderError("VideoHUB не отдал идентификатор видео")
    if not any(str(row.get("vkId") or "") == vk_id for row in rows):
        raise ProviderError("VideoHUB не нашёл это видео (обновите поиск)")
    token = str(playlist.get("vt") or "").strip()
    if not token:
        raise ProviderError("VideoHUB не выдал токен воспроизведения")
    host = _host(options)
    url = (
        f"{host}/api/v1/player/sv/video/{quote(vk_id, safe='')}"
        f"?vt={quote(token, safe='')}"
    )
    data = get_json(url, headers=API_HEADERS, timeout=15, what="VideoHUB")
    if not isinstance(data, dict):
        raise ProviderError("VideoHUB вернул непонятный ответ")
    status = str(data.get("status") or "").strip()
    if status and status != "STATUS_OK":
        raise ProviderError(f"VideoHUB отклонил воспроизведение ({status})")
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    stream = clean_url(sources.get("hlsUrl") or data.get("hlsUrl"))
    if not stream:
        raise ProviderError("VideoHUB не отдал ссылку на поток")
    return {
        "url": stream,
        "kind": "hls",
        "title": "",
        "headers": dict(STREAM_HEADERS),
    }

