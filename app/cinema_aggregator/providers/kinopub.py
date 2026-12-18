"""KinoPub (api.srvkp.com): поиск и потоки по подписке kino.pub.

API (по модулю KinoPub из lampac):

1. Поиск: ``GET /v1/items/search?q=<название>&access_token=<токен>&field=title``.
2. Карточка: ``GET /v1/items/<id>?access_token=<токен>`` — фильм приходит в
   ``item.videos`` (файлы + аудиодорожки), сериал — в ``item.seasons``.
3. Поток: ``files[].url.hls`` (аудиодорожка выбирается заменой ``a1.m3u8``
   на ``a<index>.m3u8``), ``url.hls4`` или ``url.http``.

Токен получается один раз через устройство: ``/oauth2/device`` с
``client_id=xbmc`` отдаёт ``user_code`` (вводится на kino.pub/device), затем
``grant_type=device_token`` возвращает ``access_token`` (см. ``device_code``
и ``device_token`` ниже).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from ..net import http, text_of
from .common import (
    TTLCache,
    clean_url,
    digits,
    get_json,
    key_of,
    parse_json_body,
    year_of,
)

SOURCE_ID = "kinopub"
TITLE = "KinoPub"
NOTE = "фильмы и сериалы по подписке kino.pub"
NEEDS_TOKEN = True
TOKEN_HINT = "Токен KinoPub: кнопка «Получить код» → kino.pub/device"
HELP_URL = "https://kino.pub/device"
GUIDE = (
    "Нажмите «Получить код» — появится код активации и откроется kino.pub/device.",
    "Введите код на сайте под своим аккаунтом kino.pub.",
    "Нажмите «Проверить активацию» — в поле попадёт access_token.",
    "KinoPub играет только фильмы из вашей подписки (или купленные).",
)

API_DEFAULT = "https://api.srvkp.com"
CLIENT_ID = "xbmc"
CLIENT_SECRET = "cgg3gtifu46urtfp2zp1nqtba0k2ezxh"
_ITEM_CACHE = TTLCache(ttl=600.0, limit=64)


def _api(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("kinopub_api") or API_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else API_DEFAULT


def _token(options: Any) -> str:
    return key_of(options, SOURCE_ID)


def _poster(item: Dict[str, Any]) -> str:
    posters = item.get("posters")
    if isinstance(posters, dict):
        for name in ("medium", "large", "big", "small"):
            url = clean_url(posters.get(name))
            if url:
                return url
        for value in posters.values():
            url = clean_url(value)
            if url:
                return url
    return ""


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск KinoPub по названию (нужен access_token)."""
    token = _token(options)
    if not token:
        return []
    url = (
        f"{_api(options)}/v1/items/search?q={quote(query)}"
        f"&access_token={quote(token, safe='')}&field=title&perpage=50"
    )
    data = get_json(url, timeout=15, what="KinoPub")
    rows = data.get("items") if isinstance(data, dict) else None
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("id") or "").strip()
        if not item_id.isdigit() or item_id in seen:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        if str(row.get("type") or "").lower() == "3d":
            continue
        seen.add(item_id)
        voice = str(row.get("voice") or "").strip()
        note = "KinoPub · " + (voice if voice else "фильм или сериал")
        items.append(
            {
                "source": SOURCE_ID,
                "id": item_id,
                "title": title,
                "year": year_of(row.get("year"), title),
                "note": note,
                "poster": _poster(row),
                "duration": 0,
                "link": f"https://kino.pub/item/{item_id}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _item(item_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Карточка KinoPub (``item``) с кэшем на 10 минут."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор KinoPub")
    token = _token(options)
    if not token:
        raise ProviderError("Введите токен KinoPub в «Ключи источников»")
    cache_key = f"{_api(options)}|{ident}|{token}"
    cached = _ITEM_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    url = f"{_api(options)}/v1/items/{ident}?access_token={quote(token, safe='')}"
    data = get_json(url, timeout=15, what="KinoPub")
    item = data.get("item") if isinstance(data, dict) else None
    if not isinstance(item, dict) or (
        item.get("videos") is None and item.get("seasons") is None
    ):
        raise ProviderError("KinoPub не отдал этот фильм (нет в подписке?)")
    _ITEM_CACHE.put(cache_key, item)
    return item


def _audio_voice(audio: Any) -> str:
    """Название озвучки KinoPub: автор, тип или язык дорожки."""
    if not isinstance(audio, dict):
        return "Дорожка"
    author = audio.get("author") if isinstance(audio.get("author"), dict) else {}
    kind = audio.get("type") if isinstance(audio.get("type"), dict) else {}
    name = str(author.get("title") or kind.get("title") or "").strip()
    if name:
        return name
    lang = str(audio.get("lang") or "").strip()
    return "Оригинал" if lang == "eng" else (lang or "Дорожка")


def _files(value: Any) -> List[Dict[str, Any]]:
    rows = [
        row
        for row in (value if isinstance(value, list) else [])
        if isinstance(row, dict)
    ]
    rows.sort(key=lambda row: -digits(row.get("quality"), 0))
    return rows


def _audios(value: Any) -> List[Dict[str, Any]]:
    return [
        row
        for row in (value if isinstance(value, list) else [])
        if isinstance(row, dict)
    ]


def _stream_of(
    file: Dict[str, Any], audio_index: int, options: Dict[str, Any]
) -> Tuple[str, str]:
    """Ссылка и вид потока для файла и выбранной аудиодорожки."""
    cfg = options if isinstance(options, dict) else {}
    filetype = str(cfg.get("kinopub_filetype") or "hls").lower()
    urls = file.get("url") if isinstance(file.get("url"), dict) else {}
    hls = clean_url(urls.get("hls"))
    hls4 = clean_url(urls.get("hls4"))
    plain = clean_url(urls.get("http"))
    if filetype == "http" and plain:
        return plain, "hls" if ".m3u8" in plain.lower() else "video"
    if filetype == "hls4" and hls4:
        return hls4, "hls"
    if hls:
        if audio_index > 1 and "a1.m3u8" in hls:
            hls = hls.replace("a1.m3u8", f"a{audio_index}.m3u8")
        return hls, "hls"
    if hls4:
        return hls4, "hls"
    if plain:
        return plain, "hls" if ".m3u8" in plain.lower() else "video"
    return "", ""


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты KinoPub: озвучка (аудиодорожка) и качество файла."""
    item = _item(item_id, options)
    out: List[Dict[str, Any]] = []
    videos = item.get("videos")
    if isinstance(videos, list) and videos:
        for v_index, video in enumerate(videos[:2]):
            if not isinstance(video, dict):
                continue
            files = _files(video.get("files"))
            audios = _audios(video.get("audios")) or [{"index": 0, "lang": "rus"}]
            for audio in audios[:16]:
                a_index = digits(audio.get("index"), 1) or 1
                voice = _audio_voice(audio)
                for file in files:
                    url, kind = _stream_of(file, a_index, options)
                    if not url:
                        continue
                    quality = str(file.get("quality") or "").strip() or "auto"
                    out.append(
                        {
                            "pick": f"m:{v_index}:{a_index}:{quality}",
                            "voice": voice,
                            "season": 0,
                            "episode": 0,
                            "quality": quality,
                            "kind": kind or "video",
                        }
                    )
        return out[:400]
    seasons = item.get("seasons")
    for season in seasons if isinstance(seasons, list) else []:
        if not isinstance(season, dict):
            continue
        season_num = digits(season.get("number"), 0)
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            ep_num = digits(episode.get("number"), 0)
            files = _files(episode.get("files"))
            audios = _audios(episode.get("audios")) or [{"index": 0, "lang": "rus"}]
            for audio in audios[:16]:
                a_index = digits(audio.get("index"), 1) or 1
                voice = _audio_voice(audio)
                for file in files:
                    url, kind = _stream_of(file, a_index, options)
                    if not url:
                        continue
                    quality = str(file.get("quality") or "").strip() or "auto"
                    out.append(
                        {
                            "pick": f"s:{season_num}:{ep_num}:{a_index}:{quality}",
                            "voice": voice,
                            "season": season_num,
                            "episode": ep_num,
                            "quality": quality,
                            "kind": kind or "video",
                        }
                    )
    return out[:800]


def _pick_parts(pick: str) -> Tuple[str, List[str]]:
    text = str(pick or "").strip()
    if not text:
        return "", []
    kind, _, rest = text.partition(":")
    return kind, rest.split(":") if rest else []


def _choose_audio(audios: List[Dict[str, Any]], index: int) -> int:
    """Индекс аудиодорожки: выбранный, если он есть у файла."""
    if not audios:
        return max(1, index)
    for audio in audios:
        if digits(audio.get("index"), 0) == index:
            return index
    return digits(audios[0].get("index"), 1) or 1


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток KinoPub для выбранной аудиодорожки/серии/качества."""
    item = _item(item_id, options)
    kind, parts = _pick_parts(pick)
    video: Optional[Dict[str, Any]] = None
    audio_index = 1
    wanted_quality = ""
    if kind == "s":
        season_num = digits(parts[0], 0) if len(parts) > 0 else 0
        ep_num = digits(parts[1], 0) if len(parts) > 1 else 0
        audio_index = digits(parts[2], 1) if len(parts) > 2 else 1
        wanted_quality = parts[3] if len(parts) > 3 else ""
        for season in item.get("seasons") or []:
            if not isinstance(season, dict) or digits(season.get("number"), 0) != season_num:
                continue
            for episode in season.get("episodes") or []:
                if isinstance(episode, dict) and digits(episode.get("number"), 0) == ep_num:
                    video = episode
                    break
            break
        if video is None and season_num == 0:
            seasons = [
                season
                for season in (item.get("seasons") or [])
                if isinstance(season, dict) and season.get("episodes")
            ]
            if seasons:
                first_episode = seasons[0]["episodes"][0]
                if isinstance(first_episode, dict):
                    video = first_episode
        if video is None:
            raise ProviderError("KinoPub не отдал эту серию")
    else:
        v_index = digits(parts[0], 0) if parts else 0
        if len(parts) > 1:
            audio_index = digits(parts[1], 1) or 1
        if len(parts) > 2:
            wanted_quality = parts[2]
        videos = [row for row in (item.get("videos") or []) if isinstance(row, dict)]
        if not videos:
            raise ProviderError("KinoPub не отдал видео фильма")
        video = videos[v_index] if 0 <= v_index < len(videos) else videos[0]
    files = _files(video.get("files"))
    if not files:
        raise ProviderError("KinoPub не отдал файлы видео")
    audio_index = _choose_audio(_audios(video.get("audios")), audio_index)
    chosen = files[0]
    if wanted_quality:
        for file in files:
            if str(file.get("quality") or "").strip() == wanted_quality:
                chosen = file
                break
    url, stream_kind = _stream_of(chosen, audio_index, options)
    if not url:
        raise ProviderError("KinoPub не отдал ссылку на поток")
    return {
        "url": url,
        "kind": stream_kind or "hls",
        "title": "",
        "headers": {"Referer": "https://kino.pub/", "Origin": "https://kino.pub"},
    }


def device_code(options: Dict[str, Any]) -> Dict[str, Any]:
    """Первый шаг входа: код активации для kino.pub/device."""
    api = _api(options)
    url = (
        f"{api}/oauth2/device?grant_type=device_code"
        f"&client_id={CLIENT_ID}&client_secret={CLIENT_SECRET}"
    )
    status, _, body = http(url, data=b"", method="POST", timeout=15)
    data = parse_json_body(status, body, "KinoPub")
    user_code = str((data or {}).get("user_code") or "").strip()
    code = str((data or {}).get("code") or "").strip()
    if not user_code or not code:
        raise ProviderError("KinoPub не выдал код активации")
    return {
        "userCode": user_code,
        "code": code,
        "instruction": (
            "Откройте https://kino.pub/device, введите код "
            f"{user_code}, затем нажмите «Проверить активацию»."
        ),
    }


def device_token(options: Dict[str, Any], code: str) -> Dict[str, Any]:
    """Второй шаг входа: обмен кода активации на access_token."""
    api = _api(options)
    value = str(code or "").strip()
    if not value:
        raise ProviderError("Не передан код активации KinoPub")
    url = (
        f"{api}/oauth2/device?grant_type=device_token"
        f"&client_id={CLIENT_ID}&client_secret={CLIENT_SECRET}"
        f"&code={quote(value, safe='')}"
    )
    status, _, body = http(url, data=b"", method="POST", timeout=15)
    data = parse_json_body(status, body, "KinoPub")
    token = str((data or {}).get("access_token") or "").strip()
    if not token:
        raise ProviderError(
            "KinoPub ещё не подтвердил код: введите его на kino.pub/device и повторите"
        )
    return {"value": token}


