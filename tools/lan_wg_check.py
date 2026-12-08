"""Проверка виртуальной LAN GarnyDS без сборки .exe.

Проверяет:
  * ленивое создание папки lan_modules (module_state не создаёт каталог);
  * генерацию ключей X25519 в base64 и вывод публичного ключа;
  * сборку конфигов хоста и участника, разбор адреса/ключа из конфига;
  * распределение адресов 10.10.0.2, 10.10.0.3, …;
  * выбор канала хоста: адреса виртуальной сети 26.x / 10.147.x приоритетнее
    192.168.x, endpoint участника подбирается под его канал (виртуальная сеть ↔
    виртуальная сеть, LAN ↔ LAN);
  * пересылку пакетов между участниками (forwarding) и её снятие;
  * служебный протокол UDP-ретранслятора (GDS1) и IP-пакеты инжекта.

Запуск: python tools\\lan_wg_check.py
"""

from __future__ import annotations

import base64
import os
import pathlib
import struct
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

REPORT = ROOT / "tools" / "lan_wg_check.txt"
LINES = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    mark = "OK  " if condition else "FAIL"
    LINES.append("%s %s%s" % (mark, name, (" — " + detail) if detail and not condition else ""))
    return bool(condition)


def main() -> int:
    ok = True
    temp_root = pathlib.Path(tempfile.mkdtemp(prefix="garnyds_lan_check_"))
    os.environ["GARNYDS_LAN_MODULES"] = str(temp_root / "lan_modules")
    os.environ["GARNYDS_LAN_NO_OPEN"] = "1"
    # Только lan_modules и ручной путь: системный WireGuard не подмешивается.
    os.environ["GARNYDS_LAN_NO_SYSTEM_EXE"] = "1"

    import lan_vpn
    import udp_relay

    # ------------------------------------------------------------------ модули
    ok = check(
        "обязателен только wireguard.exe",
        lan_vpn.REQUIRED_FILES == ("wireguard.exe",),
        str(lan_vpn.REQUIRED_FILES),
    ) and ok
    folder = lan_vpn.modules_dir()
    ok = check("module_state не создаёт папку", not folder.exists(), str(folder)) and ok
    state = lan_vpn.module_state()
    ok = check("готовность False при пустой папке", state["ready"] is False, str(state)) and ok
    ok = check(
        "список отсутствующих файлов",
        state["missing"] == ["wireguard.exe"],
        str(state["missing"]),
    ) and ok
    created = lan_vpn.ensure_modules_dir()
    ok = check("ensure_modules_dir создаёт папку по требованию", created.is_dir(), str(created)) and ok
    (created / "wireguard.exe").write_bytes(b"MZ")
    ok = check("готовность True по одному wireguard.exe", lan_vpn.module_state()["ready"] is True) and ok
    ok = check(
        "wintun.dll не блокирует готовность",
        [item["name"] for item in lan_vpn.module_state()["files"]] == ["wireguard.exe"],
        str(lan_vpn.module_state()["files"]),
    ) and ok
    ok = check(
        "ожидание интерфейса 35 секунд",
        lan_vpn.TUNNEL_WAIT_SECONDS == 35.0,
        str(lan_vpn.TUNNEL_WAIT_SECONDS),
    ) and ok
    ok = check(
        "повтор установки службы до 3 попыток",
        lan_vpn.TUNNEL_INSTALL_ATTEMPTS == 3,
        str(lan_vpn.TUNNEL_INSTALL_ATTEMPTS),
    ) and ok
    ok = check(
        "ожидание удаления службы задано",
        lan_vpn.TUNNEL_STOP_WAIT_SECONDS >= 5.0,
        str(lan_vpn.TUNNEL_STOP_WAIT_SECONDS),
    ) and ok
    ok = check(
        "проверка прав администратора возвращает bool",
        isinstance(lan_vpn.is_admin(), bool),
        str(lan_vpn.is_admin()),
    ) and ok
    ok = check(
        "состояние службы — известное значение",
        lan_vpn.service_state() in {"running", "stopped", "missing", "unknown"},
        lan_vpn.service_state(),
    ) and ok
    ok = check(
        "несуществующая служба не считается установленной",
        lan_vpn.wait_for_service_gone("garnyds_no_such_service", 0.6) is True,
    ) and ok
    ok = check(
        "пустой адрес не ждёт интерфейс",
        lan_vpn.wait_for_tunnel_address("", 0.1) is False,
    ) and ok

    # ------------------------------------------- поиск wireguard.exe (без C:)
    manual_exe = temp_root / "client" / "wireguard.exe"
    manual_exe.parent.mkdir(parents=True, exist_ok=True)
    manual_exe.write_bytes(b"MZ manual")
    ok = check(
        "до указания пути exe берётся из lan_modules",
        lan_vpn.find_wireguard_exe() == str(created / "wireguard.exe"),
        lan_vpn.find_wireguard_exe(),
    ) and ok
    ok = check(
        "несуществующий путь не сохраняется",
        lan_vpn.set_exe_path(str(temp_root / "нет" / "wireguard.exe")) == "",
    ) and ok
    ok = check(
        "ручной путь сохраняется",
        lan_vpn.set_exe_path(str(manual_exe)) == str(manual_exe),
        lan_vpn.saved_exe_path(),
    ) and ok
    ok = check(
        "ручной путь приоритетнее lan_modules",
        lan_vpn.find_wireguard_exe() == str(manual_exe),
        lan_vpn.find_wireguard_exe(),
    ) and ok
    ok = check(
        "источник пути — «выбран вручную»",
        lan_vpn.wireguard_exe_state()["source"] == "выбран вручную",
        str(lan_vpn.wireguard_exe_state()),
    ) and ok
    ok = check(
        "сброс ручного пути возвращает lan_modules",
        lan_vpn.set_exe_path("") == ""
        and lan_vpn.find_wireguard_exe() == str(created / "wireguard.exe"),
        lan_vpn.find_wireguard_exe(),
    ) and ok
    ok = check(
        "ImagePath службы разбирается в путь",
        lan_vpn.exe_from_command('"C:\\Program Files\\WireGuard\\wireguard.exe" /manager')
        == "C:\\Program Files\\WireGuard\\wireguard.exe",
        lan_vpn.exe_from_command('"C:\\Program Files\\WireGuard\\wireguard.exe" /manager'),
    ) and ok
    ok = check(
        "пустая ImagePath даёт пустой путь",
        lan_vpn.exe_from_command("") == "",
    ) and ok
    ok = check(
        "wintun.dll берётся из lan_modules",
        lan_vpn.find_wintun_dll("") == "",
        lan_vpn.find_wintun_dll(""),
    ) and ok
    (created / "wintun.dll").write_bytes(b"MZ")
    ok = check(
        "wintun.dll найден рядом с lan_modules",
        lan_vpn.find_wintun_dll("") == str(created / "wintun.dll"),
        lan_vpn.find_wintun_dll(""),
    ) and ok

    # ------------------------------------------------------------------- ключи
    private_key, public_key = lan_vpn.generate_keypair()
    ok = check(
        "приватный ключ 32 байта base64",
        len(base64.b64decode(private_key)) == 32,
        private_key,
    ) and ok
    ok = check(
        "публичный ключ 32 байта base64",
        len(base64.b64decode(public_key)) == 32,
        public_key,
    ) and ok
    ok = check("ключи различаются", private_key != public_key) and ok
    ok = check(
        "публичный ключ воспроизводим",
        lan_vpn.public_key_from_private(private_key) == public_key,
    ) and ok
    other_private = lan_vpn.generate_private_key()
    ok = check("ключи не повторяются", other_private != private_key) and ok

    # ------------------------------------------------------------------ адреса
    ok = check("первый участник 10.10.0.2", lan_vpn.peer_ip(0) == "10.10.0.2", lan_vpn.peer_ip(0)) and ok
    ok = check("второй участник 10.10.0.3", lan_vpn.peer_ip(1) == "10.10.0.3", lan_vpn.peer_ip(1)) and ok
    ok = check("лимит адресов", lan_vpn.peer_ip(999) == "10.10.0.254", lan_vpn.peer_ip(999)) and ok

    # ------------------------------------------- выбор канала до хоста (адрес)
    ok = check(
        "виртуальная сеть 26.x приоритетнее домашней сети",
        lan_vpn.LanNetwork._pick_host(["192.168.1.10", "26.12.34.56"]) == "26.12.34.56",
        lan_vpn.LanNetwork._pick_host(["192.168.1.10", "26.12.34.56"]),
    ) and ok
    ok = check(
        "виртуальная сеть 10.147 приоритетнее домашней сети",
        lan_vpn.LanNetwork._pick_host(["192.168.1.10", "10.147.17.5"]) == "10.147.17.5",
        lan_vpn.LanNetwork._pick_host(["192.168.1.10", "10.147.17.5"]),
    ) and ok
    ok = check(
        "loopback и CGNAT отбрасываются",
        lan_vpn.LanNetwork._pick_host(["127.0.0.1", "100.64.1.1", "192.168.1.10"])
        == "192.168.1.10",
        lan_vpn.LanNetwork._pick_host(["127.0.0.1", "100.64.1.1", "192.168.1.10"]),
    ) and ok
    ok = check(
        "канал 26.x — виртуальная сеть",
        lan_vpn.LanNetwork._addr_family("26.1.2.3") == "vpn-26",
        lan_vpn.LanNetwork._addr_family("26.1.2.3"),
    ) and ok
    ok = check(
        "канал 10.147 — виртуальная сеть",
        lan_vpn.LanNetwork._addr_family("10.147.1.2") == "vpn-10",
        lan_vpn.LanNetwork._addr_family("10.147.1.2"),
    ) and ok
    ok = check(
        "канал 192.168 — домашняя сеть",
        lan_vpn.LanNetwork._addr_family("192.168.1.2") == "lan",
        lan_vpn.LanNetwork._addr_family("192.168.1.2"),
    ) and ok

    # ---------------------------------------------------------------- конфиги
    host_config = lan_vpn.build_host_config(
        private_key, peers=[(public_key, "10.10.0.2"), (other_private, "10.10.0.3")]
    )
    ok = check("конфиг хоста: адрес 10.10.0.1/24", "Address = 10.10.0.1/24" in host_config) and ok
    ok = check("конфиг хоста: ListenPort 51820", "ListenPort = 51820" in host_config) and ok
    ok = check(
        "конфиг хоста: два [Peer]",
        host_config.count("[Peer]") == 2,
        str(host_config.count("[Peer]")),
    ) and ok

    guest_config = lan_vpn.build_guest_config(
        other_private, "10.10.0.2", public_key, "203.0.113.5:51820"
    )
    ok = check("конфиг участника: адрес /32", "Address = 10.10.0.2/32" in guest_config) and ok
    ok = check("конфиг участника: Endpoint", "Endpoint = 203.0.113.5:51820" in guest_config) and ok
    ok = check(
        "конфиг участника: keepalive 15",
        "PersistentKeepalive = 15" in guest_config,
    ) and ok
    ok = check(
        "конфиг участника: AllowedIPs 10.10.0.0/24",
        "AllowedIPs = 10.10.0.0/24" in guest_config,
    ) and ok

    address, parsed_private = lan_vpn.validate_guest_config(guest_config)
    ok = check("разбор адреса из конфига", address == "10.10.0.2", address) and ok
    ok = check("разбор приватного ключа из конфига", parsed_private == other_private) and ok
    ok = check("пустой конфиг отклоняется", not lan_vpn.config_virtual_ip("")) and ok

    bad_config = False
    try:
        lan_vpn.validate_guest_config("[Interface]\nAddress = 10.10.0.9/32\n")
    except RuntimeError:
        bad_config = True
    ok = check("конфиг без [Peer] отклоняется", bad_config) and ok

    # -------------------------------------------------------- UDP-ретранслятор
    packet = udp_relay.pack_relay(27015, 5000, b"hello-lan")
    parsed = udp_relay.unpack_relay(packet)
    ok = check(
        "протокол GDS1 собирается и разбирается",
        bool(parsed)
        and parsed["port"] == 27015
        and parsed["sourcePort"] == 5000
        and parsed["data"] == b"hello-lan",
        str(parsed),
    ) and ok
    ok = check("GDS1 отбрасывает чужой пакет", udp_relay.unpack_relay(b"XXXXjunk") is None) and ok
    ok = check(
        "broadcast 255.255.255.255 распознан",
        udp_relay.is_broadcast("255.255.255.255"),
    ) and ok
    ok = check("адрес 10.10.0.7 — виртуальный", udp_relay.is_virtual_ip("10.10.0.7")) and ok
    ok = check(
        "адрес 192.168.0.7 не виртуальный",
        not udp_relay.is_virtual_ip("192.168.0.7"),
    ) and ok

    raw = udp_relay.build_udp_packet("10.10.0.2", "255.255.255.255", 5000, 27015, b"lobby")
    parsed_packet = udp_relay.parse_udp_packet(raw)
    ok = check(
        "IP-пакет инжекта разбирается обратно",
        bool(parsed_packet)
        and parsed_packet["src"] == "10.10.0.2"
        and parsed_packet["dport"] == 27015
        and parsed_packet["data"] == b"lobby",
        str(parsed_packet),
    ) and ok
    ok = check(
        "длина IP-заголовка 20 байт",
        len(raw) == 20 + 8 + len(b"lobby"),
        str(len(raw)),
    ) and ok
    ok = check(
        "структура IP-заголовка корректна",
        struct.unpack("!B", raw[:1])[0] == 0x45,
    ) and ok

    # ------------------------------------- универсальный перехват любого порта
    sample = "\n".join(
        [
            "Адаптер Ethernet:",
            "   IPv4-адрес . . . . . . . . . . . .: 192.168.1.50",
            "   Маска подсети . . . . . . . . . . .: 255.255.255.0",
            "   Основной шлюз . . . . . . . . . . .: 192.168.1.1",
            "Адаптер garnyds_lan:",
            "   IPv4-адрес . . . . . . . . . . . .: 10.10.0.1",
            "   Маска подсети . . . . . . . . . . .: 255.255.255.0",
        ]
    )
    pairs = udp_relay.parse_ipconfig(sample)
    ok = check(
        "ipconfig разбирается в пары адрес/маска",
        {"ip": "192.168.1.50", "mask": "255.255.255.0"} in pairs,
        str(pairs),
    ) and ok
    ok = check(
        "виртуальный адрес отсекается фильтром",
        [pair["ip"] for pair in pairs if not udp_relay.is_virtual_ip(pair["ip"])]
        == ["192.168.1.50", "192.168.1.1"],
        str(pairs),
    ) and ok
    ok = check(
        "broadcast подсети вычисляется (192.168.1.255)",
        udp_relay.subnet_broadcast("192.168.1.50", "255.255.255.0") == "192.168.1.255",
        udp_relay.subnet_broadcast("192.168.1.50", "255.255.255.0"),
    ) and ok
    ok = check(
        "broadcast /24 с маской 255.255.0.0",
        udp_relay.subnet_broadcast("172.16.5.9", "255.255.0.0") == "172.16.255.255",
        udp_relay.subnet_broadcast("172.16.5.9", "255.255.0.0"),
    ) and ok
    ok = check(
        "multicast 239.255.255.250 распознан",
        udp_relay.is_multicast("239.255.255.250"),
    ) and ok
    ok = check(
        "обычный unicast не multicast",
        not udp_relay.is_multicast("192.168.1.50"),
    ) and ok
    ok = check(
        "порты Battlefield 2 в списке (16567, 29900)",
        16567 in udp_relay.env_ports() and 29900 in udp_relay.env_ports(),
        str(udp_relay.env_ports()[:8]),
    ) and ok
    ok = check(
        "служебные порты ОС не пересылаются",
        all(not udp_relay.UdpBroadcastRelay()._allow_port(port) for port in (1900, 5353, 137)),
    ) and ok
    ok = check(
        "произвольный игровой порт пересылается",
        udp_relay.UdpBroadcastRelay()._allow_port(55555),
    ) and ok

    relay_stub = udp_relay.UdpBroadcastRelay(ports=[27015], peers=lambda: ["10.10.0.2"])
    ok = check(
        "служебный пакет дублируется на 10.10.0.255",
        relay_stub._relay_targets(["10.10.0.2", "10.10.0.3"]) == ["10.10.0.2", "10.10.0.3", "10.10.0.255"],
        str(relay_stub._relay_targets(["10.10.0.2", "10.10.0.3"])),
    ) and ok
    ok = check(
        "без известных пиров пакет всё равно уходит на 10.10.0.255",
        relay_stub._relay_targets([]) == ["10.10.0.255"],
        str(relay_stub._relay_targets([])),
    ) and ok

    class _FakeChannel:
        """Заглушка служебного сокета: запоминает отправленное."""

        def __init__(self) -> None:
            self.sent = []

        def sendto(self, payload, address) -> None:
            self.sent.append((bytes(payload), address))

    lonely = udp_relay.UdpBroadcastRelay(ports=[27015], peers=lambda: [])
    lonely._channel = _FakeChannel()
    lonely._forward(5000, 27015, b"lobby-only")
    lonely_stats = lonely.stats()
    ok = check(
        "пакет без пиров не выбрасывается",
        lonely_stats["dropped"] == 0 and len(lonely._channel.sent) >= 1,
        str(lonely_stats),
    ) and ok
    ok = check(
        "пакет без пиров уходит на виртуальный broadcast",
        [str(addr[0]) for _payload, addr in lonely._channel.sent] == ["10.10.0.255"],
        str([addr for _payload, addr in lonely._channel.sent]),
    ) and ok
    ok = check(
        "отсутствие пиров учитывается в статистике",
        lonely_stats["noPeers"] == 1,
        str(lonely_stats),
    ) and ok

    mesh = udp_relay.UdpBroadcastRelay(
        ports=[27015],
        peers=lambda: ["10.10.0.2", "10.10.0.3"],
        transit=lambda: True,
    )
    mesh._channel = _FakeChannel()
    mesh._relay_transit(27015, 5000, b"from-guest", "10.10.0.2")
    mesh_targets = [str(addr[0]) for _payload, addr in mesh._channel.sent]
    ok = check(
        "транзит пересылает принятое остальным участникам",
        "10.10.0.3" in mesh_targets,
        str(mesh_targets),
    ) and ok
    ok = check(
        "транзит не возвращает пакет отправителю",
        "10.10.0.2" not in mesh_targets,
        str(mesh_targets),
    ) and ok
    ok = check(
        "счётчик транзита растёт",
        mesh.stats()["transited"] == len(mesh._channel.sent),
        str(mesh.stats()["transited"]),
    ) and ok
    passive = udp_relay.UdpBroadcastRelay(ports=[27015], peers=lambda: ["10.10.0.3"])
    passive._channel = _FakeChannel()
    passive._relay_transit(27015, 5000, b"from-guest", "10.10.0.2")
    ok = check(
        "без разрешения транзит не выполняется",
        passive._channel.sent == [] and passive.stats()["transitAllowed"] is False,
        str(passive.stats()),
    ) and ok
    ok = check(
        "диагностика моста содержит счётчики и цели",
        {"captured", "forwarded", "received", "injected", "transited", "noPeers", "peers"}
        <= set(mesh.stats().keys()),
        str(sorted(mesh.stats().keys())),
    ) and ok
    ok = check(
        "снифферы не привязаны к 10.10.0.1",
        "10.10.0.1" not in relay_stub._sniffer_addresses(),
        str(relay_stub._sniffer_addresses()),
    ) and ok
    ok = check(
        "в снифферах есть хотя бы один адрес",
        len(relay_stub._sniffer_addresses()) >= 1,
    ) and ok

    # ------------------------------------------------- крупные датаграммы (GDS2)
    big = bytes(range(256)) * 12  # 3072 байта
    chunks = udp_relay.pack_chunks(16567, 5001, big)
    ok = check(
        "крупный пакет режется на чанки GDS2",
        len(chunks) == 3 and all(chunk.startswith(udp_relay.CHUNK_MAGIC) for chunk in chunks),
        str(len(chunks)),
    ) and ok
    ok = check(
        "мелкий пакет уходит одним GDS1",
        len(udp_relay.pack_chunks(16567, 5001, b"small")) == 1
        and udp_relay.pack_chunks(16567, 5001, b"small")[0].startswith(udp_relay.PACKET_MAGIC),
    ) and ok
    assembled = None
    for chunk in chunks:
        parsed_chunk = udp_relay.unpack_chunk(chunk)
        if parsed_chunk is None:
            assembled = None
            break
        result = relay_stub._collect_chunk(parsed_chunk)
        if result is not None:
            assembled = result
    ok = check(
        "чанки собираются в исходную датаграмму",
        bool(assembled) and assembled.get("data") == big,
        "нет" if not assembled else str(len(assembled.get("data") or b"")),
    ) and ok
    ok = check(
        "GDS2 отбрасывает чужой пакет",
        udp_relay.unpack_chunk(b"GDS2short") is None,
    ) and ok

    # ---------------------------------------------------------- состояние сети
    network = lan_vpn.LanNetwork()
    status = network.status()
    ok = check("новый экземпляр выключен", status["enabled"] is False, str(status["enabled"])) and ok
    ok = check("порт по умолчанию 51820", status["listenPort"] == 51820) and ok
    ok = check("имя туннеля garnyds_lan", status["tunnelName"] == "garnyds_lan") and ok
    ok = check("пустой статус не падает", network.summary()["enabled"] is False) and ok
    ok = check("расписание ретранслятора пустое", network._relay_peers() == []) and ok
    network.set_room_ips(["10.10.0.2", "10.10.0.3", "192.168.0.5", "10.10.0.2"])
    ok = check(
        "roomIps фильтруются",
        network.status()["roomIps"] == ["10.10.0.2", "10.10.0.3"],
        str(network.status()["roomIps"]),
    ) and ok
    network.set_room_ips([])
    ok = check(
        "пустой lan_state не стирает известные адреса",
        network.status()["roomIps"] == ["10.10.0.2", "10.10.0.3"],
        str(network.status()["roomIps"]),
    ) and ok
    off = network.disable("check")
    ok = check("выключение неактивной сети безопасно", off.get("ok") is True, str(off)) and ok
    peer = network.peer_config("peer-1")
    ok = check(
        "конфиг участнику без активной сети не выдаётся",
        peer.get("ok") is False,
        str(peer),
    ) and ok

    # ------------------- логика хоста и участника без службы Windows ----------
    host = lan_vpn.LanNetwork()
    installs = []
    host._install_tunnel = lambda path, wait_seconds=0.0: (installs.append(str(path)) or True)
    host._open_upnp = lambda candidates: setattr(host, "_upnp_result", {"ok": False})
    host._start_relay = lambda: None
    host_result = host.enable("host", ["192.168.1.10"])
    ok = check("хост включился", host_result.get("ok") is True, str(host_result.get("error"))) and ok
    ok = check("адрес хоста 10.10.0.1", host_result.get("virtualIp") == "10.10.0.1") and ok
    ok = check(
        "endpoint хоста = LAN IP:51820",
        host_result.get("hostEndpoint") == "192.168.1.10:51820",
        str(host_result.get("hostEndpoint")),
    ) and ok
    first = host.peer_config("peer-a")
    second = host.peer_config("peer-b")
    ok = check("первому участнику 10.10.0.2", first.get("virtualIp") == "10.10.0.2",
               str(first)) and ok
    ok = check("второму участнику 10.10.0.3", second.get("virtualIp") == "10.10.0.3",
               str(second)) and ok
    ok = check("конфиг участника содержит его адрес",
               "Address = 10.10.0.2/32" in str(first.get("config"))) and ok
    ok = check(
        "конфиг участника содержит endpoint хоста",
        "Endpoint = 192.168.1.10:51820" in str(first.get("config")),
    ) and ok
    same = host.peer_config("peer-a")
    ok = check("повторный запрос отдаёт тот же адрес", same.get("virtualIp") == "10.10.0.2",
               str(same)) and ok
    ok = check(
        "ретранслятор хоста знает адреса участников",
        host._relay_peers() == ["10.10.0.2", "10.10.0.3"],
        str(host._relay_peers()),
    ) and ok
    ok = check("служба туннеля переустанавливалась", len(installs) >= 3, str(len(installs))) and ok
    host_config_path = pathlib.Path(str(host._config_path))
    ok = check("конфиг хоста лежит в %TEMP%", host_config_path.is_file(), str(host_config_path)) and ok
    if host_config_path.is_file():
        saved = host_config_path.read_text(encoding="utf-8")
        ok = check("в конфиге хоста два [Peer]", saved.count("[Peer]") == 2,
                   str(saved.count("[Peer]"))) and ok
        ok = check("в конфиге хоста адрес 10.10.0.1/24", "Address = 10.10.0.1/24" in saved) and ok
    ok = check("участник удаляется из конфига хоста", host.drop_peer("peer-a") is True) and ok
    ok = check("после удаления остался один участник",
               len(host.status()["peers"]) == 1, str(host.status()["peers"])) and ok
    ok = check("выключение хоста", host.disable("check").get("ok") is True) and ok
    ok = check("временные файлы удалены", not host_config_path.exists(), str(host_config_path)) and ok

    guest = lan_vpn.LanNetwork()
    guest_installs = []
    guest._install_tunnel = lambda path, wait_seconds=0.0: (guest_installs.append(str(path)) or True)
    guest._start_relay = lambda: None
    guest_result = guest.enable("guest", [], str(second.get("config")))
    ok = check("участник включился", guest_result.get("ok") is True,
               str(guest_result.get("error"))) and ok
    ok = check("адрес участника 10.10.0.3", guest_result.get("virtualIp") == "10.10.0.3",
               str(guest_result.get("virtualIp"))) and ok
    ok = check("участнику установлена служба", len(guest_installs) == 1, str(guest_installs)) and ok
    ok = check(
        "участник всегда знает адрес хоста для дублирования",
        guest._relay_peers() == ["10.10.0.1"],
        str(guest._relay_peers()),
    ) and ok
    ok = check("выключение участника", guest.disable("check").get("ok") is True) and ok
    ok = check("участник не может выдавать конфиги", guest.peer_config("x").get("ok") is False) and ok

    # ---------------- хост с двумя каналами: endpoint под тип участника ------
    multi = lan_vpn.LanNetwork()
    multi._install_tunnel = lambda path, wait_seconds=0.0: True
    multi._open_upnp = lambda candidates: setattr(multi, "_upnp_result", {"ok": False})
    multi._start_relay = lambda: None
    multi_result = multi.enable("host", ["192.168.1.10", "26.12.34.56"])
    ok = check(
        "общий endpoint хоста — виртуальная сеть (дальний участник)",
        multi_result.get("hostEndpoint") == "26.12.34.56:51820",
        str(multi_result.get("hostEndpoint")),
    ) and ok
    vpn_peer = multi.peer_config("peer-vpn", "26.99.1.2")
    ok = check(
        "участнику виртуальной сети выдаётся адрес хоста из той же подсети",
        vpn_peer.get("endpoint") == "26.12.34.56:51820",
        str(vpn_peer.get("endpoint")),
    ) and ok
    local_peer = multi.peer_config("peer-local", "192.168.1.50")
    ok = check(
        "локальному участнику выдаётся домашний адрес хоста",
        local_peer.get("endpoint") == "192.168.1.10:51820",
        str(local_peer.get("endpoint")),
    ) and ok
    ok = check(
        "адреса участников не пересекаются",
        vpn_peer.get("virtualIp") == "10.10.0.2"
        and local_peer.get("virtualIp") == "10.10.0.3",
        "%s / %s" % (vpn_peer.get("virtualIp"), local_peer.get("virtualIp")),
    ) and ok
    ok = check(
        "пересылка между участниками по умолчанию выключена",
        multi._forwarding_on is False,
    ) and ok
    ok = check(
        "правила firewall по умолчанию не наши",
        multi._firewall_on is False,
    ) and ok
    ok = check(
        "метрика туннеля 5 (маршрут 10.10.0.0/24 в приоритете)",
        lan_vpn.TUNNEL_METRIC == 5,
        str(lan_vpn.TUNNEL_METRIC),
    ) and ok
    ok = check(
        "имена правил firewall заданы константами",
        lan_vpn.FIREWALL_RULE_SUBNET == "GarnyDS LAN relay"
        and lan_vpn.FIREWALL_RULE_PORTS == "GarnyDS LAN ports",
        "%s / %s" % (lan_vpn.FIREWALL_RULE_SUBNET, lan_vpn.FIREWALL_RULE_PORTS),
    ) and ok
    forwarded_ports = lan_vpn.game_ports()
    ok = check(
        "firewall-порты включают служебный канал и Battlefield 2",
        8099 in forwarded_ports and 16567 in forwarded_ports and 29900 in forwarded_ports,
        str(forwarded_ports[:10]),
    ) and ok
    ok = check(
        "список портов для netsh без пробелов",
        " " not in lan_vpn.ports_argument() and "8099" in lan_vpn.ports_argument().split(","),
        lan_vpn.ports_argument()[:60],
    ) and ok
    ok = check(
        "снятие пересылки без включения безопасно",
        multi._disable_star_forwarding() is None,
    ) and ok
    ok = check("выключение хоста с двумя каналами", multi.disable("check").get("ok") is True) and ok
    ok = check(
        "кандидаты очищены при выключении",
        multi._host_candidates == [],
        str(multi._host_candidates),
    ) and ok

    # ------------------------------------------------ диагностика в интерфейсе
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    index_html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    ok = check(
        "в окне виртуальной LAN есть строка диагностики моста",
        'id="lan-relay"' in index_html,
    ) and ok
    ok = check(
        "элемент диагностики найден в app.js",
        'lanRelay: $("lan-relay")' in app_js,
    ) and ok
    ok = check(
        "счётчики моста выводятся в интерфейс",
        "function renderLanRelay" in app_js
        and "renderLanRelay(data.relay)" in app_js
        and "renderLanRelay(status.relay)" in app_js,
    ) and ok
    relay_stats = mesh.stats()
    ok = check(
        "интерфейс читает те же поля статистики, что отдаёт мост",
        all(field in relay_stats for field in ("transited", "reinject", "noPeers", "peers")),
        str(sorted(relay_stats)),
    ) and ok
    ok = check(
        "старое имя ключа transit больше не отдаётся",
        "transit" not in relay_stats and "transited" in relay_stats,
        str(sorted(relay_stats)),
    ) and ok

    LINES.append("")
    LINES.append("ИТОГ: %s" % ("все проверки пройдены" if ok else "есть ошибки"))
    REPORT.write_text("\n".join(LINES), encoding="utf-8")
    print("\n".join(LINES))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
