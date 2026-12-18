"""iRemux (megaoblako.com): 4K-фильмы из облака Mail.ru по логину DLE.

Как устроено (по модулю iRemux из lampac):

1. Вход: ``POST /`` формой ``login_name=<логин>&login_password=<пароль>&login=submit``
   отвечает 302 с куками ``PHPSESSID``, ``dle_user_id``, ``dle_password`` —
   их и носим в заголовке ``Cookie`` (поэтому запрос идёт без редиректов).
2. Поиск: ``GET /index.php?do=search&subaction=search&from_page=0&story=<название>``
   — HTML со ссылками ``class="item__title"><a href="…">Название (2020/…)</a>``.
3. Страница фильма: в блоке ``page__desc`` лежат ссылки
   ``cloud.mail.ru/public/<id>`` с подписью качества (2160p/1080p/720p/480p).
4. Поток: ``GET https://cloud.mail.ru/public/<id>`` → ``weblink_get.url`` →
   ``<url>/weblink/view/<id>`` — готовая ссылка на файл.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..errors import ProviderError
from ..net import http, text_of
from .common import (
    TTLCache,
    cookie_header,
    cookies_from_headers,
    digits,
    key_of,
    post_form_raw,
    split_key,
    year_of,
)

SOURCE_ID = "iremux"
TITLE = "iRemux"
NOTE = "фильмы в 4K/1080p (облако Mail.ru)"
NEEDS_TOKEN = True
TOKEN_HINT = "Логин:пароль от megaoblako.com (или готовые cookie)"
HELP_URL = "https://megaoblako.com"
GUIDE = (
    "Зарегистрируйтесь на megaoblako.com (доступ к раздачам 4K).",
    "Введите ключ в виде логин:пароль — сервер сам авторизуется.",
    "Если вход с подтверждением, вставьте строку cookie из браузера.",
)

HOST_DEFAULT = "https://megaoblako.com"
SEARCH_PATH = "/index.php?do=search&subaction=search&from_page=0&story={story}"
ITEM_RE = re.compile(
    r'class="item__title[^"]*"><a href="(https?://[^"]+)">([^<]+)</a>'
)
YEAR_IN_NAME_RE = re.compile(r"\((\d{4})/")
CLOUD_RE = re.compile(r"cloud\.mail\.ru/public/([^\"'<>\s]+)")
WEBLINK_RE = re.compile(r'"url"\s*:\s*"(https?://[^"/]+)')
QUALITY_WORDS = ("2160p", "1080p", "720p", "1400")
_COOKIE_CACHE = TTLCache(ttl=3600.0, limit=16)
_PAGE_CACHE = TTLCache(ttl=1800.0, limit=64)
_SKIP_WORDS = ("сезон", "серии", "серия")


def _host(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("iremux_host") or HOST_DEFAULT).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else HOST_DEFAULT


def login_cookie(options: Any, login: str, password: str) -> Dict[str, Any]:
    """Вход на megaoblako.com: возвращает ``{"value": "PHPSESSID=…; …"}``."""
    host = _host(options)
    name = str(login or "").strip()
    secret = str(password or "")
    if not name or not secret:
        raise ProviderError("Нужны логин и пароль megaoblako.com")
    status, headers, _body = post_form_raw(
        f"{host}/",
        {"login_name": name, "login_password": secret, "login": "submit"},
        headers={"Referer": f"{host}/", "Origin": host},
        timeout=15,
    )
    cookies = cookies_from_headers(headers)
    required = ("PHPSESSID", "dle_user_id", "dle_password")
    if status not in (200, 301, 302, 303) or not all(cookies.get(key) for key in required):
        raise ProviderError("megaoblako.com не принял логин или пароль")
    value = cookie_header(
        {key: cookies[key] for key in required}
    )
    _COOKIE_CACHE.put(f"{host}|{name}|{secret}", value)
    return {"value": value}


def _cookie(options: Any) -> str:
    """Cookie для запросов: готовая строка или вход по логину/паролю."""
    key = key_of(options, SOURCE_ID)
    if not key:
        return ""
    if "=" in key and ";" in key:
        return key
    if "=" in key and ":" not in key:
        return key
    cached = _COOKIE_CACHE.get(f"{_host(options)}|{key}")
    if cached:
        return str(cached)
    parts = split_key(key, 2)
    if len(parts) != 2:
        return key
    return str(login_cookie(options, parts[0], parts[1]).get("value") or "")


def _get(
    host_url: str, cookie: str, host: str, timeout: float = 15.0
) -> Tuple[int, str]:
    status, _headers, body = http(
        host_url,
        headers={
            "Cookie": cookie,
            "Referer": f"{host}/",
            "Accept": "text/html,application/xhtml+xml",
        },
        timeout=timeout,
    )
    return status, text_of(body)


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск по DLE-форуму megaoblako.com (нужен вход)."""
    cookie = _cookie(options)
    if not cookie:
        return []
    host = _host(options)
    url = host + SEARCH_PATH.format(story=quote(query))
    status, html = _get(url, cookie, host)
    if status != 200:
        raise ProviderError(f"megaoblako.com ответил кодом {status}")
    items: List[Dict[str, Any]] = []
    seen = set()
    for href, name in ITEM_RE.findall(html):
        title = " ".join(str(name).split())
        lowered = title.lower()
        if not title or any(word in lowered for word in _SKIP_WORDS):
            continue
        if href in seen:
            continue
        seen.add(href)
        year = YEAR_IN_NAME_RE.search(title)
        items.append(
            {
                "source": SOURCE_ID,
                "id": href[:512],
                "title": title,
                "year": year_of(year.group(1) if year else "", title),
                "note": "iRemux · облако Mail.ru",
                "poster": "",
                "duration": 0,
                "link": href,
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _qualities(link: str, options: Dict[str, Any]) -> List[Dict[str, str]]:
    """Ссылки облака Mail.ru со страницы фильма и их качества."""
    cookie = _cookie(options)
    if not cookie:
        raise ProviderError("Введите ключ iRemux в «Ключи источников»")
    href = str(link or "").strip()
    if not href.startswith(("http://", "https://")):
        raise ProviderError("Некорректная ссылка iRemux")
    cached = _PAGE_CACHE.get(href)
    if isinstance(cached, list):
        return cached
    status, html = _get(href, cookie, _host(options), timeout=18)
    if status != 200:
        raise ProviderError(f"megaoblako.com ответил кодом {status}")
    index = html.find("page__desc")
    fragment = html[index:] if index >= 0 else html
    chunks = re.split(r'class="quote"', fragment)
    rows: List[Dict[str, str]] = []
    seen = set()
    for chunk in chunks[1:] if len(chunks) > 1 else chunks:
        match = CLOUD_RE.search(chunk)
        if not match:
            continue
        linkid = match.group(1).strip("/")
        if not linkid or linkid in seen:
            continue
        quality = "480p"
        lowered = chunk.lower()
        for word in QUALITY_WORDS:
            if word in lowered:
                quality = "480p" if word == "1400" else word
                break
        seen.add(linkid)
        rows.append({"linkid": linkid, "quality": quality})
    _PAGE_CACHE.put(href, rows)
    return rows


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты iRemux: качества файлов в облаке Mail.ru."""
    out: List[Dict[str, Any]] = []
    for row in _qualities(item_id, options):
        out.append(
            {
                "pick": f"q:{row['linkid']}",
                "voice": "Оригинал",
                "season": 0,
                "episode": 0,
                "quality": row.get("quality", ""),
                "kind": "video",
            }
        )
    return out


def _weblink(linkid: str) -> str:
    """Ссылка на файл облака Mail.ru: ``<сервер>/weblink/view/<id>``."""
    key = f"weblink:{linkid}"
    cached = _PAGE_CACHE.get(key)
    if isinstance(cached, str):
        return cached
    status, _headers, body = http(
        f"https://cloud.mail.ru/public/{linkid}", timeout=15
    )
    if status != 200:
        raise ProviderError(f"облако Mail.ru ответило кодом {status}")
    html = text_of(body)
    position = html.find('"weblink_get"')
    fragment = html[position : position + 4000] if position >= 0 else html
    match = WEBLINK_RE.search(fragment)
    if not match:
        raise ProviderError("облако Mail.ru не отдало ссылку на файл")
    url = f"{match.group(1).rstrip('/')}/weblink/view/{linkid}"
    _PAGE_CACHE.put(key, url)
    return url


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток iRemux: выбранный файл облака или первый по списку."""
    kind, _, rest = str(pick or "").strip().partition(":")
    linkid = rest if kind == "q" and rest else ""
    if not linkid:
        rows = _qualities(item_id, options)
        if not rows:
            raise ProviderError("iRemux не отдал файлы этого фильма")
        linkid = rows[0]["linkid"]
    url = _weblink(linkid)
    return {
        "url": url,
        "kind": "hls" if ".m3u8" in url.lower() else "video",
        "title": "",
        "headers": {"Referer": "https://cloud.mail.ru/"},
    }

