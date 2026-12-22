"""Онлайн-каталог «Кинозала»: поиск по всем источникам и выдача потока.

Модуль не зависит от FastAPI: сервер комнаты вызывает :func:`search`,
:func:`variants` и :func:`play` в пуле потоков и сам решает, как отдать
JSON и заголовки.

Как устроена выдача
-------------------
* :func:`sources` — список провайдеров для интерфейса (кто включён);
* :func:`search` — опрашивает все включённые провайдеры параллельно, ошибки
  одного не мешают остальным (они возвращаются в ``errors``), результаты
  сортируются по выбранному порядку (``sort``: «fresh» — сначала свежие,
  «views» — популярные, «rating» — с высоким рейтингом, «title» — по
  названию) и фильтруются по длительности (``min_duration``: «Без трейлеров
  (> 40 мин)» отбрасывает ролики короче порога, если длительность известна);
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

MAX_QUERY = 120
DEFAULT_LIMIT = 12
MAX_LIMIT = 30
SEARCH_TTL = 600.0
PLAY_TTL = 600.0
VARIANTS_TTL = 600.0
CACHE_LIMIT = 64
# Сколько источников опрашиваем одновременно: 4 площадки по очереди — это
# десяток секунд ожидания, а параллельно — 3-5 секунд.
SEARCH_WORKERS = 4
# Порядок выдачи каталога: свежие (по умолчанию), популярные, рейтинг, название.
SORTS = ("fresh", "views", "rating", "title")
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


def _rating_value(value: Any) -> float:
    """Рейтинг карточки числом (пустой/мусор → 0.0)."""
    try:
        return float(str(value or "").replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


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

    * ``fresh`` — сначала свежие (по дате публикации, затем по году);
    * ``views`` — сначала популярные;
    * ``rating`` — сначала с высоким рейтингом;
    * ``title`` — по алфавиту.
    Плейлисты (сериалы, собранные из серий) поднимаются наверх при любом
    порядке: сериал в выдаче нужнее одиночного ролика. Ничья всегда решается
    совпадением с запросом, чтобы точное название оставалось выше случайных
    роликов.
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
    if order == "rating":
        rows.sort(
            key=lambda item: (
                not _is_playlist(item),
                -_rating_value(item.get("rating")),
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
            -_int(item.get("published_ts")),
            -_int(item.get("year")),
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
) -> Dict[str, Any]:
    """Поиск по всем включённым источникам: ``{query, items, errors, skipped}``.

    ``sort`` — порядок выдачи (``SORTS``: fresh/views/rating/title),
    ``min_duration`` — порог длительности в секундах (0 — без фильтра).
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
    cache_key = f"{text.lower()}|{wanted}|{per_source}|{order}|{floor}"
    cached = _cache_get(_SEARCH_CACHE, cache_key, SEARCH_TTL)
    if cached is not None:
        return cached
    # Провайдеры получают выбранный порядок в options: площадки, знающие
    # сортировку (Rutube), отдают более подходящие результаты сразу.
    provider_options = dict(cfg)
    provider_options["sort"] = order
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
    }
    _cache_put(_SEARCH_CACHE, cache_key, data)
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
