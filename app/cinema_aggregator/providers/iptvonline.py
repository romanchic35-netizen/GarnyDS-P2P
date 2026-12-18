"""iptv.online: фильмы и сериалы по дилерскому ключу X-API-ID/X-API-KEY.

API (по модулю IptvOnline из lampac):

1. Ключ дилера выдаётся в кабинете ``iptv.online/ru/dealers/api`` строкой
   ``ID:KEY`` (ID — ``X-API-ID``, KEY — ``X-API-KEY``).
2. Авторизация: ``POST /v1/api/auth`` с этими заголовками → ``{"code"}``
   (код живёт пару часов и подставляется в ``X-API-AUTH``).
3. Поиск: ``POST /v1/api/media/movies`` (и ``/serials``) с JSON
   ``{"search": "<название>"}`` → ``{"data": [{id, ru_title, orig_title}]}``.
4. Карточка: ``GET /v1/api/media/movies/<id>/`` (или ``serials``) → фильм:
   ``medias[{url}]``; сериал: ``medias[{season, episodes[{episode, title,
   url}]}]``.

Ссылка ``url`` — это HLS без расширения, поэтому ``kind`` всегда ``hls``.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

from ..errors import ProviderError
from ..net import http
from .common import TTLCache, clean_url, digits, key_of, parse_json_body, split_key

SOURCE_ID = "iptvonline"
TITLE = "iptv.online"
NOTE = "фильмы и сериалы, дилерский ключ iptv.online"
NEEDS_TOKEN = True
TOKEN_HINT = "ID:KEY из личного кабинета iptv.online (раздел дилерского API)"
HELP_URL = "https://iptv.online/ru/dealers/api"
GUIDE = (
    "Откройте iptv.online/ru/dealers/api и получите X-API-ID и X-API-KEY.",
    "Введите ключ в одно поле в виде ID:KEY.",
    "Сервер сам получит код авторизации по этим ключам.",
)

HOST_DEFAULT = "https://iptv.online"
_AUTH_CACHE = TTLCache(ttl=90 * 60.0, limit=16)
_MEDIA_CACHE = TTLCache(ttl=600.0, limit=64)


def _host(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("iptvonline_host") or HOST_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else HOST_DEFAULT


def _pair(options: Any) -> Tuple[str, str]:
    """Пара ``(X-API-ID, X-API-KEY)`` из ключа ``ID:KEY``."""
    parts = split_key(key_of(options, SOURCE_ID), 2)
    if len(parts) != 2:
        raise ProviderError("Нужен ключ iptv.online в виде ID:KEY")
    return parts[0], parts[1]


def _auth(options: Any) -> Tuple[str, str]:
    """Код авторизации и X-API-ID (кэш на полтора часа)."""
    ident, key = _pair(options)
    cache_key = f"{ident}|{key}"
    cached = _AUTH_CACHE.get(cache_key)
    if cached:
        return str(cached), ident
    host = _host(options)
    status, _, body = http(
        f"{host}/v1/api/auth",
        data=b"",
        method="POST",
        headers={"X-API-KEY": key, "X-API-ID": ident, "Accept": "application/json"},
        timeout=15,
    )
    data = parse_json_body(status, body, "iptv.online")
    code = str((data or {}).get("code") or "").strip() if isinstance(data, dict) else ""
    if not code:
        raise ProviderError("iptv.online не принял ключ ID:KEY")
    _AUTH_CACHE.put(cache_key, code)
    return code, ident


def _decode(status: int, body: bytes, what: str) -> Any:
    if status != 200:
        raise ProviderError(f"{what} ответил кодом {status}")
    try:
        return json.loads(body.decode("utf-8-sig", "replace"))
    except ValueError as exc:
        raise ProviderError(f"{what} вернул непонятный ответ") from exc


def _post_json(
    url: str, payload: Any, code: str, ident: str, what: str = "iptv.online"
) -> Any:
    status, _, body = http(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-API-AUTH": code,
            "X-API-ID": ident,
        },
        timeout=15,
    )
    return _decode(status, body, what)


def _get_json(url: str, code: str, ident: str) -> Any:
    status, _, body = http(
        url,
        headers={"Accept": "application/json", "X-API-AUTH": code, "X-API-ID": ident},
        timeout=15,
    )
    return _decode(status, body, "iptv.online")


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск iptv.online: сразу по фильмам и сериалам."""
    if not key_of(options, SOURCE_ID):
        return []
    code, ident = _auth(options)
    host = _host(options)
    items: List[Dict[str, Any]] = []
    seen = set()
    for kind, path in (("m", "movies"), ("s", "serials")):
        data = _post_json(
            f"{host}/v1/api/media/{path}", {"search": query}, code, ident
        )
        if not isinstance(data, dict):
            continue
        message = str(data.get("message") or "")
        if message and not data.get("data"):
            continue
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            media_id = str(row.get("id") or "").strip()
            title = str(row.get("ru_title") or row.get("orig_title") or "").strip()
            if not media_id or not title:
                continue
            full = f"{kind}:{media_id}"
            if full in seen:
                continue
            seen.add(full)
            original = str(row.get("orig_title") or "").strip()
            note = "iptv.online · " + ("сериал" if kind == "s" else "фильм")
            if original and original != title:
                note += f" ({original})"
            items.append(
                {
                    "source": SOURCE_ID,
                    "id": full,
                    "title": title,
                    "year": str(row.get("year") or ""),
                    "note": note,
                    "poster": clean_url(row.get("poster")),
                    "duration": 0,
                    "link": "https://iptv.online/",
                    "overview": "",
                    "genre": "",
                }
            )
            if len(items) >= limit:
                return items
    return items


def _media(item_id: str, options: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    """Карточка iptv.online: ``(kind, id, data)``, где ``kind`` — m или s."""
    text = str(item_id or "").strip()
    kind, _, media_id = text.partition(":")
    if kind not in ("m", "s") or not media_id:
        raise ProviderError("Некорректный идентификатор iptv.online")
    code, ident = _auth(options)
    cache_key = f"{kind}:{media_id}"
    cached = _MEDIA_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return kind, media_id, cached
    path = "movies" if kind == "m" else "serials"
    host = _host(options)
    url = f"{host}/v1/api/media/{path}/{media_id}/"
    data = _get_json(url, code, ident)
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        raise ProviderError("iptv.online не отдал этот фильм")
    _MEDIA_CACHE.put(cache_key, payload)
    return kind, media_id, payload


def _stream_of(row: Any) -> str:
    if not isinstance(row, dict):
        return ""
    return clean_url(row.get("url"))


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты iptv.online: один поток фильма или серии сериала."""
    kind, _media_id, data = _media(item_id, options)
    quality = digits(data.get("quality"), 0)
    quality_text = f"{quality}p" if quality else ""
    medias = [row for row in (data.get("medias") or []) if isinstance(row, dict)]
    out: List[Dict[str, Any]] = []
    if kind == "m" or str(data.get("category") or "") == "movie":
        if any(_stream_of(row) for row in medias):
            out.append(
                {
                    "pick": "m",
                    "voice": "Оригинал",
                    "season": 0,
                    "episode": 0,
                    "quality": quality_text,
                    "kind": "hls",
                }
            )
        return out
    for season in medias:
        season_num = digits(season.get("season"), 0)
        episodes = season.get("episodes")
        for episode in episodes if isinstance(episodes, list) else []:
            if not isinstance(episode, dict) or not _stream_of(episode):
                continue
            ep_num = digits(episode.get("episode"), 0)
            out.append(
                {
                    "pick": f"s:{season_num}:{ep_num}",
                    "voice": str(episode.get("title") or "Оригинал").strip()
                    or "Оригинал",
                    "season": season_num,
                    "episode": ep_num,
                    "quality": quality_text,
                    "kind": "hls",
                }
            )
    return out[:800]


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток iptv.online: ссылка фильма или выбранной серии (HLS)."""
    kind, _media_id, data = _media(item_id, options)
    medias = [row for row in (data.get("medias") or []) if isinstance(row, dict)]
    _pick_kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    url = ""
    if kind == "m" or str(data.get("category") or "") == "movie":
        url = _stream_of(medias[0]) if medias else ""
    else:
        season_num = digits(parts[0], 0) if len(parts) > 0 else 0
        ep_num = digits(parts[1], 0) if len(parts) > 1 else 0
        season = None
        for row in medias:
            if digits(row.get("season"), 0) == season_num:
                season = row
                break
        if season is None and medias:
            season = medias[0]
        episodes = (season or {}).get("episodes") or []
        chosen = None
        for row in episodes:
            if isinstance(row, dict) and digits(row.get("episode"), 0) == ep_num:
                chosen = row
                break
        if chosen is None and episodes:
            chosen = episodes[0]
        url = _stream_of(chosen)
    if not url:
        raise ProviderError("iptv.online не отдал ссылку на поток")
    return {
        "url": url,
        "kind": "hls",
        "title": "",
        "headers": {},
    }


