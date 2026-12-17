"""Матричная проверка автопроброса портов на «разных» роутерах.

Запуск: python tools/upnp_matrix_check.py
Отчёт:  tools/upnp_matrix_report.txt

Поднимает на 127.0.0.1 несколько фальшивых IGD-устройств (HTTP + SOAP) и
фальшивый NAT-PMP/PCP-сервер (UDP), затем проверяет, что upnp_helper
открывает порт на роутерах с разным поведением:

  * обычный IGD v1 принимает AddPortMapping;
  * строгий роутер отвечает 501 на «полный» набор аргументов;
  * роутер принимает только AddAnyPortMapping (IGD v2);
  * таблица проброса переполнена (501) — помогает очистка своих правил;
  * первое найденное устройство «мёртвое», второе рабочее;
  * внешний порт занят чужим правилом — открывается резервный внешний порт;
  * роутер без UPnP, но с NAT-PMP (5351/UDP) или с PCP;
  * нет ни UPnP, ни NAT-PMP/PCP — понятное сообщение пользователю;
  * роутер принимает правило, но не подтверждает его;
  * очистка удаляет только правила с описанием GarnyDS.

Все адреса в тесте локальные (127.0.0.1) или тестовые (93.184.216.34,
192.168.0.50): настоящий роутер и интернет не используются.
"""

from __future__ import annotations

import faulthandler
import re
import socket
import struct
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import natpmp  # noqa: E402
import upnp_helper  # noqa: E402

REPORT = ROOT / "tools" / "upnp_matrix_report.txt"
PUBLIC_IP = "93.184.216.34"
LOCAL_IP = "192.168.0.50"
# Адрес чужого устройства в этой же сети: его правило занимает порт комнаты.
FOREIGN_IP = "192.168.0.210"

lines: List[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        # Консоль Windows может не знать отдельных символов: тест не должен падать.
        print(message.encode("utf-8", "replace").decode("cp1251", "replace"), flush=True)
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def fault_xml(code: str, text: str) -> str:
    return (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
        "<s:Body><s:Fault><faultcode>s:Client</faultcode>"
        "<faultstring>UPnPError</faultstring><detail>"
        '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0">'
        "<errorCode>%s</errorCode><errorDescription>%s</errorDescription>"
        "</UPnPError></detail></s:Fault></s:Body></s:Envelope>" % (code, text)
    )


def ok_xml(action: str, service_type: str, inner: str = "") -> str:
    return (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
        "<s:Body>"
        '<u:%sResponse xmlns:u="%s">%s</u:%sResponse>'
        "</s:Body></s:Envelope>" % (action, service_type, inner, action)
    )


class FakeIgd:
    """Фальшивый IGD-роутер с настраиваемым поведением."""

    def __init__(
        self,
        name: str = "Fake Router",
        service_types: Optional[List[str]] = None,
        reject_full: bool = False,
        any_port_only: bool = False,
        dead: bool = False,
        liar: bool = False,
        limit: int = 0,
        stale_rules: int = 0,
        conflict_foreign: bool = False,
    ) -> None:
        self.name = name
        self.service_types = service_types or [
            "urn:schemas-upnp-org:service:WANIPConnection:1"
        ]
        self.reject_full = reject_full
        self.any_port_only = any_port_only
        self.dead = dead
        self.liar = liar
        self.limit = limit
        self.mappings: Dict[Tuple[str, int], Dict[str, Any]] = {}
        for index in range(stale_rules):
            self.mappings[("TCP", 41000 + index)] = {
                "internalClient": LOCAL_IP,
                "internalPort": 41000 + index,
                "description": "GarnyDS-%d" % (41000 + index),
                "enabled": True,
            }
        if conflict_foreign:
            # Порт комнаты уже занят правилом другого устройства в этой сети.
            self.mappings[("TCP", 8000)] = {
                "internalClient": FOREIGN_IP,
                "internalPort": 8000,
                "description": "other-device",
                "enabled": True,
            }
        self.calls: List[str] = []
        self.server: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None
        self.port = 0

    # ---------------------------------------------------------------- запуск
    def start(self) -> "FakeIgd":
        router = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                return

            def _send(self, status: int, body: str) -> None:
                payload = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", 'text/xml; charset="utf-8"')
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = True

            def do_GET(self) -> None:  # noqa: N802 - API BaseHTTPRequestHandler
                self._send(200, router.description_xml())

            def do_POST(self) -> None:  # noqa: N802 - API BaseHTTPRequestHandler
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                action = ""
                match = re.search(r"<u:(\w+)", body)
                if match:
                    action = match.group(1)
                args: Dict[str, str] = {}
                for name, value in re.findall(r"<(?:u:)?(\w+)>([^<]*)<", body):
                    args.setdefault(name, value)
                status, reply = router.handle(action, args)
                self._send(status, reply)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        # Без этого server_close() ждёт keep-alive соединения и тест виснет.
        server.block_on_close = False
        self.port = int(server.server_address[1])
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        server = self.server
        if server is None:
            return
        self.server = None
        # shutdown() ждёт цикл serve_forever: запускаем его отдельным потоком,
        # чтобы тест не завис на «залипшем» соединении.
        waiter = threading.Thread(target=server.shutdown, daemon=True)
        waiter.start()
        waiter.join(3.0)
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ описание
    def description_xml(self) -> str:
        services = "".join(
            "<service>"
            "<serviceType>%s</serviceType>"
            "<controlURL>/ctl/IPConn</controlURL>"
            "<eventSubURL>/evt/IPConn</eventSubURL>"
            "<SCPDURL>/IPConn.xml</SCPDURL>"
            "</service>" % item
            for item in self.service_types
        )
        return (
            '<?xml version="1.0"?>'
            '<root xmlns="urn:schemas-upnp-org:device-1-0">'
            "<device><friendlyName>%s</friendlyName><deviceList><device>"
            "<serviceList>%s</serviceList>"
            "</device></deviceList></device></root>" % (self.name, services)
        )

    def gateway(self, service_type: Optional[str] = None) -> "upnp_helper.Gateway":
        """Готовый Gateway на этот фальшивый роутер."""
        return upnp_helper.Gateway(
            location="http://127.0.0.1:%d/rootDesc.xml" % self.port,
            host="127.0.0.1",
            control_url="http://127.0.0.1:%d/ctl/IPConn" % self.port,
            service_type=service_type or self.service_types[0],
            name=self.name,
        )

    # ---------------------------------------------------------------- SOAP
    def service_type(self) -> str:
        return self.service_types[0]

    @staticmethod
    def _entry_xml(entry: Dict[str, Any]) -> str:
        return (
            "<NewInternalPort>%d</NewInternalPort>"
            "<NewInternalClient>%s</NewInternalClient>"
            "<NewEnabled>%d</NewEnabled>"
            "<NewPortMappingDescription>%s</NewPortMappingDescription>"
            "<NewLeaseDuration>0</NewLeaseDuration>"
            % (
                int(entry.get("internalPort") or 0),
                entry.get("internalClient") or "",
                1 if entry.get("enabled", True) else 0,
                entry.get("description") or "",
            )
        )

    def _add(self, action: str, args: Dict[str, str], service: str) -> Tuple[int, str]:
        if self.any_port_only and action == "AddPortMapping":
            return 500, fault_xml("501", "ActionFailed")
        description = args.get("NewPortMappingDescription") or ""
        if self.reject_full and description:
            # Роутер не принимает описание правила — как часть прошивок.
            return 500, fault_xml("501", "ActionFailed")
        port = int(args.get("NewExternalPort") or 0)
        protocol = (args.get("NewProtocol") or "TCP").upper()
        key = (protocol, port)
        if self.limit and key not in self.mappings and len(self.mappings) >= self.limit:
            return 500, fault_xml("501", "ActionFailed")
        existing = self.mappings.get(key)
        current_client = args.get("NewInternalClient") or LOCAL_IP
        if (
            existing is not None
            and str(existing.get("internalClient") or "") not in ("", current_client)
        ):
            # Порт занят правилом другого устройства — как настоящий IGD.
            return 500, fault_xml("718", "ConflictInMappingEntry")
        self.mappings[key] = {
            "internalClient": args.get("NewInternalClient") or LOCAL_IP,
            "internalPort": int(args.get("NewInternalPort") or port),
            "description": description,
            "enabled": (args.get("NewEnabled") or "1") in ("1", "true"),
        }
        return 200, ok_xml(action, service)

    def handle(self, action: str, args: Dict[str, str]) -> Tuple[int, str]:
        self.calls.append(action)
        service = self.service_type()
        if self.dead:
            return 500, fault_xml("501", "ActionFailed")
        if action == "GetExternalIPAddress":
            return 200, ok_xml(
                action,
                service,
                "<NewExternalIPAddress>%s</NewExternalIPAddress>" % PUBLIC_IP,
            )
        if action in ("AddPortMapping", "AddAnyPortMapping"):
            return self._add(action, args, service)
        if action == "DeletePortMapping":
            key = (
                (args.get("NewProtocol") or "TCP").upper(),
                int(args.get("NewExternalPort") or 0),
            )
            if key not in self.mappings:
                return 500, fault_xml("714", "NoSuchEntryInArray")
            self.mappings.pop(key, None)
            return 200, ok_xml(action, service)
        if action == "GetSpecificPortMappingEntry":
            key = (
                (args.get("NewProtocol") or "TCP").upper(),
                int(args.get("NewExternalPort") or 0),
            )
            entry = self.mappings.get(key)
            if entry is None or self.liar:
                return 500, fault_xml("714", "NoSuchEntryInArray")
            return 200, ok_xml(action, service, self._entry_xml(entry))
        if action == "GetGenericPortMappingEntry":
            index = int(args.get("NewPortMappingIndex") or 0)
            items = list(self.mappings.items())
            if index >= len(items):
                return 500, fault_xml("714", "NoSuchEntryInArray")
            (protocol, port), entry = items[index]
            inner = self._entry_xml(entry) + (
                "<NewExternalPort>%d</NewExternalPort>"
                "<NewProtocol>%s</NewProtocol>" % (port, protocol)
            )
            return 200, ok_xml(action, service, inner)
        return 500, fault_xml("401", "InvalidAction")


class FakeNatPmp(threading.Thread):
    """Фальшивый роутер с NAT-PMP/PCP на 127.0.0.1 (UDP)."""

    def __init__(self, pcp: bool = False) -> None:
        super().__init__(daemon=True)
        self.pcp = pcp
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self.sock.bind(("127.0.0.1", 0))
        self.port = int(self.sock.getsockname()[1])
        self.mappings: Dict[Tuple[str, int], int] = {}
        self.stopped = threading.Event()
        self.requests: List[str] = []

    def run(self) -> None:
        self.sock.settimeout(0.2)
        while not self.stopped.is_set():
            try:
                data, address = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                reply = self.handle(data)
            except Exception:  # noqa: BLE001
                reply = None
            if reply:
                try:
                    self.sock.sendto(reply, address)
                except OSError:
                    pass

    def stop(self) -> None:
        self.stopped.set()
        try:
            self.sock.close()
        except OSError:
            pass

    @staticmethod
    def _epoch() -> int:
        return 120

    def _pcp_map(self, data: bytes) -> bytes:
        lifetime = struct.unpack("!I", data[4:8])[0]
        nonce = data[24:36]
        protocol = data[36]
        inner, _suggested = struct.unpack("!HH", data[40:44])
        proto = "TCP" if protocol == 6 else "UDP"
        external = inner
        if lifetime:
            self.mappings[(proto, inner)] = inner
        else:
            self.mappings.pop((proto, inner), None)
            external = 0
        return (
            struct.pack("!BBBBII", 2, data[1] | 0x80, 0, 0, lifetime, self._epoch())
            + b"\x00" * 12
            + nonce
            + struct.pack("!B3xHH", protocol, inner, external)
            + socket.inet_aton(PUBLIC_IP)
        )

    def handle(self, data: bytes) -> Optional[bytes]:
        if len(data) < 2:
            return None
        if data[0] == natpmp.PCP_VERSION:
            self.requests.append("pcp")
            if not self.pcp:
                # «Роутер не поддерживает PCP»: код результата 1.
                return (
                    struct.pack("!BBBBII", 2, data[1] | 0x80, 0, 1, 0, self._epoch())
                    + b"\x00" * 12
                )
            if data[1] == natpmp.PCP_OP_ANNOUNCE:
                return (
                    struct.pack("!BBBBII", 2, data[1] | 0x80, 0, 0, 0, self._epoch())
                    + b"\x00" * 12
                )
            return self._pcp_map(data)
        self.requests.append("natpmp")
        opcode = data[1]
        if opcode == natpmp.NATPMP_OP_EXTERNAL:
            return struct.pack("!BBHI", 0, 0x80, 0, self._epoch()) + socket.inet_aton(
                PUBLIC_IP
            )
        if opcode in (natpmp.NATPMP_OP_MAP_TCP, natpmp.NATPMP_OP_MAP_UDP):
            inner, _suggested, lifetime = struct.unpack("!HHI", data[4:12])
            proto = "TCP" if opcode == natpmp.NATPMP_OP_MAP_TCP else "UDP"
            if lifetime:
                self.mappings[(proto, inner)] = inner
                granted = min(int(lifetime), 3600)
                external = inner
            else:
                self.mappings.pop((proto, inner), None)
                granted = 0
                external = 0
            return struct.pack(
                "!BBHIHHI",
                0,
                opcode | 0x80,
                0,
                self._epoch(),
                inner,
                external,
                granted,
            )
        return struct.pack("!BBH", 0, opcode | 0x80, 5)


def _open_ports_direct(
    gateways: List["upnp_helper.Gateway"],
    ports: Tuple[int, ...] = (8000,),
    udp_ports: Tuple[int, ...] = (),
) -> Dict[str, Any]:
    """Одна попытка проброса через PortMapper (как в приложении)."""
    mapper = upnp_helper.PortMapper()
    return mapper.open_ports(
        list(ports),
        [LOCAL_IP],
        "GarnyDS room",
        timeout=1.0,
        udp_ports=list(udp_ports),
        gateways=list(gateways),
    )


def open_ports(
    gateways: List["upnp_helper.Gateway"],
    ports: Tuple[int, ...] = (8000,),
    udp_ports: Tuple[int, ...] = (),
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """Проброс в отдельном потоке: зависший сценарий не блокирует весь тест."""
    holder: Dict[str, Any] = {}

    def work() -> None:
        try:
            holder["result"] = _open_ports_direct(gateways, ports, udp_ports)
        except BaseException as exc:  # noqa: BLE001
            holder["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        report("ПРЕДУПРЕЖДЕНИЕ: проброс не ответил за %.0f c" % timeout)
        return {"ok": False, "message": "таймаут проверки", "timeout": True}
    if "error" in holder:
        raise holder["error"]
    return holder.get("result") or {}


def use_fake_natpmp(port: int) -> None:
    """Переключает NAT-PMP/PCP на фальшивый порт (в тесте нельзя занять 5351)."""
    natpmp.NATPMP_PORT = int(port)
    natpmp.default_gateway = lambda use_cache=True: "127.0.0.1"  # type: ignore[assignment]


def run_scenarios() -> bool:
    ok = True
    report("--- Сценарии автопроброса ---")

    # 1. Обычный IGD v1.
    router = FakeIgd("Обычный роутер").start()
    try:
        result = open_ports([router.gateway()], (8000,), (8002,))
        ok &= check(
            result.get("ok") is True and result.get("method") == "upnp",
            "обычный IGD v1: порт открыт",
            "method=%s, message=%s" % (result.get("method"), result.get("message")),
        )
        ok &= check(
            ("TCP", 8000) in router.mappings and ("UDP", 8002) in router.mappings,
            "обычный IGD v1: правила TCP+UDP на роутере",
            str(sorted(router.mappings)),
        )
    finally:
        router.stop()

    report("· сценарий 2: WANPPPConnection")
    # 2. Роутер только с WANPPPConnection.
    router = FakeIgd(
        "PPP роутер", service_types=["urn:schemas-upnp-org:service:WANPPPConnection:1"]
    ).start()
    try:
        result = open_ports([router.gateway()])
        ok &= check(
            result.get("ok") is True,
            "WANPPPConnection: порт открыт",
            "message=%s" % (result.get("message"),),
        )
    finally:
        router.stop()

    report("· сценарий 3: 501 на полный набор аргументов")
    # 3. Строгий роутер: 501 на непустое описание правила.
    router = FakeIgd("Строгий роутер", reject_full=True).start()
    try:
        result = open_ports([router.gateway()])
        variants = [item.get("variant") for item in result.get("ports") or []]
        ok &= check(
            result.get("ok") is True,
            "роутер с 501 на полный набор: проброс другим вариантом",
            "variants=%s, error=%s" % (variants, str(result.get("error"))[:120]),
        )
    finally:
        router.stop()

    # 4. IGD v2: принимает только AddAnyPortMapping.
    router = FakeIgd("IGD v2", any_port_only=True).start()
    try:
        result = open_ports([router.gateway()])
        variants = [item.get("variant") for item in result.get("ports") or []]
        ok &= check(
            result.get("ok") is True and "any-port" in variants,
            "AddAnyPortMapping: проброс через IGD v2",
            "variants=%s" % variants,
        )
    finally:
        router.stop()

    report("· сценарий 5: переполненная таблица правил")
    # 5. Переполненная таблица: 501, затем очистка своих правил и повтор.
    router = FakeIgd("Переполненный", limit=1, stale_rules=2).start()
    try:
        result = open_ports([router.gateway()])
        ok &= check(
            result.get("ok") is True,
            "переполненная таблица: свои правила очищены, проброс прошёл",
            "error=%s, mappings=%s" % (str(result.get("error"))[:90], sorted(router.mappings)),
        )
        ok &= check(
            all(
                str(entry.get("description") or "").startswith("GarnyDS")
                for entry in router.mappings.values()
            ),
            "переполненная таблица: старые правила GarnyDS удалены",
            str(sorted(router.mappings)),
        )
    finally:
        router.stop()

    # 6. Первое устройство «мёртвое», второе рабочее.
    dead = FakeIgd("Мёртвый", dead=True).start()
    alive = FakeIgd("Рабочий").start()
    try:
        result = open_ports([dead.gateway(), alive.gateway()])
        ok &= check(
            result.get("ok") is True
            and ("TCP", 8000) in alive.mappings
            and not dead.mappings,
            "два устройства: проброс ушёл на рабочее",
            "gateway=%s" % result.get("gateway"),
        )
    finally:
        dead.stop()
        alive.stop()

    report("· сценарий 7: роутер без подтверждения правила")
    # 7. Роутер принимает правило, но не подтверждает его.
    router = FakeIgd("Лжец", liar=True).start()
    try:
        result = open_ports([router.gateway()])
        ok &= check(
            result.get("ok") is False and "подтвердил" in str(result.get("error") or ""),
            "роутер без подтверждения правила: проброс не считается успешным",
            "error=%s" % str(result.get("error"))[:120],
        )
    finally:
        router.stop()

    ok &= run_natpmp_scenarios()
    ok &= run_cleanup_checks()
    return ok


def run_conflict_checks() -> bool:
    """Порт комнаты занят чужим правилом: открывается резервный внешний порт."""
    ok = True
    report("--- Чужое правило на порту комнаты ---")
    router = FakeIgd("Занятый порт", conflict_foreign=True).start()
    try:
        result = open_ports([router.gateway()])
        external = int(result.get("roomExternalPort") or 0)
        ok &= check(
            result.get("ok") is True,
            "порт 8000 занят чужим правилом: проброс всё равно открыт",
            "ok=%s, message=%s"
            % (result.get("ok"), str(result.get("message") or "")[:120]),
        )
        ok &= check(
            str((router.mappings.get(("TCP", 8000)) or {}).get("internalClient") or "")
            == FOREIGN_IP,
            "чужое правило не перезаписано",
            "mappings=%s" % sorted(router.mappings),
        )
        entry = router.mappings.get(("TCP", external)) or {}
        ok &= check(
            external == upnp_helper.ALTERNATE_EXTERNAL_PORTS[0]
            and int(entry.get("internalPort") or 0) == 8000,
            "открыт резервный внешний порт и ведёт на порт сервера 8000",
            "external=%d, internal=%s" % (external, entry.get("internalPort")),
        )
        ok &= check(
            result.get("roomMapped") is True
            and int(result.get("roomPort") or 0) == external,
            "состояние комнаты: гость получит внешний порт",
            "roomPort=%s, roomMapped=%s, roomExternalPort=%s"
            % (
                result.get("roomPort"),
                result.get("roomMapped"),
                result.get("roomExternalPort"),
            ),
        )
        ok &= check(
            "внешний порт %d" % external in str(result.get("message") or ""),
            "сообщение объясняет резервный внешний порт",
            str(result.get("message") or "")[:160],
        )
        ports = [item.get("port") for item in result.get("ports") or []]
        ok &= check(
            external in ports,
            "правило удаления указывает на внешний порт",
            "ports=%s" % ports,
        )
    finally:
        router.stop()
    return ok


def run_natpmp_scenarios() -> bool:
    """NAT-PMP и PCP: проброс без UPnP и понятное сообщение при полном отказе."""
    ok = True
    report("--- NAT-PMP / PCP ---")

    report("· проверка NAT-PMP (роутер без UPnP)")
    fake = FakeNatPmp(pcp=False)
    fake.start()
    use_fake_natpmp(fake.port)
    try:
        result = open_ports([])
        ok &= check(
            result.get("ok") is True and result.get("method") == "natpmp",
            "NAT-PMP: порт открыт без UPnP",
            "method=%s, error=%s" % (result.get("method"), str(result.get("error"))[:120]),
        )
        ok &= check(
            ("TCP", 8000) in fake.mappings,
            "NAT-PMP: правило есть на «роутере»",
            str(sorted(fake.mappings)),
        )
    finally:
        fake.stop()

    fake = FakeNatPmp(pcp=True)
    fake.start()
    use_fake_natpmp(fake.port)
    try:
        result = open_ports([])
        ok &= check(
            result.get("ok") is True and result.get("method") == "pcp",
            "PCP: порт открыт без UPnP",
            "method=%s, error=%s" % (result.get("method"), str(result.get("error"))[:120]),
        )
    finally:
        fake.stop()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = int(probe.getsockname()[1])
    use_fake_natpmp(closed_port)
    result = open_ports([], ports=(8000,))
    message = str(result.get("message") or "")
    ok &= check(
        result.get("ok") is False and "Автопроброс недоступен" in message,
        "нет UPnP и NAT-PMP: понятное сообщение",
        message[:120],
    )
    return ok


def run_cleanup_checks() -> bool:
    """Очистка удаляет только свои правила и не трогает чужие."""
    ok = True
    report("--- Очистка правил и диагностика ---")
    router = FakeIgd("Смешанный").start()
    try:
        router.mappings[("TCP", 41100)] = {
            "internalClient": LOCAL_IP,
            "internalPort": 41100,
            "description": "GarnyDS-old",
            "enabled": True,
        }
        router.mappings[("TCP", 51413)] = {
            "internalClient": "192.168.0.77",
            "internalPort": 51413,
            "description": "utorrent",
            "enabled": True,
        }
        removed = upnp_helper.remove_stale_mappings(router.gateway(), timeout=2.0)
        ok &= check(
            int(removed.get("count") or 0) == 1
            and ("TCP", 51413) in router.mappings
            and ("TCP", 41100) not in router.mappings,
            "очистка удаляет только правила GarnyDS",
            "removed=%s, left=%s"
            % (removed.get("count"), sorted(router.mappings)),
        )
        entries = upnp_helper.list_port_mappings(router.gateway(), limit=8, timeout=2.0)
        ok &= check(
            len(entries) == 1 and entries[0].get("description") == "utorrent",
            "чтение таблицы правил (GetGenericPortMappingEntry)",
            str(entries),
        )
    finally:
        router.stop()

    router = FakeIgd("Диагностика").start()
    try:
        result = upnp_helper.diagnose(
            [LOCAL_IP], ports=(8000,), gateways=[router.gateway()], timeout=1.0
        )
        ok &= check(
            bool(result.get("verdict")) and bool(result.get("gateways")),
            "диагностика возвращает вердикт и список шлюзов",
            str(result.get("verdict"))[:110],
        )
        trial = result.get("trial") or {}
        ok &= check(
            trial.get("executed") is True and trial.get("ok") is True,
            "диагностика делает пробный проброс и удаляет правило",
            "trial=%s, removed=%s" % (trial.get("variant"), trial.get("removed")),
        )
        ok &= check(
            ("TCP", 8000) not in router.mappings,
            "диагностика не оставила правило на роутере",
            str(sorted(router.mappings)),
        )
    finally:
        router.stop()

    # Регресс 2.9.2: диагностика сносила правила открытой комнаты, и гость по
    # внешнему адресу получал «не удаётся получить доступ к сайту».
    router = FakeIgd("Комната и диагностика").start()
    try:
        mapper = upnp_helper.PortMapper()
        opened = mapper.open_ports(
            [8000],
            [LOCAL_IP],
            "GarnyDS room-8000",
            timeout=1.0,
            udp_ports=[8002],
            gateways=[router.gateway()],
        )
        ok &= check(
            bool(opened.get("ok"))
            and ("TCP", 8000) in router.mappings
            and ("UDP", 8002) in router.mappings,
            "комната открыта перед диагностикой",
            str(sorted(router.mappings)),
        )
        router.mappings[("TCP", 41100)] = {
            "internalClient": LOCAL_IP,
            "internalPort": 41100,
            "description": "GarnyDS-old",
            "enabled": True,
        }
        diag = mapper.diagnose(
            [LOCAL_IP], ports=(8000,), timeout=1.0, gateways=[router.gateway()]
        )
        ok &= check(
            ("TCP", 8000) in router.mappings and ("UDP", 8002) in router.mappings,
            "диагностика не удаляет правила открытой комнаты",
            "left=%s" % sorted(router.mappings),
        )
        ok &= check(
            ("TCP", 41100) not in router.mappings,
            "диагностика очищает только старое правило GarnyDS",
            "left=%s" % sorted(router.mappings),
        )
        ok &= check(
            int(diag.get("port") or 0) != 8000,
            "пробное правило диагностики не занимает порт комнаты",
            "trialPort=%s, active=%s" % (diag.get("port"), diag.get("activePorts")),
        )
        ok &= check(
            (diag.get("restored") or {}).get("lost") == [],
            "после диагностики все правила комнаты на месте",
            str(diag.get("restored")),
        )
        mapper.close()
        ok &= check(
            ("TCP", 8000) not in router.mappings,
            "выход из комнаты закрывает правило",
            str(sorted(router.mappings)),
        )
    finally:
        router.stop()

    description = FakeIgd(
        "Описание",
        service_types=[
            "urn:schemas-upnp-org:service:WANPPPConnection:1",
            "urn:schemas-upnp-org:service:WANIPConnection:2",
            "urn:schemas-upnp-org:service:WANIPConnection:1",
        ],
    ).start()
    try:
        parsed = upnp_helper.parse_gateways(description.description_xml(), "http://127.0.0.1:1/r.xml")
        order = [item.service_type.rsplit(":", 1)[-1] for item in parsed]
        ok &= check(
            [item.service_type for item in parsed][:3]
            == [
                "urn:schemas-upnp-org:service:WANIPConnection:2",
                "urn:schemas-upnp-org:service:WANIPConnection:1",
                "urn:schemas-upnp-org:service:WANPPPConnection:1",
            ],
            "порядок сервисов IGD: WANIPConnection:2 → :1 → WANPPPConnection",
            str(order),
        )
    finally:
        description.stop()
    return ok


def static_checks() -> bool:
    """Код приложения: версия, диагностика в интерфейсе, звук уведомления."""
    ok = True
    report("--- Исходники приложения ---")
    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    upnp_py = (ROOT / "app" / "upnp_helper.py").read_text(encoding="utf-8")
    natpmp_py = (ROOT / "app" / "natpmp.py").read_text(encoding="utf-8")
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    index_html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    styles_css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")

    version = re.search(r'^APP_VERSION = "(\d+\.\d+\.\d+(?:\.\d+)?)"', main_py, re.M)
    ok &= check(
        version is not None,
        "main.py: версия приложения указана",
        version.group(1) if version else "APP_VERSION не найден",
    )
    ok &= check(
        '"/api/upnp/diagnose"' in main_py, "main.py: маршрут /api/upnp/diagnose"
    )
    ok &= check(
        "def diagnose" in upnp_py and "def map_ports_upnp" in upnp_py,
        "upnp_helper.py: каскад и диагностика",
    )
    ok &= check(
        "skip_ports" in upnp_py and "skip=tuple(active)" in upnp_py,
        "upnp_helper.py: диагностика не трогает правила комнаты",
    )
    ok &= check(
        "import natpmp" in upnp_py, "upnp_helper.py: NAT-PMP подключён"
    )
    ok &= check(
        "RFC 6886" in natpmp_py and "RFC 6887" in natpmp_py,
        "natpmp.py: NAT-PMP и PCP реализованы",
    )
    ok &= check(
        'fetch("/api/upnp/diagnose"' in app_js and "function diagnoseUpnp" in app_js,
        "app.js: кнопка диагностики вызывает сервер",
    )
    ok &= check(
        "function playJoinSound" in app_js and "NOTIFY_SOUND_KEY" in app_js,
        "app.js: звук уведомления о новом участнике",
    )
    ok &= check(
        "playJoinSound()" in app_js and "onPeerJoined" in app_js,
        "app.js: сигнал вызывается при подключении участника",
    )
    ok &= check(
        'id="upnp-diagnose-btn"' in index_html and 'id="upnp-advice"' in index_html,
        "index.html: кнопка «Диагностика» и подсказка",
    )
    ok &= check(
        'id="chat-sound-btn"' in index_html, "index.html: переключатель звука в чате"
    )
    ok &= check(
        ".upnp-advice" in styles_css and ".chat-sound-btn" in styles_css,
        "styles.css: стили диагностики и кнопки звука",
    )
    personal = [name for name in ("Radmin", "95.78.", "192.168.0.200") if name in upnp_py + natpmp_py + app_js]
    ok &= check(not personal, "в коде нет пользовательских данных", ", ".join(personal))
    gateway = natpmp.default_gateway()
    ok &= check(
        isinstance(gateway, str),
        "определение шлюза по умолчанию не падает",
        gateway or "не найден в этой среде",
    )
    return ok


def ip_status_messages() -> bool:
    """Статус IP: текст зависит от того, открыт ли порт и была ли попытка проброса.

    Регрессия 3.0.0: на первом старте, когда порт ещё не открыт, интерфейс
    показывал «роутер виден, но порт не открыт» и совет перезагрузить роутер.
    """
    report("--- Статус IP: тексты сообщений ---")
    ok = True
    try:
        import main  # noqa: PLC0415 - тяжёлый импорт только для этих проверок
    except Exception as exc:  # noqa: BLE001
        return check(False, "app/main.py импортируется", str(exc))

    upnp_state = {
        "ok": True,
        "upnp": True,
        "gateway": "192.168.0.1",
        "gatewayName": "FakeRouter",
        "localIp": LOCAL_IP,
        "externalIp": PUBLIC_IP,
        "elapsed": 0.2,
    }
    stun_state = {"ok": False, "ip": "", "attempted": 2, "answered": 0, "elapsed": 0.5}

    opened = main.compose_ip_status(
        dict(upnp_state), dict(stun_state), mapped=True, attempted=True
    )
    ok &= check(
        opened.get("kind") == "white"
        and opened.get("mapped") is True
        and opened.get("attempted") is True
        and "подтверждено роутером" in str(opened.get("message")),
        "порт открыт: «подтверждено роутером»",
        str(opened.get("message")),
    )

    idle = main.compose_ip_status(
        dict(upnp_state), dict(stun_state), mapped=False, attempted=False
    )
    idle_message = str(idle.get("message"))
    ok &= check(
        idle.get("kind") == "white"
        and idle.get("mapped") is False
        and idle.get("attempted") is False
        and "Порт откроется при создании" in idle_message
        and "Перезагрузите роутер" not in idle_message,
        "проброса ещё не было: спокойный текст без совета перезагружать роутер",
        idle_message,
    )

    failed = main.compose_ip_status(
        dict(upnp_state), dict(stun_state), mapped=False, attempted=True
    )
    failed_message = str(failed.get("message"))
    failed_lower = failed_message.lower()
    ok &= check(
        "зависли или" in failed_lower and "перезагрузите роутер" in failed_lower,
        "проброс не удался: совет перезагрузить роутер сохраняется",
        failed_message,
    )

    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    ok &= check(
        "async with ip_refresh_lock:" in main_py
        and 'attempted = bool(upnp_state.get("tried"))' in main_py,
        "main.py: опросы IP сериализованы, статус берёт «пытались ли» из UPnP",
    )
    ok &= check(
        "function applyIpStatus" in app_js
        and "openUpnp(true).then(" in app_js
        and "applyIpStatus(state.upnp.ipStatus)" in app_js,
        "app.js: старый ответ не затирает свежий статус, старт ждёт автопроброс",
    )
    return ok


def main() -> int:
    started = time.time()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass
    try:
        REPORT.write_text("", encoding="utf-8")
    except OSError:
        pass
    # При зависании теста стек печатается в stderr: так видно, где он застрял.
    faulthandler.dump_traceback_later(30, repeat=True)
    report(f"Python {sys.version.split()[0]}; NAT-PMP: {'модуль загружен' if natpmp else 'нет'}")
    report(f"UPnP: MAX_GATEWAYS={upnp_helper.MAX_GATEWAYS}, пороги таблицы={upnp_helper.TABLE_SCAN_LIMIT}")
    ok = True
    sections = [str(item).strip().lower() for item in sys.argv[1:] if str(item).strip()]
    # Быстрый прогон одной группы: cleanup, static, scenarios, natpmp.
    try:
        if not sections or "scenarios" in sections:
            ok &= run_scenarios()
        elif "natpmp" in sections:
            ok &= run_natpmp_scenarios()
        if not sections or "conflict" in sections:
            ok &= run_conflict_checks()
        if "cleanup" in sections:
            ok &= run_cleanup_checks()
        if not sections or "static" in sections:
            ok &= static_checks()
            ok &= ip_status_messages()
    except BaseException:  # noqa: BLE001 - отчёт должен сохраниться при любом сбое
        report("КРИТИЧЕСКАЯ ОШИБКА ТЕСТА:\n" + traceback.format_exc())
        ok = False
    report(f"Время проверки: {time.time() - started:.1f} c")
    report("ИТОГ: ок" if ok else "ИТОГ: есть ошибки")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())




