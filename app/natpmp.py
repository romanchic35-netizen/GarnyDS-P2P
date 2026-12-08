"""NAT-PMP (RFC 6886) и PCP (RFC 6887): открытие портов без UPnP.

Модуль нужен как резервный способ автопроброса: часть роутеров отвечает на
SSDP, но отклоняет ``AddPortMapping`` (ошибка 501 / переполненная таблица),
а NAT-PMP или PCP при этом работает. Обратная ситуация тоже бывает — тогда
первым срабатывает ``upnp_helper``.

Реализация на чистом Python (socket + struct), без внешних зависимостей:

  * ``external_address()`` — внешний адрес роутера по NAT-PMP;
  * ``map_port()``         — открыть TCP/UDP-порт (сначала PCP, затем NAT-PMP);
  * ``delete_port()``      — закрыть правило;
  * ``map_ports()``        — открыть набор портов комнаты;
  * ``probe()``            — подробный отчёт для диагностики в интерфейсе.

Стандартные значения протоколов (одинаковы для всех роутеров):
порт 5351/UDP, версия PCP 2, коды протоколов TCP=6, UDP=17.
Никаких адресов конкретных сетей в коде нет: шлюз определяется по таблице
маршрутов системы, а внутренний адрес — подключением UDP-сокета к шлюзу.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import struct
import subprocess
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

NATPMP_PORT = 5351
NATPMP_VERSION = 0
PCP_VERSION = 2

REQUEST_TIMEOUT = 1.0
REQUEST_RETRIES = 2
GATEWAY_TTL = 60.0

DEFAULT_LIFETIME = 7200

# NAT-PMP: опкоды запросов и флаг ответа.
NATPMP_OP_EXTERNAL = 0
NATPMP_OP_MAP_UDP = 1
NATPMP_OP_MAP_TCP = 2
NATPMP_RESPONSE = 0x80

# NAT-PMP: коды результата (RFC 6886, раздел 3.5).
NATPMP_RESULTS = {
    0: "успешно",
    1: "роутер не поддерживает версию протокола",
    2: "роутер отклонил запрос (NAT-PMP запрещён настройками)",
    3: "сетевая ошибка на роутере",
    4: "на роутере закончились ресурсы для проброса",
    5: "роутер не поддерживает операцию",
}

# PCP: опкоды и коды результата (RFC 6887, раздел 7.4).
PCP_OP_ANNOUNCE = 0
PCP_OP_MAP = 1
PCP_RESULTS = {
    0: "успешно",
    1: "роутер не поддерживает версию PCP",
    2: "роутер не разрешает проброс (PCP запрещён)",
    3: "неверный запрос",
    4: "операция не поддерживается",
    5: "внутренний адрес клиента не подходит",
    6: "не хватает ресурсов",
    7: "роутер не поддерживает PCP для этого протокола",
    8: "внутренний порт не разрешён",
    9: "конфликт с чужим правилом",
}

PROTOCOL_NUMBERS = {"TCP": 6, "UDP": 17}

_GATEWAY_CACHE: Dict[str, Any] = {"stamp": 0.0, "ip": ""}
_IPV4_RE = re.compile(r"\b((?:\d{1,3}\.){3}\d{1,3})\b")

# Сети VPN-туннелей, TUN-клиентов и виртуальных LAN. Через них NAT-PMP/PCP не
# работают, поэтому маршрут по умолчанию ищется вне этих диапазонов.
VPN_NETWORKS = (
    ipaddress.ip_network("26.0.0.0/8"),
    ipaddress.ip_network("25.0.0.0/8"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("10.10.0.0/24"),
)


def _is_vpn(value: str) -> bool:
    """True для адресов VPN-туннелей и виртуальных сетей."""
    try:
        address = ipaddress.ip_address(str(value or "").strip().split("%", 1)[0])
    except ValueError:
        return False
    if address.version != 4:
        return False
    return any(address in network for network in VPN_NETWORKS)


# --------------------------------------------------------------------------- #
#  Шлюз по умолчанию и локальный адрес
# --------------------------------------------------------------------------- #
def _valid_ipv4(value: str) -> bool:
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    return address.version == 4


def _run(command: Sequence[str], timeout: float = 4.0) -> str:
    """Запускает системную команду и возвращает её вывод (пусто при ошибке)."""
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    text = completed.stdout or b""
    if isinstance(text, bytes):
        text = text.decode("cp866" if os.name == "nt" else "utf-8", "replace")
    return text


def _windows_gateway() -> str:
    routes = _windows_routes()
    if not routes:
        return ""
    # Первый маршрут вне VPN-туннелей: иначе NAT-PMP уйдёт в виртуальную сеть.
    for gateway, iface in routes:
        if not _is_vpn(iface):
            return gateway
    return routes[0][0]


def _windows_routes() -> List[Tuple[str, str]]:
    """Маршруты по умолчанию из ``route print -4``: (шлюз, адрес интерфейса).

    Формат строки одинаков в любой локали Windows, поэтому разбор не зависит
    от языка системы.
    """
    routes: List[Tuple[str, str]] = []
    text = _run(["route", "print", "-4"])
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        if parts[0] != "0.0.0.0" or parts[1] != "0.0.0.0":
            continue
        gateway = parts[2]
        iface = parts[3] if _valid_ipv4(parts[3]) else ""
        if _valid_ipv4(gateway) and gateway != "0.0.0.0":
            routes.append((gateway, iface))
    if routes:
        return routes
    # Резерв: строка могла быть выведена в другом формате — берём IPv4 подряд.
    for line in text.splitlines():
        addresses = _IPV4_RE.findall(line)
        if len(addresses) >= 4 and addresses[0] == "0.0.0.0" and addresses[1] == "0.0.0.0":
            if _valid_ipv4(addresses[2]) and addresses[2] != "0.0.0.0":
                routes.append((addresses[2], addresses[3]))
    return routes


def _linux_gateway() -> str:
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as handle:
            rows = handle.read().splitlines()[1:]
    except OSError:
        return ""
    for row in rows:
        parts = row.split()
        if len(parts) < 3 or parts[1] != "00000000":
            continue
        try:
            packed = int(parts[2], 16)
        except ValueError:
            continue
        return socket.inet_ntoa(struct.pack("<L", packed))
    return ""


def _macos_gateway() -> str:
    text = _run(["netstat", "-rn", "-f", "inet"])
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "default" and len(parts) > 1 and _valid_ipv4(parts[1]):
            return parts[1]
    return ""


def default_gateway(use_cache: bool = True) -> str:
    """Адрес шлюза по умолчанию (IPv4); пусто, если определить не удалось."""
    cached_at = float(_GATEWAY_CACHE.get("stamp") or 0.0)
    cached_ip = str(_GATEWAY_CACHE.get("ip") or "")
    if use_cache and cached_ip and time.time() - cached_at < GATEWAY_TTL:
        return cached_ip
    if os.name == "nt":
        value = _windows_gateway()
    elif os.path.exists("/proc/net/route"):
        value = _linux_gateway()
    else:
        value = _macos_gateway()
    if value:
        _GATEWAY_CACHE["stamp"] = time.time()
        _GATEWAY_CACHE["ip"] = value
    return value


def local_address(gateway_ip: str) -> str:
    """Локальный IPv4, через который виден шлюз (без отправки пакетов)."""
    gateway = str(gateway_ip or "").strip()
    if not _valid_ipv4(gateway):
        return ""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        probe.connect((gateway, NATPMP_PORT))
        return str(probe.getsockname()[0] or "")
    except OSError:
        return ""
    finally:
        try:
            probe.close()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
#  Транспорт UDP
# --------------------------------------------------------------------------- #
def _exchange(
    gateway_ip: str,
    payload: bytes,
    timeout: float = REQUEST_TIMEOUT,
    retries: int = REQUEST_RETRIES,
    port: Optional[int] = None,
) -> Optional[bytes]:
    """Отправляет запрос на шлюз и возвращает ответ (порт по умолчанию 5351/UDP)."""
    gateway = str(gateway_ip or "").strip()
    if not _valid_ipv4(gateway):
        return None
    local = local_address(gateway)
    target_port = int(port or NATPMP_PORT)
    for attempt in range(max(1, int(retries))):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.bind((local or "", 0))
            sock.settimeout(max(0.2, float(timeout)))
            sock.sendto(payload, (gateway, target_port))
            deadline = time.time() + max(0.2, float(timeout))
            while time.time() < deadline:
                try:
                    data, address = sock.recvfrom(4096)
                except socket.timeout:
                    break
                except OSError:
                    break
                if str(address[0]) == gateway:
                    return bytes(data)
        except OSError:
            return None
        finally:
            try:
                sock.close()
            except OSError:
                pass
        # Повтор с удвоенной паузой — как рекомендует RFC 6886.
        time.sleep(0.25 * (2 ** attempt))
    return None


# --------------------------------------------------------------------------- #
#  NAT-PMP
# --------------------------------------------------------------------------- #
def _natpmp_result_name(code: int) -> str:
    return NATPMP_RESULTS.get(int(code), "неизвестный код %d" % int(code))


def natpmp_external_address(
    gateway_ip: str, timeout: float = REQUEST_TIMEOUT
) -> Dict[str, Any]:
    """NAT-PMP ExternalAddress: внешний адрес роутера."""
    payload = struct.pack("!BB", NATPMP_VERSION, NATPMP_OP_EXTERNAL)
    data = _exchange(gateway_ip, payload, timeout)
    result: Dict[str, Any] = {"ok": False, "ip": "", "epoch": 0, "error": ""}
    if not data or len(data) < 12:
        result["error"] = "роутер не ответил на NAT-PMP (порт 5351/UDP закрыт)"
        return result
    if data[1] != (NATPMP_OP_EXTERNAL | NATPMP_RESPONSE):
        result["error"] = "неожиданный ответ NAT-PMP"
        return result
    code = struct.unpack("!H", data[2:4])[0]
    if code:
        result["error"] = _natpmp_result_name(code)
        return result
    epoch = struct.unpack("!I", data[4:8])[0]
    ip = socket.inet_ntoa(data[8:12])
    result.update({"ok": bool(ip and ip != "0.0.0.0"), "ip": ip, "epoch": int(epoch)})
    if not result["ok"]:
        result["error"] = "роутер вернул пустой внешний адрес"
    return result


def natpmp_map_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    lifetime: int = DEFAULT_LIFETIME,
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """NAT-PMP Map: открывает порт и возвращает назначенный внешний порт."""
    proto = str(protocol or "TCP").upper()
    opcode = NATPMP_OP_MAP_TCP if proto == "TCP" else NATPMP_OP_MAP_UDP
    inner = int(port)
    payload = struct.pack("!BBHHHI", NATPMP_VERSION, opcode, 0, inner, inner, int(lifetime))
    result: Dict[str, Any] = {
        "ok": False,
        "method": "natpmp",
        "externalPort": 0,
        "internalPort": inner,
        "lifetime": 0,
        "error": "",
    }
    data = _exchange(gateway_ip, payload, timeout)
    if not data or len(data) < 16:
        result["error"] = "роутер не ответил на NAT-PMP Map"
        return result
    code = struct.unpack("!H", data[2:4])[0]
    if code:
        result["error"] = _natpmp_result_name(code)
        return result
    internal = struct.unpack("!H", data[8:10])[0]
    external = struct.unpack("!H", data[10:12])[0]
    granted = struct.unpack("!I", data[12:16])[0]
    if not external:
        result["error"] = "роутер не выдал внешний порт"
        return result
    result.update(
        {
            "ok": True,
            "externalPort": int(external),
            "internalPort": int(internal),
            "lifetime": int(granted),
        }
    )
    return result


def natpmp_delete_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """NAT-PMP Map с lifetime=0 закрывает правило."""
    result = natpmp_map_port(gateway_ip, port, protocol, lifetime=0, timeout=timeout)
    if result.get("ok"):
        return {"ok": True, "method": "natpmp", "error": ""}
    return {"ok": False, "method": "natpmp", "error": result.get("error") or ""}


# --------------------------------------------------------------------------- #
#  PCP
# --------------------------------------------------------------------------- #
def _pcp_nonce(port: int, protocol: str) -> bytes:
    """Стабильный 12-байтовый nonce: по нему PCP отличает наши правила."""
    seed = ("GarnyDS-%d-%s" % (int(port), str(protocol).upper())).encode("ascii", "replace")
    return (seed * 2)[:12].ljust(12, b"\x00")


def _pcp_result_name(code: int) -> str:
    return PCP_RESULTS.get(int(code), "неизвестный код %d" % int(code))


def _pcp_client_ip(gateway_ip: str) -> bytes:
    local = local_address(gateway_ip)
    if _valid_ipv4(local):
        return b"\x00" * 12 + socket.inet_aton(local)
    return b"\x00" * 16


def pcp_map_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    lifetime: int = DEFAULT_LIFETIME,
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """PCP MAP: открывает порт (RFC 6887)."""
    proto = str(protocol or "TCP").upper()
    number = PROTOCOL_NUMBERS.get(proto, 6)
    header = (
        struct.pack("!BBHI", PCP_VERSION, PCP_OP_MAP, 0, int(lifetime))
        + _pcp_client_ip(gateway_ip)
    )
    body = (
        _pcp_nonce(port, proto)
        + struct.pack("!B3xHH", number, int(port), int(port))
        + b"\x00" * 16
    )
    result: Dict[str, Any] = {
        "ok": False,
        "method": "pcp",
        "externalPort": 0,
        "internalPort": int(port),
        "lifetime": 0,
        "error": "",
        "resultCode": -1,
    }
    data = _exchange(gateway_ip, header + body, timeout)
    if not data or len(data) < 24:
        result["error"] = "роутер не ответил на PCP Map"
        return result
    if data[0] != PCP_VERSION:
        result["error"] = "роутер ответил другой версией PCP"
        return result
    code = int(data[3])
    result["resultCode"] = code
    if code:
        result["error"] = _pcp_result_name(code)
        return result
    granted = struct.unpack("!I", data[4:8])[0]
    external = 0
    if len(data) >= 44:
        external = struct.unpack("!H", data[42:44])[0]
    if not external:
        external = int(port)
    result.update({"ok": True, "externalPort": int(external), "lifetime": int(granted)})
    if len(data) >= 48:
        result["advertised"] = socket.inet_ntoa(data[44:48])
    return result


def pcp_delete_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """PCP MAP с lifetime=0 закрывает правило."""
    result = pcp_map_port(gateway_ip, port, protocol, lifetime=0, timeout=timeout)
    if result.get("ok"):
        return {"ok": True, "method": "pcp", "error": ""}
    return {"ok": False, "method": "pcp", "error": result.get("error") or ""}


# --------------------------------------------------------------------------- #
#  Общая логика: сначала PCP, затем NAT-PMP
# --------------------------------------------------------------------------- #
def external_address(gateway_ip: str, timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
    """Внешний адрес роутера по NAT-PMP."""
    gateway = str(gateway_ip or "").strip() or default_gateway()
    if not gateway:
        return {
            "ok": False,
            "ip": "",
            "error": "шлюз по умолчанию не найден",
            "method": "",
            "gateway": "",
        }
    result = natpmp_external_address(gateway, timeout)
    result["gateway"] = gateway
    result["method"] = "natpmp" if result.get("ok") else ""
    return result


def map_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    lifetime: int = DEFAULT_LIFETIME,
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """Открывает порт: PCP → NAT-PMP."""
    gateway = str(gateway_ip or "").strip() or default_gateway()
    errors: List[str] = []
    if not gateway:
        return {
            "ok": False,
            "method": "",
            "externalPort": 0,
            "internalPort": int(port),
            "lifetime": 0,
            "error": "шлюз по умолчанию не найден",
            "errors": errors,
        }
    pcp = pcp_map_port(gateway, port, protocol, lifetime, timeout)
    if pcp.get("ok"):
        pcp["gateway"] = gateway
        pcp["errors"] = errors
        return pcp
    errors.append("PCP: %s" % (pcp.get("error") or "нет ответа"))
    natpmp = natpmp_map_port(gateway, port, protocol, lifetime, timeout)
    if natpmp.get("ok"):
        natpmp["gateway"] = gateway
        natpmp["errors"] = errors
        return natpmp
    errors.append("NAT-PMP: %s" % (natpmp.get("error") or "нет ответа"))
    return {
        "ok": False,
        "method": "",
        "externalPort": 0,
        "internalPort": int(port),
        "lifetime": 0,
        "gateway": gateway,
        "error": "; ".join(errors),
        "errors": errors,
    }


def delete_port(
    gateway_ip: str,
    port: int,
    protocol: str = "TCP",
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """Закрывает правило: PCP → NAT-PMP."""
    gateway = str(gateway_ip or "").strip()
    errors: List[str] = []
    if not gateway:
        return {"ok": False, "method": "", "error": "шлюз не найден", "errors": errors}
    pcp = pcp_delete_port(gateway, port, protocol, timeout)
    if pcp.get("ok"):
        return pcp
    errors.append("PCP: %s" % (pcp.get("error") or "нет ответа"))
    natpmp = natpmp_delete_port(gateway, port, protocol, timeout)
    if natpmp.get("ok"):
        return natpmp
    errors.append("NAT-PMP: %s" % (natpmp.get("error") or "нет ответа"))
    return {"ok": False, "method": "", "error": "; ".join(errors), "errors": errors}


def map_ports(
    gateway_ip: str,
    ports: Sequence[Tuple[int, str]],
    lifetime: int = DEFAULT_LIFETIME,
    timeout: float = REQUEST_TIMEOUT,
) -> Dict[str, Any]:
    """Открывает набор портов комнаты; возвращает открытые правила и ошибки."""
    opened: List[Dict[str, Any]] = []
    errors: List[str] = []
    gateway = str(gateway_ip or "").strip() or default_gateway()
    for port, protocol in ports:
        result = map_port(gateway, port, protocol, lifetime, timeout)
        if result.get("ok"):
            opened.append(
                {
                    "port": int(port),
                    "protocol": str(protocol).upper(),
                    "externalPort": int(result.get("externalPort") or port),
                    "method": result.get("method") or "",
                    "lifetime": int(result.get("lifetime") or 0),
                }
            )
        else:
            errors.append(
                "%d/%s: %s"
                % (int(port), str(protocol).upper(), result.get("error") or "нет ответа")
            )
    return {
        "ok": bool(opened),
        "gateway": gateway,
        "ports": opened,
        "errors": errors,
        "method": opened[0]["method"] if opened else "",
    }


def probe(gateway_ip: str = "", timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
    """Диагностика без изменения правил: шлюз, внешний адрес, поддержка протоколов."""
    gateway = str(gateway_ip or "").strip() or default_gateway()
    report: Dict[str, Any] = {
        "gateway": gateway,
        "localIp": local_address(gateway) if gateway else "",
        "natpmp": {"ok": False, "ip": "", "error": ""},
        "pcp": {"ok": False, "resultCode": -1, "error": ""},
    }
    if not gateway:
        report["natpmp"]["error"] = "шлюз по умолчанию не найден"
        report["pcp"]["error"] = "шлюз по умолчанию не найден"
        return report
    external = natpmp_external_address(gateway, timeout)
    report["natpmp"] = {
        "ok": bool(external.get("ok")),
        "ip": str(external.get("ip") or ""),
        "error": str(external.get("error") or ""),
    }
    # PCP проверяем запросом ANNOUNCE (lifetime=0): правило не создаётся.
    announce = (
        struct.pack("!BBHI", PCP_VERSION, PCP_OP_ANNOUNCE, 0, 0) + _pcp_client_ip(gateway)
    )
    data = _exchange(gateway, announce, timeout)
    if not data or len(data) < 24:
        report["pcp"] = {"ok": False, "resultCode": -1, "error": "роутер не ответил на PCP"}
    elif data[0] != PCP_VERSION:
        report["pcp"] = {
            "ok": False,
            "resultCode": -1,
            "error": "роутер ответил версией PCP %d" % int(data[0]),
        }
    else:
        code = int(data[3])
        report["pcp"] = {
            "ok": code == 0,
            "resultCode": code,
            "error": "" if code == 0 else _pcp_result_name(code),
        }
    return report


def describe(report: Dict[str, Any]) -> str:
    """Короткий текст диагностики NAT-PMP/PCP для интерфейса."""
    data = dict(report or {})
    parts: List[str] = []
    natpmp = dict(data.get("natpmp") or {})
    pcp = dict(data.get("pcp") or {})
    if natpmp.get("ok"):
        parts.append("NAT-PMP работает (внешний адрес %s)" % natpmp.get("ip"))
    else:
        parts.append("NAT-PMP недоступен: %s" % (natpmp.get("error") or "нет ответа"))
    if pcp.get("ok"):
        parts.append("PCP работает")
    else:
        parts.append("PCP недоступен: %s" % (pcp.get("error") or "нет ответа"))
    return "; ".join(parts)
