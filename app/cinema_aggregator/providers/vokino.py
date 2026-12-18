"""VoKino (api.vokino.org): агрегатор балансеров по подписке vokino.pro.

API (по модулю VoKino из lampac):

1. Вход: ``GET /v2/auth?email=<л>&passwd=<п>&deviceid=<8 символов>`` →
   ``{"authToken"}``; дальше токен идёт параметром ``token``.
2. Карточка: ``GET /v2/view/<kinopoisk_id>?token=`` → ``online`` — список
   доступных балансеров (``Vokino``, ``Filmix``, ``Alloha``, ``HDVB`` …).
3. Выдача балансера: ``GET /v2/online/<balancer>/<id>?token=&<перевод>`` →
   ``menu`` (озвучки) и ``channels``: у фильма это потоки с ``stream_url``,
   у сериала — сезоны (``submenu``) с сериями.
4. Поток бывает ``stream_url`` (готовая ссылка) или ``data_url`` (JSON со
   ``streams[].stream_url``, который надо запросить с токеном).

Каталог ищет по названию, а VoKino — по Кинопоиску: id фильма находится
через открытый API Kodik (:func:`common.kinopoisk_lookup`).
"""

from __future__ import annotations

import base64
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from .common import (
    TTLCache,
    clean_url,
    digits,
    get_json,
    key_of,
    kinopoisk_lookup,
    split_key,
)

SOURCE_ID = "vokino"
TITLE = "VoKino"
NOTE = "фильмы и сериалы, агрегатор (нужен токен)"
NEEDS_TOKEN = True
TOKEN_HINT = "E-mail:пароль от vokino.pro или готовый токен"
HELP_URL = "https://vokino.pro"
GUIDE = (
    "Нужна подписка vokino.pro (даёт доступ к десятку балансеров).",
    "Введите ключ в виде e-mail:пароль — сервер сам получит authToken.",
    "Готовый токен тоже подойдёт: вставьте его одним полем.",
)

HOST_DEFAULT = "http://api.vokino.org"
_VIEW_CACHE = TTLCache(ttl=600.0, limit=64)
_ONLINE_CACHE = TTLCache(ttl=600.0, limit=128)
_LOGIN_CACHE = TTLCache(ttl=6 * 3600.0, limit=16)


def _api(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("vokino_host") or HOST_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else HOST_DEFAULT


def _device_id() -> str:
    return secrets.token_hex(4)


def login_token(options: Any, login: str, password: str) -> Dict[str, Any]:
    """Вход в VoKino по e-mail и паролю: возвращает ``{"value": authToken}``."""
    email = str(login or "").strip()
    secret = str(password or "")
    if not email or not secret:
        raise ProviderError("Нужны e-mail и пароль VoKino")
    url = (
        f"{_api(options)}/v2/auth?email={quote(email)}"
        f"&passwd={quote(secret)}&deviceid={_device_id()}"
    )
    data = get_json(url, timeout=15, what="VoKino")
    token = str((data or {}).get("authToken") or "").strip() if isinstance(data, dict) else ""
    if not token:
        message = str((data or {}).get("error") or "") if isinstance(data, dict) else ""
        raise ProviderError("VoKino не принял e-mail или пароль" + (f": {message}" if message else ""))
    _LOGIN_CACHE.put(f"{email}|{secret}", token)
    return {"value": token}


def _token(options: Any) -> str:
    key = key_of(options, SOURCE_ID)
    if not key:
        return ""
    if ":" not in key or "@" not in key:
        return key
    cached = _LOGIN_CACHE.get(key)
    if cached:
        return str(cached)
    parts = split_key(key, 2)
    if len(parts) != 2:
        return key
    return str(login_token(options, parts[0], parts[1]).get("value") or "")


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск VoKino: kinopoisk_id через Kodik, затем список балансеров."""
    token = _token(options)
    if not token:
        return []
    meta = kinopoisk_lookup(query, options)
    if not meta:
        return []
    ident = str(meta.get("kinopoisk") or "")
    if not ident.isdigit():
        return []
    online = _view(ident, options)
    names = list(online.keys())
    if not names:
        return []
    title = str(meta.get("title") or query).strip()
    return [
        {
            "source": SOURCE_ID,
            "id": ident,
            "title": title,
            "year": str(meta.get("year") or ""),
            "note": "VoKino · " + ", ".join(names[:4]),
            "poster": clean_url(meta.get("poster")),
            "duration": 0,
            "link": f"https://vokino.pro/search?q={quote(title)}",
            "overview": "",
            "genre": "",
        }
    ][: max(1, limit)]


def _view(ident: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Балансеры, доступные для фильма по kinopoisk_id."""
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ VoKino в «Ключи источников»")
    key = f"{_api(options)}|{ident}|{token}"
    cached = _VIEW_CACHE.get(key)
    if isinstance(cached, dict):
        return cached
    url = f"{_api(options)}/v2/view/{quote(str(ident), safe='')}?token={quote(token, safe='')}"
    data = get_json(url, timeout=15, what="VoKino")
    online = data.get("online") if isinstance(data, dict) else None
    result: Dict[str, Any] = {}
    if isinstance(online, dict):
        for name, value in online.items():
            if isinstance(value, dict) and value.get("playlist_url"):
                result[str(name)] = value
    _VIEW_CACHE.put(key, result)
    return result


def _online(
    balancer: str, ident: str, query: str, options: Dict[str, Any]
) -> Dict[str, Any]:
    """Выдача балансера: ``menu`` (озвучки) и ``channels`` (потоки/сезоны)."""
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ VoKino в «Ключи источников»")
    url = (
        f"{_api(options)}/v2/online/{quote(balancer.lower(), safe='')}/"
        f"{quote(str(ident), safe='')}?token={quote(token, safe='')}"
    )
    if query:
        url += f"&{query}"
    cached = _ONLINE_CACHE.get(url)
    if isinstance(cached, dict):
        return cached
    data = get_json(url, timeout=15, what="VoKino")
    if not isinstance(data, dict):
        raise ProviderError("VoKino вернул непонятный ответ")
    _ONLINE_CACHE.put(url, data)
    return data


def _b64e(text: str) -> str:
    value = str(text or "").encode("utf-8")
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64d(text: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    padding = "=" * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(raw + padding).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def _voicings(data: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Озвучки из ``menu``: (название, query-часть ссылки с переводом)."""
    menu = data.get("menu")
    voices: List[Any] = []
    for row in menu if isinstance(menu, list) else []:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip().lower()
        if title in ("перевод", "переводы", "озвучка", "озвучки"):
            submenu = row.get("submenu")
            if isinstance(submenu, list):
                voices = submenu
                break
    result: List[Tuple[str, str]] = []
    for row in voices:
        if not isinstance(row, dict):
            continue
        url = str(row.get("playlist_url") or "")
        query = url.split("?", 1)[1] if "?" in url else ""
        result.append((str(row.get("title") or "Озвучка").strip() or "Озвучка", query))
    return result


def _is_serial(channels: List[Any]) -> bool:
    if not channels or not isinstance(channels[0], dict):
        return False
    return str(channels[0].get("playlist_url") or "") in ("submenu", "sumbenu")


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты VoKino: балансеры → озвучки → сезоны/серии."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор VoKino")
    online = _view(ident, options)
    if not online:
        raise ProviderError("VoKino не нашёл фильм на балансерах")
    out: List[Dict[str, Any]] = []
    for balancer in list(online)[:6]:
        try:
            data = _online(balancer, ident, "", options)
        except ProviderError:
            continue
        channels = [row for row in (data.get("channels") or []) if isinstance(row, dict)]
        if not channels:
            continue
        if not _is_serial(channels):
            for ch_index, channel in enumerate(channels[:30]):
                quality = str(channel.get("quality_full") or "").replace("2160p.", "4K ")
                title = str(channel.get("title") or quality or "Поток").strip()
                out.append(
                    {
                        "pick": f"b:{balancer}|{ch_index}",
                        "voice": balancer,
                        "season": 0,
                        "episode": 0,
                        "quality": title,
                        "kind": "hls",
                    }
                )
            continue
        voicings = _voicings(data) or [("Озвучка", "")]
        for voice_title, query in voicings[:4]:
            try:
                sub_data = data if not query else _online(balancer, ident, query, options)
            except ProviderError:
                continue
            seasons = [row for row in (sub_data.get("channels") or []) if isinstance(row, dict)]
            for s_index, season in enumerate(seasons[:20]):
                s_num = digits(season.get("title"), 0) or (s_index + 1)
                episodes = [row for row in (season.get("submenu") or []) if isinstance(row, dict)]
                for e_index, episode in enumerate(episodes[:200]):
                    e_num = digits(episode.get("title"), 0) or (e_index + 1)
                    out.append(
                        {
                            "pick": (
                                f"b:{balancer}|{_b64e(query)}|{s_index}|{e_index}"
                            ),
                            "voice": f"{balancer} · {voice_title}",
                            "season": s_num,
                            "episode": e_num,
                            "quality": "",
                            "kind": "hls",
                        }
                    )
            if len(out) > 800:
                return out[:800]
    return out[:800]


def _resolve_data_url(data_url: str, token: str) -> str:
    """``data_url`` VoKino отдаёт JSON со ``streams[].stream_url``."""
    url = str(data_url)
    if "token=" not in url.lower():
        url += ("&" if "?" in url else "?") + f"token={quote(token, safe='')}"
    data = get_json(url, timeout=15, what="VoKino")
    streams = data.get("streams") if isinstance(data, dict) else None
    for row in streams if isinstance(streams, list) else []:
        if isinstance(row, dict):
            stream = clean_url(row.get("stream_url"))
            if stream:
                return stream
    return ""


def _stream_of_channel(
    channel: Dict[str, Any], token: str, options: Dict[str, Any]
) -> str:
    """Ссылка канала/серии: ``stream_url`` или ``data_url`` (JSON со streams)."""
    stream = clean_url(channel.get("stream_url"))
    if stream:
        return stream
    data_url = str(channel.get("data_url") or "").strip()
    if data_url:
        if not data_url.startswith(("http://", "https://")):
            data_url = _api(options) + "/" + data_url.lstrip("/")
        return _resolve_data_url(data_url, token)
    return ""


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток VoKino для выбранного балансера/озвучки/серии."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор VoKino")
    token = _token(options)
    if not token:
        raise ProviderError("Введите ключ VoKino в «Ключи источников»")
    online = _view(ident, options)
    if not online:
        raise ProviderError("VoKino не нашёл фильм на балансерах")
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split("|") if rest else []
    balancer = parts[0] if parts else ""
    ch_index = 0
    s_index = 0
    e_index = 0
    query = ""
    if len(parts) == 2:
        ch_index = digits(parts[1], 0)
    elif len(parts) >= 4:
        query = _b64d(parts[1])
        s_index = digits(parts[2], 0)
        e_index = digits(parts[3], 0)
    if not balancer or balancer not in online:
        balancer = "Vokino" if "Vokino" in online else next(iter(online))
    data = _online(balancer, ident, query, options)
    channels = [row for row in (data.get("channels") or []) if isinstance(row, dict)]
    if not channels:
        raise ProviderError("VoKino не отдал поток этого фильма")
    if _is_serial(channels):
        season = channels[s_index] if 0 <= s_index < len(channels) else channels[0]
        episodes = [row for row in (season.get("submenu") or []) if isinstance(row, dict)]
        if not episodes:
            raise ProviderError("VoKino не отдал серии этого сезона")
        channel = episodes[e_index] if 0 <= e_index < len(episodes) else episodes[0]
    else:
        channel = channels[ch_index] if 0 <= ch_index < len(channels) else channels[0]
    url = _stream_of_channel(channel, token, options)
    if not url:
        raise ProviderError("VoKino не отдал ссылку на поток")
    return {
        "url": url,
        "kind": "hls" if ".m3u8" in url.lower() else "video",
        "title": "",
        "headers": {"Referer": "https://vokino.pro/", "Origin": "https://vokino.pro"},
    }


