"""GarnyDS - ретранслятор UDP Broadcast для старых LAN-игр.

Игры ищут лобби широковещательными UDP-пакетами на 255.255.255.255 или на
адрес подсети (x.x.x.255). Через виртуальную сеть WireGuard (адаптер wintun
работает на уровне L3) такие пакеты не проходят, поэтому лобби «в локальной
сети» не видно. Модуль перехватывает исходящие broadcast/multicast пакеты,
отправляет их напрямую (unicast) на виртуальные адреса 10.10.0.x остальных
участников комнаты, а входящие от них пакеты «впрыскивает» в локальную сеть
как broadcast — игра видит лобби так, будто все компьютеры стоят в одном
свитче.

Ключевые решения (без привязки к конкретным играм):

  * перехватываются ВСЕ UDP-broadcast/multicast пакеты, а не только порты из
    списка: список ``DEFAULT_PORTS`` нужен лишь для запасного bind-режима и
    для статистики. Исключаются заведомо служебные порты (NetBIOS, SSDP,
    mDNS, LLMNR, DHCP, WSD), чтобы не забивать канал;
  * raw-сниффер создаётся на КАЖДОМ локальном IPv4 (и на 0.0.0.0 как
    резерв): привязка к одному адресу (например, к виртуальному 10.10.0.1)
    видит только этот адрес, и broadcast физической сети теряется;
  * инжект идёт на подсетевой broadcast каждого физического адаптера
    (192.168.x.255 и т.п.), а не только на 255.255.255.255: маршрут по
    умолчанию при наличии туннеля/виртуальной сети/нескольких адаптеров может
    увести пакет не в ту сеть;
  * крупные датаграммы (>1150 байт) режутся на чанки GDS2 и собираются на
    приёмнике: WireGuard не фрагментирует IP-пакеты, иначе большой анонс
    лобби просто теряется;
  * служебный пакет дублируется на широковещательный адрес виртуальной
    подсети 10.10.0.255 — доставка не зависит от точности списка пиров.

Режимы:
  * raw (основной) — SOCK_RAW/IPPROTO_UDP с RCVALL: пакеты читаются без занятия
    игрового порта, инжект идёт пакетом с IP-заголовком (IP_HDRINCL). Нужны
    права администратора — их даёт сборка с флагом --uac-admin;
  * bind (запасной) — слушатели на самих игровых портах через SO_REUSEADDR.
    Работает не со всеми играми: часть занимает порт монопольно.

Обмен между участниками идёт по служебному UDP-порту RELAY_PORT поверх
виртуальной сети 10.10.0.0/24, поэтому проброс на роутере не нужен.
"""

from __future__ import annotations

import os
import re
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# Виртуальная подсеть GarnyDS: хост 10.10.0.1, участники 10.10.0.2 и далее.
LAN_PREFIX = "10.10.0"
VIRTUAL_IP_RE = re.compile(r"^10\.10\.0\.\d{1,3}$")
IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# Адреса, негодные для relay и broadcast: loopback, APIPA (169.254/16) и
# подменные адреса TUN-клиентов VPN (198.18.0.0/15 — Happ, Xray, sing-box).
SKIP_IP_PREFIXES = ("127.", "169.254.", "198.18.", "198.19.")

# Служебный порт обмена «широковещательными» payload'ами между участниками.
RELAY_PORT = 8099
# Метка пакета обмена: защищает от случайного чужого трафика на этом порту.
PACKET_MAGIC = b"GDS1"
# Метка чанка большого пакета: GDS2 + id(6) + index(2) + total(2) + порты(4).
CHUNK_MAGIC = b"GDS2"
CHUNK_ID_SIZE = 6
CHUNK_HEADER_SIZE = len(CHUNK_MAGIC) + CHUNK_ID_SIZE + 8
# Сколько байт payload кладём в один чанк (с запасом под MTU туннеля 1420).
CHUNK_MAX_PAYLOAD = 1150
# Больше этого датаграмму не режем и не пересылаем (защита от мусора).
MAX_DATAGRAM = 32768
# Сколько секунд ждём недостающие чанки одного пакета.
CHUNK_TTL = 3.0
# Максимум одновременных сборок (игры шлют немного крупных пакетов).
CHUNK_SLOTS = 16

# Типовые порты LAN-поиска игр (приоритет для bind-режима и статистики).
# В raw-режиме перехватываются любые порты, кроме IGNORED_PORTS.
DEFAULT_PORTS: Sequence[int] = (
    27015, 27016, 27017, 27018, 27019, 27020,  # Source / Steam (L4D2, CS)
    27005, 26900, 26901,                        # Steam client / Arma
    27900, 27901, 29900,                        # Steam master / GameSpy (BF2)
    16567,                                      # Battlefield 2 (game port)
    10308,                                      # Battlefield 1942
    6112, 6113,                                 # Blizzard (Diablo II, WC3)
    4000,                                       # Warcraft III / Heroes
    7777, 7778,                                 # Unreal / UT
    8888,                                       # Command & Conquer
    6000,                                       # StarCraft
    26000, 25000, 21000,                        # Serious Sam, Cossacks
    15000, 13500, 11000,                        # разные RTS
    9999, 9000, 5555, 5000, 4300,               # Heroes, Stronghold
    2345, 2302,                                 # Halo, ArmA
    12345, 2456, 25565,                         # Minecraft (LAN)
    1998, 1999, 34197,                          # Factorio и др.
)

# Служебный шум ОС: эти порты не пересылаем даже в режиме «все порты».
IGNORED_PORTS = frozenset(
    {
        67, 68,       # DHCP
        123,          # NTP
        137, 138, 139,  # NetBIOS
        161, 162,     # SNMP
        445,          # SMB
        631,          # IPP
        1900, 1901,   # SSDP / UPnP
        3702,         # WS-Discovery
        5353, 5355,   # mDNS / LLMNR
        8099,         # наш служебный канал
    }
)

MAX_PENDING = 2048
MAX_SOURCE_STATS = 24
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_TARGETS_LOCK = threading.Lock()
_TARGETS_CACHE: Tuple[float, List[str]] = (0.0, [])


def env_ports() -> List[int]:
    """Порты из GARNYDS_UDP_PORTS (через запятую) поверх списка по умолчанию."""
    ports = list(DEFAULT_PORTS)
    raw = str(os.environ.get("GARNYDS_UDP_PORTS") or "").strip()
    if raw:
        for chunk in raw.replace(";", ",").split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                port = int(chunk)
                if 0 < port < 65536 and port not in ports:
                    ports.append(port)
    return ports


def internet_checksum(data: bytes) -> int:
    """Контрольная сумма IP-заголовка (RFC 1071)."""
    if len(data) % 2:
        data += b"\x00"
    total = 0
    for index in range(0, len(data), 2):
        total += (data[index] << 8) + data[index + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def build_udp_packet(
    src_ip: str, dst_ip: str, src_port: int, dst_port: int, payload: bytes
) -> bytes:
    """Собирает IPv4 + UDP пакет для инжекта через IP_HDRINCL."""
    udp_length = 8 + len(payload)
    udp_header = struct.pack(
        "!HHHH", int(src_port) & 0xFFFF, int(dst_port) & 0xFFFF, udp_length, 0
    )
    total_length = 20 + udp_length
    src_bytes = socket.inet_aton(src_ip)
    dst_bytes = socket.inet_aton(dst_ip)
    base = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total_length,
        0,
        0,
        64,
        socket.IPPROTO_UDP,
        0,
        src_bytes,
        dst_bytes,
    )
    header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total_length,
        int(time.time() * 1000) & 0xFFFF,
        0,
        64,
        socket.IPPROTO_UDP,
        internet_checksum(base),
        src_bytes,
        dst_bytes,
    )
    return header + udp_header + payload


def parse_udp_packet(packet: bytes) -> Optional[Dict[str, object]]:
    """Разбирает IPv4-пакет и возвращает поля UDP или None."""
    if len(packet) < 20:
        return None
    if packet[0] >> 4 != 4:
        return None
    ihl = (packet[0] & 0x0F) * 4
    if ihl < 20 or len(packet) < ihl + 8:
        return None
    if packet[9] != socket.IPPROTO_UDP:
        return None
    sport, dport, length = struct.unpack("!HHH", packet[ihl : ihl + 6])
    end = ihl + max(8, min(length, len(packet) - ihl))
    return {
        "src": socket.inet_ntoa(packet[12:16]),
        "dst": socket.inet_ntoa(packet[16:20]),
        "sport": sport,
        "dport": dport,
        "data": packet[ihl + 8 : end],
    }


def is_broadcast(dst_ip: str) -> bool:
    """255.255.255.255 или широковещательный адрес подсети (x.x.x.255)."""
    if not dst_ip:
        return False
    return dst_ip == "255.255.255.255" or dst_ip.endswith(".255")


def is_multicast(dst_ip: str) -> bool:
    """True для multicast-адреса 224.0.0.0/4 (часть игр ищет лобби так)."""
    text = str(dst_ip or "").strip()
    if not text:
        return False
    try:
        first = int(text.split(".", 1)[0])
    except (TypeError, ValueError):
        return False
    return 224 <= first <= 239


def is_virtual_ip(ip: str) -> bool:
    """True для адреса виртуальной сети GarnyDS (10.10.0.x)."""
    return bool(VIRTUAL_IP_RE.match(str(ip or "").strip()))


def is_netmask(value: str) -> bool:
    """True, если строка похожа на маску подсети (единицы идут подряд)."""
    try:
        packed = struct.unpack("!I", socket.inet_aton(str(value or "")))[0]
    except OSError:
        return False
    if packed == 0:
        return False
    inverted = (~packed) & 0xFFFFFFFF
    return (inverted & (inverted + 1)) == 0


def parse_ipconfig(text: str) -> List[Dict[str, str]]:
    """Пары «адрес — маска» из вывода ipconfig (русский и английский).

    Опираемся только на IPv4-литералы и двоеточие: подписи локализованы, но
    после двоеточия всегда значение, а маска идёт сразу за адресом.
    """
    pairs: List[Dict[str, str]] = []
    lines = [str(line or "").strip() for line in str(text or "").splitlines()]
    for index, line in enumerate(lines):
        values = IPV4_RE.findall(line)
        if len(values) != 1 or ":" not in line:
            continue
        address = values[0]
        if address.startswith(("127.", "0.", "255.")):
            continue
        for probe in lines[index + 1 : index + 4]:
            probe_values = IPV4_RE.findall(probe)
            if len(probe_values) == 1 and is_netmask(probe_values[0]):
                pairs.append({"ip": address, "mask": probe_values[0]})
                break
    return pairs


def subnet_broadcast(ip: str, mask: str) -> str:
    """Широковещательный адрес подсети для пары ip/маска ("" при ошибке)."""
    try:
        ip_int = struct.unpack("!I", socket.inet_aton(str(ip or "")))[0]
        mask_int = struct.unpack("!I", socket.inet_aton(str(mask or "")))[0]
    except OSError:
        return ""
    if mask_int == 0:
        return ""
    value = (ip_int & mask_int) | ((~mask_int) & 0xFFFFFFFF)
    return socket.inet_ntoa(struct.pack("!I", value))


def _ipconfig_text() -> str:
    """Текст ipconfig; пустая строка, если команда недоступна."""
    if os.name != "nt":
        return ""
    try:
        result = subprocess.run(
            ["ipconfig"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    # Вывод ipconfig в OEM-кодировке; IPv4-литералы от неё не зависят.
    return result.stdout.decode("latin-1", "replace") if result.stdout else ""


def local_ipv4_addresses(refresh: bool = False) -> List[str]:
    """Все IPv4 машины, кроме loopback, APIPA и адресов виртуальной сети."""
    result: List[str] = []
    for pair in parse_ipconfig(_ipconfig_text()):
        address = pair["ip"]
        if is_virtual_ip(address) or address.startswith(SKIP_IP_PREFIXES):
            continue
        if address not in result:
            result.append(address)
    if not result:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                address = str(info[4][0])
                if address.startswith(SKIP_IP_PREFIXES) or is_virtual_ip(address):
                    continue
                if address not in result:
                    result.append(address)
        except OSError:
            pass
    return result


def broadcast_targets(refresh: bool = False) -> List[str]:
    """Куда инжектить broadcast: подсети всех физических адаптеров + global.

    Результат кэшируется на 30 секунд: ipconfig вызывается из горячего пути
    только при смене сети, а не на каждый пакет.
    """
    global _TARGETS_CACHE
    with _TARGETS_LOCK:
        stamp, cached = _TARGETS_CACHE
        if not refresh and cached and time.time() - stamp < 30.0:
            return list(cached)
    targets: List[str] = []
    for pair in parse_ipconfig(_ipconfig_text()):
        address = pair["ip"]
        mask = pair["mask"]
        if is_virtual_ip(address) or address.startswith(SKIP_IP_PREFIXES):
            continue
        target = subnet_broadcast(address, mask)
        if target and target != "255.255.255.255" and target not in targets:
            targets.append(target)
    targets.append("255.255.255.255")
    with _TARGETS_LOCK:
        _TARGETS_CACHE = (time.time(), list(targets))
    return targets


def pack_relay(port: int, source_port: int, data: bytes) -> bytes:
    """Служебный пакет обмена: MAGIC + port + source_port + payload."""
    return (
        PACKET_MAGIC
        + struct.pack("!HH", int(port) & 0xFFFF, int(source_port) & 0xFFFF)
        + data
    )


def unpack_relay(packet: bytes) -> Optional[Dict[str, object]]:
    """Разбирает служебный пакет GDS1 (None для чужого трафика)."""
    if len(packet) < len(PACKET_MAGIC) + 4 or not packet.startswith(PACKET_MAGIC):
        return None
    port, source_port = struct.unpack(
        "!HH", packet[len(PACKET_MAGIC) : len(PACKET_MAGIC) + 4]
    )
    data = packet[len(PACKET_MAGIC) + 4 :]
    if not data:
        return None
    return {"port": port, "sourcePort": source_port, "data": data}


def pack_chunks(port: int, source_port: int, data: bytes) -> List[bytes]:
    """Режет датаграмму на чанки GDS2 (один пакет GDS1, если она мелкая)."""
    payload = bytes(data or b"")
    if len(payload) <= CHUNK_MAX_PAYLOAD:
        return [pack_relay(port, source_port, payload)]
    ident = struct.pack("!I", int(time.time() * 1000) & 0xFFFFFFFF) + os.urandom(2)
    total = (len(payload) + CHUNK_MAX_PAYLOAD - 1) // CHUNK_MAX_PAYLOAD
    if total > 0xFFFF:
        return []
    result: List[bytes] = []
    for index in range(total):
        piece = payload[index * CHUNK_MAX_PAYLOAD : (index + 1) * CHUNK_MAX_PAYLOAD]
        result.append(
            CHUNK_MAGIC
            + ident
            + struct.pack(
                "!HHHH", index, total, int(port) & 0xFFFF, int(source_port) & 0xFFFF
            )
            + piece
        )
    return result


def unpack_chunk(packet: bytes) -> Optional[Dict[str, object]]:
    """Разбирает чанк GDS2 (None, если это не чанк)."""
    if len(packet) < CHUNK_HEADER_SIZE or not packet.startswith(CHUNK_MAGIC):
        return None
    offset = len(CHUNK_MAGIC)
    ident = bytes(packet[offset : offset + CHUNK_ID_SIZE])
    index, total, port, source_port = struct.unpack(
        "!HHHH", packet[offset + CHUNK_ID_SIZE : CHUNK_HEADER_SIZE]
    )
    data = packet[CHUNK_HEADER_SIZE:]
    if total <= 0 or index >= total:
        return None
    return {
        "id": ident,
        "index": index,
        "total": total,
        "port": port,
        "sourcePort": source_port,
        "data": data,
    }


class UdpBroadcastRelay:
    """Дублирует LAN-broadcast участникам виртуальной сети и инжектит ответы."""

    def __init__(
        self,
        ports: Optional[Iterable[int]] = None,
        peers: Optional[Callable[[], List[str]]] = None,
        bind_ip: str = "0.0.0.0",
        relay_port: int = RELAY_PORT,
        allow_bind_fallback: bool = True,
        log: Optional[Callable[[str], None]] = None,
        capture_all: bool = True,
        transit: Optional[Callable[[], bool]] = None,
        redundant_inject: bool = False,
    ) -> None:
        self._ports = [
            int(port)
            for port in (ports if ports is not None else env_ports())
            if 0 < int(port) < 65536
        ]
        self._peer_provider = peers
        # Кто пересылает принятое дальше: только узел, которому это разрешено
        # (хост). Иначе каждый участник дублировал бы пакеты по кругу.
        self._transit_provider = transit
        # Дублировать локальный впрыск обычным broadcast с реального адреса:
        # спасает, если Windows отбросил пакет с «чужим» src. По умолчанию
        # выключено, чтобы в списке лобби не появлялся лишний сервер с нашим
        # собственным адресом; включается GARNYDS_UDP_REINJECT=1.
        self._redundant_inject = bool(redundant_inject) or (
            str(os.environ.get("GARNYDS_UDP_REINJECT") or "").strip() == "1"
        )
        self._bind_ip = bind_ip
        self._relay_port = int(relay_port)
        self._allow_bind_fallback = bool(allow_bind_fallback)
        # capture_all=True: в raw-режиме берём любые порты, а не только список.
        self._capture_all = bool(capture_all)
        self._log = log
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._channel: Optional[socket.socket] = None
        self._sniffers: List[socket.socket] = []
        self._injector: Optional[socket.socket] = None
        self._listeners: List[socket.socket] = []
        self._seen: Dict[bytes, float] = {}
        self._chunks: Dict[bytes, Dict[str, Any]] = {}
        self._sources: Dict[int, int] = {}
        self._targets: List[str] = []
        self._mode = ""
        self._running = False
        self._error = ""
        self._last_note = 0.0
        self._stats = {
            "captured": 0,
            "forwarded": 0,
            "received": 0,
            "injected": 0,
            "reinjected": 0,
            "transited": 0,
            "dropped": 0,
            "chunked": 0,
            "errors": 0,
            "noPeers": 0,
        }

    # ------------------------------------------------------------ состояние
    @property
    def running(self) -> bool:
        return self._running

    def stats(self) -> Dict[str, object]:
        with self._lock:
            data = dict(self._stats)
            sources = dict(self._sources)
            targets = list(self._targets)
        data["mode"] = self._mode
        data["running"] = self._running
        data["ports"] = len(self._ports)
        data["error"] = self._error
        data["sources"] = sources
        data["broadcastTargets"] = targets
        # Адреса, по которым реально рассылаются пакеты: без них в интерфейсе
        # нельзя отличить «хост не отправил» от «гость не впрыснул».
        data["peers"] = self.peers_now()
        data["reinject"] = bool(self._redundant_inject)
        data["transitAllowed"] = self._transit_allowed()
        return data

    def peers_now(self) -> List[str]:
        if self._peer_provider is None:
            return []
        try:
            values = self._peer_provider() or []
        except Exception:
            return []
        result: List[str] = []
        for value in values:
            ip = str(value or "").strip()
            if ip and ip not in result:
                result.append(ip)
        return result

    def _transit_allowed(self) -> bool:
        """Разрешено ли этому узлу пересылать принятое дальше (хост — да)."""
        if self._transit_provider is None:
            return False
        try:
            return bool(self._transit_provider())
        except Exception:
            return False

    def _log_note(self, message: str, interval: float = 10.0) -> None:
        """Пишет в лог не чаще, чем раз в interval секунд (диагностика)."""
        now = time.time()
        if now - self._last_note < float(interval):
            return
        self._last_note = now
        self._log_line(message)

    # --------------------------------------------------------------- запуск
    def start(self) -> Dict[str, object]:
        """Поднимает приём служебного порта и перехват broadcast-пакетов."""
        with self._lock:
            if self._running:
                return self.stats()
            self._stop.clear()
            self._error = ""
            try:
                self._channel = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._channel.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self._channel.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                self._channel.bind((self._bind_ip, self._relay_port))
                self._channel.settimeout(0.5)
            except OSError as exc:
                self._channel = None
                self._error = (
                    "не удалось занять служебный UDP-порт %d: %s"
                    % (self._relay_port, exc)
                )
                self._log_line(self._error)
                return self.stats()

            self._running = True
            self._targets = broadcast_targets()
            self._spawn(self._channel_loop, "GarnyDS-UdpChannel")

            raw_ok = self._start_raw_capture()
            if not raw_ok and self._allow_bind_fallback:
                self._start_port_listeners()
            elif not raw_ok:
                self._error = "нет прав на raw-сокет (нужен запуск от администратора)"
                self._log_line(self._error)
            return self.stats()

    def _spawn(self, target: Callable[..., None], name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _log_line(self, message: str) -> None:
        if self._log is not None:
            try:
                self._log(message)
            except Exception:
                pass

    # -------------------------------------------------------- raw-перехват
    def _sniffer_addresses(self) -> List[str]:
        """Адреса для снифферов: все локальные IPv4 (0.0.0.0 как резерв)."""
        addresses = local_ipv4_addresses()
        return addresses or ["0.0.0.0"]

    def _start_raw_capture(self) -> bool:
        """Создаёт сниффер на КАЖДОМ локальном адресе и один инжектор."""
        if os.name != "nt":
            return False
        rcvall = getattr(socket, "SIO_RCVALL", None)
        if rcvall is None:
            return False
        try:
            injector = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_UDP)
            injector.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            injector.setsockopt(socket.IPPROTO_IP, socket.IP_HDRINCL, 1)
            injector.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError as exc:
            self._log_line("UDP-ретранслятор: raw-инжект недоступен (%s)" % exc)
            return False
        started = 0
        for address in self._sniffer_addresses():
            try:
                sniffer = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_UDP)
                sniffer.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sniffer.bind((address, 0))
                sniffer.ioctl(rcvall, 1)  # RCVALL_ON — весь IP-трафик адреса
                sniffer.settimeout(0.5)
            except OSError as exc:
                self._log_line(
                    "UDP-ретранслятор: сниффер на %s недоступен (%s)" % (address, exc)
                )
                continue
            self._sniffers.append(sniffer)
            self._spawn(lambda sock=sniffer: self._raw_loop(sock), "GarnyDS-UdpSniffer")
            started += 1
        if not started:
            try:
                injector.close()
            except OSError:
                pass
            return False
        self._injector = injector
        self._mode = "raw"
        self._log_line(
            "UDP-ретранслятор: raw-перехват на %d адрес(ах), инжект в %s"
            % (started, ", ".join(self._targets) or "-")
        )
        return True

    def _allow_port(self, port: int) -> bool:
        """Порт пересылаем? В режиме «все порты» фильтр только служебный."""
        if port in IGNORED_PORTS or port == self._relay_port:
            return False
        if self._capture_all:
            return True
        return port in self._ports

    def _count_source(self, port: int) -> None:
        """Статистика: какие порты реально ловятся (для диагностики)."""
        with self._lock:
            if port in self._sources:
                self._sources[port] += 1
                return
            if len(self._sources) < MAX_SOURCE_STATS:
                self._sources[port] = 1

    def _raw_loop(self, sock: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                packet, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = parse_udp_packet(packet)
            if not parsed:
                continue
            dport = int(parsed["dport"])
            src_ip = str(parsed["src"])
            dst_ip = str(parsed["dst"])
            data = bytes(parsed["data"] or b"")
            if not data or len(data) > MAX_DATAGRAM:
                continue
            if dport == self._relay_port:
                continue
            if not (is_broadcast(dst_ip) or is_multicast(dst_ip)):
                continue
            if is_virtual_ip(src_ip):
                # Наш же инжект из виртуальной сети: повторно не рассылаем.
                continue
            if not self._allow_port(dport):
                continue
            self._count_source(dport)
            self._forward(int(parsed["sport"]), dport, data)

    # ----------------------------------------------- запасной режим: порты
    def _start_port_listeners(self) -> None:
        started = 0
        for port in self._ports:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((self._bind_ip, port))
                sock.settimeout(0.5)
            except OSError:
                continue
            self._listeners.append(sock)
            self._spawn(
                lambda s=sock, p=port: self._listener_loop(s, p),
                "GarnyDS-UdpBind%d" % port,
            )
            started += 1
        self._mode = "bind" if started else ""
        if started:
            self._log_line("UDP-ретранслятор: режим SO_REUSEADDR, портов %d" % started)
        else:
            self._error = "не удалось ни перехватить broadcast, ни занять игровые порты"
            self._log_line(self._error)

    def _listener_loop(self, sock: socket.socket, port: int) -> None:
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            src_ip = str(addr[0])
            if not data or len(data) > MAX_DATAGRAM:
                continue
            self._count_source(port)
            if is_virtual_ip(src_ip) or src_ip in self.peers_now():
                self._inject_local(port, port, data, src_ip)
            else:
                self._forward(port, port, data)
    # ------------------------------------------------------------ транспорт
    def _fresh(self, digest: bytes) -> bool:
        """True, если такой пакет не встречался последние 1.5 секунды."""
        now = time.time()
        with self._lock:
            if len(self._seen) > MAX_PENDING:
                for key, stamp in list(self._seen.items()):
                    if now - stamp > 5:
                        self._seen.pop(key, None)
            last = self._seen.get(digest)
            if last is not None and now - last < 1.5:
                return False
            self._seen[digest] = now
            return True

    def _relay_targets(self, peers: Sequence[str]) -> List[str]:
        """Куда отправить служебный пакет: адреса участников + 10.10.0.255."""
        targets: List[str] = []
        for ip in peers:
            text = str(ip or "").strip()
            if text and text not in targets:
                targets.append(text)
        virtual_broadcast = "%s.255" % LAN_PREFIX
        if virtual_broadcast not in targets:
            targets.append(virtual_broadcast)
        return targets

    def _forward(self, source_port: int, port: int, data: bytes) -> None:
        peers = self.peers_now()
        digest = b"%d|%d|" % (port, source_port) + data[:64]
        if not self._fresh(digest):
            return
        with self._lock:
            self._stats["captured"] += 1
        if self._channel is None:
            with self._lock:
                self._stats["dropped"] += 1
            return
        payloads = pack_chunks(port, source_port, data)
        if not payloads:
            with self._lock:
                self._stats["dropped"] += 1
            return
        if len(payloads) > 1 or payloads[0][:4] == CHUNK_MAGIC:
            with self._lock:
                self._stats["chunked"] += 1
        if not peers:
            # Раньше пакет просто выбрасывался, и лобби хоста не уходило никому.
            # Теперь broadcast всё равно уходит на 10.10.0.255, а причина видна
            # в журнале: участники ещё не прислали свои виртуальные адреса.
            with self._lock:
                self._stats["noPeers"] += 1
            self._log_note(
                "UDP-ретранслятор: нет известных адресов участников — "
                "broadcast уходит только на %s.255" % LAN_PREFIX
            )
        for ip in self._relay_targets(peers):
            for payload in payloads:
                try:
                    self._channel.sendto(payload, (ip, self._relay_port))
                    with self._lock:
                        self._stats["forwarded"] += 1
                except OSError:
                    with self._lock:
                        self._stats["errors"] += 1

    def _relay_transit(
        self, port: int, source_port: int, data: bytes, peer_ip: str
    ) -> None:
        """Пересылает принятую датаграмму остальным участникам комнаты.

        Топология «звезда» требует транзита: пакет гостя А, принятый хостом,
        иначе не дойдёт до гостя Б. Плюс это страхует доставку, когда пакет
        хоста не удалось впрыснуть в локальную сеть (например, он ушёл, но
        был отброшен). Транзит разрешён только узлу-хосту, чтобы датаграммы
        не ходили по кругу.
        """
        if self._channel is None or not self._transit_allowed():
            return
        if not (0 < int(port) < 65536) or not data:
            return
        peers = [ip for ip in self.peers_now() if ip != str(peer_ip or "").strip()]
        if not peers:
            return
        payloads = pack_chunks(int(port), int(source_port), data)
        if not payloads:
            return
        for ip in self._relay_targets(peers):
            for payload in payloads:
                try:
                    self._channel.sendto(payload, (ip, self._relay_port))
                    with self._lock:
                        self._stats["transited"] += 1
                except OSError:
                    with self._lock:
                        self._stats["errors"] += 1

    def _collect_chunk(self, chunk: Dict[str, object]) -> Optional[Dict[str, object]]:
        """Собирает чанки одного пакета; готовую датаграмму или None."""
        ident = bytes(chunk["id"])
        total = int(chunk["total"])
        index = int(chunk["index"])
        now = time.time()
        with self._lock:
            for key, value in list(self._chunks.items()):
                if now - float(value.get("stamp", 0.0)) > CHUNK_TTL:
                    self._chunks.pop(key, None)
            slot = self._chunks.get(ident)
            if slot is None:
                if len(self._chunks) >= CHUNK_SLOTS:
                    oldest = min(
                        self._chunks.items(), key=lambda item: float(item[1].get("stamp", 0.0))
                    )[0]
                    self._chunks.pop(oldest, None)
                slot = {
                    "stamp": now,
                    "total": total,
                    "port": int(chunk["port"]),
                    "sourcePort": int(chunk["sourcePort"]),
                    "parts": {},
                }
                self._chunks[ident] = slot
            slot["stamp"] = now
            slot["total"] = total
            parts: Dict[int, bytes] = slot["parts"]
            parts[index] = bytes(chunk["data"])
            if len(parts) < total:
                return None
            data = b"".join(parts[order] for order in sorted(parts))
            self._chunks.pop(ident, None)
            return {
                "port": int(slot["port"]),
                "sourcePort": int(slot["sourcePort"]),
                "data": data,
            }

    def _channel_loop(self) -> None:
        while not self._stop.is_set() and self._channel is not None:
            try:
                packet, addr = self._channel.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            peer_ip = str(addr[0])
            parsed = unpack_relay(packet)
            if parsed is not None:
                data = bytes(parsed["data"])
                digest = (
                    b"r%s|%d|%d|" % (peer_ip.encode("ascii", "replace"), int(parsed["port"]), int(parsed["sourcePort"]))
                    + data[:64]
                )
                if not self._fresh(digest):
                    continue
                with self._lock:
                    self._stats["received"] += 1
                self._inject_local(
                    int(parsed["port"]),
                    int(parsed["sourcePort"]),
                    data,
                    peer_ip,
                )
                # Транзит: то, что пришло хосту от одного участника, должно
                # дойти до остальных (в звезде гости друг друга не видят).
                self._relay_transit(
                    int(parsed["port"]),
                    int(parsed["sourcePort"]),
                    data,
                    peer_ip,
                )
                continue
            chunk = unpack_chunk(packet)
            if chunk is None:
                continue
            assembled = self._collect_chunk(chunk)
            if assembled is None:
                continue
            with self._lock:
                self._stats["received"] += 1
            self._inject_local(
                int(assembled["port"]),
                int(assembled["sourcePort"]),
                bytes(assembled["data"]),
                peer_ip,
            )
            self._relay_transit(
                int(assembled["port"]),
                int(assembled["sourcePort"]),
                bytes(assembled["data"]),
                peer_ip,
            )
    # --------------------------------------------------------------- инжект
    def _broadcast_plain(self, targets: Sequence[str], port: int, data: bytes) -> bool:
        """Резервный впрыск: обычный broadcast и петля на свой же компьютер.

        Пакет уходит с реального адреса компьютера, поэтому годится как
        страховка, когда raw-пакет с виртуальным src система отбросила.
        """
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                for target in targets:
                    sock.sendto(data, (target, port))
                sock.sendto(data, ("127.0.0.1", port))
            finally:
                sock.close()
            return True
        except OSError:
            return False

    def _inject_local(
        self, port: int, source_port: int, data: bytes, peer_ip: str
    ) -> None:
        """Отправляет пакет broadcast во все локальные подсети от имени участника."""
        if not (0 < port < 65536) or not data:
            return
        src_ip = peer_ip if is_virtual_ip(peer_ip) else "%s.1" % LAN_PREFIX
        sport = int(source_port) if 0 < int(source_port) < 65536 else int(port)
        # Список целей обновляется из кэша ipconfig (пересчёт не чаще 30 с):
        # при смене сети (Wi-Fi → Ethernet) инжект идёт в актуальный broadcast.
        self._targets = broadcast_targets()
        targets = list(self._targets) or ["255.255.255.255"]
        if self._injector is not None:
            sent = 0
            for target in targets:
                packet = build_udp_packet(src_ip, target, sport, port, data)
                try:
                    self._injector.sendto(packet, (target, port))
                    sent += 1
                except OSError:
                    continue
            if sent:
                with self._lock:
                    self._stats["injected"] += 1
                if not self._redundant_inject:
                    return
                # Повтор обычным broadcast: sendto возвращает «успех» даже
                # тогда, когда Windows молча отбрасывает пакет с чужим src.
                if self._broadcast_plain(targets, port, data):
                    with self._lock:
                        self._stats["reinjected"] += 1
                return
            with self._lock:
                self._stats["errors"] += 1
            self._log_note(
                "UDP-ретранслятор: raw-инжект не сработал, "
                "использую обычный broadcast"
            )
        if self._broadcast_plain(targets, port, data):
            with self._lock:
                self._stats["injected"] += 1
        else:
            with self._lock:
                self._stats["errors"] += 1

    # --------------------------------------------------------------- стоп
    def stop(self) -> Dict[str, object]:
        """Останавливает потоки и освобождает все сокеты (идемпотентно)."""
        with self._lock:
            was_running = self._running
            self._running = False
        self._stop.set()
        sockets = [self._channel, self._injector, *self._sniffers, *self._listeners]
        for sock in sockets:
            if sock is None:
                continue
            try:
                sock.close()
            except OSError:
                pass
        self._channel = None
        self._injector = None
        self._sniffers = []
        self._listeners = []
        for thread in self._threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.5)
        self._threads = []
        with self._lock:
            self._chunks.clear()
            self._stats["running"] = False
            snapshot = dict(self._stats)
            sources = dict(self._sources)
            targets = list(self._targets)
        snapshot["stopped"] = was_running
        snapshot["mode"] = self._mode
        snapshot["ports"] = len(self._ports)
        snapshot["error"] = self._error
        snapshot["sources"] = sources
        snapshot["broadcastTargets"] = targets
        return snapshot






