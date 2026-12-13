"""UPnP IGD: автоматический проброс портов на домашнем роутере.

Модуль написан на чистом Python (socket + urllib + xml.etree) и не требует
ни miniupnpc, ни компилятора C++:

  * ``ssdp_search()``   — ищет шлюз (InternetGatewayDevice) в локальной сети;
  * ``find_gateway()``  — читает описание устройства и находит сервис
    WANIPConnection / WANPPPConnection (controlURL для SOAP);
  * ``PortMapper``      — открывает TCP-порты комнаты (сигналинг + раздатчик
    файлов), запрашивает у роутера внешний (WAN) адрес и классифицирует его
    через ``ipaddress``, чтобы отличить «белый» адрес от «серого» (CGNAT).
    Внешние HTTP-сервисы (api.ipify.org и подобные) не используются: при
    включённом VPN они возвращают адрес VPN-сервера, а не провайдера.
    При закрытии приложения все правила удаляются (DeletePortMapping).

Поиск роутера (SSDP) идёт только через физический LAN-интерфейс: пакет
привязывается к адресу 192.168/10/172.16 без VPN-диапазонов (26/8, 25/8,
TUN-клиенты 198.18/15, виртуальная LAN GarnyDS 10.10.0/24), поэтому
включённый сторонний VPN не уводит M-SEARCH в туннель.
"""

from __future__ import annotations

import copy
import ipaddress
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

APP_TAG = "GarnyDS"
SSDP_ADDRESS = "239.255.255.250"
SSDP_PORT = 1900
SSDP_TIMEOUT = 2.5
SOAP_TIMEOUT = 4.0
HTTP_TIMEOUT = 4.0
PUBLIC_IP_TTL = 60.0
# Ограничение на перебор правил в таблице роутера: слабые UPnP-демоны
# отвечают по несколько секунд на каждый запрос, поэтому список читается
# порциями и прерывается по таймауту.
TABLE_SCAN_LIMIT = 64
TABLE_SCAN_BUDGET = 12.0
# Не больше стольких шлюзов/вариантов перебирается за одну попытку проброса.
MAX_GATEWAYS = 4
# Временный порт для пробного правила диагностики: берётся из этого диапазона,
# если порты комнаты уже заняты активными правилами.
TRIAL_PORT_BASE = 49152
# Если внешний порт комнаты занят чужим правилом другого устройства в этой же
# сети (SOAP 718), проброс повторяется с резервным внешним портом: внутренний
# порт сервера не меняется, а гость получает ссылку с фактическим внешним портом.
ALTERNATE_EXTERNAL_PORTS = (8010, 8020, 8080, 8443, 8880)

try:  # резервный проброс портов: NAT-PMP (RFC 6886) и PCP (RFC 6887)
    import natpmp
except Exception:  # noqa: BLE001  # pragma: no cover - модуль всегда рядом
    natpmp = None  # type: ignore[assignment]

SSDP_TARGETS = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
    "ssdp:all",
)
# Порядок перебора сервисов: сначала IPv4-подключение IGD v2, затем v1 и PPP.
IGD_SERVICE_PRIORITY = (
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:2",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)
IGD_SERVICE_PREFIXES = (
    "urn:schemas-upnp-org:service:wanipconnection:",
    "urn:schemas-upnp-org:service:wanpppconnection:",
)
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
# Адреса VPN-туннелей и подменные адреса TUN-клиентов: через них SSDP-поиск
# роутера и UPnP-правило не работают, поэтому для UPnP берём физический LAN.
VPN_NETWORKS = (
    ipaddress.ip_network("26.0.0.0/8"),  # виртуальные сети и VPN-туннели
    ipaddress.ip_network("25.0.0.0/8"),  # виртуальные сети и VPN-туннели
    ipaddress.ip_network("198.18.0.0/15"),  # TUN-клиенты (Happ, Xray, sing-box)
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT и Tailscale
    ipaddress.ip_network("169.254.0.0/16"),  # link-local (APIPA)
    ipaddress.ip_network("10.10.0.0/24"),  # виртуальная LAN GarnyDS
)

VIRTUAL_LAN_HINT = (
    "используйте любую программу для виртуальной локальной сети "
    "(или встроенный режим Виртуальная LAN)"
)

MESSAGE_OPEN = "Порт автоматически открыт (UPnP) — программы виртуальной сети не требуются"
MESSAGE_OPEN_NATPMP = (
    "Порт автоматически открыт (NAT-PMP/PCP) — программы виртуальной сети не требуются"
)
MESSAGE_GREY = "Автопроброс недоступен (серый IP провайдера) — " + VIRTUAL_LAN_HINT
MESSAGE_NO_UPNP = "Автопроброс недоступен: UPnP не найден на роутере — " + VIRTUAL_LAN_HINT
MESSAGE_DISABLED = "Автопроброс недоступен: UPnP отключён на роутере — " + VIRTUAL_LAN_HINT
MESSAGE_NO_LOCAL = (
    "Автопроброс недоступен: не найден локальный адрес 192.168.x.x — " + VIRTUAL_LAN_HINT
)
MESSAGE_NO_PORT = "Автопроброс недоступен: порт комнаты не определён — " + VIRTUAL_LAN_HINT
MESSAGE_MODULE = "Автопроброс недоступен: модуль UPnP не загружен — " + VIRTUAL_LAN_HINT


# --------------------------------------------------------------------------- #
#  Проверка «белый»/«серый» IP
# --------------------------------------------------------------------------- #
def is_public_ipv4(value: Any) -> bool:
    """True, если адрес — публичный IPv4 (не частный, не CGNAT, не служебный)."""
    text = str(value or "").strip()
    if not text:
        return False
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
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
    """True для диапазона 100.64.0.0/10 — «серый» адрес провайдера."""
    try:
        return ipaddress.ip_address(str(value or "").strip()) in CGNAT_NETWORK
    except ValueError:
        return False


def is_lan_ipv4(value: Any) -> bool:
    """True для домашних сетей 192.168/16, 10/8 и 172.16/12."""
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    if address.version != 4:
        return False
    networks = (
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
    )
    return any(address in network for network in networks)


def is_vpn_ipv4(value: Any) -> bool:
    """True для адресов VPN-туннелей и подменных адресов TUN-клиентов."""
    try:
        address = ipaddress.ip_address(str(value or "").strip().split("%", 1)[0])
    except ValueError:
        return False
    if address.version != 4:
        return False
    return any(address in network for network in VPN_NETWORKS)


def physical_lan_ips(candidates: Sequence[str]) -> List[str]:
    """Домашние IPv4 без VPN-адресов: только по ним ищется роутер (SSDP/UPnP)."""
    result: List[str] = []
    for ip in candidates or []:
        text = str(ip or "").strip()
        if not text or text in result:
            continue
        if is_lan_ipv4(text) and not is_vpn_ipv4(text):
            result.append(text)
    return result


def describe_ip_kind(external_ip: str, public_ip: str) -> Tuple[bool, str]:
    """Классифицирует внешний адрес роутера: (белый?, пояснение)."""
    external = str(external_ip or "").strip()
    public = str(public_ip or "").strip()
    if not external:
        return False, "роутер не сообщил внешний IP"
    if is_cgnat(external):
        return False, "роутер получил адрес CGNAT 100.64.0.0/10"
    if not is_public_ipv4(external):
        return False, "внешний адрес роутера не публичный"
    if public and public != external:
        return False, "внешний IP роутера не совпадает с публичным IP провайдера"
    return True, ""


def pick_local_ip(gateway_ip: str, candidates: Sequence[str]) -> str:
    """Выбирает домашний IPv4, через который виден роутер (для UPnP-правила).

    Физический LAN в приоритете, чтобы правило не ушло на адрес VPN-туннеля.
    Если физической сети нет (компьютер подключён только через VPN), список
    не урезается — прежнее поведение сохраняется.
    """

    usable = physical_lan_ips(candidates)
    if not usable:
        usable = [str(ip or "").strip() for ip in candidates if is_lan_ipv4(ip)]
    gateway = str(gateway_ip or "").strip()
    if gateway:
        prefix = gateway.rsplit(".", 1)[0] + "."
        for ip in usable:
            if ip.startswith(prefix):
                return ip
    for ip in usable:
        if ip.startswith("192.168."):
            return ip
    return usable[0] if usable else ""


# --------------------------------------------------------------------------- #
#  SSDP: поиск шлюза
# --------------------------------------------------------------------------- #
def _msearch_message(target: str) -> bytes:
    lines = [
        "M-SEARCH * HTTP/1.1",
        "HOST: %s:%d" % (SSDP_ADDRESS, SSDP_PORT),
        'MAN: "ssdp:discover"',
        "MX: 2",
        "ST: %s" % target,
        "",
        "",
    ]
    return "\r\n".join(lines).encode("ascii", "replace")


def _header_value(raw: str, header: str) -> str:
    pattern = re.compile(r"^%s:\s*(.+)$" % re.escape(header), re.IGNORECASE | re.MULTILINE)
    match = pattern.search(raw)
    return match.group(1).strip() if match else ""


def _open_ssdp_socket(bind_ip: str = "") -> Optional[socket.socket]:
    """UDP-сокет для M-SEARCH с привязкой к интерфейсу (обход VPN-туннеля)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
        except OSError:
            pass
        if bind_ip:
            sock.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(bind_ip)
            )
        sock.bind((bind_ip, 0))
        sock.settimeout(0.3)
    except OSError:
        try:
            sock.close()
        except OSError:
            pass
        return None
    return sock


def ssdp_search(
    interface_ips: Optional[Sequence[str]] = None, timeout: float = SSDP_TIMEOUT
) -> List[str]:
    """Рассылает M-SEARCH и возвращает LOCATION-ссылки найденных устройств.

    На каждый физический LAN-адрес создаётся свой сокет (``bind`` +
    ``IP_MULTICAST_IF``), поэтому пакет уходит через этот адаптер, а не через
    туннель VPN. Если физической сети нет — прежний путь по умолчанию.
    """

    interfaces = physical_lan_ips(interface_ips or [])
    sockets: List[socket.socket] = []
    locations: List[str] = []
    try:
        for ip in interfaces:
            sock = _open_ssdp_socket(ip)
            if sock is not None:
                sockets.append(sock)
        if not sockets:
            sock = _open_ssdp_socket("")
            if sock is not None:
                sockets.append(sock)
        if not sockets:
            return locations
        for target in SSDP_TARGETS:
            message = _msearch_message(target)
            for sock in list(sockets):
                try:
                    sock.sendto(message, (SSDP_ADDRESS, SSDP_PORT))
                except OSError:
                    continue
        deadline = time.time() + max(0.5, float(timeout))
        while sockets and time.time() < deadline:
            for sock in list(sockets):
                try:
                    data, _addr = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    sockets.remove(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
                    continue
                raw = data.decode("utf-8", "replace")
                location = _header_value(raw, "LOCATION")
                if location and location not in locations:
                    locations.append(location)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
    return locations


def http_get(url: str, timeout: float = HTTP_TIMEOUT) -> str:
    """GET без системного прокси (локальная сеть/роутер)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        url, headers={"User-Agent": "%s/%s UPnP" % (APP_TAG, "1.0")}
    )
    with opener.open(request, timeout=timeout) as response:
        return response.read(262144).decode("utf-8", "replace")


def _local_name(tag: str) -> str:
    return str(tag).rsplit("}", 1)[-1].lower()


def _text(element: ET.Element, name: str) -> str:
    for child in element:
        if _local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


@dataclass
class Gateway:
    """Найденный UPnP IGD-роутер и его SOAP-сервис."""

    location: str
    host: str
    control_url: str
    service_type: str
    name: str

    def as_dict(self) -> Dict[str, str]:
        return {
            "name": self.name,
            "host": self.host,
            "controlUrl": self.control_url,
            "serviceType": self.service_type,
        }


def _service_rank(service_type: str) -> int:
    """Порядок сервиса IGD: WANIPConnection:2 → :1 → WANPPPConnection:2 → :1."""
    lowered = str(service_type or "").strip().lower()
    for index, known in enumerate(IGD_SERVICE_PRIORITY):
        if lowered == known.lower():
            return index
    if "wanipconnection" in lowered:
        return len(IGD_SERVICE_PRIORITY)
    if "wanpppconnection" in lowered:
        return len(IGD_SERVICE_PRIORITY) + 1
    return 90


def _is_igd_service(service_type: str) -> bool:
    lowered = str(service_type or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in IGD_SERVICE_PREFIXES)


def parse_gateways(xml_text: str, location: str) -> List[Gateway]:
    """Все IGD-сервисы из XML-описания устройства (по приоритету)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    parsed = urllib.parse.urlparse(location)
    host = parsed.hostname or ""
    device_name = ""
    gateways: List[Gateway] = []
    seen: set = set()
    for element in root.iter():
        local = _local_name(element.tag)
        if local == "friendlyname" and not device_name:
            device_name = (element.text or "").strip()
        if local != "service":
            continue
        service_type = _text(element, "servicetype")
        control = _text(element, "controlurl")
        if not service_type or not control:
            continue
        if not _is_igd_service(service_type):
            continue
        control_url = urllib.parse.urljoin(location, control)
        if not control_url:
            continue
        # Один и тот же controlURL могут отдавать несколько сервисов
        # (WANIPConnection:2 / :1 / WANPPPConnection:1) — дедуплицируем по паре.
        key = (control_url, service_type.strip().lower())
        if key in seen:
            continue
        seen.add(key)
        gateways.append(
            Gateway(
                location=location,
                host=host,
                control_url=control_url,
                service_type=service_type,
                name=device_name or host,
            )
        )
    gateways.sort(key=lambda item: _service_rank(item.service_type))
    return gateways


def parse_gateway(xml_text: str, location: str) -> Optional[Gateway]:
    """Первый (самый приоритетный) IGD-сервис из XML-описания устройства."""
    gateways = parse_gateways(xml_text, location)
    return gateways[0] if gateways else None


def find_gateways(
    interface_ips: Optional[Sequence[str]] = None,
    timeout: float = SSDP_TIMEOUT,
    limit: int = MAX_GATEWAYS,
) -> List[Gateway]:
    """Ищет в локальной сети все IGD-сервисы всех ответивших устройств.

    Роутеры бывают с несколькими устройствами (интернет-шлюз + точка доступа)
    и с несколькими сервисами (WANIPConnection и WANPPPConnection) — перебор
    всех вариантов повышает шансы на роутерах, где первый сервис «висит».
    """
    locations = ssdp_search(interface_ips, timeout)
    found: List[Gateway] = []
    seen: set = set()
    for location in locations:
        try:
            description = http_get(location)
        except (urllib.error.URLError, OSError, ValueError):
            continue
        for gateway in parse_gateways(description, location):
            if gateway.control_url in seen:
                continue
            seen.add(gateway.control_url)
            found.append(gateway)
    found.sort(key=lambda item: _service_rank(item.service_type))
    return found[: max(1, int(limit))]


def find_gateway(
    interface_ips: Optional[Sequence[str]] = None, timeout: float = SSDP_TIMEOUT
) -> Optional[Gateway]:
    """Первый найденный IGD-сервис (совместимость с прежним API)."""
    gateways = find_gateways(interface_ips, timeout)
    return gateways[0] if gateways else None


# --------------------------------------------------------------------------- #
#  SOAP: AddPortMapping / DeletePortMapping / GetExternalIPAddress
# --------------------------------------------------------------------------- #
def _xml_escape(value: Any) -> str:
    text = str(value if value is not None else "")
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _fault_details(raw: str) -> Tuple[str, str]:
    """Достаёт errorCode/errorDescription из SOAP Fault (или пусто)."""
    code = ""
    text = ""
    match = re.search(r"<errorCode>\s*([^<]*)</errorCode>", raw, re.IGNORECASE)
    if match:
        code = match.group(1).strip()
    match = re.search(r"<errorDescription>\s*([^<]*)</errorDescription>", raw, re.IGNORECASE)
    if match:
        text = match.group(1).strip()
    return code, text


def soap_request(
    gateway: Gateway,
    action: str,
    arguments: Sequence[Tuple[str, Any]],
    timeout: float = SOAP_TIMEOUT,
) -> Tuple[bool, str, str, str]:
    """Выполняет SOAP-вызов IGD-сервиса.

    Возвращает ``(ok, error_code, error_text, response_xml)``.
    """
    body = "".join(
        "<%s>%s</%s>" % (name, _xml_escape(value), name) for name, value in arguments
    )
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        '<s:Body><u:%s xmlns:u="%s">%s</u:%s></s:Body></s:Envelope>'
        % (action, gateway.service_type, body, action)
    )
    request = urllib.request.Request(
        gateway.control_url, data=envelope.encode("utf-8"), method="POST"
    )
    request.add_header("Content-Type", 'text/xml; charset="utf-8"')
    request.add_header("SOAPAction", '"%s#%s"' % (gateway.service_type, action))
    request.add_header("Connection", "close")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return True, "", "", response.read(65535).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            raw = ""
        code, text = _fault_details(raw)
        return False, code, text or ("HTTP %s" % exc.code), raw
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, "", str(exc), ""


def get_external_ip(gateway: Gateway, timeout: float = SOAP_TIMEOUT) -> str:
    """GetExternalIPAddress: внешний (WAN) адрес роутера."""
    ok, _code, _text, raw = soap_request(gateway, "GetExternalIPAddress", [], timeout)
    if not ok:
        return ""
    match = re.search(r"<NewExternalIPAddress>\s*([^<]*)</NewExternalIPAddress>", raw, re.IGNORECASE)
    value = match.group(1).strip() if match else ""
    return value


def _mapping_args(
    external_port: int,
    internal_ip: str,
    internal_port: Optional[int],
    protocol: str,
    description: str,
    lease: int,
    remote_host: bool = True,
) -> List[Tuple[str, Any]]:
    """Аргументы AddPortMapping: часть роутеров требует не все поля."""
    port = int(external_port)
    inner = int(internal_port or port)
    args: List[Tuple[str, Any]] = []
    if remote_host:
        args.append(("NewRemoteHost", ""))
    args.extend(
        [
            ("NewExternalPort", port),
            ("NewProtocol", str(protocol or "TCP").upper()),
            ("NewInternalPort", inner),
            ("NewInternalClient", str(internal_ip)),
            ("NewEnabled", 1),
            ("NewPortMappingDescription", str(description or "")[:64]),
            ("NewLeaseDuration", int(lease)),
        ]
    )
    return args


def add_port_mapping(
    gateway: Gateway,
    external_port: int,
    internal_ip: str,
    internal_port: Optional[int] = None,
    protocol: str = "TCP",
    description: str = APP_TAG,
    lease: int = 0,
    timeout: float = SOAP_TIMEOUT,
) -> Tuple[bool, str]:
    """AddPortMapping: пробрасывает внешний порт на локальный IPv4.

    Совместимая обёртка: базовый вариант аргументов + повторы для кодов 718
    (конфликт) и 725 (роутер поддерживает только постоянные правила).
    """
    args = _mapping_args(external_port, internal_ip, internal_port, protocol, description, lease)
    ok, code, text, _raw = soap_request(gateway, "AddPortMapping", args, timeout)
    if ok:
        return True, ""
    if code == "718":  # ConflictInMappingEntry — перезаписываем своё же правило
        delete_port_mapping(gateway, external_port, protocol, timeout)
        ok, code, text, _raw = soap_request(gateway, "AddPortMapping", args, timeout)
        if ok:
            return True, ""
    if code == "725" and lease:  # OnlyPermanentLeasesSupported
        args[-1] = ("NewLeaseDuration", 0)
        ok, code, text, _raw = soap_request(gateway, "AddPortMapping", args, timeout)
        if ok:
            return True, ""
    return False, classify_error(code, text)


def add_port_mapping_variants(
    gateway: Gateway,
    external_port: int,
    internal_ip: str,
    internal_port: Optional[int] = None,
    protocol: str = "TCP",
    description: str = APP_TAG,
    timeout: float = SOAP_TIMEOUT,
) -> Tuple[bool, str, str]:
    """Проброс с перебором вариантов аргументов и AddAnyPortMapping.

    Порядок: полный набор → пустое описание → без NewRemoteHost →
    AddAnyPortMapping (IGD v2). Возвращает ``(ok, variant, error)``.
    """
    port = int(external_port)
    inner = int(internal_port or port)
    full = _mapping_args(port, internal_ip, inner, protocol, description, 0)
    variants: List[Tuple[str, str, List[Tuple[str, Any]]]] = [
        ("full", "AddPortMapping", full),
        (
            "no-description",
            "AddPortMapping",
            _mapping_args(port, internal_ip, inner, protocol, "", 0),
        ),
        (
            "no-remote-host",
            "AddPortMapping",
            _mapping_args(port, internal_ip, inner, protocol, description, 0, remote_host=False),
        ),
        ("any-port", "AddAnyPortMapping", full),
    ]
    errors: List[str] = []
    for name, action, args in variants:
        ok, code, text, _raw = soap_request(gateway, action, args, timeout)
        if ok:
            return True, name, ""
        if code == "718":
            # Порт занят: своё правило перезаписываем, чужое — не трогаем.
            existing = get_specific_mapping(gateway, port, str(protocol), timeout)
            owner = str((existing or {}).get("internalClient") or "")
            if not existing or owner in ("", str(internal_ip)):
                delete_port_mapping(gateway, port, protocol, timeout)
                ok, code, text, _raw = soap_request(gateway, action, args, timeout)
                if ok:
                    return True, name + "+replace", ""
            else:
                return False, name, "порт %d уже занят другим устройством (%s)" % (port, owner)
        errors.append("%s: %s" % (name, classify_error(code, text)))
    return False, "", "; ".join(errors)


def delete_port_mapping(
    gateway: Gateway,
    external_port: int,
    protocol: str = "TCP",
    timeout: float = SOAP_TIMEOUT,
) -> Tuple[bool, str]:
    """DeletePortMapping: убирает правило с роутера."""
    args = [
        ("NewRemoteHost", ""),
        ("NewExternalPort", int(external_port)),
        ("NewProtocol", protocol.upper()),
    ]
    ok, code, text, _raw = soap_request(gateway, "DeletePortMapping", args, timeout)
    if ok:
        return True, ""
    if code == "714":  # NoSuchEntryInArray — правила уже нет
        return True, ""
    return False, ("%s %s" % (code, text)).strip() or "UPnP отказал в удалении"


# Коды ошибок UPnP IGD → понятное объяснение и совет (RFC 6970 / IGD v2).
ERROR_HINTS = {
    "401": ("роутер не поддерживает операцию", "обновите прошивку роутера"),
    "402": ("роутер не принял аргументы запроса", "включите UPnP в настройках роутера"),
    "501": (
        "роутер отклонил проброс (ActionFailed)",
        "обычно это переполненная таблица проброса: перезагрузите роутер "
        "(выключить питание на 10–15 секунд) и повторите",
    ),
    "714": ("правила с таким портом нет", ""),
    "715": ("роутер не принимает такой протокол", ""),
    "716": ("роутер не принимает внешний порт", "попробуйте другой порт комнаты"),
    "718": ("порт уже занят другим правилом", "удалите лишние правила в настройках роутера"),
    "724": ("роутер требует одинаковые внешний и внутренний порты", ""),
    "725": ("роутер поддерживает только постоянные правила", ""),
    "726": ("роутер не разрешает проброс на этот адрес", "проверьте адрес компьютера в сети"),
    "727": ("роутер запрещает проброс на этот порт", ""),
    "728": ("роутер отклонил правило (TooManyPortMappings)", "очистите таблицу проброса на роутере"),
    "729": ("роутер не поддерживает этот адрес", ""),
    "732": ("роутер не поддерживает проброс для этого клиента", ""),
}


def classify_error(code: str, text: str = "") -> str:
    """Понятный текст ошибки SOAP вместо голого кода."""
    key = str(code or "").strip()
    original = str(text or "").strip()
    if not key:
        return original or "роутер не ответил на запрос (таймаут)"
    message, advice = ERROR_HINTS.get(key, ("", ""))
    if not message:
        message = "ошибка проброса"
    detail = ": " + original if original and original.lower() not in message.lower() else ""
    message = "%s (код %s%s)" % (message, key, detail)
    if advice:
        message = "%s — %s" % (message, advice)
    return message


def get_specific_mapping(
    gateway: Gateway,
    external_port: int,
    protocol: str = "TCP",
    timeout: float = SOAP_TIMEOUT,
) -> Optional[Dict[str, Any]]:
    """GetSpecificPortMappingEntry: проверяет, существует ли правило порта."""
    args = [
        ("NewRemoteHost", ""),
        ("NewExternalPort", int(external_port)),
        ("NewProtocol", str(protocol or "TCP").upper()),
    ]
    ok, _code, _text, raw = soap_request(gateway, "GetSpecificPortMappingEntry", args, timeout)
    if not ok:
        return None
    return {
        "externalPort": int(external_port),
        "protocol": str(protocol or "TCP").upper(),
        "internalPort": int(_number(raw, "NewInternalPort") or 0),
        "internalClient": _value(raw, "NewInternalClient"),
        "description": _value(raw, "NewPortMappingDescription"),
        "enabled": _value(raw, "NewEnabled").lower() in ("1", "true", "yes"),
        "lease": int(_number(raw, "NewLeaseDuration") or 0),
    }


def _value(raw: str, tag: str) -> str:
    match = re.search(
        r"<%s>\s*([^<]*)</%s>" % (re.escape(tag), re.escape(tag)), raw or "", re.IGNORECASE
    )
    return match.group(1).strip() if match else ""


def _number(raw: str, tag: str) -> int:
    text = _value(raw, tag)
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def mapping_exists(
    gateway: Gateway,
    external_port: int,
    protocol: str = "TCP",
    internal_ip: str = "",
    timeout: float = SOAP_TIMEOUT,
) -> bool:
    """True, если роутер подтверждает правило (и оно ведёт на наш адрес)."""
    entry = get_specific_mapping(gateway, external_port, protocol, timeout)
    if not entry:
        return False
    if internal_ip and str(entry.get("internalClient") or "") not in ("", str(internal_ip)):
        return False
    return bool(entry.get("enabled", True))


def list_port_mappings(
    gateway: Gateway,
    limit: int = TABLE_SCAN_LIMIT,
    budget: float = TABLE_SCAN_BUDGET,
    timeout: float = SOAP_TIMEOUT,
) -> List[Dict[str, Any]]:
    """GetGenericPortMappingEntry: читает таблицу проброса (без изменений).

    Перебор ограничен по количеству и по времени: у слабых роутеров каждый
    запрос может занимать секунды, а таблица — сотни записей.
    """
    entries: List[Dict[str, Any]] = []
    started = time.time()
    for index in range(max(1, int(limit))):
        if time.time() - started > max(1.0, float(budget)):
            break
        ok, code, _text, raw = soap_request(
            gateway,
            "GetGenericPortMappingEntry",
            [("NewPortMappingIndex", index)],
            timeout,
        )
        if not ok:
            # 713 SpecifiedArrayIndexInvalid / 714 NoSuchEntryInArray — конец таблицы.
            if str(code) in ("713", "714", "701", ""):
                break
            break
        entries.append(
            {
                "index": index,
                "externalPort": _number(raw, "NewExternalPort"),
                "protocol": _value(raw, "NewProtocol").upper(),
                "internalPort": _number(raw, "NewInternalPort"),
                "internalClient": _value(raw, "NewInternalClient"),
                "description": _value(raw, "NewPortMappingDescription"),
                "enabled": _value(raw, "NewEnabled").lower() in ("1", "true", "yes"),
                "lease": _number(raw, "NewLeaseDuration"),
            }
        )
    return entries


def remove_stale_mappings(
    gateway: Gateway,
    description_prefix: str = APP_TAG,
    timeout: float = SOAP_TIMEOUT,
    limit: int = 16,
    skip: Sequence[Tuple[int, str]] = (),
) -> Dict[str, Any]:
    """Удаляет только свои правила (описание начинается с ``GarnyDS``).

    Чужие правила (другие программы, игры, торренты) не затрагиваются: без
    совпадения описания роутер не получает ни одного ``DeletePortMapping``.
    ``skip`` — пары ``(внешний порт, протокол)`` активных правил комнаты:
    такие записи не удаляются, иначе диагностика рвёт рабочий проброс.
    """
    prefix = str(description_prefix or APP_TAG).lower()
    keep = {(int(port), str(proto).upper()) for port, proto in skip or ()}
    removed: List[Dict[str, Any]] = []
    error = ""
    entries = list_port_mappings(gateway, budget=6.0, timeout=timeout)
    for entry in entries:
        if len(removed) >= max(1, int(limit)):
            break
        description = str(entry.get("description") or "").strip().lower()
        if not description.startswith(prefix):
            continue
        if (
            int(entry.get("externalPort") or 0),
            str(entry.get("protocol") or "").upper(),
        ) in keep:
            continue
        ok, message = delete_port_mapping(
            gateway,
            int(entry.get("externalPort") or 0),
            str(entry.get("protocol") or "TCP"),
            timeout,
        )
        if ok:
            removed.append(entry)
        elif message:
            error = message
    return {"removed": removed, "count": len(removed), "error": error}


def failure_hint(errors: Sequence[str]) -> str:
    """Итоговая подсказка, когда ни один способ проброса не сработал."""
    items = [str(item) for item in errors if item]
    text = " ".join(items)
    lowered = text.lower()
    base = "Автопроброс недоступен"
    if "501" in text or "actionfailed" in lowered:
        return (
            base + ": роутер отклонил проброс (501). Перезагрузите роутер "
            "(выключить питание на 10–15 секунд), удалите лишние правила "
            "«GarnyDS» в настройках роутера и повторите — " + VIRTUAL_LAN_HINT
        )
    if "718" in text or "занят" in lowered:
        return (
            base + ": порт занят другим правилом на роутере — удалите его в "
            "настройках роутера или смените порт комнаты — " + VIRTUAL_LAN_HINT
        )
    if "не подтвердил" in lowered:
        return (
            base + ": роутер принял правило, но не подтвердил его — проверьте "
            "таблицу проброса в настройках роутера — " + VIRTUAL_LAN_HINT
        )
    if "ssdp" in lowered:
        return MESSAGE_NO_UPNP
    if items:
        return "%s: %s — %s" % (base, items[0], VIRTUAL_LAN_HINT)
    return base + " — " + VIRTUAL_LAN_HINT


def diagnose(
    interface_ips: Optional[Sequence[str]] = None,
    ports: Sequence[int] = (),
    gateways: Optional[Sequence[Gateway]] = None,
    timeout: float = SSDP_TIMEOUT,
    trial: bool = True,
    skip_ports: Sequence[Tuple[int, str]] = (),
) -> Dict[str, Any]:
    """Диагностика автопроброса: что видно в сети и что именно отказывает.

    Проверяет все найденные IGD-сервисы, читает внешний адрес и таблицу
    проброса, при ``trial`` делает одну пробную попытку (правило помечается
    ``GarnyDS`` и сразу удаляется). Возвращает отчёт для интерфейса и поддержки.
    ``skip_ports`` — активные правила комнаты: их диагностика не трогает.
    """
    started = time.time()
    candidates = physical_lan_ips(interface_ips or [])
    if not candidates:
        candidates = [str(ip).strip() for ip in (interface_ips or []) if is_lan_ipv4(ip)]
    found = list(gateways or [])
    if not found and gateways is None:
        found = find_gateways(candidates, timeout)
    keep = {(int(port), str(proto).upper()) for port, proto in skip_ports or ()}
    busy = {int(port) for port, proto in keep if str(proto).upper() == "TCP"}
    trial_port = 0
    for raw in ports or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 < value < 65536 and value not in busy:
            trial_port = value
            break
    if not trial_port:
        # Активные порты комнаты не занимаем: пробуем отдельный временный порт.
        for candidate in range(TRIAL_PORT_BASE, TRIAL_PORT_BASE + 32):
            if candidate not in busy:
                trial_port = candidate
                break

    report: Dict[str, Any] = {
        "ok": False,
        "generated": time.time(),
        "localIps": list(candidates),
        "port": trial_port,
        "gateways": [],
        "mappings": [],
        "trial": {"ok": False, "variant": "", "error": "", "executed": False},
        "natpmp": {},
        "verdict": "",
        "advice": "",
        "elapsed": 0.0,
    }

    local_ip = ""
    for gateway in found[:MAX_GATEWAYS]:
        local_ip = local_ip or pick_local_ip(gateway.host, candidates)
        external_ip = get_external_ip(gateway, timeout=2.5)
        try:
            table = list_port_mappings(gateway, limit=24, budget=4.0, timeout=2.5)
        except Exception:  # noqa: BLE001  # не мешаем отчёту собираться
            table = []
        report["gateways"].append(
            {
                "name": gateway.name,
                "host": gateway.host,
                "serviceType": gateway.service_type,
                "controlUrl": gateway.control_url,
                "externalIp": external_ip,
                "cgNat": is_cgnat(external_ip),
                "whiteIp": bool(external_ip) and is_public_ipv4(external_ip),
                "mappings": table,
            }
        )
        if table and not report["mappings"]:
            report["mappings"] = [
                item
                for item in table
                if str(item.get("description") or "").strip().lower().startswith(APP_TAG.lower())
            ]

    if not found:
        report["error"] = "роутер не ответил на SSDP M-SEARCH"
        report["verdict"] = (
            "UPnP в сети не найден: роутер не ответил на широковещательный запрос"
        )
        report["advice"] = (
            "Включите UPnP (иногда называется «Universal Plug and Play» или "
            "«NAT-PMP/PCP») в настройках роутера и проверьте, что компьютер в "
            "той же домашней сети. Если включена виртуальная сеть — добавьте "
            "домашнюю сеть в её исключения (Bypass LAN)."
        )
    else:
        first = report["gateways"][0]
        if not local_ip:
            report["verdict"] = "Не найден локальный адрес 192.168/10/172.16"
            report["advice"] = (
                "Проверьте подключение к роутеру по кабелю или Wi-Fi: для "
                "проброса нужен домашний IPv4-адрес."
            )
        elif not first.get("externalIp"):
            report["verdict"] = "Роутер найден, но внешний адрес не сообщает"
            report["advice"] = (
                "Роутер отвечает на UPnP, но WAN-адрес недоступен "
                "(GetExternalIPAddress). Проверьте подключение роутера к интернету "
                "и тип подключения (PPPoE/L2TP)."
            )
        elif first.get("cgNat"):
            report["verdict"] = "Провайдер выдаёт «серый» адрес CGNAT (100.64.0.0/10)"
            report["advice"] = (
                "Проброс портов не поможет: нужен «белый» (публичный) IP от "
                "провайдера либо подключение через виртуальную локальную сеть."
            )
        elif not first.get("whiteIp"):
            report["verdict"] = "Внешний адрес роутера не публичный (%s)" % first.get(
                "externalIp"
            )
            report["advice"] = (
                "Скорее всего, провайдер использует двойной NAT: уточните у "
                "провайдера «белый IP» или используйте виртуальную локальную сеть."
            )

    _diagnose_trial(report, found, trial, trial_port, local_ip, keep)
    _diagnose_natpmp(report, found)

    if not report["verdict"]:
        report["verdict"] = "Проверка завершена без однозначного результата"
    # Явный признак переполнения таблицы проброса: пользователю нужен не просто
    # код ошибки, а понятное «что делать». Свои зависшие правила уже чистились,
    # поэтому остаются только чужие — их программа не удаляет.
    trial_error = str((report.get("trial") or {}).get("error") or "")
    report["tableFull"] = any(
        marker in trial_error for marker in ("501", "728", "ActionFailed", "TooManyPortMappings")
    )
    tables = [list(g.get("mappings") or []) for g in report.get("gateways") or []]
    report["tableTotal"] = len(tables[0]) if tables else 0
    if report["tableFull"] and not report.get("advice"):
        report["advice"] = (
            "Таблица проброса роутера переполнена. Свои старые правила GarnyDS "
            "уже удалены; если порт не открылся, таблица занята правилами других "
            "программ — удалите их в настройках роутера или перезагрузите роутер."
        )
    report["elapsed"] = round(time.time() - started, 2)
    return report


def _diagnose_trial(
    report: Dict[str, Any],
    found: Sequence[Gateway],
    trial: bool,
    trial_port: int,
    local_ip: str,
    keep: Iterable[Tuple[int, str]] = (),
) -> None:
    """Пробная попытка проброса с немедленной очисткой (часть диагностики).

    Правила активной комнаты (``keep``) не перезаписываются и не удаляются:
    иначе диагностика рвёт уже работающий проброс и гость не может зайти.
    """
    active = {(int(port), str(proto).upper()) for port, proto in keep or ()}
    if not (trial and found and trial_port and local_ip):
        return
    for gateway in list(found)[:2]:
        if (int(trial_port), "TCP") in active:
            # Порт занят правилом открытой комнаты — пробу не делаем.
            report["trial"] = {
                "ok": True,
                "variant": "",
                "error": "порт комнаты занят рабочим правилом — проба пропущена",
                "executed": False,
                "gateway": gateway.host,
                "serviceType": gateway.service_type,
                "skipped": True,
            }
            if not report["verdict"]:
                report["verdict"] = (
                    "Проброс уже открыт правилом комнаты (порт %d) — проверка не требуется"
                    % int(trial_port)
                )
            break
        ok, variant, error = add_port_mapping_variants(
            gateway,
            trial_port,
            local_ip,
            protocol="TCP",
            timeout=3.0,
        )
        report["trial"] = {
            "ok": bool(ok),
            "variant": variant,
            "error": error,
            "executed": True,
            "gateway": gateway.host,
            "serviceType": gateway.service_type,
        }
        if ok:
            confirmed = mapping_exists(gateway, trial_port, "TCP", local_ip, timeout=2.5)
            report["trial"]["confirmed"] = bool(confirmed)
            delete_port_mapping(gateway, trial_port, "TCP", timeout=2.5)
            report["trial"]["removed"] = not mapping_exists(
                gateway, trial_port, "TCP", "", timeout=2.5
            )
            report["ok"] = bool(confirmed)
            if not report["verdict"]:
                report["verdict"] = (
                    "Проброс портов выполнен"
                    if confirmed
                    else "Роутер принял правило, но не подтвердил его"
                )
            break
        if not report["verdict"]:
            report["verdict"] = "Проброс не удался: " + (error or "роутер отклонил правило")
            report["advice"] = failure_hint([error])
    # Чужие правила не трогаем, поэтому чистим только свои — и только неактивные.
    try:
        cleanup = remove_stale_mappings(found[0], timeout=2.5, skip=tuple(active))
        report["cleanup"] = {
            "count": int(cleanup.get("count") or 0),
            "error": cleanup.get("error") or "",
        }
    except Exception:  # noqa: BLE001
        report["cleanup"] = {"count": 0, "error": "очистка не удалась"}


def _diagnose_natpmp(report: Dict[str, Any], found: Sequence[Gateway]) -> None:
    """Проверка NAT-PMP/PCP по адресу найденного роутера."""
    if natpmp is None:
        report["natpmp"] = {"error": "модуль NAT-PMP не загружен"}
        return
    try:
        gateway_ip = found[0].host if found else ""
        natpmp_report = natpmp.probe(gateway_ip, timeout=1.0)
        natpmp_report["description"] = natpmp.describe(natpmp_report)
        report["natpmp"] = natpmp_report
    except Exception as exc:  # noqa: BLE001
        report["natpmp"] = {"error": str(exc)}




def detect_external_ip(
    interface_ips: Optional[Sequence[str]] = None,
    timeout: float = SSDP_TIMEOUT,
) -> Dict[str, Any]:
    """Каскад №1: прямой опрос роутера по LAN (UPnP GetExternalIPAddress).

    Работает без интернета и без STUN: SSDP M-SEARCH уходит только через
    физический LAN-интерфейс (192.168.x.x, в обход VPN), затем у роутера
    запрашивается WAN-адрес и классифицируется через ``ipaddress``
    (``is_global`` + исключение CGNAT 100.64.0.0/10).
    """
    started = time.time()
    candidates = physical_lan_ips(interface_ips or [])
    if not candidates:
        candidates = [str(ip).strip() for ip in (interface_ips or []) if is_lan_ipv4(ip)]
    result: Dict[str, Any] = {
        "ok": False,
        "upnp": False,
        "gateway": "",
        "gatewayName": "",
        "localIp": "",
        "externalIp": "",
        "kind": "",
        "cgNat": False,
        "elapsed": 0.0,
        "error": "",
    }
    gateway = find_gateway(candidates, timeout)
    if gateway is None:
        result["error"] = "роутер не ответил на SSDP M-SEARCH (UPnP выключен?)"
        result["elapsed"] = round(time.time() - started, 3)
        return result

    local_ip = pick_local_ip(gateway.host, candidates)
    external_ip = get_external_ip(gateway)
    result.update(
        {
            "upnp": True,
            "gateway": gateway.host,
            "gatewayName": gateway.name,
            "localIp": local_ip,
            "externalIp": external_ip,
            "cgNat": is_cgnat(external_ip),
            "elapsed": round(time.time() - started, 3),
        }
    )
    if not external_ip:
        result["error"] = "роутер не сообщил внешний адрес (GetExternalIPAddress)"
        return result
    if is_public_ipv4(external_ip):
        result["ok"] = True
        result["kind"] = "white"
    else:
        result["kind"] = "grey"
        result["error"] = "роутер вернул «серый» адрес (CGNAT/частная сеть)"
    return result



# --------------------------------------------------------------------------- #
#  Менеджер проброса портов комнаты
# --------------------------------------------------------------------------- #
def _mapping_owner(
    gateway: Gateway,
    external_port: int,
    protocol: str,
    timeout: float,
) -> str:
    """Адрес устройства, которому принадлежит правило; пусто — правила нет."""
    existing = get_specific_mapping(gateway, external_port, protocol, timeout)
    if not existing:
        return ""
    return str(existing.get("internalClient") or "")


def _open_mapping(
    gateway: Gateway,
    internal_port: int,
    protocol: str,
    local_ip: str,
    description: str,
    timeout: float,
    skip: Sequence[int] = (),
) -> Tuple[bool, int, str, str]:
    """AddPortMapping с запасными внешними портами при конфликте (718).

    Если внешний порт занят правилом другого устройства в этой же сети,
    трогать чужое правило нельзя — проброс повторяется с резервным внешним
    портом. Внутренний порт сервера при этом не меняется. ``skip`` — внешние
    порты, уже занятые правилами этой комнаты (их перезаписывать нельзя).

    Возвращает ``(ok, external_port, variant, error)``.
    """
    candidates: List[int] = []
    for value in (int(internal_port),) + ALTERNATE_EXTERNAL_PORTS:
        port = int(value)
        if port in skip:
            continue
        if 0 < port < 65536 and port not in candidates:
            candidates.append(port)
    errors: List[str] = []
    for external in candidates:
        ok, variant, error = add_port_mapping_variants(
            gateway,
            external,
            local_ip,
            internal_port,
            protocol=protocol,
            description=description,
            timeout=timeout,
        )
        if ok:
            return True, external, variant, ""
        errors.append("%d: %s" % (external, error))
        owner = _mapping_owner(gateway, external, protocol, timeout)
        if owner and owner not in ("", str(local_ip)):
            # Порт занят другим устройством: пробуем следующий внешний порт.
            continue
        # Ошибка не связана с чужим правилом: перебор дальше бесполезен.
        break
    return False, int(internal_port), "", "; ".join(errors) or "проброс отклонён"


def _map_ports_once(
    gateway: Gateway,
    planned: Sequence[Tuple[int, str]],
    local_ip: str,
    description: str,
    timeout: float,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Одна попытка открыть все порты на одном IGD-сервисе."""
    added: List[Dict[str, Any]] = []
    errors: List[str] = []
    used: List[int] = []
    for port, protocol in planned:
        label_port = "%s-%d%s" % (description, int(port), "" if protocol == "TCP" else "-udp")
        ok, external_port, variant, error = _open_mapping(
            gateway,
            int(port),
            protocol,
            local_ip,
            label_port,
            timeout,
            skip=used,
        )
        if ok and not mapping_exists(
            gateway, external_port, protocol, local_ip, timeout=timeout
        ):
            ok = False
            error = "роутер не подтвердил правило (GetSpecificPortMappingEntry)"
        if ok:
            used.append(int(external_port))
            added.append(
                {
                    # port — внешний порт: по нему удаляется правило и его же
                    # получает гость в ссылке; internalPort — порт сервера.
                    "port": int(external_port),
                    "externalPort": int(external_port),
                    "internalPort": int(port),
                    "protocol": str(protocol).upper(),
                    "internalIp": local_ip,
                    "description": label_port,
                    "method": "upnp",
                    "variant": variant,
                    "gateway": gateway.host,
                }
            )
        else:
            errors.append("%d/%s: %s" % (int(port), str(protocol).upper(), error))
    return added, errors


def _drop_mappings(gateway: Gateway, items: Sequence[Dict[str, Any]], timeout: float) -> None:
    """Убирает частично открытые правила перед следующей попыткой."""
    for item in items:
        try:
            delete_port_mapping(
                gateway,
                int(item.get("port") or 0),
                str(item.get("protocol") or "TCP"),
                timeout,
            )
        except Exception:  # noqa: BLE001
            continue


def map_ports_upnp(
    gateways: Sequence[Gateway],
    planned: Sequence[Tuple[int, str]],
    local_ip: str,
    description: str = APP_TAG,
    timeout: float = SOAP_TIMEOUT,
) -> Dict[str, Any]:
    """Перебирает все шлюзы и сервисы, пока не откроется TCP-порт комнаты.

    Если роутер отвечает 501 (переполненная таблица проброса), один раз
    удаляются только свои правила (``GarnyDS*``) и попытка повторяется.
    """
    errors: List[str] = []
    for gateway in list(gateways)[:MAX_GATEWAYS]:
        added, gateway_errors = _map_ports_once(
            gateway, planned, local_ip, description, timeout
        )
        if any(item.get("protocol") == "TCP" for item in added):
            return {"ok": True, "gateway": gateway, "added": added, "errors": errors + gateway_errors}
        needs_cleanup = any("501" in str(item) for item in gateway_errors)
        if needs_cleanup and not added:
            removed = remove_stale_mappings(gateway, description_prefix=APP_TAG, timeout=timeout)
            if int(removed.get("count") or 0):
                gateway_errors = gateway_errors + [
                    "очищено своих правил: %d" % int(removed.get("count") or 0)
                ]
                added, retry_errors = _map_ports_once(
                    gateway, planned, local_ip, description, timeout
                )
                if any(item.get("protocol") == "TCP" for item in added):
                    return {
                        "ok": True,
                        "gateway": gateway,
                        "added": added,
                        "errors": errors + gateway_errors + retry_errors,
                    }
                gateway_errors = retry_errors
        if added:
            # TCP не открылся — не оставляем «висячих» правил на этом шлюзе.
            _drop_mappings(gateway, added, timeout)
        errors.append(
            "%s (%s): %s"
            % (
                gateway.host,
                str(gateway.service_type).rsplit(":", 2)[-2:][0]
                if gateway.service_type.count(":") >= 3
                else gateway.service_type,
                "; ".join(gateway_errors) or "нет ответа",
            )
        )
    return {"ok": False, "gateway": None, "added": [], "errors": errors}


def map_ports_natpmp(
    planned: Sequence[Tuple[int, str]],
    gateway_ip: str = "",
    description: str = APP_TAG,
    timeout: float = 1.0,
) -> Dict[str, Any]:
    """Резервный проброс через NAT-PMP/PCP (UDP 5351)."""
    if natpmp is None:
        return {
            "ok": False,
            "gateway": "",
            "added": [],
            "errors": ["модуль NAT-PMP не загружен"],
        }
    result = natpmp.map_ports(gateway_ip, planned, timeout=timeout)
    added: List[Dict[str, Any]] = []
    for item in result.get("ports") or []:
        added.append(
            {
                "port": int(item.get("port") or 0),
                "protocol": str(item.get("protocol") or "TCP").upper(),
                "internalIp": natpmp.local_address(result.get("gateway") or gateway_ip),
                "description": "%s-%d" % (description, int(item.get("port") or 0)),
                "method": str(item.get("method") or "natpmp"),
                "externalPort": int(item.get("externalPort") or 0),
                "gateway": str(result.get("gateway") or gateway_ip),
            }
        )
    return {
        "ok": bool(added),
        "gateway": str(result.get("gateway") or gateway_ip),
        "added": added,
        "errors": list(result.get("errors") or []),
    }


class PortMapper:
    """Открывает порты комнаты на роутере и удаляет правила при выходе."""

    def __init__(self, description: str = APP_TAG) -> None:
        self._lock = threading.Lock()
        self._description = description
        self._gateway: Optional[Gateway] = None
        self._mappings: List[Dict[str, Any]] = []
        self._state: Dict[str, Any] = self._empty_state()
        self._public_cache: Tuple[float, str] = (0.0, "")
        self._cleanup_done = False
        self._gateways_by_host: Dict[str, Gateway] = {}
        # Параметры последнего открытия: нужны, чтобы восстановить правила,
        # если их случайно снесли (диагностика, перезагрузка роутера).
        self._last_open: Dict[str, Any] = {}

    @staticmethod
    def _empty_state() -> Dict[str, Any]:
        return {
            "tried": False,
            "ok": False,
            "upnp": False,
            "active": False,
            "whiteIp": False,
            "cgNat": False,
            "kind": "",
            "method": "",
            "publicIp": "",
            "externalIp": "",
            "gateway": "",
            "gatewayName": "",
            "gatewayService": "",
            "gateways": [],
            "localIp": "",
            "ports": [],
            "stunPort": 0,
            # Фактический внешний порт комнаты: отличается от порта сервера,
            # если на роутере он занят чужим правилом (см. _open_mapping).
            "roomPort": 0,
            "roomMapped": False,
            "roomExternalPort": 0,
            "description": APP_TAG,
            "message": "",
            "error": "",
            "checked": 0.0,
        }

    def _store(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._state.update(updates)
            self._state["active"] = bool(self._mappings)
            return copy.deepcopy(self._state)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self._state)
            state["active"] = bool(self._mappings)
            state["ports"] = [dict(item) for item in self._mappings]
            return state

    def public_ip(self, use_cache: bool = True) -> str:
        """Внешний (WAN) адрес роутера; без HTTP-сервисов и без VPN-адресов.

        Значение берётся только через UPnP GetExternalIPAddress, поэтому
        включённый сторонний VPN его не подменяет. Без найденного шлюза
        возвращается пустая строка (никаких сетевых запросов).
        """

        with self._lock:
            cached_at, cached_value = self._public_cache
            gateway = self._gateway
        if use_cache and cached_value and time.time() - cached_at < PUBLIC_IP_TTL:
            return cached_value
        value = ""
        if gateway is not None:
            value = get_external_ip(gateway)
        if not value and natpmp is not None:
            # Роутер без UPnP: внешний адрес можно узнать по NAT-PMP.
            result = natpmp.external_address("", timeout=1.0)
            if result.get("ok"):
                value = str(result.get("ip") or "")
        if value:
            with self._lock:
                self._public_cache = (time.time(), value)
        return value

    # ------------------------------------------------------------------ open
    def open_ports(
        self,
        ports: Iterable[int],
        candidates: Optional[Sequence[str]] = None,
        description: Optional[str] = None,
        timeout: float = SSDP_TIMEOUT,
        udp_ports: Optional[Iterable[int]] = None,
        gateways: Optional[Sequence[Gateway]] = None,
    ) -> Dict[str, Any]:
        """Пробрасывает порты комнаты: UPnP → NAT-PMP → PCP.

        Перебираются все найденные IGD-сервисы и варианты аргументов; NAT-PMP
        и PCP используются, когда UPnP на роутере выключен или отклоняет
        правила. ``gateways`` позволяет передать шлюзы напрямую (диагностика,
        тесты) — поиск по SSDP тогда не выполняется.
        """
        wanted: List[int] = []
        for raw in ports or []:
            try:
                port = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 < port < 65536 and port not in wanted:
                wanted.append(port)
        udp_wanted: List[int] = []
        for raw in udp_ports or []:
            try:
                port = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 < port < 65536 and port not in udp_wanted:
                udp_wanted.append(port)
        label = str(description or self._description)
        self._last_open = {
            "ports": list(wanted),
            "udpPorts": list(udp_wanted),
            "candidates": [
                str(ip).strip() for ip in (candidates or []) if str(ip).strip()
            ],
            "description": label,
        }

        self.close()
        base = self._empty_state()
        base.update({"tried": True, "description": label, "checked": time.time()})
        if not wanted and not udp_wanted:
            base["message"] = MESSAGE_NO_PORT
            return self._store(base)

        interface_ips = [str(ip).strip() for ip in (candidates or []) if str(ip).strip()]
        # Явно переданный список (даже пустой) отменяет поиск: так диагностика
        # и тесты не трогают настоящий роутер в сети.
        if gateways is None:
            found = find_gateways(interface_ips, timeout)
        else:
            found = list(gateways)
        base["gateways"] = [item.as_dict() for item in found]
        gateway = found[0] if found else None
        gateway_ip = gateway.host if gateway else ""

        local_ip = pick_local_ip(gateway_ip, interface_ips)
        external_ip = get_external_ip(gateway, timeout) if gateway else ""
        if not external_ip and natpmp is not None:
            # Роутер без UPnP может сообщить WAN-адрес по NAT-PMP.
            natpmp_external = natpmp.external_address(gateway_ip, timeout=1.0)
            if natpmp_external.get("ok"):
                external_ip = str(natpmp_external.get("ip") or "")
        # Внешний адрес берём только у роутера: HTTP-сервисы при включённом VPN
        # возвращают адрес VPN-сервера и дают ложный вывод «серый IP».
        white, reason = describe_ip_kind(external_ip, "")
        base.update(
            {
                "upnp": bool(found),
                "gateway": gateway_ip,
                "gatewayName": gateway.name if gateway else "",
                "gatewayService": gateway.service_type if gateway else "",
                "localIp": local_ip,
                "externalIp": external_ip,
                "publicIp": external_ip,
                "cgNat": is_cgnat(external_ip),
                "kind": ("white" if white else ("grey" if external_ip else "")),
            }
        )
        if not local_ip:
            base["message"] = MESSAGE_NO_LOCAL
            base["error"] = "в списке адресов нет IPv4 из 192.168/10/172.16"
            return self._store(base)

        if external_ip and not white:
            base["message"] = MESSAGE_GREY
            base["error"] = reason
            base["kind"] = "grey"
            return self._store(base)

        planned: List[Tuple[int, str]] = [(port, "TCP") for port in wanted]
        planned.extend((port, "UDP") for port in udp_wanted)

        upnp_result = map_ports_upnp(found, planned, local_ip, label, SOAP_TIMEOUT)
        added: List[Dict[str, Any]] = list(upnp_result.get("added") or [])
        errors: List[str] = list(upnp_result.get("errors") or [])
        used_gateway: Optional[Gateway] = upnp_result.get("gateway")
        method = "upnp" if added else ""

        if not any(item.get("protocol") == "TCP" for item in added):
            # UPnP не сработал — резервный путь: NAT-PMP (RFC 6886) и PCP (RFC 6887).
            natpmp_gateway = gateway_ip
            if not natpmp_gateway and natpmp is not None:
                natpmp_gateway = natpmp.default_gateway()
            natpmp_result = map_ports_natpmp(planned, natpmp_gateway, label, 1.0)
            if natpmp_result.get("ok"):
                added = list(natpmp_result.get("added") or [])
                method = str((added[0] if added else {}).get("method") or "natpmp")
                gateway_ip = str(natpmp_result.get("gateway") or gateway_ip)
                errors = list(natpmp_result.get("errors") or []) + errors
                used_gateway = None
            else:
                errors = list(natpmp_result.get("errors") or []) + errors

        with self._lock:
            self._gateway = used_gateway
            self._mappings = list(added)
            if used_gateway is not None:
                self._gateways_by_host[used_gateway.host] = used_gateway

        if not external_ip and used_gateway is not None:
            # Первый шлюз мог не ответить — внешний адрес берём у рабочего.
            external_ip = get_external_ip(used_gateway, timeout)
            if external_ip:
                white, reason = describe_ip_kind(external_ip, "")
            base["externalIp"] = external_ip
            base["publicIp"] = external_ip
            base["cgNat"] = is_cgnat(external_ip)

        stun_port = 0
        for item in added:
            if item.get("protocol") == "UDP":
                stun_port = int(item.get("port") or 0)
                break
        # Внешний порт комнаты (сигналинг/HTTP): по нему строятся ссылка и код.
        room_internal = wanted[0] if wanted else 0
        room_port = 0
        for item in added:
            if str(item.get("protocol") or "").upper() != "TCP":
                continue
            inner = int(item.get("internalPort") or item.get("port") or 0)
            if room_internal and inner != room_internal:
                continue
            room_port = int(item.get("port") or 0)
            break
        base["roomPort"] = room_port
        base["roomMapped"] = bool(room_port)
        base["roomExternalPort"] = room_port
        base["stunPort"] = stun_port
        base["method"] = method
        base["gateway"] = gateway_ip or base.get("gateway") or ""
        base["kind"] = "white" if white else ("grey" if external_ip else "")
        base["error"] = "; ".join(errors)

        if not any(item.get("protocol") == "TCP" for item in added):
            base["whiteIp"] = False
            base["message"] = failure_hint(errors) if errors else MESSAGE_DISABLED
            return self._store(base)

        if not external_ip:
            base["message"] = (
                "Порт открыт, но внешний IP роутера не определён — "
                "проверьте адрес вручную или " + VIRTUAL_LAN_HINT
            )
            base["ports"] = added
            return self._store(base)

        base["ok"] = True
        base["whiteIp"] = True
        base["kind"] = "white"
        base["message"] = MESSAGE_OPEN if method == "upnp" else MESSAGE_OPEN_NATPMP
        if room_port and room_internal and room_port != room_internal:
            # Внешний порт на роутере занят чужим правилом: открыт резервный,
            # поэтому ссылка и код комнаты выдаются с другим внешним портом.
            base["message"] = (
                "%s (внешний порт %d: порт %d на роутере занят другим устройством)"
                % (base["message"], room_port, room_internal)
            )
        base["ports"] = added
        return self._store(base)

    # ----------------------------------------------------------------- close
    def _delete_mapping(self, item: Dict[str, Any]) -> bool:
        """Удаляет одно правило тем способом, которым оно было открыто."""
        port = int(item.get("port") or 0)
        protocol = str(item.get("protocol") or "TCP")
        host = str(item.get("gateway") or "")
        if str(item.get("method") or "upnp") == "upnp":
            gateway = self._gateways_by_host.get(host)
            if gateway is None:
                return False
            ok, _error = delete_port_mapping(gateway, port, protocol)
            return bool(ok)
        if natpmp is None:
            return False
        result = natpmp.delete_port(host, port, protocol)
        return bool(result.get("ok"))

    def close(self) -> Dict[str, Any]:
        """Удаляет все открытые правила (UPnP или NAT-PMP/PCP)."""
        with self._lock:
            mappings = [dict(item) for item in self._mappings]
        removed = 0
        failed: List[Dict[str, Any]] = []
        for item in mappings:
            if self._delete_mapping(item):
                removed += 1
            else:
                failed.append(item)
        with self._lock:
            self._mappings = failed
            self._gateway = self._gateway if failed else None
            if not failed:
                # Кэш WAN-адреса сбрасываем: без комнаты он не нужен.
                self._public_cache = (0.0, "")
                self._gateways_by_host = {}
            if removed:
                self._state.update({"ok": False, "ports": []})
            if not failed:
                # Комната закрыта: внешний порт больше не действует.
                self._state.update(
                    {"roomPort": 0, "roomMapped": False, "roomExternalPort": 0}
                )
            self._state["active"] = bool(failed)
        return {
            "ok": not failed,
            "removed": removed,
            "failed": len(failed),
            "ports": [int(item["port"]) for item in mappings],
        }

    def diagnose(
        self,
        candidates: Optional[Sequence[str]] = None,
        ports: Sequence[int] = (),
        timeout: float = SSDP_TIMEOUT,
        gateways: Optional[Sequence[Gateway]] = None,
    ) -> Dict[str, Any]:
        """Отчёт диагностики автопроброса для интерфейса и поддержки.

        Правила открытой комнаты не удаляются и не перезаписываются: они
        передаются в ``skip_ports``. Если после проверки какое-то правило всё
        же пропало, оно открывается заново — иначе гость по внешнему адресу
        получает «не удаётся получить доступ к сайту».
        """
        interface_ips = [str(ip).strip() for ip in (candidates or []) if str(ip).strip()]
        with self._lock:
            active = [
                (int(item.get("port") or 0), str(item.get("protocol") or "TCP"))
                for item in self._mappings
            ]
        report = diagnose(
            interface_ips,
            ports,
            gateways=gateways,
            timeout=timeout,
            skip_ports=tuple(active),
        )
        report["ports"] = [int(port) for port in (ports or [])]
        report["description"] = self._description
        report["activePorts"] = [port for port, _proto in active]
        report["restored"] = self._ensure_mappings()
        return report

    def _ensure_mappings(self) -> Dict[str, Any]:
        """Проверяет, что активные правила живы, и переоткрывает пропавшие."""
        with self._lock:
            items = [dict(item) for item in self._mappings]
            gateways = dict(self._gateways_by_host)
            last_open = dict(self._last_open or {})
            local_ip = str(self._state.get("localIp") or "")
        if not items or not last_open:
            return {"checked": 0, "lost": [], "ok": True}
        lost: List[Dict[str, Any]] = []
        checked = 0
        for item in items:
            if str(item.get("method") or "upnp") != "upnp":
                continue
            gateway = gateways.get(str(item.get("gateway") or ""))
            if gateway is None:
                continue
            checked += 1
            port = int(item.get("port") or 0)
            protocol = str(item.get("protocol") or "TCP").upper()
            inner = str(item.get("internalIp") or local_ip)
            if mapping_exists(gateway, port, protocol, inner, timeout=2.0):
                continue
            lost.append({"port": port, "protocol": protocol})
        if not lost:
            return {"checked": checked, "lost": [], "ok": True}
        # Правила пропали (роутер перезагрузился или их снесла диагностика):
        # открываем порты комнаты заново.
        result = self.open_ports(
            last_open.get("ports") or [],
            candidates=last_open.get("candidates") or [],
            description=last_open.get("description") or None,
            udp_ports=last_open.get("udpPorts") or [],
        )
        return {
            "checked": checked,
            "lost": lost,
            "reopened": bool(result.get("ok")),
            "ok": bool(result.get("ok")),
            "message": str(result.get("message") or ""),
        }

    def close_protocol(self, protocol: str = "UDP") -> Dict[str, Any]:
        """Удаляет правила только одного протокола (UDP — STUN комнаты)."""
        wanted = str(protocol or "").upper()
        with self._lock:
            targets = [
                dict(item)
                for item in self._mappings
                if str(item.get("protocol") or "").upper() == wanted
            ]
            keep = [
                dict(item)
                for item in self._mappings
                if str(item.get("protocol") or "").upper() != wanted
            ]
        removed = 0
        failed: List[Dict[str, Any]] = []
        for item in targets:
            if self._delete_mapping(item):
                removed += 1
            else:
                failed.append(item)
        with self._lock:
            self._mappings = keep + failed
            self._gateway = self._gateway if self._mappings else None
            if not self._mappings:
                # Кэш WAN-адреса сбрасываем: комнаты больше нет.
                self._public_cache = (0.0, "")
                self._gateways_by_host = {}
            self._state["active"] = bool(self._mappings)
            if wanted == "UDP":
                self._state["stunPort"] = 0
            if removed:
                self._state["ports"] = [dict(item) for item in self._mappings]
        return {
            "ok": not failed,
            "removed": removed,
            "failed": len(failed),
            "ports": [int(item["port"]) for item in targets],
        }
