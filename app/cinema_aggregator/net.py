"""Сетевые запросы онлайн-каталога без сторонних библиотек.

Каталог обязан работать в настольной сборке, в APK и на «чистом» Python без
``requests``/``httpx``, поэтому здесь только стандартная библиотека:
``urllib.request``, ``gzip``, ``zlib``. Запросы блокирующие — сервер комнаты
вызывает их в пуле потоков (``run_blocking``), чтобы не тормозить event loop.

Что важно знать о площадках:

* балансеры отдают просроченные или самоподписанные сертификаты, поэтому
  цепочка не проверяется (``ssl.CERT_NONE``) — иначе каталог «пустой»;
* ответы приходят в ``gzip``/``deflate``, а ``urllib`` их сам не распаковывает;
* любой сетевой сбой превращается в :class:`ProviderError` с русским текстом.
"""

from __future__ import annotations

import gzip
import json
import socket
import ssl
import urllib.error
import urllib.request
import zlib
from typing import Any, Dict, Optional, Tuple

from .errors import ProviderError

# Тот же браузерный агент, что и у прокси кинозала (main.CINEMA_USER_AGENT):
# балансеры отвечают на «неизвестный» User-Agent пустой страницей.
CINEMA_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"
)
DEFAULT_TIMEOUT = 12.0
# Плеер HDVB вместе с рекламой и счётчиками: больше мегабайта не бывает.
MAX_BODY_BYTES = 8 * 1024 * 1024

_SSL_CONTEXT: Optional[ssl.SSLContext] = None


def ssl_context() -> ssl.SSLContext:
    """Контекст без проверки сертификата: у балансеров они часто просрочены."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        _SSL_CONTEXT = context
    return _SSL_CONTEXT


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Обработчик, который не идёт по редиректам (нужен для кук авторизации)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def http(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    method: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_BODY_BYTES,
    follow: bool = True,
) -> Tuple[int, Dict[str, str], bytes]:
    """GET/POST запрос: ``(статус, заголовки, тело)``.

    Сетевой сбой (DNS, TLS, таймаут) — это :class:`ProviderError`, а HTTP-коды
    ошибок (403, 404, 500) возвращаются как обычный статус: вызывающий сам
    решает, пробовать ли зеркало или показать ошибку.

    ``follow=False`` отключает переходы по редиректам: так DLE-форумы
    (iRemux) отдают куки авторизации в ответе 302, а ``urllib`` по умолчанию
    их проглатывает.
    """
    request = urllib.request.Request(str(url), data=data, method=method)
    request.add_header("User-Agent", CINEMA_UA)
    request.add_header("Accept-Language", "ru-RU,ru;q=0.9,en;q=0.6")
    for name, value in (headers or {}).items():
        if value is not None and str(value) != "":
            request.add_header(str(name), str(value))
    try:
        if follow:
            response = urllib.request.urlopen(
                request, timeout=timeout, context=ssl_context()
            )
        else:
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ssl_context()),
                _NoRedirect(),
            )
            response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(max_bytes)
        except Exception:  # noqa: BLE001
            body = b""
        return int(exc.code), _lower_headers(_collect_headers(exc.headers)), body
    except Exception as exc:  # noqa: BLE001
        raise connection_error(exc) from exc
    with response:
        body = response.read(max_bytes)
        status = int(getattr(response, "status", 200) or 200)
        raw_headers = _collect_headers(response.headers)
    encoding = _lower_headers(raw_headers).get("content-encoding", "").lower()
    if "gzip" in encoding:
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    elif "deflate" in encoding:
        try:
            body = zlib.decompress(body)
        except zlib.error:
            try:
                body = zlib.decompress(body, -zlib.MAX_WBITS)
            except zlib.error:
                pass
    return status, _lower_headers(raw_headers), body


def _collect_headers(source: Any) -> Dict[str, str]:
    """Заголовки ответа как словарь; несколько Set-Cookie склеиваются в один.

    ``dict(headers.items())`` теряет все куки, кроме последней, а авторизация
    DLE-форумов (iRemux) и Rezka отдаёт именно несколько Set-Cookie сразу.
    """
    if source is None:
        return {}
    try:
        result = {str(key): str(value) for key, value in source.items()}
    except Exception:  # noqa: BLE001
        return {}
    try:
        cookies = source.get_all("Set-Cookie") or []
    except Exception:  # noqa: BLE001
        cookies = []
    if cookies:
        result["Set-Cookie"] = "\n".join(str(value) for value in cookies)
    return result


def _lower_headers(raw: Dict[str, str]) -> Dict[str, str]:
    return {str(key).lower(): str(value) for key, value in (raw or {}).items()}


def connection_error(exc: BaseException) -> ProviderError:
    """Понятная причина сетевого сбоя вместо сырого текста ``urllib``.

    ``urllib`` прячет причину в ``<urlopen error [Errno 11001] getaddrinfo
    failed>`` — пользователю такой текст ничего не говорит. Поэтому DNS-сбой
    (домен не разрешился), таймаут и отказ соединения называются по-русски,
    а остальное берётся из ``reason`` без угловых скобок.
    """
    reason: Any = exc
    if isinstance(exc, urllib.error.URLError) and exc.reason is not None:
        reason = exc.reason
    text = " ".join(str(reason).split()).strip()
    low = text.lower()
    if isinstance(reason, socket.gaierror) or "getaddrinfo" in low:
        return ProviderError("нет соединения (домен не найден: DNS)")
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in low:
        return ProviderError("нет соединения (таймаут)")
    if isinstance(reason, ConnectionRefusedError) or "refused" in low:
        return ProviderError("нет соединения (сервер отклонил подключение)")
    return ProviderError(f"нет соединения ({text or 'сеть недоступна'})")


def text_of(body: bytes) -> str:
    """Тело ответа как текст: площадки пишут в UTF-8, изредка с BOM."""
    return (body or b"").decode("utf-8-sig", "replace")


def fetch_json(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    method: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    what: str = "сервис",
) -> Any:
    """GET/POST запрос с разбором JSON; любой сбой — :class:`ProviderError`."""
    status, _, body = http(
        url, headers=headers, data=data, method=method, timeout=timeout
    )
    if status != 200:
        raise ProviderError(f"{what} ответил кодом {status}")
    try:
        return json.loads(text_of(body))
    except ValueError as exc:
        raise ProviderError(f"{what} вернул непонятный ответ") from exc
