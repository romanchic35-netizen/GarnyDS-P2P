"""Filmix (мобильный шлюз filmixapp.*, API v2): поиск, озвучки, сезоны, качества.

Как устроено (по исходникам модуля Filmix в lampac):

1. Поиск: ``GET {host}/api/v2/search?story=<название>&<параметры приложения>``
   отдаёт список ``{id, title, original_title, poster, year}``. Если шлюз
   молчит, поиск повторяется на ``api.filmix.tv/api-fx/list``.
2. Карточка: ``GET {host}/api/v2/post/<id>?<параметры>`` отдаёт
   ``player_links``: для фильма — массив озвучек ``{link, translation}``, для
   сериала — ``playlist[сезон][озвучка][серия]``.
3. Ссылка на фильм выглядит как ``.../file_[2160,,,,,].mp4`` или
   ``.../file_[,,,,480,360].mp4?vs0-origin`` — маска разреженная, и качество
   подставляется заменой маски на ``_<q>.mp4``. У серий вместо маски стоит
   заглушка ``_%s.mp4``, а качества перечислены строкой ``"1080 480 720"``.
   HLS-вариант ``/hls/<путь>/index.m3u8?hash=<hash>`` текущие CDN отдают
   кодом 403, поэтому поток отдаётся как есть (mp4); включить преобразование
   можно настройкой ``filmix_hls: true``.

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

Ссылки на поток (``player_links``) шлюз отдаёт только по токену устройства,
но токен бесплатный и выдаётся сам (``token_request``): провайдер берёт его
без участия пользователя (``_auto_token``) и держит в памяти 80 минут, поэтому
поток есть и без ключа в настройках. Код активации на filmix.my/consoles
(``device_code``) нужен, если шлюз начал ограничивать запросы: пустой ответ
лечится перевыпуском токена, а введённый ключ пользователя идёт в приоритете.
В каждом запросе передаётся непустой ``user_dev_id``: постоянный идентификатор
устройства (``_device_id``: ``filmix_device_id`` из настроек или стабильный
hex от машины), иначе на filmix.my/consoles устройство показывалось как
«null null» и токен не привязывался к устройству.
``filmix_pro`` в настройках открывает качества выше 720p. Маска качества у
фильмов бывает разреженной и нечестной (файла нет — CDN отдаёт 10-мегабайтную
заглушку), поэтому ``_first_alive`` проверяет размер файла Range-запросом.
Сериал шлюз отдаёт и словарём ``playlist[сезон][озвучка][серия]``, и списком
объектов сезонов/озвучек/серий — оба вида приводит к одному словарю
``_normalize_playlist``.
"""

from __future__ import annotations

import hashlib
import platform
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

from ..errors import ProviderError
from ..net import http
from .common import TTLCache, clean_url, digits, get_json, key_of, year_of

SOURCE_ID = "filmix"
TITLE = "Filmix"
NOTE = "фильмы и сериалы, поток работает сразу (свой токен — по желанию)"
NEEDS_TOKEN = False
TOKEN_HINT = "Токен Filmix: кнопка «Получить код» → filmix.my/consoles, затем поле «код»"
HELP_URL = "https://filmix.my/consoles"
GUIDE = (
    "Обычно ключ не нужен: сервер сам получает бесплатный токен устройства.",
    "Нажмите «Получить код» — сервер попросит у Filmix пару код/токен.",
    "Откройте filmix.my/consoles, введите показанный код (user_code) и нажмите «Сохранить».",
    "Свой токен снимает лимит запросов и даёт качество до 720p (filmix_pro — выше).",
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
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36 GarnyDS"
)
APP_APK = "2.2.13"
APP_OS = "12"
APP_DEVICE_NAME = "Desktop"
APP_VENDOR = "GarnyDS"
# Длина постоянного идентификатора устройства (hex) для user_dev_id.
DEVICE_ID_LEN = 16
# Соль для стабильного идентификатора машины, когда filmix_device_id не задан.
DEVICE_ID_SALT = "GarnyDS"
QUALITIES = (2160, 1440, 1080, 720, 480, 360)
# Файл меньше этого размера — заглушка CDN (несуществующее качество: 10 МБ).
# Короткие серии сериалов в 360p/480p весят 12–19 МБ, поэтому порог — 11 МБ.
MIN_STREAM_BYTES = 11 * 1024 * 1024
# Бесплатный токен устройства живёт около 1.5 часов: обновляем заранее.
AUTO_TOKEN_TTL = 80 * 60.0
HLS_LINK_RE = re.compile(r"^(https?://[^/]+)/s/([^/]+)/(.*)$")
IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
MASK_RE = re.compile(r"_\[([0-9,]*)\]\.mp4")
_POST_CACHE = TTLCache(ttl=600.0, limit=64)
# Живой домен шлюза: выбирается перебором и живёт в кэше 10 минут.
_LIVE_HOST = TTLCache(ttl=600.0, limit=8)
# IP доменов шлюза, разрешённые через DNS-over-HTTPS: живут 10 минут.
_DNS_CACHE = TTLCache(ttl=600.0, limit=8)
# Авто-токен устройства по списку зеркал: свой ключ пользователя идёт первым.
_TOKEN_CACHE = TTLCache(ttl=AUTO_TOKEN_TTL, limit=8)
# Пустой ответ шлюза (лимит запросов): не долбим его повторно целую минуту.
_EMPTY_CACHE = TTLCache(ttl=60.0, limit=64)
# Время последней попытки перевыпустить авто-токен: не чаще раза в 45 секунд.
_RETRY_CACHE = TTLCache(ttl=45.0, limit=8)
# Размер файла потока по ссылке: 0 — файла нет или это заглушка.
_STREAM_CACHE = TTLCache(ttl=600.0, limit=256)
# Постоянный идентификатор машины (hex): считается один раз на процесс.
_DEVICE_FALLBACK = ""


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


def _auto_token(options: Any) -> str:
    """Бесплатный токен устройства: шлюз выдаёт его сам, без filmix.my.

    Токен живёт в памяти 80 минут и переиспользуется всеми запросами:
    без него ``player_links`` пустой, а с ним шлюз отдаёт ссылки на поток.
    """
    key = _host_key(options)
    cached = _TOKEN_CACHE.get(key)
    if isinstance(cached, str) and cached.strip():
        return cached.strip()
    data, _host = _gateway(
        f"/api/v2/token_request?{_app_args('', options)}", options, timeout=12
    )
    code = str(data.get("code") or "").strip() if isinstance(data, dict) else ""
    if code:
        _TOKEN_CACHE.put(key, code)
    return code


def _effective_token(options: Any) -> str:
    """Токен для запросов: ключ пользователя, иначе бесплатный авто-токен."""
    user = _token(options)
    if user:
        return user
    try:
        return _auto_token(options)
    except ProviderError:
        return ""


def _device_id(options: Any) -> str:
    """Постоянный идентификатор устройства для filmix.my/consoles.

    Пустой ``user_dev_id`` шлюз показывал на сайте как «null null» и не
    привязывал к нему токен, поэтому id всегда непустой: ``filmix_device_id``
    из настроек, иначе стабильный 16-символьный hex от ``uuid.getnode()`` и
    ``platform.node()`` — он не меняется между запусками и не требует ручной
    правки конфига.
    """
    cfg = options if isinstance(options, dict) else {}
    raw = str(cfg.get("filmix_device_id") or "").strip()
    cleaned = re.sub(r"[^0-9a-zA-Z_.\-]", "", raw)
    if cleaned:
        return cleaned[:64]
    return _fallback_device_id()


def _fallback_device_id() -> str:
    """Стабильный hex-идентификатор машины: кэшируется на процесс."""
    global _DEVICE_FALLBACK
    if _DEVICE_FALLBACK:
        return _DEVICE_FALLBACK
    node = str(platform.node() or "").strip()
    mac = uuid.getnode()
    # Случайный MAC (multicast-бит) меняется от запуска к запуску — берём
    # только имя машины, чтобы идентификатор оставался постоянным.
    seed = f"{node}|{DEVICE_ID_SALT}"
    if not mac & 0x010000000000:
        seed = f"{node}|{mac:x}|{DEVICE_ID_SALT}"
    _DEVICE_FALLBACK = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:DEVICE_ID_LEN]
    return _DEVICE_FALLBACK


def _app_args(token: str, options: Any = None) -> str:
    """Параметры приложения Filmix: без них API v2 отвечает пустым списком."""
    return (
        f"app_lang=ru_RU&user_dev_apk={APP_APK}"
        f"&user_dev_id={quote(_device_id(options), safe='')}"
        f"&user_dev_name={APP_DEVICE_NAME}"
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
    """Причина пустых ``player_links``: лимит шлюза, а не отсутствие ключа."""
    if not _token(options):
        return ProviderError(
            "Filmix не отдал поток: шлюз ограничил запросы — подождите минуту "
            "и повторите; «Получить код» в «Ключи источников» даёт свой токен"
        )
    return ProviderError(
        "Filmix не отдал поток: фильм недоступен или шлюз ограничил запросы"
    )


def _max_quality(options: Any) -> int:
    """Потолок качества: 720p (столько даёт бесплатный токен), pro — всё."""
    cfg = options if isinstance(options, dict) else {}
    return 2160 if bool(cfg.get("filmix_pro")) else 720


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
    token = _effective_token(options)
    error: Optional[ProviderError] = None
    rows: List[Dict[str, Any]] = []
    try:
        data, _host = _gateway(
            f"/api/v2/search?story={quote(query)}&{_app_args(token, options)}",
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


# Ключи шлюза в объектах сезонов/озвучек/серий (player_links.playlist).
EPISODE_LINK_KEYS = ("link", "file", "url", "src")
SEASON_LABEL_KEYS = (
    "season",
    "season_number",
    "seasonnumber",
    "season_id",
    "seasonid",
)
VOICE_LABEL_KEYS = (
    "translation",
    "voice",
    "voice_name",
    "voicename",
    "dubbing",
    "dub",
)
# «name»/«title» — общие ярлыки: у сезона это «Сезон 1», у озвучки — имя.
VOICE_WEAK_KEYS = ("name", "title")
EPISODE_LABEL_KEYS = (
    "episode",
    "episode_number",
    "episodenumber",
    "episode_id",
    "episodeid",
    "series",
    "serie",
    "num",
    "number",
    "ep",
)
CHILD_KEYS = (
    "playlist",
    "seasons",
    "voices",
    "translations",
    "episodes",
    "series",
    "items",
    "data",
    "list",
    "files",
)


def _is_episode(value: Any) -> bool:
    """Похож ли словарь на серию: есть ссылка на файл."""
    if not isinstance(value, dict):
        return False
    return any(str(value.get(key) or "").strip() for key in EPISODE_LINK_KEYS)


def _label_of(value: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    """Первое непустое значение-ярлык по списку ключей."""
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, bool) or raw is None:
            continue
        if isinstance(raw, (str, int, float)):
            text = str(raw).strip()
            if text:
                return text
    return ""


def _season_key(raw: Any, fallback: str) -> str:
    """Ключ сезона: номер из ярлыка («1 сезон» → «1») или исходная строка."""
    num = digits(raw, 0)
    if num > 0:
        return str(num)
    text = str(raw or "").strip()
    return text or fallback


def _looks_season_label(text: str) -> bool:
    """Похож ли общий ярлык (name/title) на сезон: «Сезон 1», «1 сезон», «1»."""
    low = str(text or "").strip().lower()
    if not low:
        return False
    if "сезон" in low or "season" in low:
        return True
    return low.isdigit()


def _normalize_playlist(playlist: Any) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Любой формат ``player_links.playlist`` → ``{сезон: {озвучка: {серия: данные}}}``.

    Шлюз Filmix отдаёт сериал и словарём ``playlist[сезон][озвучка][серия]``,
    и списком объектов сезонов/озвучек/серий (или смесью). Приводим оба вида к
    одному словарю: сезон — строковый номер (``"1"``), озвучка — её имя,
    серия — ключ серии; значения — исходные словари серий.
    """
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def add_episode(
        season: Any, voice: Any, ep_key: Any, episode: Dict[str, Any]
    ) -> None:
        voices = out.setdefault(_season_key(season, "1"), {})
        name = str(voice or "").strip() or "Озвучка"
        episodes = voices.setdefault(name, {})
        key = str(ep_key or "").strip()
        if not key or key in episodes:
            key = str(len(episodes) + 1)
            while key in episodes:
                key = str(digits(key, 0) + 1)
        episodes[key] = episode

    def walk(node: Any, season: str, voice: str, depth: int) -> None:
        if depth > 8:
            return
        if isinstance(node, (list, tuple)):
            for index, item in enumerate(node, start=1):
                if _is_episode(item):
                    key = _label_of(item, EPISODE_LABEL_KEYS) or str(index)
                    add_episode(season, voice, key, item)
                elif isinstance(item, (list, tuple)):
                    # Список списков серий: внешний индекс — сезон.
                    walk(item, season or str(index), voice, depth + 1)
                else:
                    walk(item, season, voice, depth + 1)
            return
        if not isinstance(node, dict):
            return
        if _is_episode(node):
            add_episode(season, voice, _label_of(node, EPISODE_LABEL_KEYS), node)
            return
        own_season = _label_of(node, SEASON_LABEL_KEYS)
        own_voice = _label_of(node, VOICE_LABEL_KEYS)
        weak = _label_of(node, VOICE_WEAK_KEYS)
        season_child = any(
            isinstance(node.get(key), (dict, list, tuple))
            for key in ("seasons", "playlist")
        )
        if not own_season and weak and (season_child or _looks_season_label(weak)):
            own_season = weak
        elif weak and not own_voice:
            own_voice = weak
        if own_season:
            season = _season_key(own_season, season or "1")
        if own_voice:
            voice = own_voice
        containers = [
            node.get(key)
            for key in CHILD_KEYS
            if isinstance(node.get(key), (dict, list, tuple))
        ]
        if containers:
            for child in containers:
                walk(child, season, voice, depth + 1)
            return
        values = list(node.values())
        # Карта серий: {"1": {"link": ...}, "2": {...}}.
        if values and all(_is_episode(value) for value in values):
            for key, episode in node.items():
                add_episode(season, voice, str(key), episode)
            return
        # Карта списков серий: {"Дубляж": [...]} или {"1": [[...]]}.
        if values and all(
            isinstance(value, (list, tuple))
            and value
            and all(_is_episode(item) for item in value)
            for value in values
        ):
            keys = [str(key).strip() for key in node]
            by_season = all(digits(key, 0) > 0 for key in keys)
            for key, episodes in node.items():
                for index, episode in enumerate(episodes, start=1):
                    ep_key = _label_of(episode, EPISODE_LABEL_KEYS) or str(index)
                    if by_season:
                        add_episode(str(key), voice, ep_key, episode)
                    else:
                        add_episode(season, str(key), ep_key, episode)
            return
        # Вложенные уровни: ключ становится ярлыком сезона или озвучки.
        for key, value in node.items():
            if not isinstance(value, (dict, list, tuple)):
                continue
            text = str(key).strip()
            num = digits(text, 0)
            if num > 0 and not voice:
                walk(value, str(num), voice, depth + 1)
            elif num > 0:
                walk(value, season, str(num), depth + 1)
            else:
                walk(value, season, text, depth + 1)

    walk(playlist, "", "", 0)
    return out


def _has_stream(links: Any) -> bool:
    """Есть ли в ``player_links`` хоть одна живая озвучка или серия."""
    if not isinstance(links, dict):
        return False
    if _movie_rows(links):
        return True
    return bool(_normalize_playlist(links.get("playlist")))


def _links(item_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """``player_links`` поста Filmix с кэшем на 10 минут.

    Шлюз ограничивает число запросов на токен: если с бесплатным авто-токеном
    пришёл пустой ответ (а ключа пользователя нет), токен перевыпускается и
    запрос повторяется один раз — но не чаще раза в 45 секунд. Пустой ответ
    живёт в коротком кэше минуту, чтобы повторное открытие карточки не
    дёргало шлюз заново.
    """
    ident = str(item_id or "").strip()
    if not ident.isdigit():
        raise ProviderError("Некорректный идентификатор Filmix")
    token = _effective_token(options)
    host_key = _host_key(options)
    cache_key = f"{host_key}|{ident}|{token}"
    cached = _POST_CACHE.get(cache_key)
    if isinstance(cached, dict):
        return cached
    empty_key = f"{host_key}|{ident}"
    if not _token(options):
        empty = _EMPTY_CACHE.get(empty_key)
        if isinstance(empty, dict):
            return empty
    data, host = _gateway(
        f"/api/v2/post/{ident}?{_app_args(token, options)}", options, timeout=15
    )
    if not isinstance(data, dict):
        raise ProviderError("Filmix вернул непонятный ответ")
    links = data.get("player_links")
    if (
        not _has_stream(links)
        and not _token(options)
        and not _RETRY_CACHE.get(host_key)
    ):
        _RETRY_CACHE.put(host_key, True)
        _TOKEN_CACHE.clear()
        fresh = _effective_token(options)
        if fresh and fresh != token:
            data, host = _gateway(
                f"/api/v2/post/{ident}?{_app_args(fresh, options)}", options, timeout=15
            )
            if not isinstance(data, dict):
                raise ProviderError("Filmix вернул непонятный ответ")
            links = data.get("player_links")
            token = fresh
    if not isinstance(links, dict):
        raise ProviderError("Filmix не отдал озвучки этого фильма")
    if links.get("playlist") == []:
        links["playlist"] = None
    result = {
        "links": links,
        "quality": str(data.get("quality") or ""),
        "host": host,
    }
    if _has_stream(links):
        _POST_CACHE.put(cache_key, result)
    elif not _token(options):
        _EMPTY_CACHE.put(empty_key, result)
    return result


def _is_abuse(row: Dict[str, Any]) -> bool:
    """Заглушка «Заблокировано правообладателем!» вместо фильма."""
    link = str(row.get("link") or "")
    name = link.rsplit("/", 1)[-1].lower()
    text = str(row.get("translation") or "").lower()
    return name.startswith("abuse_") or "заблокировано" in text


def _movie_rows(links: Any) -> List[Dict[str, Any]]:
    """Озвучки фильма без заглушек и без ссылок не по http."""
    movie = links.get("movie") if isinstance(links, dict) else None
    rows: List[Dict[str, Any]] = []
    for row in movie if isinstance(movie, list) else []:
        if not isinstance(row, dict) or _is_abuse(row):
            continue
        if not str(row.get("link") or "").startswith(("http://", "https://")):
            continue
        rows.append(row)
    return rows


def _quality_list(raw: Any) -> List[int]:
    """Качества из списка или строки шлюза: ``[1080, 480]`` / ``"1080 480 720"``."""
    if isinstance(raw, (list, tuple)):
        return [digits(value, 0) for value in raw]
    if isinstance(raw, str):
        return [digits(part, 0) for part in re.findall(r"\d+", raw)]
    return []


def _movie_qualities(movie: Dict[str, Any]) -> List[int]:
    """Качества фильма: маска ``file_[2160,,,,,].mp4`` и поле ``qualities``."""
    found: List[int] = []
    link = str(movie.get("link") or "")
    match = MASK_RE.search(link)
    if match:
        found.extend(digits(part, 0) for part in match.group(1).split(","))
    found.extend(_quality_list(movie.get("qualities")))
    return sorted(set(value for value in found if value > 0), reverse=True)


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
    """Качества серии: поле ``qualities`` (список или строка) или ``_%s.mp4``."""
    values = [value for value in _quality_list(episode.get("qualities")) if value > 0]
    return sorted(set(values), reverse=True)


def _candidates(qualities: List[int], cap: int, wanted: int = 0) -> List[int]:
    """Порядок перебора качества: желаемое, маска ≤ потолка, потолок, ниже, прочее.

    Маска Filmix бывает разреженной (``[2160,,,,,]``) и нечестной: файла
    нужного качества может не быть (CDN отдаёт заглушку). Поэтому после маски
    перебираются стандартные разрешения ≤ потолка (720 → 480 → 360) и только
    потом остальные значения маски.
    """
    ordered: List[int] = [q for q in qualities if 0 < q <= cap]
    if wanted and wanted > 0:
        if wanted in ordered:
            ordered.remove(wanted)
        ordered.insert(0, wanted)
    pool = [cap] + [q for q in QUALITIES if q <= cap] + list(qualities)
    for quality in pool:
        if quality > 0 and quality not in ordered:
            ordered.append(quality)
    return ordered


def _variants_from_movie(
    rows: List[Dict[str, Any]], cap: int, out: List[Dict[str, Any]]
) -> None:
    """Варианты фильма: на озвучку — качества из маски ≤ потолка (или потолок)."""
    for index, row in enumerate(rows):
        voice = str(row.get("translation") or "Озвучка").strip() or "Озвучка"
        qualities = _movie_qualities(row)
        allowed = [q for q in qualities if q <= cap] or _candidates(qualities, cap)[:1]
        for quality in allowed:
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
    for season_key, voices in _normalize_playlist(playlist).items():
        season_num = digits(season_key, 1)
        if season_num <= 0:
            season_num = 1
        for voice_index, (voice_name, voice_value) in enumerate(voices.items()):
            for episode_key, episode in _episodes(voice_value):
                episodes_num = digits(episode_key, 0)
                qualities = _episode_qualities(episode)
                allowed = [q for q in qualities if q <= cap] or _candidates(
                    qualities, cap
                )[:1]
                for quality in allowed:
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
    rows = _movie_rows(links)
    if rows:
        _variants_from_movie(rows, cap, out)
    elif isinstance(movie, list) and movie:
        # Все озвучки — заглушки «Заблокировано правообладателем!».
        raise ProviderError("Filmix: фильм заблокирован правообладателем")
    else:
        _variants_from_playlist(links.get("playlist"), cap, out)
    if not out and not rows and not _normalize_playlist(links.get("playlist")):
        raise _no_links_error(options)
    return out[:800]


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


def _quality_url(link: str, quality: int) -> str:
    """Ссылка с подставленным качеством: ``_%s.mp4``, маска ``_[,,480,]`` или ``_720``."""
    if "_%s.mp4" in link:
        return link.replace("_%s.mp4", f"_{quality}.mp4")
    if "_[" in link:
        return MASK_RE.sub(f"_{quality}.mp4", link)
    return re.sub(r"_\d{3,4}\.mp4", f"_{quality}.mp4", link)


def _movie_urls(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> List[str]:
    """Ссылки фильма по кандидатам качества: сначала лучшее допустимое."""
    rows = _movie_rows(links)
    if not rows:
        if isinstance(links.get("movie"), list) and links.get("movie"):
            raise ProviderError("Filmix: фильм заблокирован правообладателем")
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
    candidates = _candidates(_movie_qualities(rows[index]), cap, wanted)
    return [_quality_url(link, quality) for quality in candidates]


def _movie_url(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> str:
    """Лучшая ссылка фильма (без сетевой проверки — её делает ``_first_alive``)."""
    return _movie_urls(links, pick, cap, wanted)[0]


def _episode_urls(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> List[str]:
    """Ссылки серии по кандидатам качества: сначала лучшее допустимое."""
    playlist = _normalize_playlist(links.get("playlist"))
    if not playlist:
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
    candidates = _candidates(_episode_qualities(episode), cap, wanted)
    urls = [_quality_url(link, quality) for quality in candidates]
    # Ссылка без шаблона качества (обычный файл) не должна повторяться.
    unique: List[str] = []
    for url in urls:
        if url not in unique:
            unique.append(url)
    return unique


def _episode_url(
    links: Dict[str, Any], pick: str, cap: int, wanted: int = 0
) -> str:
    """Лучшая ссылка серии (без сетевой проверки — её делает ``_first_alive``)."""
    return _episode_urls(links, pick, cap, wanted)[0]


def _range_total(value: str) -> int:
    """Полный размер файла из ``Content-Range: bytes 0-1/729935706``."""
    _, _, rest = str(value or "").partition("/")
    return digits(rest.strip(), 0)


def _stream_size(url: str) -> int:
    """Размер файла потока по Range-запросу: 0 — файла нет (или сбой сети).

    CDN Filmix на несуществующее качество отвечает 206 с заглушкой в 10 МБ,
    поэтому одного кода ответа мало — сравниваем размер с ``MIN_STREAM_BYTES``
    (11 МБ: короткие серии 360p/480p весят 12–19 МБ и раньше отбрасывались).
    Заголовки — как у приложения (UA и Referer шлюза), таймаут 6 секунд, чтобы
    перебор качеств не подвешивал запуск видео.
    """
    cached = _STREAM_CACHE.get(url)
    if isinstance(cached, int):
        return cached
    size = 0
    try:
        status, headers, _body = http(
            url,
            headers={
                "Range": "bytes=0-1",
                "User-Agent": APP_UA,
                "Referer": f"{API_DEFAULT}/",
            },
            timeout=6,
            max_bytes=2,
        )
    except ProviderError:
        return 0
    if status in (200, 206):
        size = _range_total(str(headers.get("content-range") or ""))
        if size <= 0:
            size = digits(str(headers.get("content-length") or ""), 0)
    _STREAM_CACHE.put(url, size)
    return size


def _first_alive(urls: List[str]) -> str:
    """Первый реально существующий файл: заглушки CDN пропускаются.

    Заглушка CDN весит ~10 МБ, поэтому порог ``MIN_STREAM_BYTES`` — 11 МБ:
    короткие серии сериалов (360p/480p, 12–19 МБ) считаются живыми.
    Если ни один кандидат не подтвердился (сеть моргнула), отдаётся лучший:
    тогда решение остаётся за плеером.
    """
    for url in urls:
        if _stream_size(url) >= MIN_STREAM_BYTES:
            return url
    return urls[0]


def _to_hls(url: str, options: Any) -> str:
    """HLS-вариант Filmix (``/hls/<путь>/index.m3u8?hash=...``) — по флагу.

    Текущие CDN Filmix такую ссылку не отдают (403/404), поэтому по умолчанию
    поток идёт как есть (mp4). Включить преобразование: ``filmix_hls: true``.
    """
    cfg = options if isinstance(options, dict) else {}
    if cfg.get("filmix_hls") is not True:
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
    has_playlist = bool(_normalize_playlist(playlist))
    if not has_movie and not has_playlist:
        raise _no_links_error(options)
    cap = _max_quality(options)
    wanted = digits(quality, 0)
    choice = _pick_quality(pick, quality)
    kind, _ = _parse_pick(choice)
    if kind == "s":
        urls = _episode_urls(links, choice, cap, wanted)
    elif kind == "m":
        urls = _movie_urls(links, choice, cap, wanted)
    elif has_movie:
        urls = _movie_urls(links, choice, cap, wanted)
    else:
        urls = _episode_urls(links, choice, cap, wanted)
    url = _first_alive(urls)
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
        f"/api/v2/token_request?{_app_args('', options)}", options, timeout=12
    )
    if not isinstance(data, dict):
        raise ProviderError("Filmix не выдал код")
    user_code = str(data.get("user_code") or "").strip()
    value = str(data.get("code") or "").strip()
    if not user_code or not value:
        raise ProviderError("Filmix не выдал код: попробуйте позже")
    # Токен уже рабочий: поток пойдёт и до нажатия «Сохранить».
    _TOKEN_CACHE.put(_host_key(options), value)
    return {
        "userCode": user_code,
        "value": value,
        "instruction": (
            f"Откройте {HELP_URL} и введите код {user_code}, "
            "затем нажмите «Сохранить»: токен уже получен."
        ),
    }



