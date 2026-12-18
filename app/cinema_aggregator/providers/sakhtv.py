"""SakhTV (api.sakh.tv): фильмы и сериалы по аккаунту sakh.tv.

API (по модулю SakhTV из lampac):

1. Вход: ``POST /v2/users/login`` с ``{"login", "password"}`` и заголовком
   ``authorization: <guid>`` → ``{"token"}``.
2. Каждый запрос идёт с ``x-force-code: 1``, ``x-app-id: 5``,
   ``authorization: <token>`` и UA телевизора ``SakhTVAndroid/1.2.0-tv``.
3. Поиск: ``GET /v2/common/search?query=<название>&amount=20`` —
   ``{movies: [...], serials: [...]}``.
4. Фильм: ``GET /v2/movie/<id>`` → ``sources.default`` — готовая ссылка.
5. Сериал: ``GET /v1/serials/get?tvshow=<id>`` (сезоны),
   ``GET /v1/serials/get_episodes?season_id=<id>`` (серии и озвучки),
   ``GET /v1/serial/watch/get_playlist?season_id=&rg=`` (плейлисты серий).
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List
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

SOURCE_ID = "sakhtv"
TITLE = "SakhTV"
NOTE = "фильмы и сериалы по аккаунту sakh.tv"
NEEDS_TOKEN = True
TOKEN_HINT = "Логин:пароль от sakh.tv или готовый токен приложения"
HELP_URL = "https://sakh.tv"
GUIDE = (
    "Нужен аккаунт sakh.tv (подписка оформляется на сайте).",
    "Введите ключ в виде логин:пароль — сервер сам получит токен.",
    "Если у вас уже есть токен приложения, вставьте его одним полем.",
)

HOST = "https://api.sakh.tv"
APP_ID = "5"
APP_VERSION = "1.2.0-tv"
RELEASE = "12"
DEVICE_UA = "Xiaomi Mi BOX 4"
UA = f"SakhTVAndroid/{APP_VERSION}/{DEVICE_UA}/Android {RELEASE}"
_DETAILS_CACHE = TTLCache(ttl=600.0, limit=64)
_LOGIN_CACHE = TTLCache(ttl=6 * 3600.0, limit=16)


def _headers(token: str) -> Dict[str, str]:
    return {
        "x-force-code": "1",
        "x-app-id": APP_ID,
        "user-agent": UA,
        "authorization": token or str(uuid.uuid4()),
        "accept": "application/json",
    }


def login_token(options: Any, login: str, password: str) -> Dict[str, Any]:
    """Вход по логину и паролю: возвращает ``{"value": token}``."""
    name = str(login or "").strip()
    secret = str(password or "")
    if not name or not secret:
        raise ProviderError("Нужны логин и пароль SakhTV")
    data = post_json(
        f"{HOST}/v2/users/login",
        {"login": name, "password": secret},
        headers=_headers(""),
        timeout=15,
        what="SakhTV",
    )
    token = str((data or {}).get("token") or "").strip() if isinstance(data, dict) else ""
    if not token:
        raise ProviderError("SakhTV не принял логин или пароль")
    _LOGIN_CACHE.put(f"{name}|{secret}", token)
    return {"value": token}


def _token(options: Any) -> str:
    key = key_of(options, SOURCE_ID)
    if not key:
        return ""
    if ":" not in key:
        return key
    cached = _LOGIN_CACHE.get(key)
    if cached:
        return str(cached)
    parts = split_key(key, 2)
    if len(parts) != 2:
        return key
    return str(login_token(options, parts[0], parts[1]).get("value") or "")


def _title(item: Dict[str, Any]) -> str:
    return str(item.get("name") or item.get("ru_title") or "").strip()


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск SakhTV по названию (нужен аккаунт)."""
    token = _token(options)
    if not token:
        return []
    url = f"{HOST}/v2/common/search?query={quote(query)}&amount=20"
    data = get_json(url, headers=_headers(token), timeout=15, what="SakhTV")
    if not isinstance(data, dict):
        return []
    items: List[Dict[str, Any]] = []
    seen = set()
    for kind, key in (("m", "movies"), ("s", "serials")):
        for row in data.get(key) or []:
            if not isinstance(row, dict):
                continue
            ident = str(row.get("id_alpha") or row.get("tvshow") or "").strip()
            title = _title(row)
            if not ident or not title:
                continue
            full = f"{kind}:{ident}"
            if full in seen:
                continue
            seen.add(full)
            original = str(row.get("ename") or row.get("origin_title") or "").strip()
            note = "SakhTV · " + (original if original and original != title else "фильм или сериал")
            year = str(row.get("release_date") or "").split("-")[0]
            items.append(
                {
                    "source": SOURCE_ID,
                    "id": full,
                    "title": title,
                    "year": year_of(year or row.get("year"), title),
                    "note": note,
                    "poster": clean_url(row.get("cover") or row.get("poster")),
                    "duration": 0,
                    "link": f"https://sakh.tv/search?q={quote(title)}",
                    "overview": "",
                    "genre": "",
                }
            )
            if len(items) >= limit:
                return items
    return items


def _split_id(item_id: str) -> tuple:
    """Идентификатор каталога: ``m:<id>`` (фильм) или ``s:<id>`` (сериал)."""
    text = str(item_id or "").strip()
    kind, _, ident = text.partition(":")
    if kind not in ("m", "s") or not ident:
        raise ProviderError("Некорректный идентификатор SakhTV")
    return kind, ident


def _movie_url(ident: str, options: Dict[str, Any]) -> str:
    """Готовая ссылка фильма из ``sources.default``."""
    cache_key = f"movie:{ident}"
    cached = _DETAILS_CACHE.get(cache_key)
    if isinstance(cached, str):
        return cached
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ SakhTV в «Ключи источников»")
    url = f"{HOST}/v2/movie/{quote(ident, safe='')}"
    data = get_json(url, headers=_headers(token), timeout=15, what="SakhTV")
    sources = data.get("sources") if isinstance(data, dict) else None
    stream = clean_url((sources or {}).get("default")) if isinstance(sources, dict) else ""
    if not stream:
        raise ProviderError("SakhTV не отдал поток этого фильма")
    _DETAILS_CACHE.put(cache_key, stream)
    return stream


def _seasons(ident: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    cache_key = f"seasons:{ident}"
    cached = _DETAILS_CACHE.get(cache_key)
    if isinstance(cached, list):
        return cached
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ SakhTV в «Ключи источников»")
    url = f"{HOST}/v1/serials/get?tvshow={quote(ident, safe='')}"
    data = get_json(url, headers=_headers(token), timeout=15, what="SakhTV")
    rows = data.get("seasons") if isinstance(data, dict) else None
    result = [row for row in (rows or []) if isinstance(row, dict)]
    _DETAILS_CACHE.put(cache_key, result)
    return result


def _episodes(season_id: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    cache_key = f"episodes:{season_id}"
    cached = _DETAILS_CACHE.get(cache_key)
    if isinstance(cached, list):
        return cached
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ SakhTV в «Ключи источников»")
    url = f"{HOST}/v1/serials/get_episodes?season_id={int(season_id)}"
    data = get_json(url, headers=_headers(token), timeout=15, what="SakhTV")
    result = [row for row in (data if isinstance(data, list) else []) if isinstance(row, dict)]
    _DETAILS_CACHE.put(cache_key, result)
    return result


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты SakhTV: фильм — один поток, сериал — сезон/серия/озвучка."""
    kind, ident = _split_id(item_id)
    if kind == "m":
        return [
            {
                "pick": "m",
                "voice": "Оригинал",
                "season": 0,
                "episode": 0,
                "quality": "",
                "kind": "hls",
            }
        ]
    out: List[Dict[str, Any]] = []
    for season in _seasons(ident, options):
        season_id = digits(season.get("id"), 0)
        season_num = digits(season.get("index"), 0)
        if not season_id:
            continue
        for episode in _episodes(season_id, options):
            ep_index = str(episode.get("index") or "").strip()
            ep_num = digits(ep_index, 0)
            for group in episode.get("rgs") or []:
                if not isinstance(group, dict):
                    continue
                rg = str(group.get("rg") or "").strip()
                if not rg:
                    continue
                out.append(
                    {
                        "pick": f"s:{season_id}:{rg}:{ep_index}",
                        "voice": str(group.get("runame") or "Озвучка").strip()
                        or "Озвучка",
                        "season": season_num,
                        "episode": ep_num,
                        "quality": "",
                        "kind": "hls",
                    }
                )
            if len(out) > 800:
                return out[:800]
    return out


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток SakhTV для фильма или выбранной серии сериала."""
    kind, ident = _split_id(item_id)
    headers = {"Referer": "https://sakh.tv/", "Origin": "https://sakh.tv"}
    pick_kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    if kind == "m" and pick_kind != "s":
        stream = _movie_url(ident, options)
        return {
            "url": stream,
            "kind": "hls" if ".m3u8" in stream.lower() else "video",
            "title": "",
            "headers": headers,
        }
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ SakhTV в «Ключи источников»")
    season_id = digits(parts[0], 0) if len(parts) > 0 else 0
    rg = parts[1] if len(parts) > 1 else ""
    episode_index = parts[2] if len(parts) > 2 else ""
    if not season_id or not rg:
        seasons = _seasons(ident, options)
        if not seasons:
            raise ProviderError("SakhTV не отдал сезоны этого сериала")
        season_id = digits(seasons[0].get("id"), 0)
        episodes = _episodes(season_id, options)
        groups = (episodes[0].get("rgs") if episodes else None) or []
        rg = str(groups[0].get("rg") or "") if groups and isinstance(groups[0], dict) else ""
        episode_index = str(episodes[0].get("index") or "") if episodes else ""
        if not season_id or not rg:
            raise ProviderError("SakhTV не отдал серии этого сериала")
    url = f"{HOST}/v1/serial/watch/get_playlist?season_id={season_id}&rg={quote(rg, safe='')}"
    data = get_json(url, headers=_headers(token), timeout=15, what="SakhTV")
    rows = [row for row in (data if isinstance(data, list) else []) if isinstance(row, dict)]
    chosen = None
    for row in rows:
        if str(row.get("episode_index") or "") == str(episode_index):
            chosen = row
            break
    if chosen is None and rows:
        chosen = rows[0]
    stream = clean_url((chosen or {}).get("episode_playlist"))
    if not stream:
        raise ProviderError("SakhTV не отдал поток этой серии")
    return {
        "url": stream,
        "kind": "hls" if ".m3u8" in stream.lower() else "video",
        "title": "",
        "headers": headers,
    }



