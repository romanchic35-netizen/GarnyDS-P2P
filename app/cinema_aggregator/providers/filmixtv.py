"""Filmix TV (api.filmix.tv): личный вход по логину/паролю filmix.tv.

API (по модулю FilmixTV из lampac):

1. ``GET /api-fx/request-token`` → ``{"token": "<hash>"}`` — «соль» сессии,
   она передаётся заголовком ``hash``.
2. ``POST /api-fx/auth`` с ``{"user_name", "user_passw", "session": true}`` →
   ``{"accessToken", "refreshToken"}``; токен живёт недолго, поэтому
   обновляется сам (кэш 4 минуты).
3. ``GET /api-fx/list?search=<название>&limit=48`` — поиск.
4. ``GET /api-fx/post/<id>/video-links`` — фильмы (список озвучек с файлами)
   или сериалы (озвучка → сезон → серия → файлы).

Ключ источника — ``логин:пароль`` от filmix.tv (тариф TV), как в lampac
(``user_apitv`` + ``passwd_apitv``).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple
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

SOURCE_ID = "filmixtv"
TITLE = "Filmix TV"
NOTE = "фильмы и сериалы, вход по логину filmix.tv"
NEEDS_TOKEN = True
TOKEN_HINT = "Логин:пароль от filmix.tv (тариф TV), например mail@site.ru:пароль"
HELP_URL = "https://filmix.tv"
GUIDE = (
    "Нужна подписка Filmix TV: тот же логин и пароль, что на filmix.tv.",
    "Введите ключ в виде логин:пароль (одно поле).",
    "Сервер сам получит accessToken и будет обновлять его без вас.",
)

HOST = "https://api.filmix.tv"
UA = (
    "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) 76.0.3809.146/6.0 TV Safari/537.36"
)
SESSION_TTL = 240.0
_POST_CACHE = TTLCache(ttl=600.0, limit=64)
_SESSIONS: Dict[str, Tuple[float, str, str]] = {}
_SESSION_LOCK = threading.Lock()


def _headers(token: str = "", salt: str = "") -> Dict[str, str]:
    headers = {"user-agent": UA, "accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if salt:
        headers["hash"] = salt
    return headers


def _login_parts(options: Any) -> Tuple[str, str]:
    parts = split_key(key_of(options, SOURCE_ID), 2)
    if len(parts) != 2:
        raise ProviderError(
            "Нужен ключ Filmix TV в виде логин:пароль от filmix.tv"
        )
    return parts[0], parts[1]


def _session(options: Any) -> Tuple[str, str]:
    """Пара (accessToken, hash) для логина из ключей; кэш 4 минуты."""
    login, password = _login_parts(options)
    cache_key = f"{login}:{password}"
    now = time.time()
    with _SESSION_LOCK:
        cached = _SESSIONS.get(cache_key)
        if cached and now < cached[0]:
            return cached[1], cached[2]
    salt_data = get_json(
        f"{HOST}/api-fx/request-token", headers=_headers(), timeout=12, what="Filmix TV"
    )
    salt = str((salt_data or {}).get("token") or "") if isinstance(salt_data, dict) else ""
    if not salt:
        raise ProviderError("Filmix TV не выдал hash сессии")
    auth = post_json(
        f"{HOST}/api-fx/auth",
        {"user_name": login, "user_passw": password, "session": True},
        headers=_headers(salt=salt),
        timeout=15,
        what="Filmix TV",
    )
    token = ""
    if isinstance(auth, dict):
        token = str(auth.get("accessToken") or "").strip()
        if not token and auth.get("msg"):
            raise ProviderError(f"Filmix TV: {auth.get('msg')}")
    if not token:
        raise ProviderError("Filmix TV не принял логин или пароль")
    with _SESSION_LOCK:
        _SESSIONS[cache_key] = (now + SESSION_TTL, token, salt)
    return token, salt


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Filmix TV по названию (нужен вход)."""
    token, salt = _session(options)
    url = f"{HOST}/api-fx/list?search={quote(query)}&limit=48"
    data = get_json(url, headers=_headers(token, salt), timeout=15, what="Filmix TV")
    rows = data.get("items") if isinstance(data, dict) else None
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        post_id = str(row.get("id") or "").strip()
        if not post_id.isdigit() or post_id in seen:
            continue
        title = str(row.get("title") or row.get("original_title") or "").strip()
        if not title:
            continue
        original = str(row.get("original_name") or row.get("original_title") or "").strip()
        seen.add(post_id)
        note = "Filmix TV · фильм или сериал"
        if original and original.lower() != title.lower():
            note = f"Filmix TV · {original}"
        items.append(
            {
                "source": SOURCE_ID,
                "id": post_id,
                "title": title,
                "year": year_of(row.get("year"), title),
                "note": note,
                "poster": clean_url(row.get("poster")),
                "duration": 0,
                "link": f"https://filmix.tv/search/?q={quote(title)}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _files(value: Any) -> List[Tuple[str, int]]:
    """Файлы озвучки/серии: ``(url, качество)`` по убыванию качества."""
    rows: List[Tuple[str, int]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        url = clean_url(item.get("url"))
        if not url:
            continue
        rows.append((url, digits(item.get("quality"), 0)))
    rows.sort(key=lambda row: -row[1])
    return rows


def _raw(item_id: str, options: Dict[str, Any]) -> Any:
    """``video-links`` поста Filmix TV: список (фильм) или словарь (сериал)."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор Filmix TV")
    cache_key = f"{ident}"
    cached = _POST_CACHE.get(cache_key)
    if cached is not None:
        return cached
    token, salt = _session(options)
    url = f"{HOST}/api-fx/post/{ident}/video-links"
    data = get_json(url, headers=_headers(token, salt), timeout=18, what="Filmix TV")
    if not isinstance(data, (list, dict)):
        raise ProviderError("Filmix TV не отдал ссылки этого фильма")
    _POST_CACHE.put(cache_key, data)
    return data


def _movies(data: Any) -> List[Dict[str, Any]]:
    """Фильм: озвучки с файлами (формат lampac: voiceover + files)."""
    rows: List[Dict[str, Any]] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        files = _files(item.get("files"))
        if not files:
            continue
        rows.append(
            {
                "voice": str(item.get("voiceover") or "Озвучка").strip() or "Озвучка",
                "files": files,
            }
        )
    return rows


def _serials(data: Any) -> List[Dict[str, Any]]:
    """Сериал: озвучка → сезон → серия → файлы (словарь по переводам)."""
    rows: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return rows
    for voice_name, seasons in data.items():
        if not isinstance(seasons, dict):
            continue
        seasons_list: List[Dict[str, Any]] = []
        for season_key, season in seasons.items():
            if not isinstance(season, dict):
                continue
            episodes_raw = season.get("episodes")
            episodes: List[Dict[str, Any]] = []
            if isinstance(episodes_raw, dict):
                pairs = list(episodes_raw.items())
            elif isinstance(episodes_raw, list):
                pairs = [(str(index), value) for index, value in enumerate(episodes_raw, 1)]
            else:
                pairs = []
            for episode_key, episode in pairs:
                if not isinstance(episode, dict):
                    continue
                files = _files(episode.get("files"))
                if not files:
                    continue
                number = digits(episode.get("episode"), 0) or digits(
                    str(episode_key).lstrip("eE"), 0
                )
                episodes.append({"episode": number, "files": files})
            if not episodes:
                continue
            number = digits(season.get("season"), 0) or digits(season_key, 0)
            seasons_list.append({"season": number, "episodes": episodes})
        if seasons_list:
            rows.append({"voice": str(voice_name or "Озвучка"), "seasons": seasons_list})
    return rows


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Filmix TV: озвучка · сезон · серия · качество."""
    data = _raw(item_id, options)
    out: List[Dict[str, Any]] = []
    movies = _movies(data)
    if movies:
        for voice_index, movie in enumerate(movies):
            for url, quality in movie["files"]:
                out.append(
                    {
                        "pick": f"m:{voice_index}:{quality}",
                        "voice": movie["voice"],
                        "season": 0,
                        "episode": 0,
                        "quality": f"{quality}p",
                        "kind": "hls" if ".m3u8" in url.lower() else "video",
                    }
                )
        return out
    for voice_index, voice in enumerate(_serials(data)):
        for s_index, season in enumerate(voice["seasons"]):
            for e_index, episode in enumerate(season["episodes"]):
                for url, quality in episode["files"]:
                    out.append(
                        {
                            "pick": (
                                f"s:{voice_index}:{s_index}:{e_index}:{quality}"
                            ),
                            "voice": voice["voice"],
                            "season": season["season"],
                            "episode": episode["episode"],
                            "quality": f"{quality}p",
                            "kind": "hls" if ".m3u8" in url.lower() else "video",
                        }
                    )
    return out[:800]


def _pick_file(files: List[Tuple[str, int]], wanted: int) -> str:
    """Файл выбранного качества (или лучший, если такого нет)."""
    if not files:
        raise ProviderError("Filmix TV не отдал ссылку на видео")
    for url, quality in files:
        if wanted and quality == wanted:
            return url
    return files[0][0]


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток Filmix TV для выбранного варианта (озвучка/серия/качество)."""
    data = _raw(item_id, options)
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    url = ""
    movies = _movies(data)
    if movies:
        voice_index = digits(parts[0], 0) if parts else 0
        wanted = digits(parts[1], 0) if len(parts) > 1 else 0
        if voice_index < 0 or voice_index >= len(movies):
            voice_index = 0
        url = _pick_file(movies[voice_index]["files"], wanted)
    else:
        voices = _serials(data)
        if not voices:
            raise ProviderError("Filmix TV не отдал ссылки этого фильма")
        voice_index = digits(parts[0], 0) if len(parts) > 0 else 0
        s_index = digits(parts[1], 0) if len(parts) > 1 else 0
        e_index = digits(parts[2], 0) if len(parts) > 2 else 0
        wanted = digits(parts[3], 0) if len(parts) > 3 else 0
        if voice_index < 0 or voice_index >= len(voices):
            voice_index = 0
        seasons = voices[voice_index]["seasons"]
        if s_index < 0 or s_index >= len(seasons):
            s_index = 0
        episodes = seasons[s_index]["episodes"]
        if e_index < 0 or e_index >= len(episodes):
            e_index = 0
        url = _pick_file(episodes[e_index]["files"], wanted)
    return {
        "url": url,
        "kind": "hls" if ".m3u8" in url.lower() else "video",
        "title": "",
        "headers": {"Referer": "https://filmix.tv/", "Origin": "https://filmix.tv"},
    }


