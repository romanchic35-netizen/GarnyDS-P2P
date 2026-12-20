"""Filmix (мобильный шлюз filmixapp.*, API v2): поиск, озвучки, сезоны, качества.

Как устроено (по исходникам модуля Filmix в lampac):

1. Поиск: ``GET {host}/api/v2/search?story=<название>&<параметры приложения>``
   отдаёт список ``{id, title, original_title, poster, year}``. Если шлюз
   молчит, поиск повторяется на ``api.filmix.tv/api-fx/list``.
2. Карточка: ``GET {host}/api/v2/post/<id>?<параметры>`` отдаёт
   ``player_links``: для фильма — массив озвучек ``{link, translation}``, для
   сериала — ``playlist[сезон][озвучка][серия]``.
3. Ссылка на фильм выглядит как ``.../file_[2160,1080,720,480].mp4`` — качество
   подставляется заменой суффикса на ``_<q>.mp4``. Из HLS-варианта
   ``/s/<hash>/<путь>`` получается ``/hls/<путь>/index.m3u8?hash=<hash>``.

Домены шлюза регулярно меняются, поэтому запросы перебирают зеркала
(``filmix_api`` из настроек → ``API_DEFAULT`` → ``API_FALLBACK``) и запоминают
живое на 10 минут. Ответ ``{"status": "error"}`` неудачного зеркала живым не
считается: перебор идёт к следующему домену (иначе код активации не выдавался
бы, пока первое зеркало отказывает). Если отказали все зеркала, текст ошибки —
сводка причин по каждому домену, а не ошибка последнего в списке.

Когда провайдер или роутер не разрешает имя зеркала (``getaddrinfo failed``),
домен разрешается через DNS-over-HTTPS (``cloudflare-dns.com`` /
``dns.google``), и запрос повторяется на ``http://<ip>`` с заголовком
``Host: <домен>``: шлюз работает по http и отвечает по IP так же, как по имени.
Все запросы идут с User-Agent мобильного приложения.

Поиск и карточка работают без токена, а ссылки на поток (``player_links``)
шлюз отдаёт только авторизованному приложению: без токена списки пустые.
Токен бесплатный: его выдаёт консоль filmix.my после ввода кода (см.
``device_code`` ниже); ``filmix_pro`` в настройках открывает качества выше 720p.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

from ..errors import ProviderError
from ..net import http
from .common import TTLCache, clean_url, digits, get_json, key_of, year_of

SOURCE_ID = "filmix"
TITLE = "Filmix"
NOTE = "фильмы и сериалы, поток — с токеном"
NEEDS_TOKEN = False
TOKEN_HINT = "Токен Filmix: кнопка «Получить код» → filmix.my/consoles, затем поле «код»"
HELP_URL = "https://filmix.my/consoles"
GUIDE = (
    "Нажмите «Получить код» — сервер попросит у Filmix пару код/токен.",
    "Откройте filmix.my/consoles и введите показанный код (user_code).",
    "Нажмите «Сохранить»: токен в поле — это доступ к потоку (до 720p).",
    "Без токена Filmix показывает карточки, но ссылки на поток не отдаёт.",
)

# Первым идёт то зеркало, которое реально выдаёт код активации; остальные —
# запасные: filmixapp.cyou отвечает «status: error», filmixapp.vip
# периодически молчит. Домен filmixapp.me не существует (DNS-имя не найдено),
# поэтому в переборе его нет — из-за него ошибка выглядела как «getaddrinfo
# failed»; в белом списке афиш он остался.
API_DEFAULT = "http://fxapp.biz"
API_FALLBACK = ("http://filmixapp.cyou", "http://filmixapp.vip")
# DNS-over-HTTPS: нужен, когда имя зеркала не разрешается локальным DNS.
DOH_CLOUDFLARE = "https://cloudflare-dns.com/dns-query"
DOH_GOOGLE = "https://dns.google/resolve"
DOH_TIMEOUT = 6.0
FXTV_LIST = "https://api.filmix.tv/api-fx/list"
FXTV_UA = (
    "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) 76.0.3809.146/6.0 TV Safari/537.36"
)
# Заголовки мобильного приложения: шлюз отвечает полными карточками только
# клиентам Filmix, браузерный UA даёт пустой ответ.
APP_UA = (
    "Mozilla/5.0 (Linux; Android 12; 24069PC21G) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
APP_APK = "2.2.13"
APP_OS = "12"
APP_DEVICE_NAME = "Xiaomi"
APP_VENDOR = "Xiaomi"
APP_DEVICE_ID = ""
QUALITIES = (2160, 1440, 1080, 720, 480)
HLS_LINK_RE = re.compile(r"^(https?://[^/]+)/s/([^/]+)/(.*)$")
IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_POST_CACHE = TTLCache(ttl=600.0, limit=64)
# Живой домен шлюза: выбирается перебором и живёт в кэше 10 минут.
_LIVE_HOST = TTLCache(ttl=600.0, limit=8)
# IP доменов шлюза, разрешённые через DNS-over-HTTPS: живут 10 минут.
_DNS_CACHE = TTLCache(ttl=600.0, limit=8)


def _hosts(options: Any) -> List[str]:
    """Домены шлюза по порядку: ``filmix_api`` из настроек, основной, запасные."""
    cfg = options if isinstance(options, dict) else {}
    raw = str(cfg.get("filmix_api") or "").strip().rstrip("/")
    hosts: List[str] = []
    if raw.startswith(("http://", "https://")):
        hosts.append(raw)
    for host in (API_DEFAULT,) + tuple(API_FALLBACK):
        if host not in hosts:
            hosts.append(host)
    return hosts


def _host_key(options: Any) -> str:
    """Ключ кэша живого домена: свой список зеркал — свой живой домен."""
    return "|".join(_hosts(options))


def _api(options: Any) -> str:
    """Действующий домен шлюза: живой из кэша или первый из списка зеркал."""
    hosts = _hosts(options)
    cached = _LIVE_HOST.get(_host_key(options))
    if isinstance(cached, str) and cached in hosts:
        return cached
    return hosts[0]


def _headers() -> Dict[str, str]:
    """Заголовки запросов к шлюзу: UA мобильного приложения Filmix."""
    return {
        "User-Agent": APP_UA,
        "Accept": "application/json",
        "Accept-Language": "ru-RU,ru;q=0.9",
    }


def _token(options: Any) -> str:
    return key_of(options, SOURCE_ID)


def _app_args(token: str) -> str:
    """Параметры приложения Filmix: без них API v2 отвечает пустым списком."""
    return (
        f"app_lang=ru_RU&user_dev_apk={APP_APK}"
        f"&user_dev_id={APP_DEVICE_ID}&user_dev_name={APP_DEVICE_NAME}"
        f"&user_dev_os={APP_OS}&user_dev_token={quote(token, safe='')}"
        f"&user_dev_vendor={APP_VENDOR}"
    )


def _gateway_error(data: Any) -> str:
    """Текст отказа шлюза: ``{"status": "error", "message": ...}``.

    Пустая строка — ответ успешный. Такое зеркало не считается живым: иначе
    первое отказавшее зеркало (``filmixapp.cyou``) на 10 минут закрывало бы
    дорогу к рабочему (``fxapp.biz``) и код активации не выдавался бы.
    """
    if not isinstance(data, dict):
        return ""
    status = str(data.get("status") or "").strip().lower()
    if status != "error":
        return ""
    return str(data.get("message") or "").strip() or "шлюз вернул ошибку"


def _host_name(host: str) -> str:
    """Короткое имя зеркала для текста ошибки: ``fxapp.biz``."""
    try:
        return urlsplit(host).hostname or host
    except ValueError:
        return host


def _is_dns_error(exc: BaseException) -> bool:
    """Сбой DNS: имя зеркала не разрешилось (``getaddrinfo failed``)."""
    text = str(exc).lower()
    return "домен не найден" in text or "getaddrinfo" in text or "11001" in text


def _reason(exc: BaseException) -> str:
    """Короткая причина отказа зеркала для сводки в ошибке."""
    text = " ".join(str(exc).split()).strip()
    low = text.lower()
    if _is_dns_error(exc):
        return "домен не найден (DNS)"
    if "таймаут" in low or "timed out" in low:
        return "таймаут"
    if "отклонил" in low or "refused" in low:
        return "сервер отклонил подключение"
    return text or "нет соединения"


def _doh_ip(hostname: str) -> str:
    """IP домена через DNS-over-HTTPS: обход DNS-сбоя провайдера.

    Спрашиваем ``cloudflare-dns.com``, при сбое — ``dns.google``; берём первый
    IPv4 из ответа ``type=A``. Найденный IP кэшируется на 10 минут.
    """
    name = str(hostname or "").strip().lower()
    if not name:
        return ""
    cached = _DNS_CACHE.get(name)
    if isinstance(cached, str):
        return cached
    for service in (DOH_CLOUDFLARE, DOH_GOOGLE):
        try:
            data = get_json(
                f"{service}?name={quote(name, safe='')}&type=A",
                headers={"Accept": "application/dns-json"},
                timeout=DOH_TIMEOUT,
                what="DNS",
            )
        except ProviderError:
            continue
        answer = data.get("Answer") if isinstance(data, dict) else None
        for row in answer or []:
            if not isinstance(row, dict):
                continue
            if int(row.get("type") or 0) != 1:
                continue
            value = str(row.get("data") or "").strip()
            if IPV4_RE.match(value):
                _DNS_CACHE.put(name, value)
                return value
    return ""


def _request(host: str, path: str, timeout: float, what: str) -> Any:
    """GET к зеркалу; при DNS-сбое запрос повторяется по IP с ``Host``.

    Шлюз Filmix работает по http, поэтому после разрешения имени через DoH
    достаточно обратиться на ``http://<ip>/...`` с заголовком ``Host: <домен>``.
    Для https-зеркал (свой ``filmix_api``) запасной путь не используется:
    без имени в SNI сервер отдаст чужой сертификат или ошибку.
    """
    try:
        return get_json(f"{host}{path}", headers=_headers(), timeout=timeout, what=what)
    except ProviderError as exc:
        if not _is_dns_error(exc):
            raise
        parts = urlsplit(host)
        if parts.scheme != "http" or not parts.hostname:
            raise
        ip = _doh_ip(parts.hostname)
        if not ip:
            raise
        headers = _headers()
        headers["Host"] = parts.hostname
        return get_json(f"http://{ip}{path}", headers=headers, timeout=timeout, what=what)


def _gateway(
    path: str, options: Any, *, timeout: float = 12.0, what: str = "Filmix"
) -> Tuple[Any, str]:
    """GET к шлюзу Filmix с перебором зеркал: ``(ответ, ответивший домен)``.

    Живой домен из кэша пробуется первым, остальные — по порядку списка.
    Сетевая ошибка (в том числе DNS), HTTP-код не 200 и ответ ``status: error``
    уводят запрос к следующему зеркалу. Если отказали все, текст ошибки —
    сводка причин по каждому домену: понятно, какой домен не резолвится,
    какой ответил кодом, а какой вернул ``status: error``.
    """
    hosts = _hosts(options)
    cached = _LIVE_HOST.get(_host_key(options))
    if isinstance(cached, str) and cached in hosts:
        hosts = [cached] + [host for host in hosts if host != cached]
    reasons: List[str] = []
    for host in hosts:
        try:
            data = _request(host, path, timeout, what)
        except ProviderError as exc:
            reasons.append(f"{_host_name(host)}: {_reason(exc)}")
            continue
        failed = _gateway_error(data)
        if failed:
            reasons.append(f"{_host_name(host)}: шлюз отказал — {failed}")
            continue
        _LIVE_HOST.put(_host_key(options), host)
        return data, host
    raise ProviderError(f"{what}: серверы недоступны ({'; '.join(reasons)})")


def _no_links_error(options: Any) -> ProviderError:
    """Причина пустых ``player_links``: без токена шлюз поток не отдаёт."""
    if not _token(options):
        return ProviderError(
            "Filmix: нужен токен — нажмите «Получить код» в «Ключи источников»"
        )
    return ProviderError("Filmix не отдал поток: фильм недоступен")


def _max_quality(options: Any) -> int:
    """Потолок качества: без токена 480p, с токеном 720p, pro — всё."""
    cfg = options if isinstance(options, dict) else {}
    token = _token(options)
    pro = bool(cfg.get("filmix_pro"))
    if not token:
        return 480
    return 2160 if pro else 720


def _search_fxtv(query: str) -> List[Dict[str, Any]]:
    """Запасной поиск Filmix TV: работает без токена и отдаёт те же id."""
    url = f"{FXTV_LIST}?search={quote(query)}&limit=48"
    data = get_json(url, headers={"user-agent": FXTV_UA}, timeout=12, what="Filmix TV")
    items = data.get("items") if isinstance(data, dict) else None
    return [row for row in (items or []) if isinstance(row, dict)]


def _looks_alive(api: str) -> bool:
    """Отвечает ли зеркало Filmix хоть каким-то кодом (не сетевой сбой)."""
    try:
        status, _, _ = http(
            f"{api}/api/v2/search?story=matrix", headers=_headers(), timeout=8
        )
    except ProviderError:
        return False
    return 200 <= status < 500


def search(query: str, limit: int, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Поиск Filmix по названию (при сбое — через поиск Filmix TV)."""
    token = _token(options)
    error: Optional[ProviderError] = None
    rows: List[Dict[str, Any]] = []
    try:
        data, _host = _gateway(
            f"/api/v2/search?story={quote(query)}&{_app_args(token)}",
            options,
            timeout=12,
        )
        if isinstance(data, list):
            rows = [row for row in data if isinstance(row, dict)]
        elif isinstance(data, dict):
            rows = [row for row in (data.get("items") or []) if isinstance(row, dict)]
    except ProviderError as exc:
        error = exc
    if not rows:
        try:
            rows = _search_fxtv(query)
        except ProviderError as exc:
            if error is None:
                error = exc
            else:
                error = ProviderError(f"{error}; поиск Filmix TV: {_reason(exc)}")
    if not rows and error is not None and not _looks_alive(_api(options)):
        raise error
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        post_id = str(row.get("id") or "").strip()
        if not post_id.isdigit() or post_id in seen:
            continue
        title = str(row.get("title") or row.get("original_title") or "").strip()
        if not title:
            continue
        original = str(
            row.get("original_title") or row.get("original_name") or ""
        ).strip()
        seen.add(post_id)
        note = "Filmix · фильм или сериал"
        if original and original.lower() != title.lower():
            note = f"Filmix · {original}"
        items.append(
            {
                "source": SOURCE_ID,
                "id": post_id,
                "title": title,
                "year": year_of(row.get("year"), title),
                "note": note,
                "poster": clean_url(row.get("poster")),
                "duration": 0,
                "link": f"https://filmix.my/search/?q={quote(title)}",
                "overview": "",
                "genre": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def _links(item_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """``player_links`` поста Filmix с кэшем на 10 минут."""
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор Filmix")
    token = _token(options)
    cache_key = f"{_host_key(options)}|{ident}|{token}"
    cached = _POST_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    data, host = _gateway(
        f"/api/v2/post/{ident}?{_app_args(token)}", options, timeout=15
    )
    if not isinstance(data, dict):
        raise ProviderError("Filmix вернул непонятный ответ")
    links = data.get("player_links")
    if not isinstance(links, dict):
        raise ProviderError("Filmix не отдал озвучки этого фильма")
    if links.get("playlist") == []:
        links["playlist"] = None
    result = {
        "links": links,
        "quality": str(data.get("quality") or ""),
        "host": host,
    }
    _POST_CACHE.put(cache_key, result)
    return result


def _movie_qualities(movie: Dict[str, Any]) -> List[int]:
    """Качества фильма из ``link`` (``file_[2160,1080,720].mp4``)."""
    found: List[int] = []
    link = str(movie.get("link") or "")
    match = re.search(r"_\[([0-9,]+)\]\.mp4", link)
    if match:
        found = [digits(part, 0) for part in match.group(1).split(",")]
    raw = movie.get("qualities")
    if isinstance(raw, list):
        found.extend(digits(value, 0) for value in raw)
    values = sorted(set(value for value in found if value > 0), reverse=True)
    return values or [480]


def _episodes(voice_value: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Серии перевода: словарь ``{"1": {...}}`` или список озвучек."""
    rows: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(voice_value, dict):
        for key, value in voice_value.items():
            if isinstance(value, dict):
                rows.append((str(key), value))
    elif isinstance(voice_value, list):
        for index, value in enumerate(voice_value, start=1):
            if isinstance(value, dict):
                rows.append((str(index), value))
    return rows


def _episode_qualities(episode: Dict[str, Any]) -> List[int]:
    """Качества серии: список ``qualities`` или заглушка ``_%s.mp4``."""
    raw = episode.get("qualities")
    values: List[int] = []
    if isinstance(raw, list):
        values = [digits(value, 0) for value in raw]
    values = sorted(set(value for value in values if value > 0), reverse=True)
    return values or [480]


def _variants_from_movie(movie: Any, cap: int, out: List[Dict[str, Any]]) -> None:
    for index, row in enumerate(movie if isinstance(movie, list) else []):
        if not isinstance(row, dict):
            continue
        voice = str(row.get("translation") or "Озвучка").strip() or "Озвучка"
        for quality in _movie_qualities(row):
            if quality > cap:
                continue
            out.append(
                {
                    "pick": f"m:{index}:{quality}",
                    "voice": voice,
                    "season": 0,
                    "episode": 0,
                    "quality": f"{quality}p",
                    "kind": "video",
                }
            )


def _variants_from_playlist(playlist: Any, cap: int, out: List[Dict[str, Any]]) -> None:
    if not isinstance(playlist, dict):
        return
    for season_key, voices in playlist.items():
        if not isinstance(voices, dict):
            continue
        season_num = digits(season_key, 1)
        if season_num <= 0:
            season_num = 1
        for voice_index, (voice_name, voice_value) in enumerate(voices.items()):
            for episode_key, episode in _episodes(voice_value):
                episodes_num = digits(episode_key, 0)
                for quality in _episode_qualities(episode):
                    if quality > cap:
                        continue
                    out.append(
                        {
                            "pick": (
                                f"s:{season_key}:{voice_index}:"
                                f"{episode_key}:{quality}"
                            ),
                            "voice": str(voice_name or "Озвучка"),
                            "season": season_num,
                            "episode": episodes_num,
                            "quality": f"{quality}p",
                            "kind": "video",
                        }
                    )


def variants(item_id: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Варианты Filmix: озвучка · сезон · серия · качество (по посту)."""
    data = _links(item_id, options)
    links = data.get("links") or {}
    cap = _max_quality(options)
    out: List[Dict[str, Any]] = []
    movie = links.get("movie")
    if isinstance(movie, list) and movie:
        _variants_from_movie(movie, cap, out)
    else:
        _variants_from_playlist(links.get("playlist"), cap, out)
    return out[:800]


def _best_quality(qualities: List[int], cap: int, wanted: int = 0) -> int:
    """Лучшее допустимое качество; выбранное пользователем — если подходит."""
    allowed = [value for value in qualities if value <= cap] or [min(qualities)]
    if wanted and wanted in allowed:
        return wanted
    return max(allowed)


def _parse_pick(pick: str) -> Tuple[str, List[str]]:
    text = str(pick or "").strip()
    if not text:
        return "", []
    kind, _, rest = text.partition(":")
    return kind, rest.split(":") if rest else []


def _pick_quality(pick: str, quality: str) -> str:
    """Подставляет выбранное разрешение («720p») в ``pick`` Filmix.

    Формат выбора: ``m:<озвучка>:<качество>`` для фильма и
    ``s:<сезон>:<озвучка>:<серия>:<качество>`` для сериала.
    """
    height = digits(quality, 0)
    if height <= 0:
        return str(pick or "")
    kind, parts = _parse_pick(pick)
    if kind == "m":
        index = digits(parts[0], 0) if parts else 0
        return f"m:{index}:{height}"
    if kind == "s":
        season_key = parts[0] if len(parts) > 0 else ""
        voice_index = digits(parts[1], 0) if len(parts) > 1 else 0
        episode_key = parts[2] if len(parts) > 2 else ""
        return f"s:{season_key}:{voice_index}:{episode_key}:{height}"
    return str(pick or "")


def _movie_url(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> str:
    movie = links.get("movie")
    rows = [row for row in (movie if isinstance(movie, list) else []) if isinstance(row, dict)]
    if not rows:
        raise ProviderError("Filmix не отдал озвучки этого фильма")
    index = 0
    _, parts = _parse_pick(pick)
    if parts:
        index = digits(parts[0], 0)
    if len(parts) >= 2:
        wanted = digits(parts[1], 0) or wanted
    if index < 0 or index >= len(rows):
        index = 0
    link = str(rows[index].get("link") or "")
    if not link.startswith(("http://", "https://")):
        raise ProviderError("Filmix не отдал ссылку на фильм")
    quality = _best_quality(_movie_qualities(rows[index]), cap, wanted)
    if "_[" in link:
        return re.sub(r"_\[[0-9,]+\]\.mp4", f"_{quality}.mp4", link)
    return re.sub(r"_\d{3,4}\.mp4", f"_{quality}.mp4", link)


def _episode_url(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> str:
    playlist = links.get("playlist")
    if not isinstance(playlist, dict) or not playlist:
        raise ProviderError("Filmix не отдал серии этого сериала")
    _, parts = _parse_pick(pick)
    season_key = parts[0] if len(parts) > 0 else ""
    voice_index = digits(parts[1], 0) if len(parts) > 1 else 0
    episode_key = parts[2] if len(parts) > 2 else ""
    wanted = (digits(parts[3], 0) if len(parts) > 3 else 0) or wanted
    if season_key not in playlist:
        season_key = next(iter(playlist))
    voices = playlist.get(season_key)
    if not isinstance(voices, dict) or not voices:
        raise ProviderError("Filmix не отдал озвучки этого сезона")
    voice_names = list(voices)
    if voice_index < 0 or voice_index >= len(voice_names):
        voice_index = 0
    episodes = _episodes(voices[voice_names[voice_index]])
    if not episodes:
        raise ProviderError("Filmix не отдал серии этого сезона")
    chosen = next((row for row in episodes if row[0] == episode_key), episodes[0])
    episode = chosen[1]
    link = str(episode.get("link") or "")
    if not link.startswith(("http://", "https://")):
        raise ProviderError("Filmix не отдал ссылку на серию")
    quality = _best_quality(_episode_qualities(episode), cap, wanted)
    if "_%s.mp4" in link:
        return link.replace("_%s.mp4", f"_{quality}.mp4")
    if "_[" in link:
        return re.sub(r"_\[[0-9,]+\]\.mp4", f"_{quality}.mp4", link)
    return link


def _to_hls(url: str, options: Any) -> str:
    """MP4-ссылку Filmix можно отдать как HLS (/hls/<путь>/index.m3u8)."""
    cfg = options if isinstance(options, dict) else {}
    if cfg.get("filmix_hls") is False:
        return url
    if re.search(r"/(HDR10p?|HEVC)/", url):
        return url
    match = HLS_LINK_RE.match(url)
    if not match:
        return url
    return f"{match.group(1)}/hls/{match.group(3)}/index.m3u8?hash={match.group(2)}"


def play(
    item_id: str, options: Dict[str, Any], pick: str = "", quality: str = ""
) -> Dict[str, Any]:
    """Поток Filmix для выбранного варианта (озвучка/серия/качество)."""
    data = _links(item_id, options)
    links = data.get("links") or {}
    movie = links.get("movie")
    playlist = links.get("playlist")
    has_movie = isinstance(movie, list) and bool(movie)
    has_playlist = isinstance(playlist, dict) and bool(playlist)
    if not has_movie and not has_playlist:
        raise _no_links_error(options)
    cap = _max_quality(options)
    wanted = digits(quality, 0)
    choice = _pick_quality(pick, quality)
    kind, _ = _parse_pick(choice)
    if kind == "s":
        url = _episode_url(links, choice, cap, wanted)
    elif kind == "m":
        url = _movie_url(links, choice, cap, wanted)
    elif has_movie:
        url = _movie_url(links, choice, cap, wanted)
    else:
        url = _episode_url(links, choice, cap, wanted)
    stream = _to_hls(url, options)
    api = str(data.get("host") or _api(options))
    return {
        "url": stream,
        "kind": "hls" if ".m3u8" in stream.lower() else "video",
        "title": "",
        "headers": {"Referer": api + "/", "Origin": api},
    }


def device_code(options: Dict[str, Any]) -> Dict[str, Any]:
    """Код для консоли Filmix: ``user_code`` вводится на сайте, ``value`` — токен."""
    data, _host = _gateway(
        f"/api/v2/token_request?{_app_args('')}", options, timeout=12
    )
    if not isinstance(data, dict):
        raise ProviderError("Filmix не выдал код")
    user_code = str(data.get("user_code") or "").strip()
    value = str(data.get("code") or "").strip()
    if not user_code or not value:
        raise ProviderError("Filmix не выдал код: попробуйте позже")
    return {
        "userCode": user_code,
        "value": value,
        "instruction": (
            f"Откройте {HELP_URL} и введите код {user_code}, "
            "затем нажмите «Сохранить»: токен уже получен."
        ),
    }



