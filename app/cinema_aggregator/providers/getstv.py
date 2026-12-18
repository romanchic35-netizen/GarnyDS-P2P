"""GetsTV (getstv.com): фильмы и сериалы по аккаунту GetsTV.

API (по модулю GetsTV из lampac):

1. Вход: ``POST /api/login`` с ``{"email", "password", "fingerprint", "device"}``
   → ``{"token"}``; дальше токен идёт как ``Authorization: Bearer <token>``.
2. Поиск: ``GET /api/movies?skip=0&sort=updated&searchText=<название>`` — список
   ``{_id, title: {ru, en}, released, poster, contentType}``.
3. Карточка: ``GET /api/movies/<id>`` — фильм в ``media[]`` (озвучки), сериал
   в ``seasons[].episodes[].trs[]`` (озвучки серии).
4. Поток: ``GET /api/media/<media_id>?format=m3u8&protocol=https`` →
   ``resolutions[{type, url}]`` по качеству.

Ключ источника — либо готовый токен, либо ``e-mail:пароль`` (сервер сам
выполнит вход). UA — как у телевизора WebOS: без него API отвечает 403.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, List, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from .common import (
    TTLCache,
    clean_url,
    digits,
    get_json,
    key_of,
    post_json,
    split_key,
    year_of,
)

SOURCE_ID = "getstv"
TITLE = "GetsTV"
NOTE = "фильмы и сериалы по аккаунту getstv.com"
NEEDS_TOKEN = True
TOKEN_HINT = "Токен GetsTV или e-mail:пароль от getstv.com"
HELP_URL = "https://getstv.com"
GUIDE = (
    "Зарегистрируйтесь на getstv.com (есть бесплатный тариф).",
    "Введите ключ в виде e-mail:пароль или готовый токен.",
    "Сервер сам выполнит вход и сохранит токен в кэше.",
)

HOST = "https://getstv.com"
UA = (
    "Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/53.0.2785.34 Safari/537.36 WebAppManager"
)
POSTER = "https://img.getstv.com/poster/cover/345x518/{}.jpg"
_DETAILS_CACHE = TTLCache(ttl=600.0, limit=64)
_LOGIN_CACHE = TTLCache(ttl=6 * 3600.0, limit=16)


def _headers(token: str) -> Dict[str, str]:
    headers = {"user-agent": UA, "accept": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return headers


def login_token(options: Any, login: str, password: str) -> Dict[str, Any]:
    """Вход по e-mail и паролю: возвращает ``{"value": token}``."""
    email = str(login or "").strip()
    secret = str(password or "")
    if not email or not secret:
        raise ProviderError("Нужны e-mail и пароль GetsTV")
    payload = {
        "email": email,
        "password": secret,
        "fingerprint": hashlib.md5(str(time.time()).encode("utf-8")).hexdigest(),
        "device": {},
    }
    data = post_json(
        f"{HOST}/api/login", payload, headers=_headers(""), timeout=15, what="GetsTV"
    )
    token = str((data or {}).get("token") or "").strip() if isinstance(data, dict) else ""
    if not token:
        raise ProviderError("GetsTV не принял e-mail или пароль")
    _LOGIN_CACHE.put(f"{email}|{secret}", token)
    return {"value": token}


def _token(options: Any) -> str:
    """Готовый токен или токен, полученный входом по e-mail/паролю."""
    key = key_of(options, SOURCE_ID)
    if not key:
        return ""
    if ":" not in key or key.startswith("ey"):
        return key
    cached = _LOGIN_CACHE.get(key)
    if cached:
        return str(cached)
    parts = split_key(key, 2)
    if len(parts) != 2:
        return key
    return str(login_token(options, parts[0], parts[1]).get("value") or "")


def _poster(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        return ""
    if name.startswith(("http://", "https://")):
        return name
    return POSTER.format(quote(name, safe=""))


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск GetsTV по названию (нужен аккаунт)."""
    token = _token(options)
    if not token:
        return []
    url = f"{HOST}/api/movies?skip=0&sort=updated&searchText={quote(query)}"
    data = get_json(url, headers=_headers(token), timeout=15, what="GetsTV")
    rows = data if isinstance(data, list) else []
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("_id") or "").strip()
        if not item_id or item_id in seen:
            continue
        title_obj = row.get("title") if isinstance(row.get("title"), dict) else {}
        title_ru = str(title_obj.get("ru") or "").strip()
        title_en = str(title_obj.get("en") or "").strip()
        title = title_ru or title_en
        if not title:
            continue
        seen.add(item_id)
        note = "GetsTV · " + (title_en if title_ru and title_en else "фильм или сериал")
        items.append(
            {
                "source": SOURCE_ID,
                "id": item_id,
                "title": title,
                "year": year_of(row.get("released"), title),
                "note": note,
                "poster": _poster(row.get("poster")),
                "duration": 0,
                "link": f"https://getstv.com/movies/{item_id}",
                "overview": "",
                "genre": str(row.get("contentType") or ""),
            }
        )
        if len(items) >= limit:
            break
    return items


def _details(item_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Карточка GetsTV: ``{type, media, seasons}``."""
    ident = str(item_id or "").strip()
    if not ident:
        raise ProviderError("Некорректный идентификатор GetsTV")
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ GetsTV в «Ключи источников»")
    cached = _DETAILS_CACHE.get(ident)
    if isinstance(cached, dict):
        return cached
    url = f"{HOST}/api/movies/{quote(ident, safe='')}"
    data = get_json(url, headers=_headers(token), timeout=15, what="GetsTV")
    if not isinstance(data, dict):
        raise ProviderError("GetsTV не отдал этот фильм")
    _DETAILS_CACHE.put(ident, data)
    return data


def _quality(value: Any) -> str:
    """Качество из подписи GetsTV: «WEB-DLRip 1080p» → «1080p»."""
    number = digits(value, 0)
    return f"{number}p" if number else str(value or "").strip()


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты GetsTV: озвучки фильма или серии сериала."""
    data = _details(item_id, options)
    out: List[Dict[str, Any]] = []
    if str(data.get("type") or "") == "movie":
        for media in data.get("media") or []:
            if not isinstance(media, dict):
                continue
            media_id = str(media.get("_id") or "").strip()
            if not media_id:
                continue
            out.append(
                {
                    "pick": f"m:{media_id}",
                    "voice": str(media.get("trName") or "Озвучка").strip() or "Озвучка",
                    "season": 0,
                    "episode": 0,
                    "quality": _quality(media.get("sourceType")),
                    "kind": "hls",
                }
            )
        return out
    for season in data.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        season_num = digits(season.get("seasonNum"), 0)
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            ep_num = digits(episode.get("episodeNum"), 0)
            seen = set()
            for tr in episode.get("trs") or []:
                if not isinstance(tr, dict):
                    continue
                media_id = str(tr.get("_id") or tr.get("trId") or "").strip()
                if not media_id or media_id in seen:
                    continue
                seen.add(media_id)
                out.append(
                    {
                        "pick": f"s:{season_num}:{ep_num}:{media_id}",
                        "voice": str(tr.get("trName") or "Озвучка").strip() or "Озвучка",
                        "season": season_num,
                        "episode": ep_num,
                        "quality": "",
                        "kind": "hls",
                    }
                )
    return out[:800]


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток GetsTV: ``GET /api/media/<id>?format=m3u8`` — лучший по качеству."""
    ident = str(item_id or "").strip()
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ GetsTV в «Ключи источников»")
    media_id = ""
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    if kind == "m" and parts:
        media_id = parts[0]
    elif kind == "s" and len(parts) >= 3:
        media_id = parts[2]
    if not media_id:
        found = variants(ident, options)
        if not found:
            raise ProviderError("GetsTV не отдал озвучки этого фильма")
        media_id = found[0]["pick"].split(":")[-1]
    url = (
        f"{HOST}/api/media/{quote(media_id, safe='')}"
        "?format=m3u8&protocol=https"
    )
    data = get_json(url, headers=_headers(token), timeout=15, what="GetsTV")
    resolutions = data.get("resolutions") if isinstance(data, dict) else None
    best = ""
    best_type = -1
    for row in resolutions if isinstance(resolutions, list) else []:
        if not isinstance(row, dict):
            continue
        stream = clean_url(row.get("url"))
        if not stream:
            continue
        quality = digits(row.get("type"), 0)
        if quality > best_type:
            best, best_type = stream, quality
    if not best:
        raise ProviderError("GetsTV не отдал поток (нет подписки на этот фильм?)")
    return {
        "url": best,
        "kind": "hls",
        "title": "",
        "headers": {"Referer": "https://getstv.com/", "Origin": "https://getstv.com"},
    }

