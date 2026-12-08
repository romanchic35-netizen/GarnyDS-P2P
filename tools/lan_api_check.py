"""Живой тест виртуальной LAN GarnyDS: API + WebSocket (без wireguard.exe).

Проверяет на запущенном сервере:
  1) GET /api/lan/status — модули не готовы, папка ещё не создана;
  2) POST /api/lan/toggle — бэкенд создаёт lan_modules и просит файлы;
  3) после появления fake-файлов включение хоста даёт 10.10.0.1 и endpoint;
  4) WS lan_request возвращает lan_connect с готовым конфигом 10.10.0.2;
  5) WS lan_ip публикует адрес участника в комнате;
  6) /api/lan/status не содержит локального поля room (его затирало
     состояние комнаты хоста и участник видел ложное «хост не включил LAN»);
  7) участник, подключившийся с сетевого адреса (не 127.0.0.1), тоже
     получает конфиг — раньше хостом считался только loopback;
  8) включение с конфигом хоста даёт роль «участник» (10.10.0.2), а не хост;
  9) выключение тумблера очищает состояние.

Служба туннеля и UPnP подменяются заглушками, поэтому тест безопасен.

Запуск: python tools\\lan_api_check.py
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import ssl
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

OUT = ROOT / "tools" / "lan_api_check.txt"
SSL_CTX = ssl._create_unverified_context()
lines: list[str] = []


def report(text: str) -> None:
    lines.append(text)
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))


def check(name: str, condition: bool, detail: str = "") -> bool:
    mark = "ОК  " if condition else "ОШИБКА"
    report("%s %s%s" % (mark, name, (" — " + detail) if detail and not condition else ""))
    return bool(condition)


def http_json(url: str, payload: dict | None = None) -> tuple[int, dict]:
    if payload is None:
        request = urllib.request.Request(url, method="GET")
    else:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urllib.request.urlopen(request, timeout=20, context=SSL_CTX) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def detect_scheme(port: int) -> str:
    """Сервер GarnyDS по умолчанию работает по HTTPS с самоподписанным сертификатом."""
    for scheme in ("https", "http"):
        try:
            status, _data = http_json("%s://127.0.0.1:%d/api/health" % (scheme, port))
            if status == 200:
                return scheme
        except Exception:  # noqa: BLE001
            continue
    return "http"


async def ws_checks(port: int, scheme: str = "http") -> bool:
    import websockets

    ok = True
    secure = scheme == "https"
    base = "%s://127.0.0.1:%d/ws" % ("wss" if secure else "ws", port)
    options = {"ssl": SSL_CTX} if secure else {}
    async with websockets.connect(base + "?name=" + urllib.parse.quote("Хост"), **options) as host:
        welcome = json.loads(await asyncio.wait_for(host.recv(), 20))
        ok = check("хост получил welcome", welcome.get("type") == "welcome") and ok
        ok = check("в welcome есть состояние LAN", isinstance(welcome.get("lan"), dict)) and ok
        ok = check(
            "хост помечен создателем комнаты",
            welcome.get("isHost") is True
            and welcome.get("hostId") == welcome.get("peerId"),
            str({k: welcome.get(k) for k in ("peerId", "isHost", "hostId")}),
        ) and ok

        guest_url = base + "?name=" + urllib.parse.quote("Участник")
        async with websockets.connect(guest_url, **options) as guest:
            guest_welcome = json.loads(await asyncio.wait_for(guest.recv(), 20))
            ok = check(
                "участник получил welcome", guest_welcome.get("type") == "welcome"
            ) and ok
            ok = check(
                "гость видит hostId хоста",
                bool(guest_welcome.get("hostId"))
                and guest_welcome.get("hostId") == welcome.get("peerId"),
                str(guest_welcome.get("hostId")),
            ) and ok
            await host.recv()  # peer-joined

            await guest.send(json.dumps({"type": "lan_request"}))
            reply = None
            for _ in range(12):
                message = json.loads(await asyncio.wait_for(guest.recv(), 20))
                if message.get("type") == "lan_connect":
                    reply = message
                    break
            ok = check("lan_connect получен", reply is not None, "нет ответа") and ok
            if reply is not None:
                ok = check(
                    "lan_connect содержит конфиг",
                    "[Interface]" in str(reply.get("config")),
                    str(reply)[:200],
                ) and ok
                ok = check(
                    "конфиг участника с адресом 10.10.0.2",
                    "Address = 10.10.0.2/32" in str(reply.get("config")),
                ) and ok
                ok = check(
                    "конфиг участника с endpoint хоста",
                    "Endpoint = " in str(reply.get("config")),
                ) and ok

            await guest.send(json.dumps({"type": "lan_ip", "ip": "10.10.0.2"}))
            announced = None
            for _ in range(12):
                message = json.loads(await asyncio.wait_for(host.recv(), 20))
                if message.get("type") == "lan_ip":
                    announced = message
                    break
            ok = check(
                "адрес участника разослан комнате",
                bool(announced) and announced.get("ip") == "10.10.0.2",
                str(announced),
            ) and ok
            ok = check(
                "welcome содержит карту LAN-адресов",
                isinstance(guest_welcome.get("lanIps"), dict),
                str(guest_welcome.get("lanIps")),
            ) and ok
    return ok


async def remote_guest_check(port: int, scheme: str, address: str) -> tuple[bool, str, str]:
    """Участник с сетевого адреса (не 127.0.0.1) просит конфиг у хоста.

    Сервер слушает 0.0.0.0, поэтому подключение по локальному адресу компьютера
    — это уже «удалённый» клиент. Раньше бэкенд считал хостом только loopback и
    отвечал такому участнику «Хост не включил виртуальную LAN».
    Возвращает (успех, конфиг, диагностика).
    """
    import websockets

    if not address:
        return False, "", "нет сетевого адреса"
    secure = scheme == "https"
    url = "%s://%s:%d/ws?name=%s" % (
        "wss" if secure else "ws",
        address,
        port,
        urllib.parse.quote("Удалённый"),
    )
    options = {"ssl": SSL_CTX} if secure else {}
    async with websockets.connect(url, **options) as guest:
        welcome = json.loads(await asyncio.wait_for(guest.recv(), 20))
        await guest.send(json.dumps({"type": "lan_request"}))
        reply = None
        for _ in range(12):
            message = json.loads(await asyncio.wait_for(guest.recv(), 20))
            if message.get("type") == "lan_connect":
                reply = message
                break
        config = str((reply or {}).get("config") or "")
        error = str((reply or {}).get("error") or "")
        ok = (
            welcome.get("isHost") is False
            and "[Interface]" in config
            and "Address = 10.10.0." in config
        )
        detail = error or str(reply)[:200]
        return ok, config, detail


def main() -> int:
    folder = pathlib.Path(tempfile.mkdtemp(prefix="garnyds_lan_api_")) / "lan_modules"
    os.environ["GARNYDS_LAN_MODULES"] = str(folder)
    os.environ["GARNYDS_LAN_NO_OPEN"] = "1"
    # Системный WireGuard (реестр/PATH) не учитываем — только папка модулей.
    os.environ["GARNYDS_LAN_NO_SYSTEM_EXE"] = "1"

    import main as app_main

    lan_vpn = app_main.lan_vpn
    if lan_vpn is None:
        report("ОШИБКА: lan_vpn не импортировался: %s" % app_main.LAN_IMPORT_ERROR)
        OUT.write_text("\n".join(lines), encoding="utf-8")
        return 1
    # Ручной путь пишется в config.json — вернём исходное значение в конце.
    original_config = app_main.load_config()
    # Заглушки: не трогаем настоящую службу WireGuard, UPnP и сокеты ретранслятора.
    lan_vpn.LanNetwork._install_tunnel = lambda self, path, wait_seconds=0.0: True
    lan_vpn.LanNetwork._uninstall_tunnel = lambda self: None
    lan_vpn.LanNetwork._open_upnp = lambda self, candidates: None
    lan_vpn.LanNetwork._close_upnp = lambda self: None
    lan_vpn.LanNetwork._start_relay = lambda self: None

    ok = True
    # Ручной путь из прошлых запусков убираем: тест стартует с пустой папкой.
    app_main.save_config({"wireguard_exe": ""})
    lan_vpn.set_exe_path("")
    port = app_main.find_free_port(8223, 5)
    report("порт: %d" % port)
    server = app_main.start_server(port)
    if not app_main.wait_for_server(port, 25):
        report("ОШИБКА: сервер не поднялся")
        OUT.write_text("\n".join(lines), encoding="utf-8")
        return 1
    base = "http://127.0.0.1:%d" % port
    try:
        scheme = detect_scheme(port)
        report("схема: %s" % scheme)
        base = "%s://127.0.0.1:%d" % (scheme, port)
        status, data = http_json(base + "/api/lan/status")
        ok = check("GET /api/lan/status 200", status == 200) and ok
        ok = check("модуль LAN доступен", data.get("available") is True, str(data)[:200]) and ok
        ok = check("модули не готовы", (data.get("modules") or {}).get("ready") is False) and ok
        ok = check("папка ещё не создана", folder.is_dir() is False, str(folder)) and ok
        ok = check(
            "в списке обязателен только wireguard.exe",
            [item.get("name") for item in (data.get("modules") or {}).get("files", [])]
            == ["wireguard.exe"],
            str((data.get("modules") or {}).get("files")),
        ) and ok

        status, data = http_json(base + "/api/lan/toggle", {"enabled": True})
        ok = check("toggle просит файлы", data.get("needsFiles") is True, str(data)[:200]) and ok
        ok = check("папка НЕ создаётся автоматически", folder.is_dir() is False, str(folder)) and ok
        ok = check(
            "путь к папке в ответе",
            str(data.get("path") or "").endswith("lan_modules"),
            str(data.get("path")),
        ) and ok
        ok = check(
            "в ответе есть состояние wireguard.exe",
            isinstance(data.get("exe"), dict),
            str(data.get("exe"))[:200],
        ) and ok

        # Ручной выбор пути: API /api/lan/exe-path (без системного диалога).
        manual = folder.parent / "manual" / "wireguard.exe"
        manual.parent.mkdir(parents=True, exist_ok=True)
        manual.write_bytes(b"MZ manual")
        status, data = http_json(base + "/api/lan/exe-path", {"path": str(manual)})
        ok = check("POST /api/lan/exe-path 200", status == 200, str(data)[:200]) and ok
        ok = check("путь сохранён", data.get("path") == str(manual), str(data.get("path"))) and ok
        ok = check(
            "wireguard.exe найден по ручному пути",
            (data.get("exe") or {}).get("path") == str(manual),
            str(data.get("exe")),
        ) and ok

        # /api/lan/pick-exe с заглушкой диалога возвращает тот же путь.
        lan_vpn.ask_wireguard_exe = lambda: str(manual)
        status, data = http_json(base + "/api/lan/pick-exe", {})
        ok = check("POST /api/lan/pick-exe 200", status == 200, str(data)[:200]) and ok
        ok = check("диалог вернул путь", data.get("path") == str(manual), str(data.get("path"))) and ok

        status, data = http_json(base + "/api/lan/exe-path", {"path": ""})
        ok = check("сброс ручного пути", status == 200 and data.get("path") == "", str(data)[:200]) and ok

        folder.mkdir(parents=True, exist_ok=True)
        (folder / "wireguard.exe").write_bytes(b"MZ fake")
        (folder / "wintun.dll").write_bytes(b"MZ fake")  # не обязателен для LAN

        status, data = http_json(base + "/api/lan/toggle", {"enabled": True})
        ok = check("хост включил LAN", data.get("ok") is True, str(data)[:300]) and ok
        ok = check(
            "виртуальный IP хоста 10.10.0.1",
            (data.get("status") or {}).get("virtualIp") == "10.10.0.1",
            str((data.get("status") or {}).get("virtualIp")),
        ) and ok
        ok = check(
            "порт прослушивания 51820",
            (data.get("status") or {}).get("listenPort") == 51820,
        ) and ok

        ok = asyncio.run(ws_checks(port, scheme)) and ok

        # /api/lan/status — состояние этого компьютера, без поля room: раньше
        # локальный room затирал в интерфейсе состояние комнаты хоста.
        status, data = http_json(base + "/api/lan/status")
        ok = check(
            "статус LAN без локального поля room",
            "room" not in data,
            str(sorted(data.keys())),
        ) and ok

        # Участник с сетевого адреса (не loopback) должен получать конфиг.
        remote_addresses = [
            ip for ip in app_main.collect_ipv4_addresses() if not str(ip).startswith("127.")
        ]
        remote_address = remote_addresses[0] if remote_addresses else ""
        report("сетевой адрес для проверки: %s" % (remote_address or "нет"))
        remote_config = ""
        if remote_address:
            remote_ok, remote_config, remote_detail = asyncio.run(
                remote_guest_check(port, scheme, remote_address)
            )
            ok = check(
                "участник с сетевого IP получает конфиг (не только хост)",
                remote_ok,
                remote_detail,
            ) and ok
        else:
            report("ПРОПУСК: нет сетевого адреса — шаг удалённого участника не проверен")

        # Конфиг от хоста превращает программу в участника, а не в хост.
        if remote_config:
            status, data = http_json(
                base + "/api/lan/toggle", {"enabled": True, "config": remote_config}
            )
            role = (data.get("status") or {}).get("role")
            ok = check(
                "включение с конфигом даёт роль «участник»",
                data.get("ok") is True and role == "guest",
                "%s / %s" % (data.get("ok"), role),
            ) and ok
            ok = check(
                "адрес участника 10.10.0.2",
                (data.get("status") or {}).get("virtualIp") == "10.10.0.2",
                str((data.get("status") or {}).get("virtualIp")),
            ) and ok
        else:
            report("ПРОПУСК: конфиг участника не получен — роль не проверена")

        status, data = http_json(base + "/api/bans")
        ok = check("GET /api/bans 200", status == 200, str(data)[:200]) and ok
        ok = check(
            "список банов пуст",
            data.get("banned") == [] and data.get("count") == 0,
            str(data)[:200],
        ) and ok
        status, data = http_json(base + "/api/bans/unban", {"ip": "203.0.113.9"})
        ok = check(
            "разбан неизвестного IP безопасен",
            status == 200 and data.get("count") == 0,
            str(data)[:200],
        ) and ok
        try:
            http_json(base + "/api/bans/unban", {"ip": ""})
            empty_rejected = False
        except urllib.error.HTTPError as exc:
            empty_rejected = exc.code == 400
        ok = check("пустой IP для разбана отклонён", empty_rejected) and ok
        # Кнопка «Открыть папку lan_modules» удалена вместе с маршрутом.
        try:
            http_json(base + "/api/lan/open-folder", {})
            folder_route = False
        except urllib.error.HTTPError as exc:
            folder_route = exc.code == 404
        ok = check("маршрут open-folder удалён", folder_route) and ok

        status, data = http_json(base + "/api/lan/toggle", {"enabled": False})
        ok = check("выключение через API", data.get("ok") is True) and ok
        ok = check("LAN выключена", (data.get("status") or {}).get("enabled") is False) and ok
    except Exception as exc:  # noqa: BLE001
        report("ОШИБКА: %s: %s" % (type(exc).__name__, exc))
        ok = False
    finally:
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        try:
            app_main.save_config(
                {"wireguard_exe": str(original_config.get("wireguard_exe") or "")}
            )
        except Exception:  # noqa: BLE001
            pass

    report("ИТОГ: %s" % ("тест пройден" if ok else "есть ошибки"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
