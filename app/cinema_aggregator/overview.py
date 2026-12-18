"""Описания фильмов для карточек онлайн-каталога.

Провайдеры отдают описание далеко не всегда: у Rutube оно есть, у VK — не
всегда, у HDVB (apivb.com) его нет вовсе. Поэтому карточки без описания
дополняются краткой справкой из русской Википедии: поиск страницы по
названию и году, затем первые абзацы статьи через REST summary.

Почему Википедия: открытый API без ключей и регистрации, работает из России,
а при вежливом User-Agent отвечает быстро (браузерный Chrome-агент Википедия
отклоняет кодом 429). Любой сбой — не ошибка каталога: карточка просто
остаётся без описания.

Описания кэшируются в памяти процесса (``cinema_catalog.wiki_enabled: false``
в config.json полностью выключает походы в Википедию).
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from .errors import ProviderError
from .net import http, text_of

WIKI_API = "https://ru.wikipedia.org/w/api.php"
WIKI_SUMMARY = "https://ru.wikipedia.org/api/rest_v1/page/summary/"
# Википедия требует осмысленный User-Agent: иначе 429 Too Many Requests.
WIKI_HEADERS = {"User-Agent": "GarnyDS/4.3 (cinema catalog; ru.wikipedia.org)"}
OVERVIEW_MAX = 700
MIN_LENGTH = 60
MAX_ITEMS = 18
WORKERS = 6
TIMEOUT = 6.0
CACHE_TTL = 86400.0
CACHE_LIMIT = 400
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
NOISE_RE = re.compile(
    r"\b(смотреть\s+онлайн|онлайн|бесплатно|в\s+хорошем\s+качестве|полный\s+фильм|"
    r"4k|uhd|full\s*hd|hd|1080p|720p|hdrip|bdrip|web-dl|webrip|лицензия|дубляж|"
    r"многоголосый|одноголосый|озвучка|фильм)\b",
    re.IGNORECASE,
)
_CACHE: Dict[str, Tuple[float, str]] = {}
_CACHE_LOCK = threading.Lock()


def _norm(text: str) -> str:
    """Нормализация названия и заголовка статьи для сравнения."""
    value = str(text or "").replace("ё", "е").replace("Ё", "Е")
    value = NOISE_RE.sub(" ", value.lower())
    value = re.sub(r"[^0-9a-zа-я]+", " ", value)
    return " ".join(value.split())


def _query_name(title: str) -> str:
    """Название для поиска в Википедии: «Матрица (1999) 4K» → «матрица»."""
    text = str(title or "").split("|")[0].split(" / ")[0]
    text = re.sub(r"\([^)]*\)", " ", text)
    return _norm(text)


def _clean_overview(text: str) -> str:
    """Текст описания в одну строку, не длиннее ``OVERVIEW_MAX``."""
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if not value:
        return ""
    if len(value) <= OVERVIEW_MAX:
        return value
    cut = value[:OVERVIEW_MAX]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if stop >= MIN_LENGTH:
        return cut[: stop + 1]
    space = cut.rfind(" ")
    return (cut[:space] if space >= MIN_LENGTH else cut).rstrip(" ,;:") + "…"


def _matches(query: str, page_title: str) -> bool:
    """Статья о том же фильме: «Матрица (фильм)» → «матрица»."""
    candidate = _norm(re.sub(r"\([^)]*\)", " ", str(page_title or "")))
    if not query or not candidate:
        return False
    return candidate == query or candidate.startswith(query + " ")


def _search_page(query: str, year: str) -> str:
    """Заголовок статьи Википедии по названию фильма и году."""
    text = query
    if year and year not in text:
        text = f"{query} {year}"
    params = urlencode(
        {
            "action": "query",
            "format": "json",
            "list": "search",
            "srsearch": f"{text} фильм".strip(),
            "srlimit": "5",
            "srnamespace": "0",
        }
    )
    status, _, body = http(f"{WIKI_API}?{params}", headers=WIKI_HEADERS, timeout=TIMEOUT)
    if status != 200:
        return ""
    try:
        data = json.loads(text_of(body))
    except ValueError:
        return ""
    rows = (data.get("query") or {}).get("search") if isinstance(data, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        page = str(row.get("title") or "").strip()
        if page and _matches(query, page):
            return page
    return ""


def _summary(page: str) -> str:
    """Первый абзац статьи: ``extract`` из REST summary."""
    url = WIKI_SUMMARY + quote(page.replace(" ", "_"), safe="")
    status, _, body = http(url, headers=WIKI_HEADERS, timeout=TIMEOUT)
    if status != 200:
        return ""
    try:
        data = json.loads(text_of(body))
    except ValueError:
        return ""
    if not isinstance(data, dict) or data.get("type") != "standard":
        return ""
    return _clean_overview(str(data.get("extract") or ""))


def _cache_get(key: str) -> Optional[str]:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        if time.time() - entry[0] > CACHE_TTL:
            _CACHE.pop(key, None)
            return None
        return entry[1]


def _cache_put(key: str, value: str) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        if len(_CACHE) > CACHE_LIMIT:
            oldest = min(_CACHE, key=lambda name: _CACHE[name][0])
            _CACHE.pop(oldest, None)


def lookup(title: str, year: str = "") -> str:
    """Краткое описание фильма из Википедии; пустая строка — не нашлось."""
    query = _query_name(title)
    if not query:
        return ""
    match = YEAR_RE.search(str(year or "")) or YEAR_RE.search(str(title or ""))
    year_text = match.group(1) if match else ""
    key = f"{query}|{year_text}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    try:
        page = _search_page(query, year_text)
        text = _summary(page) if page else ""
    except ProviderError:
        text = ""
    except Exception:  # noqa: BLE001
        text = ""
    if len(text) < MIN_LENGTH:
        text = ""
    _cache_put(key, text)
    return text


def enrich(items: List[Dict[str, Any]], options: Optional[Dict[str, Any]] = None) -> None:
    """Дописывает ``overview`` карточкам, у которых описания ещё нет."""
    cfg = options or {}
    if cfg.get("wiki_enabled") is False:
        return
    pending: List[Dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("overview") or "").strip():
            continue
        if not str(item.get("title") or "").strip():
            continue
        pending.append(item)
        if len(pending) >= MAX_ITEMS:
            break
    if not pending:
        return
    found: Dict[int, str] = {}

    def task(item: Dict[str, Any]) -> Tuple[int, str]:
        return id(item), lookup(str(item.get("title") or ""), str(item.get("year") or ""))

    with ThreadPoolExecutor(max_workers=min(WORKERS, len(pending))) as pool:
        for item_id, text in pool.map(task, pending):
            if text:
                found[item_id] = text
    for item in pending:
        text = found.get(id(item))
        if text:
            item["overview"] = text
