"""Filmix (filmixapp.cyou, API v2): поиск, озвучки, сезоны, качества.

Как устроено (по исходникам модуля Filmix в lampac):

1. Поиск: ``GET {host}/api/v2/search?story=<название>&<параметры приложения>``
   отдаёт список ``{id, title, original_title, poster, year}``. Если сайт
   молчит, поиск повторяется на ``api.filmix.tv/api-fx/list``.
2. Карточка: ``GET {host}/api/v2/post/<id>?<параметры>`` отдаёт
   ``player_links``: для фильма — массив озвучек ``{link, translation}``, для
   сериала — ``playlist[сезон][озвучка][серия]``.
3. Ссылка на фильм выглядит как ``.../file_[2160,1080,720,480].mp4`` — качество
   подставляется заменой суффикса на ``_<q>.mp4``. Из HLS-варианта
   ``/s/<hash>/<путь>`` получается ``/hls/<путь>/index.m3u8?hash=<hash>``.

Без токена Filmix отдаёт только 480p (так же работает и lampac). Токен
бесплатный: его выдаёт консоль filmix.my после ввода кода (см. ``device_code``
ниже); ``filmix_pro`` в настройках открывает качества выше 720p.
"""

from __future__ import annotations

import re
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from ..net import http
from .common import TTLCache, clean_url, digits, get_json, key_of, year_of

SOURCE_ID = "filmix"
TITLE = "Filmix"
NOTE = "фильмы и сериалы, 480p без токена"
NEEDS_TOKEN = False
TOKEN_HINT = "Токен Filmix: кнопка «Получить код» → filmix.my/consoles, затем поле «код»"
HELP_URL = "https://filmix.my/consoles"
GUIDE = (
    "Нажмите «Получить код» — сервер попросит у Filmix пару код/токен.",
    "Откройте filmix.my/consoles и введите показанный код (user_code).",
    "Нажмите «Сохранить»: токен в поле — это доступ к 720p и 1080p.",
    "Без токена Filmix отдаёт только 480p — фильм всё равно откроется.",
)

API_DEFAULT = "http://filmixapp.cyou"
API_FALLBACK = ("http://filmixapp.vip", "http://fxapp.biz")
FXTV_LIST = "https://api.filmix.tv/api-fx/list"
FXTV_UA = (
    "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) 76.0.3809.146/6.0 TV Safari/537.36"
)
QUALITIES = (2160, 1440, 1080, 720, 480)
HLS_LINK_RE = re.compile(r"^(https?://[^/]+)/s/([^/]+)/(.*)$")
DEVICE_ID = secrets.token_hex(8)
_POST_CACHE = TTLCache(ttl=600.0, limit=64)


def _api(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("filmix_api") or API_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else API_DEFAULT


def _token(options: Any) -> str:
    return key_of(options, SOURCE_ID)


def _app_args(token: str) -> str:
    """Параметры приложения Filmix: без них API v2 отвечает пустым списком."""
    return (
        "app_lang=ru_RU&user_dev_apk=2.2.13"
        f"&user_dev_id={DEVICE_ID}&user_dev_name=Xiaomi+24069PC21G"
        f"&user_dev_os=12&user_dev_token={quote(token, safe='')}"
        "&user_dev_vendor=Xiaomi"
    )


def _max_quality(options: Any) -> int:
    """Потолок качества: без токена 480p, с токеном 720p, pro — всё."""
    cfg = options if isinstance(options, dict) else {}
    token = _token(options)
    pro = bool(cfg.get("filmix_pro"))
    if not token:
        return 480
    return 2160 if pro else 720


def _search_fxtv(query: str) -> List[Dict[str, Any]]:
    """Запасной поиск Filmix TV: работает без токена и отдаёт те же id."""
    url = f"{FXTV_LIST}?search={quote(query)}&limit=48"
    data = get_json(url, headers={"user-agent": FXTV_UA}, timeout=12, what="Filmix")
    items = data.get("items") if isinstance(data, dict) else None
    return [row for row in (items or []) if isinstance(row, dict)]


def _looks_alive(api: str) -> bool:
    """Отвечает ли зеркало Filmix хоть каким-то кодом (не сетевой сбой)."""
    try:
        status, _, _ = http(f"{api}/api/v2/search?story=matrix", timeout=8)
    except ProviderError:
        return False
    return 200 <= status < 500


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Filmix по названию (при сбое — через поиск Filmix TV)."""
    api = _api(options)
    token = _token(options)
    url = f"{api}/api/v2/search?story={quote(query)}&{_app_args(token)}"
    error: Optional[ProviderError] = None
    rows: List[Dict[str, Any]] = []
    try:
        data = get_json(url, timeout=12, what="Filmix")
        if isinstance(data, list):
            rows = [row for row in data if isinstance(row, dict)]
        elif isinstance(data, dict):
            rows = [row for row in (data.get("items") or []) if isinstance(row, dict)]
    except ProviderError as exc:
        error = exc
    if not rows:
        try:
            rows = _search_fxtv(query)
        except ProviderError as exc:
            if error is None:
                error = exc
    if not rows and error is not None and not _looks_alive(api):
        raise error
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        post_id = str(row.get("id") or "").strip()
        if not post_id.isdigit() or post_id in seen:
            continue
        title = str(row.get("title") or row.get("original_title") or "").strip()
        if not title:
            continue
        original = str(
            row.get("original_title") or row.get("original_name") or ""
        ).strip()
        seen.add(post_id)
        note = "Filmix · фильм или сериал"
        if original and original.lower() != title.lower():
            note = f"Filmix · {original}"
        items.append(
            {
                "source": SOURCE_ID,
                "id": post_id,
                "title": title,
                "year": year_of(row.get("year"), title),
                "note": note,
                "poster": clean_url(row.get("poster")),
                "duration": 0,
                "link": f"https://filmix.my/search/?q={quote(title)}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _links(item_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """``player_links`` поста Filmix с кэшем на 10 минут."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор Filmix")
    api = _api(options)
    token = _token(options)
    cache_key = f"{api}|{ident}|{token}"
    cached = _POST_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    url = f"{api}/api/v2/post/{ident}?{_app_args(token)}"
    data = get_json(url, timeout=15, what="Filmix")
    if not isinstance(data, dict):
        raise ProviderError("Filmix вернул непонятный ответ")
    links = data.get("player_links")
    if not isinstance(links, dict):
        raise ProviderError("Filmix не отдал озвучки этого фильма")
    if links.get("playlist") == []:
        links["playlist"] = None
    result = {"links": links, "quality": str(data.get("quality") or "")}
    _POST_CACHE.put(cache_key, result)
    return result


def _movie_qualities(movie: Dict[str, Any]) -> List[int]:
    """Качества фильма из ``link`` (``file_[2160,1080,720].mp4``)."""
    found: List[int] = []
    link = str(movie.get("link") or "")
    match = re.search(r"_\[([0-9,]+)\]\.mp4", link)
    if match:
        found = [digits(part, 0) for part in match.group(1).split(",")]
    raw = movie.get("qualities")
    if isinstance(raw, list):
        found.extend(digits(value, 0) for value in raw)
    values = sorted(set(value for value in found if value > 0), reverse=True)
    return values or [480]


def _episodes(voice_value: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Серии перевода: словарь ``{"1": {...}}`` или список озвучек."""
    rows: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(voice_value, dict):
        for key, value in voice_value.items():
            if isinstance(value, dict):
                rows.append((str(key), value))
    elif isinstance(voice_value, list):
        for index, value in enumerate(voice_value, start=1):
            if isinstance(value, dict):
                rows.append((str(index), value))
    return rows


def _episode_qualities(episode: Dict[str, Any]) -> List[int]:
    """Качества серии: список ``qualities`` или заглушка ``_%s.mp4``."""
    raw = episode.get("qualities")
    values: List[int] = []
    if isinstance(raw, list):
        values = [digits(value, 0) for value in raw]
    values = sorted(set(value for value in values if value > 0), reverse=True)
    return values or [480]


def _variants_from_movie(movie: Any, cap: int, out: List[Dict[str, Any]]) -> None:
    for index, row in enumerate(movie if isinstance(movie, list) else []):
        if not isinstance(row, dict):
            continue
        voice = str(row.get("translation") or "Озвучка").strip() or "Озвучка"
        for quality in _movie_qualities(row):
            if quality > cap:
                continue
            out.append(
                {
                    "pick": f"m:{index}:{quality}",
                    "voice": voice,
                    "season": 0,
                    "episode": 0,
                    "quality": f"{quality}p",
                    "kind": "video",
                }
            )


def _variants_from_playlist(playlist: Any, cap: int, out: List[Dict[str, Any]]) -> None:
    if not isinstance(playlist, dict):
        return
    for season_key, voices in playlist.items():
        if not isinstance(voices, dict):
            continue
        season_num = digits(season_key, 1)
        if season_num <= 0:
            season_num = 1
        for voice_index, (voice_name, voice_value) in enumerate(voices.items()):
            for episode_key, episode in _episodes(voice_value):
                episodes_num = digits(episode_key, 0)
                for quality in _episode_qualities(episode):
                    if quality > cap:
                        continue
                    out.append(
                        {
                            "pick": (
                                f"s:{season_key}:{voice_index}:"
                                f"{episode_key}:{quality}"
                            ),
                            "voice": str(voice_name or "Озвучка"),
                            "season": season_num,
                            "episode": episodes_num,
                            "quality": f"{quality}p",
                            "kind": "video",
                        }
                    )


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Filmix: озвучка · сезон · серия · качество (по посту)."""
    data = _links(item_id, options)
    links = data.get("links") or {}
    cap = _max_quality(options)
    out: List[Dict[str, Any]] = []
    movie = links.get("movie")
    if isinstance(movie, list) and movie:
        _variants_from_movie(movie, cap, out)
    else:
        _variants_from_playlist(links.get("playlist"), cap, out)
    return out[:800]


def _best_quality(qualities: List[int], cap: int, wanted: int = 0) -> int:
    """Лучшее допустимое качество; выбранное пользователем — если подходит."""
    allowed = [value for value in qualities if value <= cap] or [min(qualities)]
    if wanted and wanted in allowed:
        return wanted
    return max(allowed)


def _parse_pick(pick: str) -> Tuple[str, List[str]]:
    text = str(pick or "").strip()
    if not text:
        return "", []
    kind, _, rest = text.partition(":")
    return kind, rest.split(":") if rest else []


def _movie_url(links: Dict[str, Any], pick: str, cap: int) -> str:
    movie = links.get("movie")
    rows = [row for row in (movie if isinstance(movie, list) else []) if isinstance(row, dict)]
    if not rows:
        raise ProviderError("Filmix не отдал озвучки этого фильма")
    index = 0
    wanted = 0
    _, parts = _parse_pick(pick)
    if len(parts) >= 2:
        index = digits(parts[0], 0)
        wanted = digits(parts[1], 0)
    if index < 0 or index >= len(rows):
        index = 0
    link = str(rows[index].get("link") or "")
    if not link.startswith(("http://", "https://")):
        raise ProviderError("Filmix не отдал ссылку на фильм")
    quality = _best_quality(_movie_qualities(rows[index]), cap, wanted)
    if "_[" in link:
        return re.sub(r"_\[[0-9,]+\]\.mp4", f"_{quality}.mp4", link)
    return re.sub(r"_\d{3,4}\.mp4", f"_{quality}.mp4", link)


def _episode_url(links: Dict[str, Any], pick: str, cap: int) -> str:
    playlist = links.get("playlist")
    if not isinstance(playlist, dict) or not playlist:
        raise ProviderError("Filmix не отдал серии этого сериала")
    _, parts = _parse_pick(pick)
    season_key = parts[0] if len(parts) > 0 else ""
    voice_index = digits(parts[1], 0) if len(parts) > 1 else 0
    episode_key = parts[2] if len(parts) > 2 else ""
    wanted = digits(parts[3], 0) if len(parts) > 3 else 0
    if season_key not in playlist:
        season_key = next(iter(playlist))
    voices = playlist.get(season_key)
    if not isinstance(voices, dict) or not voices:
        raise ProviderError("Filmix не отдал озвучки этого сезона")
    voice_names = list(voices)
    if voice_index < 0 or voice_index >= len(voice_names):
        voice_index = 0
    episodes = _episodes(voices[voice_names[voice_index]])
    if not episodes:
        raise ProviderError("Filmix не отдал серии этого сезона")
    chosen = next((row for row in episodes if row[0] == episode_key), episodes[0])
    episode = chosen[1]
    link = str(episode.get("link") or "")
    if not link.startswith(("http://", "https://")):
        raise ProviderError("Filmix не отдал ссылку на серию")
    quality = _best_quality(_episode_qualities(episode), cap, wanted)
    if "_%s.mp4" in link:
        return link.replace("_%s.mp4", f"_{quality}.mp4")
    if "_[" in link:
        return re.sub(r"_\[[0-9,]+\]\.mp4", f"_{quality}.mp4", link)
    return link


def _to_hls(url: str, options: Any) -> str:
    """MP4-ссылку Filmix можно отдать как HLS (/hls/<путь>/index.m3u8)."""
    cfg = options if isinstance(options, dict) else {}
    if cfg.get("filmix_hls") is False:
        return url
    if re.search(r"/(HDR10p?|HEVC)/", url):
        return url
    match = HLS_LINK_RE.match(url)
    if not match:
        return url
    return f"{match.group(1)}/hls/{match.group(3)}/index.m3u8?hash={match.group(2)}"


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток Filmix для выбранного варианта (озвучка/серия/качество)."""
    data = _links(item_id, options)
    links = data.get("links") or {}
    cap = _max_quality(options)
    kind, _ = _parse_pick(pick)
    if kind == "s":
        url = _episode_url(links, pick, cap)
    elif kind == "m":
        url = _movie_url(links, pick, cap)
    else:
        playlist = links.get("playlist")
        movie = links.get("movie")
        if isinstance(movie, list) and movie:
            url = _movie_url(links, "", cap)
        elif isinstance(playlist, dict) and playlist:
            url = _episode_url(links, "", cap)
        else:
            raise ProviderError("Filmix не отдал поток: фильм недоступен")
    stream = _to_hls(url, options)
    api = _api(options)
    return {
        "url": stream,
        "kind": "hls" if ".m3u8" in stream.lower() else "video",
        "title": "",
        "headers": {"Referer": api + "/", "Origin": api},
    }


def device_code(options: Dict[str, Any]) -> Dict[str, Any]:
    """Код для консоли Filmix: ``user_code`` вводится на сайте, ``value`` — токен."""
    api = _api(options)
    data = get_json(
        f"{api}/api/v2/token_request?{_app_args('')}", timeout=12, what="Filmix"
    )
    if not isinstance(data, dict):
        raise ProviderError("Filmix не выдал код")
    user_code = str(data.get("user_code") or "").strip()
    value = str(data.get("code") or "").strip()
    if not user_code or not value:
        raise ProviderError("Filmix не выдал код: попробуйте позже")
    return {
        "userCode": user_code,
        "value": value,
        "instruction": (
            f"Откройте {HELP_URL} и введите код {user_code}, "
            "затем нажмите «Сохранить»: токен уже получен."
        ),
    }



