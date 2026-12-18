"""Общие помощники источников онлайн-каталога.

Здесь только то, что нужно сразу нескольким провайдерам: чтение личного
ключа пользователя, разбор года и числовых полей, запросы JSON/форм,
небольшой кэш ответов площадок и поиск kinopoisk_id через открытый API
Kodik (он нужен балансерам, которые ищут фильм только по Кинопоиску).
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus as _quote_plus
from urllib.parse import urlencode, urljoin

from ..errors import ProviderError
from ..net import fetch_json, http, text_of

YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Ограничение длины идентификатора фильма: у iRemux это ссылка на страницу.
MAX_ID_LENGTH = 512

# Публичный токен Kodik из lampac: он открыт и работает без регистрации,
# но пользователь может указать свой (cinema_catalog.keys.kodik).
KODIK_API = "https://kodik-api.com"
KODIK_PUBLIC_TOKEN = "41dd95f84c21719b09d6c71182237a25"


def key_of(options: Any, source_id: str) -> str:
    """Личный ключ источника из ``cinema_catalog.keys`` (или ``<id>_token``)."""
    cfg = options if isinstance(options, dict) else {}
    keys = cfg.get("keys")
    if isinstance(keys, dict):
        value = keys.get(source_id)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    for name in (f"{source_id}_token", f"{source_id}_key"):
        value = cfg.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def split_key(value: str, parts: int = 2) -> List[str]:
    """Делит ключ вида ``login:password`` максимум на ``parts`` частей.

    Пароль может содержать двоеточия, поэтому разделяется только первое.
    """
    text = str(value or "").strip()
    if not text:
        return []
    result: List[str] = []
    rest = text
    for _ in range(max(1, parts - 1)):
        head, sep, tail = rest.partition(":")
        if not sep:
            break
        result.append(head.strip())
        rest = tail
    result.append(rest.strip())
    return [part for part in result if part != ""]


def digits(value: Any, default: int = 0) -> int:
    """Число из строки/числа: «1 080p» → 1080, мусор → ``default``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default
    match = re.search(r"\d+", str(value or ""))
    return int(match.group(0)) if match else default


def year_of(value: Any = None, text: str = "") -> str:
    """Год выпуска: из поля ответа площадки или из названия фильма."""
    number = digits(value, 0) if value not in (None, "") else 0
    if 1900 <= number <= 2100:
        return str(number)
    match = YEAR_RE.search(str(text or ""))
    return match.group(1) if match else ""


def clean_text(value: Any, limit: int = 600) -> str:
    """Текст описания одной строкой и без лишней длины."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: stop + 1] if stop >= 80 else cut.rstrip() + "…"


def clean_url(value: Any) -> str:
    """Только http/https-ссылка, иначе пустая строка."""
    url = str(value or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    return url if url.startswith(("http://", "https://")) else ""


def urlenc(value: Any) -> str:
    return _quote_plus(str(value or ""))


def get_json(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
    what: str = "источник",
) -> Any:
    return fetch_json(url, headers=headers, timeout=timeout, what=what)


def post_json(
    url: str,
    payload: Any,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
    what: str = "источник",
) -> Any:
    """POST с JSON-телом (площадки ждут ``application/json``)."""
    merged = {"Content-Type": "application/json", "Accept": "application/json"}
    merged.update(headers or {})
    return fetch_json(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=merged,
        timeout=timeout,
        what=what,
    )


def post_form(
    url: str,
    fields: Any,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
    what: str = "источник",
) -> Any:
    """POST формой ``application/x-www-form-urlencoded`` с разбором JSON."""
    body = urlencode(fields if isinstance(fields, dict) else list(fields or []))
    merged = {"Content-Type": "application/x-www-form-urlencoded"}
    merged.update(headers or {})
    return fetch_json(
        url,
        data=body.encode("utf-8"),
        method="POST",
        headers=merged,
        timeout=timeout,
        what=what,
    )


def post_form_raw(
    url: str,
    fields: Any,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
) -> Tuple[int, Dict[str, str], bytes]:
    """POST формой без разбора JSON: нужен, когда ждём куки в ответе."""
    body = urlencode(fields if isinstance(fields, dict) else list(fields or []))
    merged = {"Content-Type": "application/x-www-form-urlencoded"}
    merged.update(headers or {})
    return http(
        url,
        headers=merged,
        data=body.encode("utf-8"),
        method="POST",
        timeout=timeout,
    )


def parse_json_body(status: int, body: bytes, what: str = "источник") -> Any:
    """JSON из ответа ``http()``; понятная ошибка вместо исключения."""
    if status != 200:
        raise ProviderError(f"{what} ответил кодом {status}")
    try:
        return json.loads(text_of(body))
    except ValueError as exc:
        raise ProviderError(f"{what} вернул непонятный ответ") from exc


def cookies_from_headers(headers: Any) -> Dict[str, str]:
    """Куки из склеенного заголовка ``set-cookie`` (``name=value`` по ``; ``)."""
    raw = ""
    if isinstance(headers, dict):
        raw = str(headers.get("set-cookie") or "")
    result: Dict[str, str] = {}
    for chunk in re.split(r"\n|,(?=\s*[A-Za-z0-9_.-]+=)", raw):
        pair = str(chunk).split(";", 1)[0].strip()
        name, sep, value = pair.partition("=")
        name = name.strip()
        if sep and name and "=" not in name:
            if value.strip() and value.strip().lower() != "deleted":
                result[name] = value.strip()
    return result


def cookie_header(cookies: Dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


class TTLCache:
    """Небольшой кэш ответов площадки в памяти процесса (потокобезопасный)."""

    def __init__(self, ttl: float = 600.0, limit: int = 64) -> None:
        self.ttl = float(ttl)
        self.limit = int(limit)
        self._data: Dict[str, Tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                return None
            if time.time() - entry[0] > self.ttl:
                self._data.pop(key, None)
                return None
            return entry[1]

    def put(self, key: str, value: Any) -> Any:
        with self._lock:
            self._data[key] = (time.time(), value)
            if len(self._data) > self.limit:
                oldest = min(self._data, key=lambda name: self._data[name][0])
                self._data.pop(oldest, None)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


# --- Поиск kinopoisk_id через открытый API Kodik -------------------------- #

_KP_CACHE = TTLCache(ttl=6 * 3600.0, limit=128)


def kinopoisk_lookup(title: str, options: Any = None) -> Optional[Dict[str, Any]]:
    """Ищет фильм по названию в Kodik и возвращает Кинопоиск/IMDb id.

    Балансеры вроде VideoHUB и VoKino работают только по ``kinopoisk_id``,
    а каталог ищет по названию. Kodik отдаёт ``kinopoisk_id`` вместе с
    постером и годом, поэтому его открытый API и используется как мост.
    """
    name = " ".join(str(title or "").split()).lower()
    if len(name) < 2:
        return None
    cached = _KP_CACHE.get(name)
    if cached is not None:
        return cached if cached else None
    token = key_of(options, "kodik") or KODIK_PUBLIC_TOKEN
    url = (
        f"{KODIK_API}/search?token={token}&limit=20&with_material_data=true"
        f"&title={urlenc(name)}"
    )
    try:
        data = get_json(url, timeout=10, what="Kodik")
    except ProviderError:
        return None
    results = data.get("results") if isinstance(data, dict) else None
    found: Optional[Dict[str, Any]] = None
    for row in results or []:
        if not isinstance(row, dict):
            continue
        kp = str(row.get("kinopoisk_id") or "").strip()
        if not kp.isdigit():
            continue
        meta = row.get("material_data") if isinstance(row.get("material_data"), dict) else {}
        found = {
            "kinopoisk": kp,
            "imdb": str(row.get("imdb_id") or "").strip(),
            "title": str(row.get("title") or "").strip(),
            "year": year_of(row.get("year"), str(row.get("title") or "")),
            "poster": clean_url(
                meta.get("poster_url")
                or meta.get("anime_poster_url")
                or meta.get("drama_poster_url")
            ),
            "type": str(row.get("type") or ""),
        }
        break
    _KP_CACHE.put(name, found or {})
    return found


# --- Мастер-плейлист HLS: разрешения и ссылки на дочерние потоки ---------- #

HLS_RESOLUTION_RE = re.compile(r"RESOLUTION=\d+x(\d+)", re.IGNORECASE)


def hls_streams(text: Any, base_url: str = "") -> List[Tuple[int, str]]:
    """Потоки мастер-плейлиста ``.m3u8``: ``[(высота, ссылка), ...]``.

    Каждая строка ``#EXT-X-STREAM-INF`` с атрибутом ``RESOLUTION=WxH``
    связывается со следующей за ней строкой-ссылкой на дочерний плейлист.
    Относительные ссылки дополняются адресом мастер-плейлиста (``base_url``),
    повторы одной высоты отбрасываются, результат — от большего к меньшему.
    Мастер без ``RESOLUTION`` или обычный медиа-плейлист дают пустой список.
    """
    rows: Dict[int, str] = {}
    pending = 0
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.upper().startswith("#EXT-X-STREAM-INF"):
                match = HLS_RESOLUTION_RE.search(line)
                pending = int(match.group(1)) if match else 0
            continue
        if pending <= 0:
            continue
        link = line.split("|", 1)[0].strip()
        if base_url:
            link = urljoin(base_url, link)
        if link.startswith(("http://", "https://")) and pending not in rows:
            rows[pending] = link
        pending = 0
    return sorted(rows.items(), key=lambda row: -row[0])


def quality_label(height: Any) -> str:
    """Подпись разрешения для интерфейса: ``1920x1080`` / ``1080`` → «1080p»."""
    value = digits(height, 0)
    return f"{value}p" if value > 0 else ""


def pick_height(pick: Any = "", quality: Any = "") -> int:
    """Высота из выбора ``q:1080`` и/или качества «1080p» (0 — «Авто»/не задано)."""
    text = str(pick or "").strip().lower()
    if text.startswith("q:"):
        value = digits(text[2:], 0)
        if value > 0:
            return value
    return digits(quality, 0)
