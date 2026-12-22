"""HDVB (apivb.com): поиск по названию и HLS-поток через iframe-плеер.

Как это работает
----------------
1. ``apivb.com/api/videos.json?token=...&title=...`` отдаёт список озвучек:
   название, год, постер, перевод и ``iframe_url`` вида
   ``https://vidNNNN.<зеркало>/movie/<token>/iframe``.
2. Хост ``vidNNNN`` в ответе постоянно меняется, а часть таких хостов
   заблокирована в России. lampac поэтому подставляет свой рабочий хост
   (по умолчанию ``vid1733431681.entouaedon.com``) — путь ``/movie/<token>/
   iframe`` у всех зеркал один и тот же. Хост можно переопределить в
   config.json (``cinema_catalog.hdvb_host``), не выпуская новую версию.
3. Страница плеера содержит объект ``p2aCon``: ``key`` (CSRF-токен) и
   зашифрованное ``file``.
4. ``POST <зеркало>/playlist/<file>.txt`` с заголовком ``x-csrf-token``
   возвращает подписанный ``.m3u8`` (подпись привязана к IP, поэтому поток
   идёт через прокси комнаты). Отдельный домен ``vid11.<href>`` из страницы
   не используется: он часто закрыт, а зеркало плеера отдаёт тот же плейлист.
5. Домен CDN в ответе (``b-401.<домен зеркала>``) заменяется на домен сайта
   из ``href``: сами файлы лежат только там, иначе CDN отвечает 404.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

from ..errors import ProviderError
from ..net import http, text_of
from .common import (
    TTLCache,
    detect_kind,
    detect_voice,
    hls_streams,
    pick_height,
    quality_label,
)

SOURCE_ID = "hdvb"
TITLE = "HDVB"
NOTE = "фильмы и сериалы, мультипереводы"
# Типы раздела apivb: фильмы и сериалы (остальные — шоу и мусор).
FILM_TYPES = ("movie", "serial")

API_URL = "https://apivb.com/api/videos.json"
API_TOKEN = "5e2fe4c70bafd9a7414c4f170ee1b192"
DEFAULT_HOST = "https://vid1733431681.entouaedon.com"
# Зеркала плеера: берётся первое рабочее. Список расширяется в config.json
# (cinema_catalog.hdvb_hosts), потому что провайдер меняет домены.
FALLBACK_HOSTS = (
    DEFAULT_HOST,
)
IFRAME_PATH = "/movie/{token}/iframe"
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
SITE_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{2,80}$")
HREF_RE = re.compile(r'"href":"([^"]+)"')
KEY_RE = re.compile(r'"key":"([^"]+)"')
FILE_RE = re.compile(r'"file":"([^"]+)"')
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Подписанный m3u8 живёт часами, но подпись привязана к IP: держим цепочку
# плеера пять минут, чтобы карточка фильма и запуск не проходили её дважды.
_STREAM_CACHE = TTLCache(ttl=300.0, limit=32)


def _year(value: Any, title: str) -> str:
    try:
        year = int(value or 0)
    except (TypeError, ValueError):
        year = 0
    if 1900 <= year <= 2100:
        return str(year)
    match = YEAR_RE.search(title or "")
    return match.group(1) if match else ""


def _genres(raw: Dict[str, Any]) -> str:
    """Жанры HDVB: список строк или строка через запятую (часто пусто)."""
    values = raw.get("genres")
    if isinstance(values, list):
        names = [str(value).strip() for value in values if str(value).strip()]
    else:
        names = [part.strip() for part in str(values or "").split(",")]
    return ", ".join(name for name in names if name)


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Фильмы и сериалы HDVB по названию: ``type`` из ``movie``/``serial``."""
    token = str(options.get("hdvb_token") or API_TOKEN)
    url = f"{API_URL}?token={quote(token)}&title={quote(query)}"
    status, _, body = http(url, timeout=15)
    if status != 200:
        raise ProviderError(f"HDVB ответил кодом {status}")
    try:
        data = json.loads(text_of(body))
    except ValueError as exc:
        raise ProviderError("HDVB вернул непонятный ответ") from exc
    if not isinstance(data, list):
        raise ProviderError("HDVB вернул не список фильмов")
    items: List[Dict[str, Any]] = []
    seen = set()
    for raw in data:
        if not isinstance(raw, dict):
            continue
        item_type = str(raw.get("type") or "").strip().lower()
        if item_type not in FILM_TYPES:
            continue
        token_value = str(raw.get("token") or "").strip()
        if not TOKEN_RE.match(token_value) or token_value in seen:
            continue
        title = str(raw.get("title_ru") or raw.get("title_en") or "").strip()
        if not title:
            continue
        translator = str(raw.get("translator") or "").strip()
        quality = str(raw.get("quality") or "").strip()
        # Вид: аниме и мультфильмы узнаются по названию и жанрам, а тип
        # «serial» от apivb делает оставшиеся карточки сериалами.
        kind = detect_kind(title, "", _genres(raw))
        if item_type == "serial" and kind == "movie":
            kind = "serial"
        note_parts = ["HDVB"]
        if translator:
            note_parts.append(translator)
        if quality:
            note_parts.append(quality)
        seen.add(token_value)
        items.append(
            {
                "source": SOURCE_ID,
                "id": token_value,
                "title": title,
                "year": _year(raw.get("year"), title),
                "note": " · ".join(note_parts),
                "poster": str(raw.get("poster") or ""),
                "duration": 0,
                "link": DEFAULT_HOST + IFRAME_PATH.format(token=token_value),
                # apivb не отдаёт описание: карточку дополнит Википедия
                # (cinema_aggregator.overview) уже после сборки каталога.
                "overview": "",
                "genre": _genres(raw),
                # Метаданные карточки: вид и озвучка из перевода площадки.
                # Дату и просмотры apivb не отдаёт — карточка покажет
                # только то, что известно (год, озвучка, качество).
                "kind": kind,
                "published_ts": 0,
                "views": 0,
                "voice": detect_voice(translator) or translator[:40],
            }
        )
        if len(items) >= limit:
            break
    return items


def _hosts(options: Dict[str, Any]) -> List[str]:
    """Адреса плеера: свой из конфига, затем штатные зеркала."""
    hosts: List[str] = []
    configured = str(options.get("hdvb_host") or "").strip().rstrip("/")
    if configured.startswith(("http://", "https://")):
        hosts.append(configured)
    extra = options.get("hdvb_hosts")
    if isinstance(extra, list):
        for value in extra:
            text = str(value or "").strip().rstrip("/")
            if text.startswith(("http://", "https://")) and text not in hosts:
                hosts.append(text)
    for value in FALLBACK_HOSTS:
        if value not in hosts:
            hosts.append(value)
    return hosts


def _clean_file(value: str) -> str:
    """Путь файла плейлиста: lampac снимает ``/playlist/`` и ``.txt``."""
    text = str(value or "").replace("\\", "")
    text = re.sub(r"^/playlist/", "/", text)
    return re.sub(r"\.txt$", "", text)


def _request(url: str, **kwargs: Any) -> Tuple[int, Dict[str, str], bytes]:
    """Запрос с повтором: TLS-рукопожатие CDN HDVB иногда обрывается.

    Первый запрос к ``vid11.<домен>`` нередко падает по таймауту рукопожатия,
    а повторный проходит за доли секунды, поэтому сетевые сбои повторяем.
    HTTP-ошибки (403/404) не повторяем — это ответ сервера.
    """
    last: Optional[ProviderError] = None
    for attempt in range(3):
        try:
            return http(url, **kwargs)
        except ProviderError as exc:
            last = exc
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
    raise last if last is not None else ProviderError("нет соединения")


def _post_playlist(origin: str, playlist: str, headers: Dict[str, str]) -> str:
    """``POST /playlist/<файл>.txt``: подписанный m3u8 или следующий файл."""
    status, _, body = _request(
        f"{origin}/playlist/{playlist}.txt",
        headers=headers,
        data=b"",
        method="POST",
        timeout=10,
    )
    if status != 200:
        raise ProviderError(f"плеер HDVB ответил кодом {status}")
    raw = text_of(body).strip()
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            raw = str(parsed.get("file") or parsed.get("url") or "")
    return raw.strip().strip('"').strip()


def _rewrite_cdn_host(stream: str, site: str) -> str:
    """CDN в ответе плеера указывает на домен зеркала — меняем на домен сайта.

    Плеер возвращает ``https://b-401.<домен зеркала>/stream2/.../index.m3u8``,
    а файлы лежат на том же поддомене сайта из ``href`` (``sevstar933krop.com``):
    без подмены CDN отвечает 404.
    """
    if not site or not SITE_RE.match(site):
        return stream
    parts = urlsplit(stream)
    host = parts.hostname or ""
    label, _, domain = host.partition(".")
    if not label or not domain or domain == site:
        return stream
    netloc = f"{label}.{site}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _play_on_host(host: str, token: str) -> Dict[str, Any]:
    """Полная цепочка одного зеркала: iframe -> playlist -> проверка m3u8."""
    status, _, body = _request(
        host + IFRAME_PATH.format(token=token),
        headers={"Referer": host + "/", "Origin": host},
        timeout=10,
    )
    if status != 200:
        raise ProviderError(f"плеер HDVB не открылся (код {status})")
    page = text_of(body)
    href = HREF_RE.search(page)
    key = KEY_RE.search(page)
    file_match = FILE_RE.search(page)
    if not (key and file_match):
        raise ProviderError("плеер HDVB не отдал параметры потока")
    site = href.group(1).strip() if href else ""
    headers = {
        "accept": "*/*",
        "origin": host,
        "referer": host + "/",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-site",
        "x-csrf-token": key.group(1).replace("\\", ""),
    }
    stream = _post_playlist(host, _clean_file(file_match.group(1)), headers)
    if "/index.m3u8" not in stream:
        # Плеер вернул следующий зашифрованный файл — раскручиваем ещё раз.
        nested = FILE_RE.search(stream)
        if nested:
            stream = _post_playlist(host, _clean_file(nested.group(1)), headers)
    if not stream.startswith(("http://", "https://")):
        raise ProviderError("HDVB не отдал ссылку на поток")
    stream = _rewrite_cdn_host(stream, site)
    stream_headers = {"Referer": host + "/", "Origin": host}
    manifest_status, _, manifest = _request(
        stream,
        headers=stream_headers,
        timeout=10,
    )
    if manifest_status != 200 or b"#EXTM3U" not in manifest[:2048]:
        raise ProviderError(f"поток HDVB не открылся (код {manifest_status})")
    # Подписанный адрес — мастер-плейлист: в нём перечислены разрешения
    # (``#EXT-X-STREAM-INF`` с ``RESOLUTION``), из которых и выбирает зритель.
    streams: List[Tuple[int, str]] = hls_streams(text_of(manifest), stream)
    return {
        "url": stream,
        "kind": "hls",
        "title": "",
        "headers": stream_headers,
        "streams": streams,
    }


def _stream(token: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Цепочка плеера с кэшем 5 минут: перебираем зеркала, пока одно не ответит."""
    cached = _STREAM_CACHE.get(token)
    if isinstance(cached, dict):
        return cached
    last_error = "зеркала недоступны"
    for host in _hosts(options):
        try:
            data = _play_on_host(host, token)
        except ProviderError as exc:
            last_error = str(exc)
            continue
        except Exception as exc:  # noqa: BLE001
            last_error = f"ошибка плеера ({exc.__class__.__name__})"
            continue
        _STREAM_CACHE.put(token, data)
        return data
    raise ProviderError(f"HDVB недоступен: {last_error}")


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Разрешения HDVB из мастер-плейлиста: «Авто» и каждый уровень качества.

    Если плеер отдал один поток (или плейлист без ``RESOLUTION``), выбора
    нет — список пустой, и интерфейс не показывает селектор качества.
    """
    token = str(item_id or "").strip()
    if not TOKEN_RE.match(token):
        raise ProviderError("Некорректный идентификатор HDVB")
    streams = _stream(token, options).get("streams") or []
    if len(streams) < 2:
        return []
    rows: List[Dict[str, Any]] = [
        {
            "pick": "q:auto",
            "voice": "",
            "season": 0,
            "episode": 0,
            "quality": "Авто",
            "kind": "hls",
        }
    ]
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
                "kind": "hls",
            }
        )
    return rows if len(rows) >= 2 else []


def play(
    item_id: str, options: Dict[str, Any], pick: str = "", quality: str = ""
) -> Dict[str, Any]:
    """Поток HDVB: выбранное разрешение или мастер, с перебором зеркал плеера."""
    token = str(item_id or "").strip()
    if not TOKEN_RE.match(token):
        raise ProviderError("Некорректный идентификатор HDVB")
    data = _stream(token, options)
    streams = data.get("streams") or []
    url = str(data.get("url") or "")
    height = pick_height(pick, quality)
    if height > 0 and streams:
        found = next((link for value, link in streams if value == height), "")
        if not found:
            # Выбранного разрешения нет — берём ближайшее не выше запрошенного.
            below = [row for row in streams if row[0] <= height]
            found = (below[0] if below else streams[0])[1]
        url = found
    if not url.startswith(("http://", "https://")):
        raise ProviderError("HDVB не отдал ссылку на поток")
    return {
        "url": url,
        "kind": "hls",
        "title": str(data.get("title") or ""),
        "headers": dict(data.get("headers") or {}),
    }
