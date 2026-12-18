"""Alloha (apbugall.org): фильмы и сериалы по партнёрскому ключу.

API (по модулю Alloha из lampac):

1. Ключ партнёра — ``token`` (Bearer для API) и ``secret_token`` (ссылка
   ``/direct``); в каталоге они хранятся одной строкой ``token:secret_token``.
2. Поиск: ``GET {apihost}/movies/name/list?name=<название>`` → ``data[]``
   (``name``, ``year``, ``token``, ``poster``, ``category.slug``,
   ``translations``, ``seasons``).
3. Карточка по токену фильма: ``GET {apihost}/movies/token/<token>``.
4. Поток: ``GET {linkhost}/direct?secret_token=&token_movie=&ip=&translation=``
   (для серии ещё ``&season=&episode=``) → ``file.hlsSource[].quality`` —
   словарь ``{"1080": "url"}``; берётся источник с ``default: true``.

``ip`` в запросе — внешний IP сервера комнаты: Alloha привязывает ссылку к
нему, поэтому поток смотрится через прокси комнаты.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from ..net import http, text_of
from .common import TTLCache, clean_url, digits, get_json, key_of, split_key, year_of

SOURCE_ID = "alloha"
TITLE = "Alloha"
NOTE = "фильмы и сериалы, партнёрский ключ Alloha"
NEEDS_TOKEN = True
TOKEN_HINT = "Ключ Alloha в виде token:secret_token (из партнёрского кабинета)"
HELP_URL = "https://alloha.tv"
GUIDE = (
    "Нужен партнёрский доступ Alloha (token и secret_token).",
    "Введите ключ одним полем в виде token:secret_token.",
    "Первый — Bearer для поиска, второй — подпись ссылки /direct.",
)

API_DEFAULT = "https://apbugall.org/v2"
LINK_DEFAULT = "https://torso-as.stloadi.live"
_IP_CACHE = TTLCache(ttl=600.0, limit=4)
_POST_CACHE = TTLCache(ttl=600.0, limit=64)


def _cfg(options: Any) -> Tuple[str, str, str, str]:
    """(apihost, linkhost, token, secret_token) из ключа ``token:secret``."""
    cfg = options if isinstance(options, dict) else {}
    host = str(cfg.get("alloha_api") or API_DEFAULT).strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = API_DEFAULT
    link = str(cfg.get("alloha_link") or LINK_DEFAULT).strip().rstrip("/")
    if not link.startswith(("http://", "https://")):
        link = LINK_DEFAULT
    parts = split_key(key_of(options, SOURCE_ID), 2)
    token = parts[0] if parts else ""
    secret = parts[1] if len(parts) > 1 else ""
    return host, link, token, secret


def _headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Alloha по названию (нужен token)."""
    host, _link, token, _secret = _cfg(options)
    if not token:
        return []
    url = f"{host}/movies/name/list?name={quote(query)}"
    data = get_json(url, headers=_headers(token), timeout=15, what="Alloha")
    rows = data.get("data") if isinstance(data, dict) else None
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        movie_token = str(row.get("token") or "").strip()
        title = str(row.get("name") or row.get("original_name") or "").strip()
        if not movie_token or not title or movie_token in seen:
            continue
        seen.add(movie_token)
        original = str(row.get("original_name") or "").strip()
        category = row.get("category") if isinstance(row.get("category"), dict) else {}
        slug = str(category.get("slug") or "").strip()
        note = "Alloha · " + ("сериал" if slug == "series" else "фильм")
        if original and original != title:
            note += f" ({original})"
        items.append(
            {
                "source": SOURCE_ID,
                "id": movie_token,
                "title": title,
                "year": year_of(row.get("year"), title),
                "note": note,
                "poster": clean_url(row.get("poster")),
                "duration": 0,
                "link": f"https://alloha.tv/search?q={quote(title)}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _movie(movie_token: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Карточка Alloha по токену фильма (кэш 10 минут)."""
    ident = str(movie_token or "").strip()
    if not ident:
        raise ProviderError("Некорректный идентификатор Alloha")
    cached = _POST_CACHE.get(ident)
    if isinstance(cached, dict):
        return cached
    host, _link, token, _secret = _cfg(options)
    if not token:
        raise ProviderError("Введите ключ Alloha в «Ключи источников»")
    url = f"{host}/movies/token/{quote(ident, safe='')}"
    data = get_json(url, headers=_headers(token), timeout=15, what="Alloha")
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict) or not (
        isinstance(payload.get("category"), dict) or payload.get("translations")
    ):
        raise ProviderError("Alloha не отдал этот фильм")
    _POST_CACHE.put(ident, payload)
    return payload


def _quality_of(translation: Dict[str, Any], m4s: bool) -> str:
    if translation.get("uhd") and m4s:
        return "2160p"
    return str(translation.get("quality") or "").strip()


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Alloha: озвучки фильма или серии сериала."""
    data = _movie(item_id, options)
    m4s = bool((options or {}).get("alloha_m4s")) if isinstance(options, dict) else False
    category = data.get("category") if isinstance(data.get("category"), dict) else {}
    slug = str(category.get("slug") or "")
    out: List[Dict[str, Any]] = []
    if slug in ("movie", "anime"):
        for tr in data.get("translations") or []:
            if not isinstance(tr, dict):
                continue
            tr_id = digits(tr.get("id"), 0)
            if not tr_id:
                continue
            out.append(
                {
                    "pick": f"m:{tr_id}",
                    "voice": str(tr.get("name") or "Озвучка").strip() or "Озвучка",
                    "season": 0,
                    "episode": 0,
                    "quality": _quality_of(tr, m4s),
                    "kind": "hls",
                }
            )
        return out
    for season in data.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        season_num = digits(season.get("season"), 0)
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            ep_num = digits(episode.get("episode"), 0)
            seen = set()
            for tr in episode.get("translations") or []:
                if not isinstance(tr, dict):
                    continue
                tr_id = digits(tr.get("id"), 0)
                if not tr_id or tr_id in seen:
                    continue
                seen.add(tr_id)
                out.append(
                    {
                        "pick": f"s:{season_num}:{ep_num}:{tr_id}",
                        "voice": str(tr.get("name") or "Озвучка").strip() or "Озвучка",
                        "season": season_num,
                        "episode": ep_num,
                        "quality": _quality_of(tr, m4s),
                        "kind": "hls",
                    }
                )
    return out[:800]


def _ip() -> str:
    """Внешний IP сервера комнаты: Alloha подписывает ссылку на него."""
    cached = _IP_CACHE.get("ip")
    if cached:
        return str(cached)
    try:
        status, _headers, body = http("https://api.ipify.org", timeout=8)
    except ProviderError:
        return ""
    value = text_of(body).strip() if status == 200 else ""
    if value and len(value) <= 45:
        _IP_CACHE.put("ip", value)
        return value
    return ""


def _first_translation(data: Dict[str, Any]) -> int:
    """Первый id озвучки: для фильма — из translations, для сериала — из серии."""
    for tr in data.get("translations") or []:
        if isinstance(tr, dict) and digits(tr.get("id"), 0):
            return digits(tr.get("id"), 0)
    for season in data.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            for tr in episode.get("translations") or []:
                if isinstance(tr, dict) and digits(tr.get("id"), 0):
                    return digits(tr.get("id"), 0)
    return 0


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток Alloha: ``/direct`` по переводу (и серии), качество из hlsSource."""
    data = _movie(item_id, options)
    host, link, token, secret = _cfg(options)
    if not secret:
        raise ProviderError(
            "Нужен secret_token Alloha: ключ хранится как token:secret_token"
        )
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    season = 0
    episode = 0
    translation = 0
    if kind == "m" and parts:
        translation = digits(parts[0], 0)
    elif kind == "s" and len(parts) >= 3:
        season = digits(parts[0], 0)
        episode = digits(parts[1], 0)
        translation = digits(parts[2], 0)
    if not translation:
        translation = _first_translation(data)
    url = (
        f"{link}/direct?secret_token={quote(secret, safe='')}"
        f"&token_movie={quote(str(item_id), safe='')}"
        f"&ip={quote(_ip(), safe='')}&translation={translation}"
    )
    if season:
        url += f"&season={season}"
    if episode:
        url += f"&episode={episode}"
    if isinstance(options, dict) and options.get("alloha_m4s"):
        url += "&av1=true"
    payload = get_json(url, timeout=15, what="Alloha")
    direct = payload.get("data") if isinstance(payload, dict) else None
    file_data = direct.get("file") if isinstance(direct, dict) else None
    sources = file_data.get("hlsSource") if isinstance(file_data, dict) else None
    chosen: Optional[Dict[str, Any]] = None
    for row in sources if isinstance(sources, list) else []:
        if not isinstance(row, dict):
            continue
        if row.get("default") or chosen is None:
            chosen = row
            if row.get("default"):
                break
    best = ""
    best_quality = -1
    qualities = (chosen or {}).get("quality") if isinstance(chosen, dict) else None
    if isinstance(qualities, dict):
        for name, value in qualities.items():
            stream = clean_url(value)
            if not stream:
                continue
            number = digits(name, 0)
            if number > best_quality:
                best, best_quality = stream, number
    if not best:
        raise ProviderError("Alloha не отдал ссылку на поток")
    return {
        "url": best,
        "kind": "hls",
        "title": "",
        "headers": {},
    }

