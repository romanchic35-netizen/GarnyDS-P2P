"""Kodik: поиск и потоки через открытый API kodik-api.com.

Как устроено (по модулю Kodik из lampac):

1. Поиск: ``GET /search?token=<токен>&title=<название>&with_episodes=true``
   отдаёт ``results``: переводы, ``type``, ``year``, ``material_data``
   (постеры), ``seasons`` с ``episodes`` (ссылки на плеер).
2. Плеер: ссылка ``link`` открывается как iframe. Внутри страницы лежат
   параметры ``domain``, ``d_sign``, ``pd``, ``pd_sign``, ``ref``,
   ``ref_sign``, ``vInfo.type``, ``vInfo.hash``, ``vInfo.id`` и имя скрипта
   ``assets/js/app.player_*.js``; в скрипте — зашитый в base64 путь POST.
3. ``POST <linkhost><путь>`` формой с этими параметрами возвращает JSON
   ``{"720": [{"src": "…manifest.m3u8"}], …}``. Иногда ``src`` закодирован
   сдвигом букв на 18 и base64url — тогда он раскодируется.
4. Токен открытый (как в lampac): ключи и регистрация не нужны.
"""

from __future__ import annotations

import base64
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from ..errors import ProviderError
from ..net import http, text_of
from .common import (
    TTLCache,
    KODIK_API,
    KODIK_PUBLIC_TOKEN,
    clean_url,
    detect_kind,
    detect_voice,
    digits,
    get_json,
    year_of,
)

SOURCE_ID = "kodik"
TITLE = "Kodik"
NOTE = "фильмы, сериалы и аниме (открытый API)"

PLAYER_HOST = "https://kodikplayer.com"
LINK_HOST = "https://kodikres.com"
FILM_TYPES = (
    "foreign-movie",
    "soviet-cartoon",
    "foreign-cartoon",
    "russian-cartoon",
    "anime",
    "russian-movie",
)
# Типы Kodik, у которых есть сезоны и серии: в каталоге это «Сериал».
SERIAL_TYPES = (
    "foreign-serial",
    "russian-serial",
    "cartoon-serial",
    "anime-serial",
    "serial",
)
# Типы Kodik, которые в каталоге показываются как «Мультфильм» и «Аниме»:
# вид решается по типу материала, а не только по названию.
CARTOON_TYPES = (
    "soviet-cartoon",
    "foreign-cartoon",
    "russian-cartoon",
    "cartoon-serial",
    "cartoon",
)
ANIME_TYPES = ("anime", "anime-serial")

# Витрина: порядок выдачи «Популярное» (рейтинг Кинопоиска) и «Новинки» (год).
# Проверено на живом API: sort=views открытый токен игнорирует.
FEATURED_SORTS = ("kinopoisk_rating", "year")
# Десятилетия витрины: год начала → десять лет через запятую. Kodik принимает
# список лет в параметре year, а диапазоны вида 1990-1999 отклоняет (400).
FEATURED_DECADES: Dict[str, Tuple[int, int]] = {
    "1980": (1980, 1989),
    "1990": (1990, 1999),
    "2000": (2000, 2009),
    "2010": (2010, 2019),
    "2020": (2020, 2029),
}
_FEATURED_CACHE = TTLCache(ttl=900.0, limit=48)
_RESULTS_CACHE = TTLCache(ttl=600.0, limit=64)
_PLAYER_CACHE = TTLCache(ttl=3600.0, limit=32)
_SCRIPTS: Dict[str, str] = {}

IFRAME_SRC_RE = re.compile(r'src="/(assets/js/app\.player_[^"]+\.js)"')
SETTINGS_RE = re.compile(r'advertDebug', re.S)
ATTR_RE = {
    "domain": re.compile(r'domain="([^"]+)"'),
    "d_sign": re.compile(r'd_sign="([^"]+)"'),
    "pd": re.compile(r'pd="([^"]+)"'),
    "pd_sign": re.compile(r'pd_sign="([^"]+)"'),
    "ref": re.compile(r'ref="([^"]+)"'),
    "ref_sign": re.compile(r'ref_sign="([^"]+)"'),
    "type": re.compile(r"vInfo\.type='([^']+)'"),
    "hash": re.compile(r"vInfo\.hash='([^']+)'"),
    "id": re.compile(r"vInfo\.id='([^']+)'"),
}
SCRIPT_POST_RE = re.compile(r'type:"POST",url:atob\("([^"]+)"\)')
STREAM_RE = re.compile(r'"([0-9]+)p?":\[\{"src":"([^"]+)')


def _api(options: Any) -> str:
    cfg = options if isinstance(options, dict) else {}
    value = str(cfg.get("kodik_api") or KODIK_API).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else KODIK_API


def _headers() -> Dict[str, str]:
    return {"Referer": "https://anilib.me/", "Accept": "application/json"}


def _b64url(data: str) -> str:
    """Декодирует base64url (без выравнивания), как в модуле Kodik."""
    text = str(data or "")
    if not text:
        return ""
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def _b64(data: str) -> str:
    text = str(data or "")
    if not text:
        return ""
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def _shift(text: str) -> str:
    """Обратный сдвиг букв на 18 (так Kodik прячет ссылки в ответе)."""
    out: List[str] = []
    for char in text:
        code = ord(char)
        if 65 <= code <= 90 or 97 <= code <= 122:
            limit = 90 if code <= 90 else 122
            moved = code + 18
            out.append(chr(moved if moved <= limit else moved - 26))
        else:
            out.append(char)
    return "".join(out)


def _poster(row: Dict[str, Any]) -> str:
    meta = row.get("material_data") if isinstance(row.get("material_data"), dict) else {}
    return clean_url(
        meta.get("anime_poster_url")
        or meta.get("drama_poster_url")
        or meta.get("poster_url")
    )


def _rows(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return [row for row in data["results"] if isinstance(row, dict)]
    return []


def _translation(row: Dict[str, Any]) -> str:
    tr = row.get("translation") if isinstance(row.get("translation"), dict) else {}
    return str(tr.get("title") or "Озвучка").strip() or "Озвучка"


def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    """Блок ``material_data`` ответа Kodik (постер, описание, рейтинг, жанры)."""
    meta = row.get("material_data")
    return meta if isinstance(meta, dict) else {}


def _kind_of(row: Dict[str, Any], title: str = "") -> str:
    """Вид карточки по типу материала Kodik: 4 вида каталога.

    ``anime``/``anime-serial`` → аниме, мультфильмы и мультсериалы → мультфильм,
    сериалы (в том числе с сезонами) → сериал, остальное → фильм.
    """
    item_type = str(row.get("type") or "").strip().lower()
    if item_type in ANIME_TYPES:
        return "anime"
    if item_type in CARTOON_TYPES:
        return "cartoon"
    # Жанры Kodik: у мультфильмов и аниме тип бывает «russian-movie» или
    # «foreign-movie», а вид виден только по жанрам («мультфильм», «аниме»).
    values = _meta(row).get("genres")
    lowered = " ".join(str(value).lower() for value in values) if isinstance(values, list) else ""
    if "аниме" in lowered:
        return "anime"
    if "мультфильм" in lowered or "мультсериал" in lowered:
        return "cartoon"
    if item_type in SERIAL_TYPES or digits(row.get("last_season"), 0) > 0:
        return "serial"
    return "serial" if detect_kind(title) == "serial" else "movie"


def _rating(value: Any) -> str:
    """Рейтинг Кинопоиска строкой: 7.8 → «7.8», 8.0 → «8», пусто → «»."""
    if isinstance(value, bool) or value in (None, ""):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    text = f"{number:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _genres(row: Dict[str, Any]) -> str:
    """Жанры из ``material_data``: список строк через запятую (не больше трёх)."""
    meta = _meta(row)
    values = meta.get("genres")
    if isinstance(values, list):
        names = [str(value).strip() for value in values if str(value).strip()]
    else:
        names = [part.strip() for part in str(values or "").split(",")]
    return ", ".join(name for name in names[:3] if name)


def _overview(row: Dict[str, Any]) -> str:
    """Описание фильма из ``material_data`` одной строкой (до 600 знаков)."""
    meta = _meta(row)
    text = meta.get("description") or meta.get("short_description") or ""
    return " ".join(str(text).split())[:600]


def _card_name(row: Dict[str, Any]) -> str:
    """Название карточки: «Русское / Оригинальное», если отличаются."""
    title = str(row.get("title") or "").strip()
    original = str(row.get("title_orig") or "").strip()
    name = title or original
    if title and original and original.lower() != title.lower():
        name = f"{title} / {original}"
    return name


def _rating_number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Kodik по названию (одна карточка на тайтл)."""
    url = (
        f"{_api(options)}/search?token={KODIK_PUBLIC_TOKEN}&limit=100"
        f"&title={quote(query)}&with_episodes=true&with_material_data=true"
    )
    data = get_json(url, headers=_headers(), timeout=15, what="Kodik")
    rows = _rows(data)
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        title = str(row.get("title") or "").strip()
        original = str(row.get("title_orig") or "").strip()
        name = title or original
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        if title and original and original.lower() != title.lower():
            name = f"{title} / {original}"
        item_id = str(row.get("id") or "").strip()
        if not item_id:
            continue
        voice = _translation(row)
        details = [voice]
        last_season = digits(row.get("last_season"), 0)
        if last_season > 0:
            details.append(f"{last_season}-й сезон")
        item_type = str(row.get("type") or "").strip()
        kind = _kind_of(row, name)
        items.append(
            {
                "source": SOURCE_ID,
                "id": item_id,
                "title": name,
                "year": year_of(row.get("year"), name),
                "note": "Kodik · " + " · ".join(details),
                "poster": _poster(row),
                "duration": 0,
                "link": f"https://kodikplayer.com/{item_id}",
                "overview": _overview(row),
                "genre": _genres(row) or item_type,
                "rating": _rating(_meta(row).get("kinopoisk_rating")),
                # Метаданные карточки: вид и озвучка перевода. Дату и просмотры
                # открытый API Kodik не отдаёт — карточка покажет год и озвучку.
                "kind": kind,
                "published_ts": 0,
                "views": 0,
                "voice": detect_voice(voice) or voice[:40],
            }
        )
        if len(items) >= limit:
            break
    return items


def _featured_years(decade: str) -> str:
    """Список лет десятилетия для параметра ``year``: «1990» → «1990,…,1999»."""
    limits = FEATURED_DECADES.get(str(decade or "").strip())
    if not limits:
        return ""
    start, end = limits
    return ",".join(str(year) for year in range(start, end + 1))


def _featured_url(options: Dict[str, Any], sort: str, years: str, genre: str) -> str:
    url = (
        f"{_api(options)}/list?token={KODIK_PUBLIC_TOKEN}&limit=100"
        f"&sort={sort}&with_material_data=true"
    )
    if years:
        url += f"&year={quote(years, safe=',')}"
    if genre:
        url += f"&genres={quote(genre)}"
    return url


def _featured_item(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Карточка витрины из строки ``/list`` Kodik (``with_material_data``)."""
    item_id = str(row.get("id") or "").strip()
    name = _card_name(row)
    if not item_id or not name:
        return None
    return {
        "source": SOURCE_ID,
        "id": item_id,
        "title": name,
        "year": year_of(row.get("year"), name),
        "note": "Kodik",
        "poster": _poster(row),
        "duration": 0,
        "link": f"https://kodikplayer.com/{item_id}",
        "overview": _overview(row),
        "genre": _genres(row),
        "rating": _rating(_meta(row).get("kinopoisk_rating")),
        "kind": _kind_of(row, name),
        "published_ts": 0,
        "views": 0,
    }


def featured(
    mode: str = "popular",
    decade: str = "",
    genre: str = "",
    limit: int = 100,
    options: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Витрина Kodik: «популярное» или «новинки» с фильтрами по году и жанру.

    ``mode``: ``popular`` — по рейтингу Кинопоиска (``sort=kinopoisk_rating``),
    ``new`` — по году выпуска (``sort=year``); ``decade``: «1980»/«1990»/
    «2000»/«2010»/«2020» — десятилетие уходит в параметр ``year`` списком лет;
    ``genre``: русское название жанра строчными («комедия», «боевик»).
    Повторы одного тайтла из разных озвучек склеиваются по «название + год»,
    остаётся карточка с лучшим рейтингом. Ответ кэшируется на 15 минут.
    """
    cfg = options if isinstance(options, dict) else {}
    order = str(mode or "").strip().lower()
    if order not in ("popular", "new"):
        order = "popular"
    sort = "kinopoisk_rating" if order == "popular" else "year"
    decade_key = str(decade or "").strip()
    years = _featured_years(decade_key)
    if not years:
        decade_key = ""
    genre_key = " ".join(str(genre or "").split()).lower()[:32]
    try:
        cap = max(1, min(int(limit or 100), 100))
    except (TypeError, ValueError):
        cap = 100
    cache_key = f"{_api(cfg)}|{order}|{decade_key}|{genre_key}"
    cached = _FEATURED_CACHE.get(cache_key)
    if not isinstance(cached, list):
        data = get_json(
            _featured_url(cfg, sort, years, genre_key),
            headers=_headers(),
            timeout=20,
            what="Kodik",
        )
        rows: List[Dict[str, Any]] = []
        index: Dict[str, int] = {}
        for row in _rows(data):
            item = _featured_item(row)
            if not item:
                continue
            key = f"{str(item.get('title') or '').lower()}|{item.get('year') or ''}"
            position = index.get(key)
            if position is None:
                index[key] = len(rows)
                rows.append(item)
                continue
            if _rating_number(item.get("rating")) > _rating_number(
                rows[position].get("rating")
            ):
                rows[position] = item
        cached = _FEATURED_CACHE.put(cache_key, rows)
    return list(cached)[:cap]


def _by_id(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Все переводы и серии материала Kodik (кэш 10 минут)."""
    ident = str(item_id or "").strip()
    if not ident or len(ident) > 120:
        raise ProviderError("Некорректный идентификатор Kodik")
    cache_key = f"{_api(options)}|{ident}"
    cached = _RESULTS_CACHE.get(cache_key)
    if isinstance(cached, list) and cached:
        return cached
    url = (
        f"{_api(options)}/search?token={KODIK_PUBLIC_TOKEN}&limit=100"
        f"&id={quote(ident, safe='')}&with_episodes=true"
    )
    data = get_json(url, headers=_headers(), timeout=15, what="Kodik")
    rows = _rows(data)
    if not rows:
        raise ProviderError("Kodik не отдал переводы этого фильма")
    _RESULTS_CACHE.put(cache_key, rows)
    return rows


def _episodes_of(
    row: Dict[str, Any], season_key: str
) -> List[Tuple[str, str]]:
    seasons = row.get("seasons") if isinstance(row.get("seasons"), dict) else {}
    season = seasons.get(season_key) if isinstance(seasons, dict) else None
    if not isinstance(season, dict):
        return []
    episodes = season.get("episodes")
    if not isinstance(episodes, dict):
        return []
    return [(str(key), str(value)) for key, value in episodes.items() if value]


def _has_episodes(row: Dict[str, Any]) -> bool:
    """Есть ли у материала сезоны с сериями (признак сериала)."""
    seasons = row.get("seasons") if isinstance(row.get("seasons"), dict) else {}
    for season_key in list(seasons)[:3]:
        if _episodes_of(row, str(season_key)):
            return True
    return False


def _is_serial(row: Dict[str, Any]) -> bool:
    """Сериал ли это по типу Kodik и наличию серий."""
    item_type = str(row.get("type") or "").strip()
    if item_type in SERIAL_TYPES:
        return True
    if item_type in FILM_TYPES:
        return False
    return _has_episodes(row)


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Kodik: переводы фильма или переводы/сезоны/серии сериала."""
    rows = _by_id(item_id, options)
    out: List[Dict[str, Any]] = []
    if not _is_serial(rows[0]):
        for index, row in enumerate(rows[:40]):
            out.append(
                {
                    "pick": f"m:{index}",
                    "voice": _translation(row),
                    "season": 0,
                    "episode": 0,
                    "quality": "720p",
                    "kind": "hls",
                }
            )
        return out
    for r_index, row in enumerate(rows[:8]):
        voice = _translation(row)
        seasons = row.get("seasons") if isinstance(row.get("seasons"), dict) else {}
        for season_key in list(seasons)[:30]:
            season_num = digits(season_key, 0)
            for episode_key, _link in _episodes_of(row, str(season_key))[:300]:
                out.append(
                    {
                        "pick": f"s:{r_index}:{season_key}:{episode_key}",
                        "voice": voice,
                        "season": season_num,
                        "episode": digits(episode_key, 0),
                        "quality": "720p",
                        "kind": "hls",
                    }
                )
            if len(out) > 800:
                return out[:800]
    return out[:800]


def _attr(pattern: re.Pattern, text: str) -> str:
    match = pattern.search(text)
    return match.group(1) if match else ""


def _video_parse(link: str) -> List[Tuple[int, str]]:
    """Разбор iframe Kodik: параметры плеера → POST → список потоков."""
    href = clean_url(link)
    if not href:
        raise ProviderError("Kodik не отдал ссылку на плеер")
    headers = _headers()
    status, _, body = http(href, headers=headers, timeout=15)
    if status != 200:
        raise ProviderError(f"плеер Kodik не открылся (код {status})")
    html = text_of(body)
    script_match = IFRAME_SRC_RE.search(html)
    start = html.find("advertDebug")
    end = html.find("preview-icons")
    settings = html[start:end] if start >= 0 and end > start else html
    compact = re.sub(r"[\n\r\t ]+", "", settings)
    attrs = {name: _attr(pattern, compact) for name, pattern in ATTR_RE.items()}
    if not attrs["domain"] or not script_match:
        raise ProviderError("плеер Kodik не отдал параметры потока")
    script = script_match.group(1)
    uri = _SCRIPTS.get(script)
    if uri is None:
        js_status, _, js_body = http(
            f"{LINK_HOST}/{script}", headers=headers, timeout=15
        )
        js = text_of(js_body) if js_status == 200 else ""
        match = SCRIPT_POST_RE.search(js)
        uri = _b64(match.group(1)) if match else ""
        if uri:
            _SCRIPTS[script] = uri
    if not uri:
        raise ProviderError("Kodik не отдал путь к потоку")
    form = urlencode(
        {
            "d": attrs["domain"],
            "d_sign": attrs["d_sign"],
            "pd": attrs["pd"],
            "pd_sign": attrs["pd_sign"],
            "ref": attrs["ref"],
            "ref_sign": attrs["ref_sign"],
            "bad_user": "false",
            "cdn_is_working": "true",
            "type": attrs["type"],
            "hash": attrs["hash"],
            "id": attrs["id"],
            "info": "{}",
        }
    ).encode("utf-8")
    post_headers = dict(headers)
    post_headers["Content-Type"] = "application/x-www-form-urlencoded"
    post_headers["Origin"] = LINK_HOST
    post_headers["Referer"] = f"{PLAYER_HOST}/"
    status, _, answer = http(
        f"{LINK_HOST}{uri}",
        data=form,
        method="POST",
        headers=post_headers,
        timeout=15,
    )
    if status != 200:
        raise ProviderError(f"Kodik не отдал поток (код {status})")
    text = text_of(answer)
    streams: List[Tuple[int, str]] = []
    for match in STREAM_RE.finditer(text):
        quality = digits(match.group(1), 0)
        src = match.group(2)
        if "manifest.m3u8" not in src:
            src = _b64url(_shift(src))
        if src.startswith("//"):
            src = "https:" + src
        if src.startswith(("http://", "https://")):
            streams.append((quality, src))
    return streams


def play(item_id: str, options: Dict[str, Any], pick: str = "") -> Dict[str, Any]:
    """Поток Kodik: перевод/серия → iframe плеера → подписанный m3u8."""
    rows = _by_id(item_id, options)
    kind, _, rest = str(pick or "").strip().partition(":")
    parts = rest.split(":") if rest else []
    link = ""
    if kind == "m" and parts:
        index = digits(parts[0], 0)
        row = rows[index] if 0 <= index < len(rows) else rows[0]
        link = str(row.get("link") or "")
    elif kind == "s" and len(parts) >= 3:
        index = digits(parts[0], 0)
        row = rows[index] if 0 <= index < len(rows) else rows[0]
        seasons = row.get("seasons") if isinstance(row.get("seasons"), dict) else {}
        season = seasons.get(parts[1]) if isinstance(seasons, dict) else None
        episodes = season.get("episodes") if isinstance(season, dict) else None
        if isinstance(episodes, dict):
            link = str(episodes.get(parts[2]) or "")
    if not link:
        link = str(rows[0].get("link") or "")
    streams = _video_parse(link)
    if not streams:
        raise ProviderError("Kodik не отдал поток этого фильма")
    streams.sort(key=lambda row: -row[0])
    url = streams[0][1]
    return {
        "url": url,
        "kind": "hls",
        "title": "",
        "headers": {"Referer": f"{PLAYER_HOST}/", "Origin": PLAYER_HOST},
    }


