"""Встроенный микро-STUN сервер и STUN-клиент (RFC 5389, чистый Python).

Модуль не требует сторонних библиотек:

  * ``HostStunServer``  — лёгкий асинхронный UDP-сервер на
    ``asyncio.DatagramProtocol``: отвечает на Binding Request (0x0001) пакетом
    Binding Response (0x0101) с атрибутом XOR-MAPPED-ADDRESS (0x0020). Он
    поднимается на компьютере хоста комнаты (UDP 8002) и позволяет участникам
    узнать свой внешний адрес, даже если публичные STUN-серверы недоступны;
  * ``stun_query``      — один запрос к STUN-серверу (``stun:host:port``);
  * ``probe_stun_pool`` — параллельный опрос пула серверов через
    ``asyncio.wait(..., return_when=FIRST_COMPLETED)`` с общим таймаутом
    (по умолчанию 1.5 с) — первый живой STUN сразу даёт внешний IPv4;
  * ``address_kind``    — классификация адреса «белый»/«серый» (``ipaddress``,
    ``is_global`` и исключение CGNAT ``100.64.0.0/10``).
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import struct
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- #
#  Константы протокола
# --------------------------------------------------------------------------- #
MAGIC_COOKIE = 0x2112A442
BINDING_REQUEST = 0x0001
BINDING_RESPONSE = 0x0101
ATTR_MAPPED_ADDRESS = 0x0001
ATTR_XOR_MAPPED_ADDRESS = 0x0020
ATTR_SOFTWARE = 0x8022

HEADER_LENGTH = 20
FAMILY_IPV4 = 0x01
DEFAULT_STUN_PORT = 3478
STUN_HOST_PORT_BASE = 8002
STUN_SOFTWARE = b"GarnyDS-STUN"

CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
LAN_NETWORKS = (
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
)
# stun:host:port | stun:host | host:port | host
STUN_URL_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9](?:[A-Za-z0-9\-.]*[A-Za-z0-9])?)"
    r"(?::(?P<port>\d{1,5}))?$"
)


# --------------------------------------------------------------------------- #
#  Классификация IPv4
# --------------------------------------------------------------------------- #
def is_public_ipv4(value: Any) -> bool:
    """True, если адрес — публичный IPv4 (не частный, не CGNAT, не служебный)."""
    text = str(value or "").strip().split("%", 1)[0]
    if not text:
        return False
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.version != 4:
        return False
    if address.is_private or address.is_loopback or address.is_link_local:
        return False
    if address.is_multicast or address.is_reserved or address.is_unspecified:
        return False
    if address in CGNAT_NETWORK:
        return False
    return address.is_global


def is_cgnat(value: Any) -> bool:
    """True для диапазона 100.64.0.0/10 — «серый» адрес провайдера (CGNAT)."""
    try:
        return ipaddress.ip_address(str(value or "").strip()) in CGNAT_NETWORK
    except ValueError:
        return False


def is_lan_ipv4(value: Any) -> bool:
    """True для домашних сетей 192.168/16, 10/8 и 172.16/12 (без CGNAT)."""
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    if address.version != 4:
        return False
    if address in CGNAT_NETWORK:
        return False
    return any(address in network for network in LAN_NETWORKS)


def address_kind(value: Any) -> str:
    """Классифицирует IPv4: ``"white"`` (глобальный), ``"grey"``, ``""`` (нет адреса).

    «Серыми» считаются частные диапазоны (10.x, 172.16-31.x, 192.168.x),
    CGNAT 100.64.0.0/10 и служебные адреса — по ним вход по внешней ссылке
    из браузера недоступен.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if address.version != 4:
        return ""
    if is_public_ipv4(text):
        return "white"
    return "grey"


# --------------------------------------------------------------------------- #
#  Разбор и сборка STUN-сообщений
# --------------------------------------------------------------------------- #
def normalize_stun_url(value: Any) -> str:
    """Приводит строку к виду ``stun:host:port``.

    Если пользователь ввёл адрес без префикса ``stun:``, он добавляется сам.
    Некорректная строка возвращает пустую строку.
    """
    text = str(value or "").strip().replace(" ", "")
    if not text:
        return ""
    text = re.sub(r"^(?:stuns?|turns?|turn):/*", "", text, flags=re.IGNORECASE)
    text = text.lstrip("/:")
    match = STUN_URL_RE.match(text)
    if not match:
        return ""
    host = match.group("host").lower()
    if not host or host.startswith("-") or host.endswith("-"):
        return ""
    raw_port = match.group("port")
    try:
        port = int(raw_port) if raw_port else DEFAULT_STUN_PORT
    except ValueError:
        return ""
    if not 0 < port < 65536:
        return ""
    return "stun:%s:%d" % (host, port)


def parse_stun_url(value: Any) -> Optional[Tuple[str, int]]:
    """Возвращает ``(host, port)`` из ``stun:host:port`` или ``None``."""
    normalized = normalize_stun_url(value)
    if not normalized:
        return None
    body = normalized[len("stun:"):]
    host, _sep, raw_port = body.rpartition(":")
    if not host:
        return None
    try:
        port = int(raw_port)
    except ValueError:
        return None
    return host, port


def _pack_xor_address(ip: str, port: int) -> bytes:
    """Значение атрибута XOR-MAPPED-ADDRESS (RFC 5389, раздел 15.2)."""
    address = ipaddress.IPv4Address(str(ip).strip())
    cookie = struct.pack("!I", MAGIC_COOKIE)
    x_port = int(port) ^ (MAGIC_COOKIE >> 16)
    x_address = bytes(a ^ b for a, b in zip(address.packed, cookie))
    return b"\x00" + bytes([FAMILY_IPV4]) + struct.pack("!H", x_port) + x_address


def _pack_plain_address(ip: str, port: int) -> bytes:
    """Значение атрибута MAPPED_ADDRESS (для старых клиентов)."""
    address = ipaddress.IPv4Address(str(ip).strip())
    return b"\x00" + bytes([FAMILY_IPV4]) + struct.pack("!H", int(port)) + address.packed


def _attribute(attr_type: int, value: bytes) -> bytes:
    padding = b"\x00" * ((4 - len(value) % 4) % 4)
    return struct.pack("!HH", attr_type, len(value)) + value + padding


def build_binding_request(transaction_id: Optional[bytes] = None) -> bytes:
    """Собирает STUN Binding Request (0x0001) с Magic Cookie."""
    tid = transaction_id if transaction_id and len(transaction_id) == 12 else os.urandom(12)
    return struct.pack("!HHI", BINDING_REQUEST, 0, MAGIC_COOKIE) + tid


def build_binding_response(peer_ip: str, peer_port: int, transaction_id: bytes) -> bytes:
    """Собирает STUN Binding Response (0x0101) с XOR-MAPPED-ADDRESS."""
    attributes = _attribute(ATTR_XOR_MAPPED_ADDRESS, _pack_xor_address(peer_ip, peer_port))
    attributes += _attribute(ATTR_MAPPED_ADDRESS, _pack_plain_address(peer_ip, peer_port))
    attributes += _attribute(ATTR_SOFTWARE, STUN_SOFTWARE)
    header = struct.pack("!HHI", BINDING_RESPONSE, len(attributes), MAGIC_COOKIE)
    return header + transaction_id + attributes


def parse_binding_response(data: bytes) -> Optional[Dict[str, Any]]:
    """Разбирает Binding Response и достаёт внешний IPv4/порт (или ``None``)."""
    if not data or len(data) < HEADER_LENGTH:
        return None
    try:
        msg_type, length, cookie = struct.unpack("!HHI", data[:8])
    except struct.error:
        return None
    if cookie != MAGIC_COOKIE or msg_type != BINDING_RESPONSE:
        return None
    body = data[HEADER_LENGTH:HEADER_LENGTH + int(length)]
    offset = 0
    mapped: Optional[Dict[str, Any]] = None
    while offset + 4 <= len(body):
        try:
            attr_type, attr_length = struct.unpack("!HH", body[offset:offset + 4])
        except struct.error:
            break
        value = body[offset + 4:offset + 4 + attr_length]
        offset += 4 + attr_length + ((4 - attr_length % 4) % 4)
        if attr_type not in (ATTR_XOR_MAPPED_ADDRESS, ATTR_MAPPED_ADDRESS):
            continue
        if len(value) < 8 or value[1] != FAMILY_IPV4:
            continue
        raw_port = struct.unpack("!H", value[2:4])[0]
        raw_ip = value[4:8]
        if attr_type == ATTR_XOR_MAPPED_ADDRESS:
            port = raw_port ^ (MAGIC_COOKIE >> 16)
            cookie_bytes = struct.pack("!I", MAGIC_COOKIE)
            raw_ip = bytes(a ^ b for a, b in zip(raw_ip, cookie_bytes))
        else:
            port = raw_port
        ip = str(ipaddress.IPv4Address(raw_ip))
        mapped = {"ip": ip, "port": int(port), "xor": attr_type == ATTR_XOR_MAPPED_ADDRESS}
        if mapped["xor"]:
            break
    return mapped


# --------------------------------------------------------------------------- #
#  Серверная часть: asyncio.DatagramProtocol
# --------------------------------------------------------------------------- #
class _StunServerProtocol(asyncio.DatagramProtocol):
    """Обрабатывает Binding Request и отвечает XOR-MAPPED-ADDRESS."""

    def __init__(self, on_request: Optional[Callable[[], None]] = None) -> None:
        self.transport: Optional[asyncio.DatagramTransport] = None
        self._on_request = on_request

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        if not data or len(data) < HEADER_LENGTH or self.transport is None:
            return
        try:
            msg_type, length, cookie = struct.unpack("!HHI", data[:8])
        except struct.error:
            return
        if cookie != MAGIC_COOKIE or msg_type != BINDING_REQUEST:
            return
        if length > len(data) - HEADER_LENGTH:
            return
        response = build_binding_response(str(addr[0]), int(addr[1]), data[8:20])
        try:
            self.transport.sendto(response, addr)
        except OSError:
            return
        if self._on_request is not None:
            self._on_request()

    def error_received(self, exc: Exception) -> None:
        return


class HostStunServer:
    """Встроенный STUN-сервер хоста комнаты (UDP, отдельный поток + event loop)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._transport: Optional[asyncio.DatagramTransport] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._port = 0
        self._error = ""
        self._requests = 0
        self._started_at = 0.0

    @property
    def running(self) -> bool:
        with self._lock:
            return self._transport is not None

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._transport is not None,
                "port": self._port,
                "requests": self._requests,
                "startedAt": self._started_at,
                "error": self._error,
            }

    def start(self, port: int = STUN_HOST_PORT_BASE) -> Dict[str, Any]:
        """Запускает сервер на UDP-порту и ждёт готовности (не дольше 3 с)."""
        wanted = int(port or STUN_HOST_PORT_BASE)
        with self._lock:
            already = self._transport is not None and self._port == wanted
        if already:
            return self.status()
        self.stop()
        with self._lock:
            self._error = ""
            self._port = wanted
            self._requests = 0
            self._started_at = 0.0
        self._ready.clear()
        thread = threading.Thread(
            target=self._run, args=(wanted,), name="GarnyDS-STUN", daemon=True
        )
        with self._lock:
            self._thread = thread
        thread.start()
        self._ready.wait(3.0)
        return self.status()

    def _run(self, port: int) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        try:
            loop.run_until_complete(self._bind(port))
            if self._transport is not None:
                loop.run_forever()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._error = str(exc)
        finally:
            self._ready.set()
            self._close_transport()
            with self._lock:
                self._transport = None
                self._loop = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass

    async def _bind(self, port: int) -> None:
        loop = asyncio.get_running_loop()
        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _StunServerProtocol(self._count_request),
            local_addr=("0.0.0.0", int(port)),
        )
        with self._lock:
            self._transport = transport  # type: ignore[assignment]
            try:
                self._port = int(transport.get_extra_info("sockname")[1])
            except Exception:  # noqa: BLE001
                self._port = int(port)
            self._started_at = time.time()
            self._error = ""
        self._ready.set()

    def _count_request(self) -> None:
        with self._lock:
            self._requests += 1

    def stop(self) -> Dict[str, Any]:
        """Останавливает сервер и освобождает UDP-порт."""
        with self._lock:
            loop = self._loop
            thread = self._thread
        if loop is not None and not loop.is_closed():
            async def _shutdown() -> None:
                self._close_transport()
                await asyncio.sleep(0)
                asyncio.get_running_loop().stop()

            try:
                asyncio.run_coroutine_threadsafe(_shutdown(), loop)
            except RuntimeError:
                try:
                    loop.call_soon_threadsafe(self._close_transport)
                    loop.call_soon_threadsafe(loop.stop)
                except RuntimeError:
                    pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._thread = None
            self._loop = None
            self._transport = None
            self._port = 0
            self._started_at = 0.0
        self._ready.clear()
        return self.status()

    def _close_transport(self) -> None:
        transport = self._transport
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
#  Клиентская часть: запросы к STUN-серверам
# --------------------------------------------------------------------------- #
class _StunClientProtocol(asyncio.DatagramProtocol):
    def __init__(self, future: "asyncio.Future[Optional[Dict[str, Any]]]") -> None:
        self._future = future

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        parsed = parse_binding_response(data)
        if parsed and not self._future.done():
            parsed["addr"] = "%s:%d" % (addr[0], addr[1])
            self._future.set_result(parsed)

    def error_received(self, exc: Exception) -> None:
        if not self._future.done():
            self._future.set_result(None)


async def stun_query(url: str, timeout: float = 1.2) -> Optional[Dict[str, Any]]:
    """Один Binding Request: ``{"ip", "port", "server", "elapsed"}`` или ``None``."""
    target = parse_stun_url(url)
    if target is None:
        return None
    host, port = target
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    future: "asyncio.Future[Optional[Dict[str, Any]]]" = loop.create_future()
    transport: Optional[asyncio.DatagramTransport] = None

    async def _exchange() -> Optional[Dict[str, Any]]:
        nonlocal transport
        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _StunClientProtocol(future),
            remote_addr=(host, int(port)),
        )
        transport.sendto(build_binding_request())
        return await future

    try:
        result = await asyncio.wait_for(_exchange(), timeout)
    except asyncio.TimeoutError:
        result = None
    except (OSError, asyncio.CancelledError):
        result = None
    except Exception:  # noqa: BLE001 (DNS, сокеты, отмена)
        result = None
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                pass
        if not future.done():
            future.cancel()
    if not result:
        return None
    ip = str(result.get("ip") or "")
    if not ip:
        return None
    return {
        "ip": ip,
        "port": int(result.get("port") or 0),
        "server": normalize_stun_url(url),
        "elapsed": round(time.monotonic() - started, 3),
    }


def _empty_probe(elapsed: float = 0.0, attempted: int = 0, answered: int = 0) -> Dict[str, Any]:
    return {
        "ok": False,
        "ip": "",
        "port": 0,
        "server": "",
        "elapsed": elapsed,
        "attempted": attempted,
        "answered": answered,
    }


async def probe_stun_pool(servers: Sequence[str], timeout: float = 1.5) -> Dict[str, Any]:
    """Параллельный опрос пула STUN: первый живой сервер даёт внешний IPv4.

    Использует ``asyncio.wait(..., return_when=FIRST_COMPLETED)`` и общий
    таймаут (по умолчанию 1.5 с), поэтому интерфейс не зависает.
    """
    cleaned: List[str] = []
    for raw in servers or []:
        normalized = normalize_stun_url(raw)
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
    started = time.monotonic()
    if not cleaned:
        return _empty_probe()

    tasks = [asyncio.create_task(stun_query(url, timeout)) for url in cleaned]
    pending = set(tasks)
    answered = 0
    found: Optional[Dict[str, Any]] = None
    deadline = started + max(0.1, float(timeout))
    while pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        done, pending = await asyncio.wait(
            pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            try:
                value = task.result()
            except Exception:  # noqa: BLE001
                value = None
            if value:
                answered += 1
                if found is None:
                    found = value
        if found is not None:
            break

    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    elapsed = round(time.monotonic() - started, 3)
    if found is None:
        return _empty_probe(elapsed, len(cleaned), answered)
    return {
        "ok": True,
        "ip": found["ip"],
        "port": int(found.get("port") or 0),
        "server": found.get("server", ""),
        "elapsed": elapsed,
        "attempted": len(cleaned),
        "answered": answered,
    }


def host_stun_url(external_ip: str, port: int = STUN_HOST_PORT_BASE) -> str:
    """URL встроенного STUN-сервера хоста: ``stun:<белый IP>:<порт>``."""
    ip = str(external_ip or "").strip()
    if not ip or not is_public_ipv4(ip):
        return ""
    try:
        number = int(port)
    except (TypeError, ValueError):
        number = STUN_HOST_PORT_BASE
    if not 0 < number < 65536:
        number = STUN_HOST_PORT_BASE
    return "stun:%s:%d" % (ip, number)


