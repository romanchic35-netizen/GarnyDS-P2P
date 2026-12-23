"""Онлайн-каталог «Кинозала»: поиск по всем источникам и выдача потока.

Модуль не зависит от FastAPI: сервер комнаты вызывает :func:`search`,
:func:`variants` и :func:`play` в пуле потоков и сам решает, как отдать
JSON и заголовки.

Как устроена выдача
-------------------
* :func:`sources` — список провайдеров для интерфейса (кто включён);
* :func:`search` — опрашивает все включённые провайдеры параллельно, ошибки
  одного не мешают остальным (они возвращаются в ``errors``), результаты
  сортируются по выбранному порядку (``sort``: «fresh» — сначала свежие по
  году, «published_ts» — по дате заливки на сайт, «views» — по просмотрам на
  сайте, «duration» — по длительности, «title» — по названию) и фильтруются
  по длительности (``min_duration``: «Без трейлеров (> 40 мин)» отбрасывает
  ролики короче порога, если длительность известна);
* :func:`variants` — озвучки, сезоны, серии и качества выбранного фильма;
* :func:`play` — прямой поток выбранного варианта + заголовки для прокси;
* :func:`poster_allowed` — белый список хостов афиш для прокси-загрузки.

Настройки приходят из раздела ``cinema_catalog`` файла config.json:
``rutube_enabled``/``vk_enabled``/``hdvb_enabled``/``kodik_enabled``
(выключить источник), ``hdvb_host``/``hdvb_hosts`` (зеркала плеера HDVB),
``hdvb_token``, ``vk_client_id``/``vk_client_secret``/``vk_app_id``,
``kodik_api`` (адрес API Kodik) и ``wiki_enabled`` (подтягивать описания
фильмов из Википедии). Перезапуск приложения не нужен: конфиг читается на
каждый запрос.
"""

from __future__ import annotations

import inspect
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from . import overview
from .errors import ProviderError
from .providers import hdvb, kodik, rutube, vk
from .providers.common import KINDS, normalize_kind

MAX_QUERY = 120
# Сколько карточек отдаётся на источник и всего: источники отдают страницы по
# 20-100 роликов, и при лимите 12 выдача площадок обрезалась вполовину.
DEFAULT_LIMIT = 30
MAX_LIMIT = 60
SEARCH_TTL = 600.0
PLAY_TTL = 600.0
VARIANTS_TTL = 600.0
CACHE_LIMIT = 64
# Витрина каталога (популярное и новинки Rutube): порядок, срок кэша и сколько
# карточек просим у Rutube. Поиск Rutube отдаёт не больше 100 роликов на полку
# и не листается (page/offset не работают), поэтому витрина собирает все четыре
# полки сразу — до 357 карточек. Показываем 100, кнопка «Показать ещё» в
# интерфейсе добавляет по 100 до потолка 400: остальное уже лежит в кэше
# выдачи Rutube, сеть повторно не дёргается.
FEATURED_MODES = ("popular", "new")
FEATURED_DEFAULT = "popular"
FEATURED_TTL = 900.0
FEATURED_LIMIT = 100
FEATURED_LIMIT_MAX = 400
FEATURED_FETCH = 400
# Сколько источников опрашиваем одновременно: 4 площадки по очереди — это
# десяток секунд ожидания, а параллельно — 3-5 секунд.
SEARCH_WORKERS = 4
# Порядок выдачи каталога: свежие по году (по умолчанию), дата заливки на
# сайт, просмотры на сайте, длительность и название. Рейтинг в порядок не
# входит: его отдаёт только Rutube, и «лучшие» по нему — случайная выборка.
SORTS = ("fresh", "published_ts", "views", "duration", "title")
DEFAULT_SORT = "fresh"
# Порог фильтра «Без трейлеров (> 40 мин)»: трейлеры и ролики короче отсекаются.
FULL_DURATION = 2400

PROVIDERS = (
    rutube,
    vk,
    hdvb,
    kodik,
)
_BY_ID = {provider.SOURCE_ID: provider for provider in PROVIDERS}

# Афиши показываются через сервер комнаты: у браузера нет Referer площадки.
# Список — только домены источников каталога, чужую ссылку прокси не откроет.
POSTER_HOSTS = (
    "kinopoiskapiunofficial.tech",
    "st.kp.yandex.net",
    "rtbcdn.ru",
    "userapi.com",
    "vkuserphoto.ru",
    "vkuser.net",
    "vk.com",
    "vkvideo.ru",
    "kodik.biz",
    "kodikplayer.com",
    "kinopoisk.ru",
    "tmdb.org",
    "image.tmdb.org",
)

_SEARCH_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_PLAY_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_VARIANTS_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_FEATURED_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()



def normalize_query(query: str) -> str:
    """Запрос без лишних пробелов; «ё» приравнена к «е» (как в названиях)."""
    text = str(query or "").replace("ё", "е").replace("Ё", "Е")
    return " ".join(text.split())[:MAX_QUERY]


def sources(options: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Провайдеры для интерфейса: название, подпись и признак включения."""
    cfg = options or {}
    result: List[Dict[str, Any]] = []
    for provider in PROVIDERS:
        enabled = cfg.get(f"{provider.SOURCE_ID}_enabled")
        result.append(
            {
                "id": provider.SOURCE_ID,
                "title": provider.TITLE,
                "note": provider.NOTE,
                "filmsOnly": bool(getattr(provider, "FILMS_ONLY", False)),
                "enabled": True if enabled is None else bool(enabled),
            }
        )
    return result


def _cache_get(
    cache: Dict[str, Tuple[float, Any]], key: str, ttl: float
) -> Optional[Any]:
    with _CACHE_LOCK:
        entry = cache.get(key)
        if not entry:
            return None
        if time.time() - entry[0] > ttl:
            cache.pop(key, None)
            return None
        return entry[1]


def _cache_put(cache: Dict[str, Tuple[float, Any]], key: str, value: Any) -> None:
    with _CACHE_LOCK:
        cache[key] = (time.time(), value)
        if len(cache) > CACHE_LIMIT:
            now = time.time()
            for stale in [
                name for name, entry in cache.items() if now - entry[0] > SEARCH_TTL
            ]:
                cache.pop(stale, None)
            while len(cache) > CACHE_LIMIT:
                oldest = min(cache, key=lambda name: cache[name][0])
                cache.pop(oldest, None)


def _tokens(query: str) -> List[str]:
    lowered = query.lower()
    return [part for part in re.split(r"[^\w]+", lowered) if part]


def _score(query: str, item: Dict[str, Any]) -> float:
    """Ближе к началу названия и совпадение года — выше в списке."""
    title = str(item.get("title") or "").lower().replace("ё", "е")
    score = 0.0
    for token in _tokens(query):
        if token.isdigit():
            if token in title or token == str(item.get("year") or ""):
                score += 2.0
        elif token in title:
            score += 4.0 if title.startswith(token) else 2.5
    if int(item.get("category") or 0) == 4:
        score += 0.5
    return score


def _int(value: Any, default: int = 0) -> int:
    """Целое из поля карточки: строка, число или мусор (→ ``default``)."""
    if isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _title_key(item: Dict[str, Any]) -> str:
    return str(item.get("title") or "").lower().replace("ё", "е")


def _is_playlist(item: Dict[str, Any]) -> bool:
    """Карточка-плейлист: сериал, собранный из серий в один список.

    Источники помечают такие карточки полем ``playlist`` и числом серий
    (``episodes``); плейлист VK и Rutube — это две серии и больше.
    """
    if item.get("playlist") is True or item.get("playlist_id"):
        return True
    return _int(item.get("episodes") or item.get("episodes_count")) > 1


def _sorted_items(
    items: List[Dict[str, Any]], query: str, order: str
) -> List[Dict[str, Any]]:
    """Порядок выдачи: сначала плейлисты, затем выбранный зрителем признак.

    * ``fresh`` — сначала свежие: год выпуска по убыванию, затем дата
      заливки на сайт, затем просмотры;
    * ``published_ts`` — по дате заливки на сайт (новые сверху);
    * ``views`` — по просмотрам на сайте (популярные сверху);
    * ``duration`` — по длительности (полные фильмы и серии сверху);
    * ``title`` — по алфавиту.

    Плейлисты (сериалы, собранные из серий) поднимаются наверх при любом
    порядке: сериал в выдаче нужнее одиночного ролика. Карточка без нужного
    поля (например, HDVB и Kodik не отдают ни дату, ни просмотры) получает
    ноль и уходит в конец своей группы, а не пропадает из выдачи. Ничья
    решается совпадением с запросом, чтобы точное название оставалось выше
    случайных роликов.
    """
    rows = list(items)
    if order == "title":
        rows.sort(
            key=lambda item: (
                not _is_playlist(item),
                _title_key(item),
                -_score(query, item),
            )
        )
        return rows
    if order == "published_ts":
        rows.sort(
            key=lambda item: (
                not _is_playlist(item),
                -_int(item.get("published_ts")),
                -_int(item.get("year")),
                -_int(item.get("views")),
                -_score(query, item),
                _title_key(item),
            )
        )
        return rows
    if order == "views":
        rows.sort(
            key=lambda item: (
                not _is_playlist(item),
                -_int(item.get("views")),
                -_int(item.get("published_ts")),
                -_int(item.get("year")),
                -_score(query, item),
                _title_key(item),
            )
        )
        return rows
    if order == "duration":
        rows.sort(
            key=lambda item: (
                not _is_playlist(item),
                -_int(item.get("duration")),
                -_int(item.get("published_ts")),
                -_int(item.get("year")),
                -_score(query, item),
                _title_key(item),
            )
        )
        return rows
    rows.sort(
        key=lambda item: (
            not _is_playlist(item),
            -_int(item.get("year")),
            -_int(item.get("published_ts")),
            -_int(item.get("views")),
            -_score(query, item),
            _title_key(item),
        )
    )
    return rows


def _long_enough(items: List[Dict[str, Any]], min_duration: int) -> List[Dict[str, Any]]:
    """Фильтр «Без трейлеров (> 40 мин)»: короткие ролики отсекаются.

    Карточки без известной длительности (HDVB, Kodik отдают 0) остаются:
    иначе вместе с трейлерами пропали бы целые источники.
    """
    if min_duration <= 0:
        return list(items)
    keep: List[Dict[str, Any]] = []
    for item in items:
        duration = _int(item.get("duration"))
        if 0 < duration < min_duration:
            continue
        keep.append(item)
    return keep


def _ask(
    provider: Any, text: str, per_source: int, cfg: Dict[str, Any]
) -> Tuple[str, List[Dict[str, Any]], str]:
    """Опрос одного источника: ``(id, карточки, текст ошибки)``."""
    try:
        found = provider.search(text, per_source, cfg)
    except ProviderError as exc:
        return provider.SOURCE_ID, [], str(exc)
    except Exception as exc:  # noqa: BLE001
        return (
            provider.SOURCE_ID,
            [],
            f"ошибка источника ({exc.__class__.__name__})",
        )
    rows = [item for item in (found or []) if isinstance(item, dict)]
    return provider.SOURCE_ID, rows, ""


def search(
    query: str,
    source: str = "",
    limit: int = DEFAULT_LIMIT,
    options: Optional[Dict[str, Any]] = None,
    sort: str = DEFAULT_SORT,
    min_duration: int = 0,
    kind: str = "",
) -> Dict[str, Any]:
    """Поиск по всем включённым источникам: ``{query, items, errors, skipped}``.

    ``sort`` — порядок выдачи (``SORTS``: fresh/published_ts/views/duration/title),
    ``min_duration`` — порог длительности в секундах (0 — без фильтра),
    ``kind`` — вид карточки (``KINDS``: movie/serial/cartoon/anime; пусто — все).
    В ответе ``kinds`` — сколько карточек каждого вида нашлось до фильтра
    по виду: по нему интерфейс показывает только встретившиеся виды.
    """
    text = normalize_query(query)
    if len(text) < 2:
        raise ProviderError("Введите название фильма (минимум 2 буквы)")
    cfg = options or {}
    try:
        per_source = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    except (TypeError, ValueError):
        per_source = DEFAULT_LIMIT
    order = str(sort or "").strip().lower()
    if order not in SORTS:
        order = DEFAULT_SORT
    try:
        floor = max(0, int(min_duration or 0))
    except (TypeError, ValueError):
        floor = 0
    wanted = str(source or "").strip().lower()
    wanted_kind = normalize_kind(kind)
    cache_key = f"{text.lower()}|{wanted}|{per_source}|{order}|{floor}|{wanted_kind}"
    cached = _cache_get(_SEARCH_CACHE, cache_key, SEARCH_TTL)
    if cached is not None:
        return cached
    # Площадки порядок выдачи не сортируют (Rutube параметр sort игнорирует),
    # поэтому в options его не передаём: результат сортирует _sorted_items.
    provider_options = dict(cfg)
    errors: Dict[str, str] = {}
    active: List[Any] = []
    for provider in PROVIDERS:
        if wanted and provider.SOURCE_ID != wanted:
            continue
        if cfg.get(f"{provider.SOURCE_ID}_enabled") is False:
            continue
        active.append(provider)
    results: List[Tuple[str, List[Dict[str, Any]], str]] = []
    if len(active) > 1:
        workers = max(1, min(SEARCH_WORKERS, len(active)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_ask, provider, text, per_source, provider_options)
                for provider in active
            ]
            for future in futures:
                try:
                    results.append(future.result())
                except Exception as exc:  # noqa: BLE001
                    errors["каталог"] = f"ошибка опроса ({exc.__class__.__name__})"
    else:
        for provider in active:
            results.append(_ask(provider, text, per_source, provider_options))
    items: List[Dict[str, Any]] = []
    for source_id, rows, error in results:
        if error:
            errors[source_id] = error
            continue
        items.extend(rows)
    # Фильтр «Без трейлеров (> 40 мин)», затем сортировка выбранным порядком.
    items = _long_enough(items, floor)
    # Сколько карточек каждого вида нашлось: интерфейс показывает чипы только
    # встретившихся видов, а сам фильтр по виду применяется ниже.
    kinds_count: Dict[str, int] = {}
    for row in items:
        row_kind = normalize_kind(row.get("kind")) or "movie"
        kinds_count[row_kind] = kinds_count.get(row_kind, 0) + 1
    if wanted_kind:
        items = [
            row
            for row in items
            if (normalize_kind(row.get("kind")) or "movie") == wanted_kind
        ]
    items = _sorted_items(items, text, order)
    # Лимит — на каждый источник: иначе выдача одного провайдера вытесняет
    # остальные и выбор фильма в интерфейсе пропадает.
    answered = sum(1 for source_id, _rows, error in results if not error)
    cap = per_source if wanted else per_source * max(1, answered)
    result_items = items[: max(DEFAULT_LIMIT, min(cap, MAX_LIMIT * 3))]
    # Описание фильма для карточки: Rutube и VK отдают его сами, а карточки
    # без описания (HDVB, ролики VK без текста) добираются из Википедии.
    overview.enrich(result_items, cfg)
    data: Dict[str, Any] = {
        "query": text,
        "items": result_items,
        "errors": errors,
        "skipped": {},
        "sort": order,
        "min_duration": floor,
        "kind": wanted_kind,
        "kinds": kinds_count,
    }
    _cache_put(_SEARCH_CACHE, cache_key, data)
    return data


def featured(
    mode: str = FEATURED_DEFAULT,
    decade: str = "",
    genre: str = "",
    kind: str = "",
    limit: int = FEATURED_LIMIT,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Витрина онлайн-каталога: ``{mode, decade, genre, kind, limit, total, items, errors}``.

    Витрину отдаёт Rutube: ``mode`` — «popular» (популярное по просмотрам) или
    «new» (новинки по году выпуска), ``decade`` — десятилетие («1980»/«1990»/
    «2000»/«2010»/«2020»), ``genre`` — жанр строчными («комедия», «боевик») из
    ``movie_meta`` Rutube, ``kind`` — полка каталога (``KINDS``). ``limit`` —
    сколько карточек вернуть (по умолчанию 100, потолок 400: кнопка «Показать
    ещё» просит следующую сотню), ``total`` — сколько карточек всего собрано по
    этим фильтрам, чтобы интерфейс знал, есть ли что добавлять. Ответ
    кэшируется на 15 минут; выключенный в настройках Rutube даёт пустой список
    и причину в ``errors``, а не ошибку запроса.
    """
    cfg = options or {}
    order = str(mode or "").strip().lower()
    if order not in FEATURED_MODES:
        order = FEATURED_DEFAULT
    decade_key = str(decade or "").strip()
    if decade_key not in getattr(rutube, "FEATURED_DECADES", {}):
        decade_key = ""
    genre_key = " ".join(str(genre or "").split()).lower()[:32]
    wanted_kind = normalize_kind(kind)
    try:
        count = max(1, min(int(limit or FEATURED_LIMIT), FEATURED_LIMIT_MAX))
    except (TypeError, ValueError):
        count = FEATURED_LIMIT
    cache_key = f"{order}|{decade_key}|{genre_key}|{wanted_kind}|{count}"
    cached = _cache_get(_FEATURED_CACHE, cache_key, FEATURED_TTL)
    if cached is not None:
        return cached
    data: Dict[str, Any] = {
        "mode": order,
        "decade": decade_key,
        "genre": genre_key,
        "kind": wanted_kind,
        "limit": count,
        "total": 0,
        "items": [],
        "errors": {},
    }
    if cfg.get(f"{rutube.SOURCE_ID}_enabled") is False:
        data["errors"][rutube.SOURCE_ID] = "источник выключен в настройках"
        return data
    try:
        found = rutube.featured(order, decade_key, genre_key, wanted_kind, FEATURED_FETCH, cfg)
    except ProviderError as exc:
        data["errors"][rutube.SOURCE_ID] = str(exc)
        return data
    except Exception as exc:  # noqa: BLE001
        data["errors"][rutube.SOURCE_ID] = f"ошибка источника ({exc.__class__.__name__})"
        return data
    rows = [item for item in (found or []) if isinstance(item, dict)]
    if wanted_kind:
        rows = [
            item
            for item in rows
            if (normalize_kind(item.get("kind")) or "movie") == wanted_kind
        ]
    data["items"] = rows[:count]
    data["total"] = len(rows)
    _cache_put(_FEATURED_CACHE, cache_key, data)
    return data


def variants(
    source: str, item_id: str, options: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Варианты просмотра фильма: ``{source, variants, notice}``.

    Источники с качеством отдают по варианту на каждое разрешение: Rutube и
    HDVB — разбор мастер-плейлиста (``RESOLUTION=WxH``), VK — ссылки
    ``url1080..url360`` из ``files``, Kodik — переводы и серии. У источников
    без выбора (один поток, одна озвучка) список пустой — интерфейс просто не
    показывает селекторы.
    """
    provider = _BY_ID.get(str(source or "").strip().lower())
    if provider is None:
        raise ProviderError("Неизвестный онлайн-источник")
    ident = str(item_id or "").strip()
    if not ident or len(ident) > 512:
        raise ProviderError("Не выбран фильм для запуска")
    cfg = options or {}
    cache_key = f"{provider.SOURCE_ID}|{ident}"
    cached = _cache_get(_VARIANTS_CACHE, cache_key, VARIANTS_TTL)
    if cached is not None:
        return {"source": provider.SOURCE_ID, "variants": cached, "notice": ""}
    getter = getattr(provider, "variants", None)
    rows: List[Dict[str, Any]] = []
    if callable(getter):
        found = getter(ident, cfg) or []
        for row in found if isinstance(found, list) else []:
            if not isinstance(row, dict):
                continue
            pick = str(row.get("pick") or "").strip()
            if not pick:
                continue
            rows.append(
                {
                    "pick": pick[:160],
                    "voice": str(row.get("voice") or "").strip()[:80],
                    "season": _int(row.get("season")),
                    "episode": _int(row.get("episode")),
                    "quality": str(row.get("quality") or "").strip()[:32],
                    "kind": str(row.get("kind") or "").strip()[:8],
                    # Название и длительность серии: по ним список серий в
                    # деталях плейлиста показывает «Серия 5 · <название> · 10:14».
                    "title": str(row.get("title") or "").strip()[:160],
                    "duration": _int(row.get("duration")),
                }
            )
    _cache_put(_VARIANTS_CACHE, cache_key, rows)
    return {"source": provider.SOURCE_ID, "variants": rows, "notice": ""}


def _quality_text(value: Any) -> str:
    """Выбранное качество в каноническом виде: «1080p», «720p» или «auto»."""
    text = " ".join(str(value or "").split())[:32].lower()
    if not text:
        return ""
    if text in ("авто", "auto", "адаптивно"):
        return "auto"
    match = re.search(r"\d{3,4}", text)
    if match:
        return f"{match.group(0)}p"
    return text


def _provider_play(
    provider: Any, ident: str, cfg: Dict[str, Any], pick: str, quality: str
) -> Any:
    """Вызов ``provider.play``: качество передаём только тем, кто его принимает."""
    func = provider.play
    try:
        accepts = "quality" in inspect.signature(func).parameters
    except (TypeError, ValueError):
        accepts = False
    if accepts:
        return func(ident, cfg, pick, quality)
    return func(ident, cfg, pick)


def play(
    source: str,
    item_id: str,
    options: Optional[Dict[str, Any]] = None,
    pick: str = "",
    quality: str = "",
) -> Dict[str, Any]:
    """Прямой поток выбранного варианта: ``{url, kind, title, headers}``.

    ``pick`` — вариант из :func:`variants` (озвучка · серия · качество),
    ``quality`` — выбранное разрешение («1080p», «720p», «Авто»): источник
    отдаёт ссылку именно на этот поток.
    """
    provider = _BY_ID.get(str(source or "").strip().lower())
    if provider is None:
        raise ProviderError("Неизвестный онлайн-источник")
    ident = str(item_id or "").strip()
    if not ident or len(ident) > 512:
        raise ProviderError("Не выбран фильм для запуска")
    cfg = options or {}
    choice = str(pick or "").strip()[:160]
    wanted = _quality_text(quality)
    cache_key = f"{provider.SOURCE_ID}|{ident}|{choice}|{wanted}"
    cached = _cache_get(_PLAY_CACHE, cache_key, PLAY_TTL)
    if cached is not None:
        return cached
    data = _provider_play(provider, ident, cfg, choice, wanted)
    url = str((data or {}).get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ProviderError("Источник не отдал ссылку на поток")
    headers = (data or {}).get("headers")
    result: Dict[str, Any] = {
        "url": url,
        "kind": str(
            (data or {}).get("kind") or ("hls" if ".m3u8" in url else "video")
        ),
        "title": str((data or {}).get("title") or ""),
        "headers": dict(headers) if isinstance(headers, dict) else {},
        "source": provider.SOURCE_ID,
    }
    _cache_put(_PLAY_CACHE, cache_key, result)
    return result


def reset_caches() -> None:
    """Сброс кэшей каталога: нужен проверкам и смене настроек источников."""
    with _CACHE_LOCK:
        _SEARCH_CACHE.clear()
        _PLAY_CACHE.clear()
        _VARIANTS_CACHE.clear()
        _FEATURED_CACHE.clear()


def poster_allowed(url: str) -> bool:
    """Пускает ли прокси афиш эту ссылку: только домены источников каталога."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in POSTER_HOSTS)
