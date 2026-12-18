"""Кинозал: потоковое HTTP-соединение через пул keep-alive (стандартная библиотека).

Зачем модуль нужен:
  * прокси кинозала ``/api/cinema/proxy`` раньше открывал новое соединение на
    каждый сегмент HLS (``urllib.request.urlopen``): на HLS это десятки TLS-
    рукопожатий в минуту, а CDN за каждый «холодный» коннект добавляет
    задержку;
  * здесь соединения переиспользуются: закрытый сегмент возвращается в пул,
    если тело прочитано целиком, и следующий запрос идёт по тому же сокету;
  * подключение ограничено 8 секундами: недоступный CDN больше не держит
    зрителя с бесконечным спиннером, а получает понятную ошибку.

Модуль намеренно не зависит от ``main.py``: SSL-контексты создаются лениво
внутри, а ``ProxyResponse`` повторяет интерфейс urllib-ответа
(``status``, ``headers``, ``read``, ``close``, ``geturl``), поэтому
``remote_stream_response`` в ``main.py`` не меняется.

Самопроверка пула: ``python app/cinema_proxy.py``.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

# Подключение к CDN: недоступный источник должен «падать» за 8 секунд,
# а не держать кинозал со спиннером.
CONNECT_TIMEOUT = 8.0
# Ожидание данных уже открытого потока: HLS-сегмент отдаётся быстро,
# но у перегруженного зеркала бывают паузы.
READ_TIMEOUT = 30.0
MAX_REDIRECTS = 5
# Пул: сколько секунд простаивающее соединение ещё считается живым.
POOL_IDLE_TTL = 45.0
POOL_MAX_IDLE_PER_KEY = 4
POOL_MAX_KEYS = 32
# Первые байты ответа для снифа HLS-манифеста («#EXTM3U»).
SNIFF_BYTES = 64
_MANIFEST_PREFIX = b"#EXTM3U"


class ProxyTimeout(Exception):
    """Источник не ответил за отведённое на подключение время."""


class ProxyError(Exception):
    """Поток не открылся: сеть, TLS или HTTP-ошибка."""


# --------------------------------------------------------------------------- #
#  SSL-контексты: обычный и «без проверки» (самоподписанные сертификаты)
# --------------------------------------------------------------------------- #
_contexts: Dict[bool, ssl.SSLContext] = {}
_context_lock = threading.Lock()


def _ssl_context(insecure: bool) -> ssl.SSLContext:
    """Обычный контекст, а для участников и зеркал — без проверки сертификата."""
    flag = bool(insecure)
    with _context_lock:
        cached = _contexts.get(flag)
        if cached is None:
            cached = ssl.create_default_context()
            if flag:
                cached.check_hostname = False
                cached.verify_mode = ssl.CERT_NONE
            _contexts[flag] = cached
        return cached


def _is_certificate_error(exc: BaseException) -> bool:
    """Отличает ошибку самоподписанного сертификата от сетевой ошибки."""
    stack: List[BaseException] = [exc]
    seen: set = set()
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        text = str(current).lower()
        if "certificate" in text and ("verify" in text or "self" in text):
            return True
        if isinstance(current, ssl.SSLError) and "certificate" in text:
            return True
        for attribute in ("reason", "__cause__", "__context__"):
            nested = getattr(current, attribute, None)
            if isinstance(nested, BaseException):
                stack.append(nested)
    return False


# --------------------------------------------------------------------------- #
#  Пул keep-alive соединений по (scheme, host, port, insecure)
# --------------------------------------------------------------------------- #
PoolKey = Tuple[str, str, int, bool]


class _ConnectionPool:
    """Простой потокобезопасный пул простаивающих соединений."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Ключ -> список (соединение, время возврата в пул).
        self._idle: Dict[PoolKey, List[Tuple[Any, float]]] = {}
        self.hits = 0
        self.misses = 0
        self.returns = 0
        self.drops = 0

    def take(self, key: PoolKey) -> Any:
        """Берёт живое соединение из пула или возвращает ``None``."""
        now = time.monotonic()
        picked: Any = None
        stale: List[Any] = []
        with self._lock:
            rows = self._idle.get(key)
            if rows:
                while rows:
                    conn, stamp = rows.pop(0)
                    if now - float(stamp) <= POOL_IDLE_TTL:
                        picked = conn
                        break
                    stale.append(conn)
                if not rows:
                    self._idle.pop(key, None)
            if picked is None:
                self.misses += 1
            else:
                self.hits += 1
        for conn in stale:
            _close_quiet(conn)
        return picked

    def give(self, key: PoolKey, conn: Any) -> None:
        """Возвращает полностью прочитанное соединение в пул."""
        now = time.monotonic()
        dropped: List[Any] = []
        with self._lock:
            rows = self._idle.get(key)
            if rows is None:
                if len(self._idle) >= POOL_MAX_KEYS:
                    # Самый старый ключ освобождаем: пул не должен расти бесконечно.
                    oldest_key = min(
                        self._idle,
                        key=lambda item: max(
                            (float(stamp) for _, stamp in self._idle[item]),
                            default=0.0,
                        ),
                    )
                    for conn_old, _ in self._idle.pop(oldest_key, []):
                        dropped.append(conn_old)
                rows = []
                self._idle[key] = rows
            rows.append((conn, now))
            while len(rows) > POOL_MAX_IDLE_PER_KEY:
                dropped.append(rows.pop(0)[0])
            self.returns += 1
        for conn in dropped:
            self.drops += 1
            _close_quiet(conn)

    def drop(self, conn: Any) -> None:
        with self._lock:
            self.drops += 1
        _close_quiet(conn)

    def stats(self) -> Dict[PoolKey, int]:
        with self._lock:
            return {key: len(rows) for key, rows in self._idle.items() if rows}

    def reset(self) -> None:
        with self._lock:
            rows = list(self._idle.values())
            self._idle.clear()
        for bucket in rows:
            for conn, _ in bucket:
                _close_quiet(conn)


POOL = _ConnectionPool()


def _close_quiet(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
#  Ответ-обёртка с интерфейсом urllib-ответа
# --------------------------------------------------------------------------- #
class ProxyResponse:
    """Ответ источника, совместимый с тем, что возвращает ``open_peer_url``."""

    def __init__(
        self,
        raw: Any,
        conn: Any,
        key: PoolKey,
        url: str,
        from_pool: bool = False,
    ) -> None:
        self._raw = raw
        self._conn = conn
        self._key = key
        self._url = url
        self.from_pool = bool(from_pool)
        self.status = int(getattr(raw, "status", 0) or 0)
        self.reason = str(getattr(raw, "reason", "") or "")
        self.headers = raw.headers
        self._closed = False

    # --- чтение --- #
    def read(self, size: int = -1) -> bytes:
        raw = self._raw
        if raw is None:
            return b""
        try:
            if size is None or int(size) < 0:
                return raw.read()
            return raw.read(int(size))
        except Exception:  # noqa: BLE001
            self._drop()
            raise

    def geturl(self) -> str:
        return self._url

    # --- закрытие --- #
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        raw = self._raw
        self._raw = None
        conn, self._conn = self._conn, None
        reusable = False
        if raw is not None:
            try:
                # Тело прочитано целиком (включая ответы без Content-Length):
                # только тогда сокет можно переиспользовать.
                reusable = bool(raw.isclosed()) and not bool(
                    getattr(raw, "will_close", True)
                )
            except Exception:  # noqa: BLE001
                reusable = False
            try:
                raw.close()
            except Exception:  # noqa: BLE001
                pass
        if conn is None:
            return
        if reusable:
            POOL.give(self._key, conn)
        else:
            POOL.drop(conn)

    def _drop(self) -> None:
        self._closed = True
        raw, self._raw = self._raw, None
        conn, self._conn = self._conn, None
        if raw is not None:
            try:
                raw.close()
            except Exception:  # noqa: BLE001
                pass
        if conn is not None:
            POOL.drop(conn)

    # --- контекстный менеджер (как у urllib-ответа) --- #
    def __enter__(self) -> "ProxyResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


# --------------------------------------------------------------------------- #
#  Открытие потока
# --------------------------------------------------------------------------- #
def _new_connection(
    scheme: str, host: str, port: int, timeout: float, insecure: bool
) -> Any:
    if scheme == "https":
        return http.client.HTTPSConnection(
            host, port, timeout=timeout, context=_ssl_context(insecure)
        )
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _request_once(
    url: str,
    method: str,
    headers: Dict[str, str],
    connect_timeout: float,
    read_timeout: float,
    insecure: bool,
    allow_tls_retry: bool = True,
) -> ProxyResponse:
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host:
        raise ProxyError(f"некорректная ссылка: {url}")
    try:
        port = int(parts.port or (443 if scheme == "https" else 80))
    except ValueError as exc:
        raise ProxyError(f"некорректный порт: {url}") from exc
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    key: PoolKey = (scheme, host, port, insecure)
    connect_limit = max(0.5, float(connect_timeout))
    read_limit = max(0.5, float(read_timeout))

    last_exc: Optional[BaseException] = None
    for _ in (0, 1):
        conn = POOL.take(key)
        from_pool = conn is not None
        if conn is None:
            conn = _new_connection(scheme, host, port, connect_limit, insecure)
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                sock.settimeout(read_limit)
            else:
                conn.timeout = connect_limit
            conn.request(method, path, headers=headers)
            raw = conn.getresponse()
            return ProxyResponse(raw, conn, key, url, from_pool=from_pool)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            POOL.drop(conn)
            if from_pool:
                # Соединение из пула могло закрыться со стороны CDN: пробуем свежее.
                continue
            break

    assert last_exc is not None
    if (
        allow_tls_retry
        and scheme == "https"
        and not insecure
        and _is_certificate_error(last_exc)
    ):
        # Самоподписанный сертификат участника или зеркала: повтор без проверки.
        return _request_once(
            url,
            method,
            headers,
            connect_timeout,
            read_timeout,
            True,
            allow_tls_retry=False,
        )
    if isinstance(last_exc, (socket.timeout, TimeoutError)):
        raise ProxyTimeout(f"источник не ответил за {connect_limit:.0f} с") from last_exc
    if isinstance(last_exc, ProxyError):
        raise last_exc
    raise ProxyError(f"{type(last_exc).__name__}: {last_exc}") from last_exc


def _is_loopback_tls(url: str) -> bool:
    """Локальный https-адрес: у участника всегда самоподписанный сертификат."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "127.0.0.1", "::1")


def open_stream(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    method: str = "GET",
    connect_timeout: float = CONNECT_TIMEOUT,
    read_timeout: float = READ_TIMEOUT,
) -> ProxyResponse:
    """Открывает поток через пул keep-alive, повторяя редиректы (до 5).

    Возвращает объект с интерфейсом urllib-ответа. При ошибке сертификата
    (самоподписанные сертификаты участников) запрос повторяется без проверки —
    так же, как делает ``open_peer_url`` в ``main.py``.
    """
    target = str(url or "").strip()
    if not target.startswith(("http://", "https://")):
        raise ProxyError("нужна http/https ссылка на поток")
    extra = {str(k): str(v) for k, v in dict(headers or {}).items() if v is not None}
    current = target
    current_method = str(method or "GET").upper()
    for _ in range(MAX_REDIRECTS + 1):
        response = _request_once(
            current,
            current_method,
            extra,
            connect_timeout,
            read_timeout,
            insecure=_is_loopback_tls(current),
        )
        location = str(response.headers.get("Location") or "").strip()
        status = int(response.status or 0)
        if status in (301, 302, 303, 307, 308) and location:
            response.close()
            current = urljoin(current, location)
            if status == 303:
                current_method = "GET"
            continue
        return response
    raise ProxyError(f"слишком много перенаправлений (больше {MAX_REDIRECTS})")


# --------------------------------------------------------------------------- #
#  Признаки HLS
# --------------------------------------------------------------------------- #
def is_hls_hint(url: str, content_type: str = "") -> bool:
    """Ответ похож на HLS-манифест: ``.m3u8`` в пути или MIME ``mpegurl``."""
    kind = str(content_type or "").lower()
    if "mpegurl" in kind:
        return True
    text = str(url or "").lower()
    try:
        path = urlsplit(text).path
    except ValueError:
        path = text
    return ".m3u8" in path


def looks_like_manifest(body: Any) -> bool:
    """Сниф первых байт ответа: HLS-манифест всегда начинается с ``#EXTM3U``."""
    if not body:
        return False
    try:
        data = bytes(body)
    except (TypeError, ValueError):
        return False
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.lstrip().startswith(_MANIFEST_PREFIX)


# --------------------------------------------------------------------------- #
#  Самопроверка пула: python app/cinema_proxy.py
# --------------------------------------------------------------------------- #
def _self_check() -> int:
    """Локальный HTTP/1.1 сервер: два запроса подряд идут по одному сокету."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    payload = b"#EXTM3U\n#EXTINF:1,\nseg.ts\n"
    stats = {"setups": 0, "gets": 0}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            stats["setups"] += 1
            super().setup()

        def do_GET(self) -> None:  # noqa: N802
            stats["gets"] += 1
            body = payload if self.path.startswith("/manifest") else b"x" * 1000
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    failures: List[str] = []
    try:
        base = f"http://127.0.0.1:{port}"
        first = open_stream(f"{base}/manifest.m3u8")
        chunk = first.read(SNIFF_BYTES)
        if not looks_like_manifest(chunk):
            failures.append("сниф манифеста не сработал")
        rest = first.read()
        first.close()
        if chunk + rest != payload:
            failures.append("манифест прочитан не полностью")
        second = open_stream(f"{base}/manifest.m3u8")
        data = second.read()
        second.close()
        if data != payload:
            failures.append("повторный запрос вернул не тот ответ")
        if stats["setups"] != 1:
            failures.append(
                f"пул не переиспользовал сокет (подключений {stats['setups']})"
            )
        if not is_hls_hint("https://cdn/x/index.m3u8?t=1", ""):
            failures.append("is_hls_hint не узнал .m3u8")
        if not is_hls_hint("https://cdn/stream", "application/vnd.apple.mpegurl"):
            failures.append("is_hls_hint не узнал mpegurl")
        if is_hls_hint("https://cdn/movie.mp4", "video/mp4"):
            failures.append("is_hls_hint ложно сработал на mp4")
        if not looks_like_manifest(b"\xef\xbb\xbf#EXTM3U\n"):
            failures.append("сниф не учёл BOM")
        # Незакрытое чтение не должно возвращать сокет в пул.
        third = open_stream(f"{base}/manifest.m3u8")
        third.read(4)
        third.close()
        if POOL.stats():
            failures.append("недочитанное соединение попало в пул")
    finally:
        server.shutdown()
        server.server_close()
        POOL.reset()
    if failures:
        for line in failures:
            print("FAIL " + line)
        return 1
    print("OK   cinema_proxy: пул keep-alive, сниф манифеста, признаки HLS")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
