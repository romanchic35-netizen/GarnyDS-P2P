"""Rezka (rezka.ag и зеркала): поиск, переводы, сезоны/серии и потоки из HTML/AJAX.

Как устроено (по модулю Rezka из lampac):

1. Поиск: ``GET /search/?do=search&subaction=search&q=<название>`` — HTML,
   карточки ``b-content__inline_item``: ссылка ``films/12345-name.html``,
   название и год.
2. Карточка: ``GET /<ссылка>`` — переводы помечены ``data-translator_id``,
   у сериала серии лежат с ``data-season_id`` / ``data-episode_id``.
3. Серии перевода: ``POST /ajax/get_cdn_series/`` с
   ``id=<id>&translator_id=<t>&action=get_episodes`` → ``{episodes, seasons}``.
4. Поток: ``POST /ajax/get_cdn_series/`` с ``action=get_movie`` (фильм) или
   ``action=get_stream`` (серия) → ``{"url": "#base64…"}``; в base64 лежит
   список ``[1080p]https://…`` (ссылки бывают с мусором — чистим).

Зеркала. Домен rezka.ag блокируется у провайдеров, поэтому площадка ходит по
списку зеркал (``MIRRORS``): сначала проверяется явный адрес из поля ключа
(«https://rezka.ag» или другое зеркало), затем список. Живое зеркало
запоминается на 10 минут (``_PROBE_CACHE``), а при обрыве связи поиск сам
переходит к следующему адресу. Если не ответило ни одно — источник отдаёт
понятную ошибку с подсказкой, где указать зеркало.

Без аккаунта Rezka отдаёт 720p/480p; cookie после входа (поле ключа)
открывает премиум-качества. Официально сторонние приложения запрещены
правилами Rezka — ответственность за использование на владельце аккаунта.
"""

from __future__ import annotations

import base64
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from ..errors import ProviderError
from ..net import http, text_of
from .common import TTLCache, clean_url, digits, key_of, post_form, year_of

SOURCE_ID = "rezka"
TITLE = "Rezka"
NOTE = "фильмы и сериалы, гость 720p / cookie 1080p+"
NEEDS_TOKEN = False
TOKEN_HINT = (
    "Cookie из браузера после входа на Rezka (необязательно). "
    "Вместо cookie можно указать адрес рабочего зеркала: https://rezka.ag"
)
HELP_URL = "https://rezka.ag"
GUIDE = (
    "Rezka работает и без ключа: гостем доступны 720p и 480p.",
    "Для 1080p и 4K войдите на Rezka в браузере и скопируйте cookie.",
    "Если домен заблокирован, вставьте в поле ключа адрес рабочего зеркала "
    "(например, https://rezka.sh) — приложение само проверит его.",
    "Без указания зеркала приложение переберёт встроенные адреса "
    "и покажет понятную ошибку, если ни одно не отвечает.",
    "Rezka запрещает сторонние приложения — используйте на свой риск.",
)

HOST_DEFAULT = "https://rezka.ag"
# Зеркала Rezka: перебираются по порядку, живые запоминаются на 10 минут.
MIRRORS = (
    "https://rezka.ag",
    "https://hdrezka.ag",
    "https://hdrezka.me",
    "https://rezka.sh",
    "https://hdrezka.sh",
)
NO_MIRROR_TEXT = (
    "Rezka недоступна: зеркала не отвечают или заблокированы провайдером. "
    "Укажите рабочее зеркало в «Ключи источников» → Rezka "
    "(адрес вида https://rezka.ag) или включите VPN."
)
ANUBIS_TEXT = (
    "Rezka включила проверку Anubis: откройте сайт в браузере, "
    "пройдите проверку и вставьте cookie в «Ключи источников» → Rezka"
)
SEARCH_PATH = "/search/?do=search&subaction=search&q={q}"
AJAX_PATH = "/ajax/get_cdn_series/?t={ts}"
ITEM_RE = re.compile(
    r'href="https?://[^/]+/([^"]+)">([^<]+)</a>\s*<div>(\d{4})'
)
TRANSLATOR_RE = re.compile(
    r'data-translator_id="(\d+)"[^>]*>(?:\s*<img title="([^"]+)"[^>]*/>)?\s*([^<]*)'
)
TRANSLATOR_BLOCK_RE = re.compile(
    r'<([a-z]+)[^>]+data-translator_id="(\d+)"([^>]*)>(.*?)</\1>', re.S
)
TAG_RE = re.compile(r"<[^>]+>")
IMG_TITLE_RE = re.compile(r'<img[^>]+title="([^"]+)"')
TRS_RE = re.compile(r"\.initCDNSeriesEvents\(\d+,\s*(\d+),")
EPISODE_HTML_RE = re.compile(
    r'data-season_id="(\d+)" data-episode_id="(\d+)"[^>]*>([^<]+)</'
)
POSTER_RE = re.compile(r'<img[^>]+src="([^"]+)"')
TRASH_BASE = (
    "JCQhIUAkJEBeIUAjJCRA",
    "QEBAQEAhIyMhXl5e",
    "IyMjI14hISMjIUBA",
    "Xl5eIUAjIyEhIyM=",
    "JCQjISFAIyFAIyM=",
)
LINK_RE = re.compile(r"\[([^\]]+)\]([^,\[]+)")
URL_RE = re.compile(r"(https?://[^\[\n\r, ]+)")
_PAGE_CACHE = TTLCache(ttl=600.0, limit=64)
_AJAX_CACHE = TTLCache(ttl=600.0, limit=64)
# Признаки настоящей страницы каталога Rezka (а не заглушки «Вход на HDrezka»).
CATALOG_MARKERS = (
    "b-content__inline",
    "b-content__main",
    "preload_content",
    "data-translator_id",
)
# Состояние зеркала: ok / wall / anubis / down. Живёт 10 минут.
_PROBE_CACHE = TTLCache(ttl=600.0, limit=64)


def _explicit_host(options: Any) -> str:
    """Зеркало, указанное пользователем: в поле ключа или ``rezka_host``."""
    cfg = options if isinstance(options, dict) else {}
    raw = str(cfg.get("rezka_host") or "").strip()
    key = key_of(options, SOURCE_ID)
    if key.startswith(("http://", "https://")):
        raw = key
    raw = raw.rstrip("/")
    return raw if raw.startswith(("http://", "https://")) else ""


def _catalog_page(html: str) -> bool:
    """На странице есть разметка каталога Rezka (а не форма входа)."""
    text = str(html or "")
    return any(marker in text for marker in CATALOG_MARKERS)


def _probe(host: str, options: Any) -> str:
    """Проверяет зеркало: ``ok`` / ``wall`` / ``anubis`` / ``down`` (с кэшем)."""
    key = f"probe|{host}"
    cached = _PROBE_CACHE.get(key)
    if cached:
        return str(cached)
    state = "down"
    try:
        status, _out, body = http(
            host + "/", headers=_headers(options, host), timeout=8.0
        )
    except ProviderError:
        status, body = 0, b""
    if status == 200:
        html = text_of(body)
        if "anubis_challenge" in html:
            state = "anubis"
        elif _catalog_page(html):
            state = "ok"
        else:
            # 200 без разметки каталога — зеркало отдаёт заглушку или вход.
            state = "wall"
    _PROBE_CACHE.put(key, state)
    return state


def _reachable(options: Any) -> List[Tuple[str, str]]:
    """Зеркала, которые вообще ответили: ``[(host, state), …]``.

    Явное зеркало из ключа идёт первым и используется даже при сомнительном
    ответе (решение пользователя). Если не ответило ни одно зеркало, а явное
    не задано — :class:`ProviderError` с подсказкой про поле ключа.
    """
    explicit = _explicit_host(options)
    if explicit:
        state = _probe(explicit, options)
        if state == "down":
            raise ProviderError(
                f"Зеркало Rezka {explicit} не отвечает или заблокировано. "
                "Проверьте адрес в «Ключи источников» → Rezka."
            )
        if state == "anubis":
            raise ProviderError(ANUBIS_TEXT)
        return [(explicit, state)]
    hosts: List[str] = []
    for host in MIRRORS:
        if host not in hosts:
            hosts.append(host)
    states = [(host, _probe(host, options)) for host in hosts]
    ok = [(host, state) for host, state in states if state == "ok"]
    soft = [(host, state) for host, state in states if state in ("wall", "anubis")]
    if ok:
        return ok
    if soft:
        return soft
    raise ProviderError(NO_MIRROR_TEXT)


def _host(options: Any) -> str:
    """Активное зеркало Rezka (первое живое или явное из ключа)."""
    reachable = _reachable(options)
    return reachable[0][0] if reachable else HOST_DEFAULT


def _cookie(options: Any) -> str:
    key = key_of(options, SOURCE_ID)
    if "=" in key and ";" in key:
        return key
    return ""


def _headers(options: Any, host: str = "", ajax: bool = False) -> Dict[str, str]:
    base = host or HOST_DEFAULT
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01"
        if ajax
        else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": f"{base}/",
        "X-Requested-With": "XMLHttpRequest" if ajax else "XMLHttpRequest",
        "Origin": base,
    }
    cookie = _cookie(options)
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _get_html(
    url: str, options: Any, host: str = "", timeout: float = 15.0
) -> Tuple[int, str]:
    status, _headers_out, body = http(
        url, headers=_headers(options, host), timeout=timeout
    )
    html = text_of(body)
    if "anubis_challenge" in html:
        raise ProviderError(ANUBIS_TEXT)
    return status, html


def _search_on(
    host: str, query: str, limit: int, options: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Поиск на одном зеркале (HTML-страница поиска)."""
    url = host + SEARCH_PATH.format(q=quote(query))
    status, html = _get_html(url, options, host)
    if status != 200:
        raise ProviderError(f"Rezka ({host}) ответила кодом {status}")
    items: List[Dict[str, Any]] = []
    seen = set()
    for href, name, year in ITEM_RE.findall(html):
        title = " ".join(str(name).split())
        if not title or href in seen:
            continue
        seen.add(href)
        items.append(
            {
                "source": SOURCE_ID,
                "id": href[:512],
                "title": title,
                "year": year_of(year, title),
                "note": "Rezka",
                "poster": "",
                "duration": 0,
                "link": f"{host}/{href.lstrip('/')}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Rezka по названию: перебор зеркал с переходом на следующее.

    Ноль карточек на одном зеркале — ещё не «не найдено» (зеркало может
    отдавать заглушку), поэтому пробуются все ответившие адреса. Если хоть
    одно зеркало ответило настоящей страницей каталога и ничего не нашло —
    возвращается пустой список; если все зеркала упали — :class:`ProviderError`.
    """
    reachable = _reachable(options)
    errors: List[str] = []
    real_empty = False
    for host, state in reachable:
        try:
            items = _search_on(host, query, limit, options)
        except ProviderError as exc:
            errors.append(str(exc))
            continue
        if items:
            if state != "ok":
                # Зеркало оказалось рабочим — запоминаем его живым.
                _PROBE_CACHE.put(f"probe|{host}", "ok")
            return items
        if state == "ok":
            real_empty = True
    if real_empty:
        return []
    if errors:
        raise ProviderError(errors[-1])
    if any(state == "anubis" for _host_name, state in reachable):
        raise ProviderError(ANUBIS_TEXT)
    raise ProviderError(NO_MIRROR_TEXT)


def _translations(html: str) -> List[Tuple[str, str]]:
    """Переводы со страницы фильма: ``(translator_id, название)``."""
    result: List[Tuple[str, str]] = []
    seen = set()
    for match in TRANSLATOR_BLOCK_RE.finditer(html or ""):
        tid = match.group(2)
        if not tid or tid == "0" or tid in seen:
            continue
        inner = match.group(4) or ""
        img = IMG_TITLE_RE.search(inner)
        text = TAG_RE.sub("", inner).strip()
        name = (img.group(1).strip() if img else "") or text or "Озвучка"
        seen.add(tid)
        result.append((tid, " ".join(str(name).split())))
    return result


def _details(
    item_id: str, options: Dict[str, Any], host: str = ""
) -> Dict[str, Any]:
    """Страница фильма Rezka: номер, переводы, признак сериала."""
    ident = str(item_id or "").strip()
    if not ident:
        raise ProviderError("Некорректный идентификатор Rezka")
    base = host or _host(options)
    cache_key = f"{base}|{ident}"
    cached = _PAGE_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    url = (
        ident
        if ident.startswith(("http://", "https://"))
        else f"{base}/{ident.lstrip('/')}"
    )
    status, html = _get_html(url, options, base)
    if status != 200:
        raise ProviderError(f"Rezka ответила кодом {status}")
    number_match = re.search(r"/(\d+)-[^/]+\.html", url)
    trs_match = TRS_RE.search(html)
    data = {
        "href": ident,
        "url": url,
        "host": base,
        "num": number_match.group(1) if number_match else "",
        "is_serial": "data-season_id=" in html,
        "trs": trs_match.group(1) if trs_match else "",
        "translations": _translations(html),
    }
    _PAGE_CACHE.put(cache_key, data)
    return data


def _ajax(
    options: Dict[str, Any], fields: Dict[str, Any], host: str = ""
) -> Dict[str, Any]:
    """POST ``/ajax/get_cdn_series/`` Rezka с защитой от «мусорного» ответа."""
    base = host or _host(options)
    ts = f"{int(time.time())}{random.randint(101, 999)}"
    url = base + AJAX_PATH.format(ts=ts)
    data = post_form(
        url,
        fields,
        headers=_headers(options, base, ajax=True),
        timeout=15,
        what="Rezka",
    )
    return data if isinstance(data, dict) else {}


def _episodes(
    item_num: str, translator_id: str, options: Dict[str, Any], host: str = ""
) -> List[Tuple[str, str, str]]:
    """Серии перевода: ``(сезон, серия, название)`` из ответа get_episodes."""
    key = f"{item_num}|{translator_id}|{host}|{_cookie(options)}"
    cached = _AJAX_CACHE.get(key)
    if isinstance(cached, list):
        return cached
    data = _ajax(
        options,
        {
            "id": item_num,
            "translator_id": translator_id,
            "action": "get_episodes",
        },
        host,
    )
    episodes_html = str(data.get("episodes") or "")
    rows: List[Tuple[str, str, str]] = []
    for season, episode, name in EPISODE_HTML_RE.findall(episodes_html):
        rows.append((season, episode, " ".join(str(name).split())))
    _AJAX_CACHE.put(key, rows)
    return rows


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Rezka: переводы фильма или переводы/сезоны/серии сериала."""
    host = _host(options)
    info = _details(item_id, options, host)
    translations = info.get("translations") or []
    out: List[Dict[str, Any]] = []
    if not info.get("is_serial"):
        for translator_id, voice in translations[:40]:
            out.append(
                {
                    "pick": f"m:{translator_id}",
                    "voice": voice,
                    "season": 0,
                    "episode": 0,
                    "quality": "",
                    "kind": "hls",
                }
            )
        return out
    number = str(info.get("num") or "")
    if not number:
        raise ProviderError("Rezka не отдала номер фильма")
    for translator_id, voice in translations[:8]:
        try:
            episodes = _episodes(number, translator_id, options, host)
        except ProviderError:
            continue
        for season, episode, _name in episodes[:300]:
            out.append(
                {
                    "pick": f"s:{translator_id}:{season}:{episode}",
                    "voice": voice,
                    "season": digits(season, 0),
                    "episode": digits(episode, 0),
                    "quality": "",
                    "kind": "hls",
                }
            )
        if len(out) > 800:
            return out[:800]
    return out[:800]


def _b64_try(text: str) -> str:
    value = str(text or "")
    if not value:
        return ""
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4))
    except Exception:  # noqa: BLE001
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def _decode_base64(data: str) -> str:
    """Rezka прячет список ссылок в base64 с мусором: чистим и раскодируем."""
    text = str(data or "")
    if not text.startswith("#"):
        return text
    body = text[2:]
    for trash in TRASH_BASE:
        body = body.replace("//_//" + trash, "")
    decoded = _b64_try(body)
    if "http" in decoded:
        return decoded
    cleaned = re.sub(r"//[^/]+_//", "", body).replace("//_//", "")
    decoded = _b64_try(cleaned)
    if "http" in decoded:
        return decoded
    cleaned = re.sub(r"//[^/]+_//", "", text[2:].replace("//_//", ""))
    only = re.sub(r"[^A-Za-z0-9+/=]", "", cleaned)
    decoded = _b64_try(only)
    if "http" in decoded:
        return decoded
    return text


def _links_from_raw(raw: str) -> List[Tuple[str, str]]:
    """Список ``[качество]ссылка`` из раскодированного ответа Rezka."""
    data = _decode_base64(raw)
    links: List[Tuple[str, str]] = []
    for match in LINK_RE.finditer(data):
        quality = match.group(1).strip()
        part = match.group(2).split(" or ")[0]
        url_match = URL_RE.search(part)
        if not url_match:
            continue
        url = url_match.group(1).rstrip(";")
        if url.startswith(("http://", "https://")):
            links.append((quality, url))
    return links


def _choose_link(links: List[Tuple[str, str]], options: Dict[str, Any]) -> str:
    """Лучшее доступное качество: с cookie — вплоть до 4K, без — 1080p/720p."""
    premium = bool(_cookie(options)) or bool(
        isinstance(options, dict) and options.get("rezka_premium")
    )
    groups: List[Tuple[str, ...]] = []
    if premium:
        groups.append(("4K", "2160p"))
        groups.append(("2K", "1440p"))
    groups.extend([("1080p Ultra",), ("1080p",), ("720p",), ("480p",)])
    for names in groups:
        for name in names:
            for quality, url in links:
                if name.lower() in str(quality).lower():
                    return url
    return links[0][1] if links else ""


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток Rezka для выбранного перевода/серии (AJAX get_movie/get_stream)."""
    host = _host(options)
    info = _details(item_id, options, host)
    number = str(info.get("num") or "")
    if not number:
        raise ProviderError("Rezka не отдала номер фильма")
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    translator = ""
    season = 0
    episode = 0
    if kind == "m" and parts:
        translator = parts[0]
    elif kind == "s" and len(parts) >= 3:
        translator = parts[0]
        season = digits(parts[1], 0)
        episode = digits(parts[2], 0)
    if not translator:
        translator = str(info.get("trs") or "")
    if not translator and info.get("translations"):
        translator = info["translations"][0][0]
    if not translator:
        raise ProviderError("Rezka не отдала переводы фильма")
    fields: Dict[str, Any] = {"id": number, "translator_id": translator, "favs": ""}
    if season and episode:
        fields.update(
            {"season": str(season), "episode": str(episode), "action": "get_stream"}
        )
    else:
        fields.update(
            {
                "is_camrip": "0",
                "is_ads": "0",
                "is_director": "0",
                "action": "get_movie",
            }
        )
    data = _ajax(options, fields, host)
    raw = str(data.get("url") or "")
    if not raw or raw == "false":
        raise ProviderError("Rezka не отдала поток (возможно, нужен вход в аккаунт)")
    links = _links_from_raw(raw)
    if not links:
        raise ProviderError("Rezka не отдала ссылки на поток")
    url = _choose_link(links, options)
    if not url:
        raise ProviderError("Rezka не отдала ссылку на поток")
    use_hls = not (isinstance(options, dict) and options.get("rezka_hls") is False)
    if use_hls and not url.endswith(".m3u8") and ":hls:" not in url:
        url += ":hls:manifest.m3u8"
    return {
        "url": url,
        "kind": "hls" if use_hls or ".m3u8" in url.lower() else "video",
        "title": "",
        "headers": {"Referer": f"{host}/", "Origin": host},
    }



