"""Комплексная проверка безопасности GarnyDS.

Что проверяется:
  1. Статический аудит: TLS 1.2/1.3, E2EE (PBKDF2 + AES-GCM 256), brute-force
     защита, лимиты комнаты/сообщения, file_id из secrets, закрытие UPnP в
     четырёх точках, отсутствие опасных innerHTML-вставок.
  2. Сертификат: ECDSA P-256, SAN, срок; SSL-контекст только TLS 1.2/1.3.
  3. Реальный HTTPS: TLS 1.0/1.1 отклоняются, TLS 1.2 и 1.3 работают.
  4. Brute-force: 3 неверных пароля с одного IP -> бан на 15 минут.
  5. Кик и бан участника хостом; гость не может модерировать.
  6. Лимит комнаты 8 участников и лимит WS-сообщения 64 КБ.
  7. Файловый HTTPS-раздатчик: скачивание, 404 на чужой file_id и Path Traversal.
  8. E2EE в браузере (Web Crypto): шифрование, расшифровка, чужой пароль.
  9. XSS: HTML в нике и тексте чата остаётся текстом (нет узлов img/script).
 10. UPnP: shutdown-обработчик FastAPI, atexit, окно, выход процесса.

Запуск: python tools/security_check.py
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402

from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    wait_port,
)

OUT = ROOT / "tools" / "security_report.txt"
SSL_CTX = ssl._create_unverified_context()
lines: list[str] = []
failed = 0


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


def report_bool(condition: bool, message: str) -> bool:
    report(message, bool(condition))
    return bool(condition)


def read_text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def lan_ip() -> str:
    for ip in app_main.collect_ipv4_addresses():
        if not str(ip).startswith("127."):
            return str(ip)
    return ""


def static_audit() -> bool:
    report("--- 1. Статический аудит исходников ---")
    main_src = read_text("app/main.py")
    js = read_text("app/static/app.js")
    html = read_text("app/static/index.html")
    css = read_text("app/static/styles.css")
    ok = True

    for marker, title in (
        ("minimum_version = ssl.TLSVersion.TLSv1_2", "TLS: минимум TLSv1.2"),
        ("maximum_version = ssl.TLSVersion.TLSv1_3", "TLS: максимум TLSv1.3"),
        ("OP_NO_TLSv1_1", "TLS: TLSv1.1 запрещён"),
        ("OP_NO_COMPRESSION", "TLS: сжатие (CRIME) отключено"),
        ("ec.generate_private_key(ec.SECP256R1())", "сертификат: ECDSA P-256"),
        ("secrets.token_urlsafe(32)", "file_id: secrets.token_urlsafe(32)"),
        ("FILE_ID_RE", "file_id: строгая проверка формата"),
        ("class LoginGuard", "brute-force: LoginGuard"),
        ("LOGIN_FAIL_LIMIT = 3", "brute-force: 3 попытки"),
        ("LOGIN_BAN_SECONDS = 15 * 60", "brute-force: бан 15 минут"),
        ("MAX_PEERS = 8", "лимит комнаты: 8 участников"),
        ("MAX_WS_MESSAGE_BYTES = 64 * 1024", "лимит сообщения: 64 КБ"),
        ("RESERVED_SIGNALS", "WS: защита от подделки служебных событий"),
        ("guard.ban(target_ip, HOST_BAN_SECONDS)", "модерация: бан по IP"),
        ('"moderate"', "модерация: команда moderate"),
        ("window.events.closed +=", "UPnP: закрытие по events.closed"),
        ("lifespan=lifespan", "UPnP: закрытие в lifespan/shutdown"),
        ("close_upnp_on_shutdown()", "UPnP: вызов закрытия при остановке"),
        ("atexit.register(shutdown_upnp", "UPnP: закрытие через atexit"),
        ('shutdown_upnp("process-exit")', "UPnP: закрытие перед os._exit"),
        ('@app.post("/api/upnp/close")', "UPnP: кнопка выхода (/api/upnp/close)"),
        ("apply_tls(config)", "TLS применяется к uvicorn.Config"),
        ("IPV6_V6ONLY", "IPv6: отдельный слушатель не забирает IPv4"),
        ("ROOM_CODE_CHARS_V6 = 31", "код комнаты IPv6: 31 символ"),
        ("def collect_ipv6_addresses", "IPv6: только глобальные адреса"),
        ("def ensure_firewall_rules", "брандмауэр: правило для портов комнаты"),
        ('"protocol=TCP"', "брандмауэр: правило только для TCP"),
    ):
        ok = report_bool(marker in main_src, f"main.py: {title}") and ok

    ok = report_bool(
        '"remoteip="' not in main_src and '"profile=any"' in main_src,
        "main.py: правило брандмауэра без ограничения адресов (IPv4 и IPv6)",
    ) and ok

    ok = report_bool(
        main_src.count("apply_tls(config)") >= 2,
        "main.py: TLS и для сигналинга, и для файлового сервера",
    ) and ok
    ok = report_bool(
        "ws_max_size" in main_src,
        "main.py: uvicorn ws_max_size ограничивает WS-сообщение",
    ) and ok
    ok = report_bool(
        "if len(others) >= MAX_PEERS" in main_src,
        "main.py: девятый участник получает room-full",
    ) and ok
    ok = report_bool(
        "if not is_host:" in main_src,
        "main.py: модерировать может только хост (is_host)",
    ) and ok
    ok = report_bool(
        "target == peer_id" in main_src,
        "main.py: хост не может кикнуть сам себя",
    ) and ok

    for marker, title in (
        ("prepareChatCrypto", "E2EE: prepareChatCrypto"),
        ("PBKDF2", "E2EE: PBKDF2"),
        ("AES-GCM", "E2EE: AES-GCM"),
        ("length: 256", "E2EE: ключ 256 бит"),
        ("E2EE_ITERATIONS = 210000", "E2EE: 210000 итераций PBKDF2"),
        ("window.crypto.getRandomValues(new Uint8Array(12))", "E2EE: случайный IV"),
        ("appendChatText(text, opts.text", "XSS: текст чата через текстовые узлы"),
        ("document.createTextNode", "XSS: текст чата из текстовых узлов"),
        ("link.textContent = label", "XSS: ссылка в чате через textContent"),
        ("peer.nameEl.textContent = name", "XSS: ник через textContent"),
        ("author.textContent = cleanName", "XSS: автор сообщения через textContent"),
        ("moderatePeer", "модерация: moderatePeer"),
        ("peer-kick", "модерация: кнопка «Кик»"),
        ("peer-ban", "модерация: кнопка «Бан»"),
        ("state.isHost", "модерация: права хоста на клиенте"),
        ("https://${hostForUrl(host)}:${state.sharePort}/download/", "файлы: HTTPS-ссылка"),
        ("https://${hostForUrl(host)}:${state.sharePort}/media/", "кинозал: HTTPS-ссылка"),
        ('message.type === "banned"', "клиент: обработка бана"),
    ):
        ok = report_bool(marker in js, f"app.js: {title}") and ok

    ok = report_bool(
        js.count("hostForUrl(") >= 5,
        "app.js: IPv6-адреса в ссылках в квадратных скобках (%d)" % js.count("hostForUrl("),
    ) and ok

    dangerous = re.findall(
        r"innerHTML\s*=\s*[^;\n]*(?:message\.|peer\.name|file\.name|\.text\b)",
        js,
    )
    ok = report_bool(
        not dangerous,
        "app.js: нет innerHTML с пользовательскими данными (%d)" % len(dangerous),
    ) and ok
    ok = report_bool("gamesEsc(" in js, "app.js: игры экранируют данные") and ok
    ok = report_bool(".peer-mod" in css, "styles.css: кнопки модерации оформлены") and ok
    ok = report_bool(
        "до 8 участников" in html and "1 / 8" in html,
        "index.html: лимит комнаты 8 указан в интерфейсе",
    ) and ok
    ok = report_bool(
        not re.search(r"\son(?:error|load|click)\s*=", html, re.IGNORECASE),
        "index.html: нет inline-обработчиков событий",
    ) and ok
    return ok


def check_certificates() -> bool:
    report("--- 2. Сертификат и TLS-контекст ---")
    ok = True
    certificates = app_main.ensure_certificates()
    ok = report_bool(bool(certificates), "сертификаты созданы или уже годны") and ok
    if not certificates:
        return False
    cert_path, key_path = certificates
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    ok = report_bool(
        isinstance(key, ec.EllipticCurvePrivateKey)
        and isinstance(key.curve, ec.SECP256R1),
        "ключ сертификата: ECDSA P-256",
    ) and ok
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    names = san.get_values_for_type(x509.DNSName)
    ok = report_bool("localhost" in names, "SAN: localhost / имя ПК") and ok
    ok = report_bool(bool(san.get_values_for_type(x509.IPAddress)), "SAN: IP-адреса") and ok
    ip_values = [str(item) for item in san.get_values_for_type(x509.IPAddress)]
    global_v6 = app_main.global_ipv6_address()
    v6_entries = [item for item in ip_values if ":" in item]
    if global_v6:
        ok = report_bool(
            global_v6 in ip_values,
            "SAN: глобальный IPv6 %s" % global_v6,
        ) and ok
    else:
        ok = report_bool(
            not v6_entries,
            "SAN: IPv6 только при наличии глобального адреса (%s)" % (v6_entries or "нет"),
        ) and ok
    meta_path = cert_path.parent / app_main.CERT_META_NAME
    meta = json.loads(meta_path.read_text(encoding="utf-8") or "{}")
    ok = report_bool(meta.get("scheme") == app_main.CERT_SCHEME, "мета: схема сертификата") and ok
    context = app_main.server_ssl_context()
    ok = report_bool(context is not None, "SSL-контекст собран") and ok
    if context is not None:
        ok = report_bool(
            context.minimum_version == ssl.TLSVersion.TLSv1_2,
            "контекст: минимум TLSv1.2",
        ) and ok
        ok = report_bool(
            context.maximum_version == ssl.TLSVersion.TLSv1_3,
            "контекст: максимум TLSv1.3",
        ) and ok
    return ok


def tls_handshake(port: int, low: ssl.TLSVersion, high: ssl.TLSVersion) -> str:
    """Возвращает версию протокола, 'error:...' или 'unsupported'."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        context.minimum_version = low
        context.maximum_version = high
    except (ValueError, ssl.SSLError):
        return "unsupported"
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=8) as raw:
            with context.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                return str(tls.version() or "?")
    except (ssl.SSLError, OSError) as exc:
        return "error:%s" % exc


def start_app_server() -> tuple[int, object]:
    port = free_port()
    registry = app_main.FileRegistry()
    upnp = app_main.UpnpController()
    upnp.configure(port, 0)
    server = app_main.start_server(port, registry, 0, upnp)
    if not wait_port(port, 25):
        raise RuntimeError("сервер GarnyDS не поднялся на порту %s" % port)
    return port, server


def check_tls_endpoint(port: int) -> bool:
    report("--- 3. HTTPS: только TLS 1.2 и TLS 1.3 ---")
    ok = True
    version = tls_handshake(port, ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_2)
    ok = report_bool(version == "TLSv1.2", f"TLS 1.2 подключение: {version}") and ok
    version = tls_handshake(port, ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_3)
    ok = report_bool(version == "TLSv1.3", f"TLS 1.3 подключение: {version}") and ok
    version = tls_handshake(port, ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1)
    ok = report_bool(version.startswith(("error", "unsupported")), f"TLS 1.0 отклонён: {version}") and ok
    version = tls_handshake(port, ssl.TLSVersion.TLSv1_1, ssl.TLSVersion.TLSv1_1)
    ok = report_bool(version.startswith(("error", "unsupported")), f"TLS 1.1 отклонён: {version}") and ok
    return ok


def http_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10, context=SSL_CTX) as response:
        return json.loads(response.read().decode("utf-8"))


def post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10, context=SSL_CTX) as response:
        return json.loads(response.read().decode("utf-8"))


def http_status(url: str, context: ssl.SSLContext | None = None) -> int | str:
    try:
        with urllib.request.urlopen(url, timeout=15, context=context or SSL_CTX) as response:
            response.read()
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception as exc:  # noqa: BLE001
        return "error:%s" % type(exc).__name__


# --------------------------------------------------------------------------- #
#  WebSocket-хелперы
# --------------------------------------------------------------------------- #
async def ws_open(url: str, timeout: float = 15.0):
    from websockets.asyncio.client import connect

    return await connect(
        url,
        ssl=SSL_CTX,
        open_timeout=timeout,
        close_timeout=5,
        max_size=None,
        ping_interval=None,
    )


async def ws_recv(ws, timeout: float = 15.0):
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout)
    except Exception:  # noqa: BLE001
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def ws_closed(ws, timeout: float = 15.0):
    """Ждёт закрытия сокета и возвращает код (None — не закрылся)."""
    from websockets.exceptions import ConnectionClosed

    try:
        while True:
            await asyncio.wait_for(ws.recv(), timeout)
    except ConnectionClosed as exc:
        return exc.code
    except Exception:  # noqa: BLE001
        return None


async def ws_close(ws) -> None:
    try:
        await ws.close()
    except Exception:  # noqa: BLE001
        pass


async def ws_wait(ws, wanted, timeout: float = 15.0):
    """Ждёт сообщение одного из типов wanted (str или набор), пропуская остальные."""
    wanted_set = {wanted} if isinstance(wanted, str) else set(wanted)
    deadline = time.time() + timeout
    while time.time() < deadline:
        message = await ws_recv(ws, max(0.5, deadline - time.time()))
        if message is None:
            return None
        if message.get("type") in wanted_set:
            return message
    return None


def check_room_limits(port: int) -> bool:
    report("--- 6. Лимиты комнаты (8 участников) и сообщения (64 КБ) ---")

    async def scenario() -> bool:
        base = "wss://127.0.0.1:%d/ws" % port
        ok = True
        sockets = []
        for index in range(app_main.MAX_PEERS):
            ws = await ws_open("%s?name=limit%d" % (base, index))
            hello = await ws_recv(ws)
            sockets.append((ws, hello))
        joined = [hello for _, hello in sockets]
        ok = report_bool(
            all(hello and hello.get("type") == "welcome" for hello in joined),
            "8 участников вошли в комнату",
        ) and ok
        welcome = joined[0] or {}
        ok = report_bool(welcome.get("maxPeers") == 8, "welcome.maxPeers = 8") and ok
        ok = report_bool(
            welcome.get("maxMessageBytes") == app_main.MAX_WS_MESSAGE_BYTES,
            "welcome.maxMessageBytes = %d" % app_main.MAX_WS_MESSAGE_BYTES,
        ) and ok
        ok = report_bool(welcome.get("name") == "limit0", "ник участника дошёл до сервера") and ok

        ninth = await ws_open("%s?name=limit9" % base)
        message = await ws_recv(ninth)
        code = await ws_closed(ninth)
        ok = report_bool(
            bool(message) and message.get("type") == "room-full",
            "девятый участник получил room-full (%s)" % message,
        ) and ok
        ok = report_bool(code == 4000, "девятый участник отключён кодом 4000 (%s)" % code) and ok
        await ws_close(ninth)

        ws, _ = sockets[0]
        oversize = json.dumps(
            {"type": "chat", "text": "x" * (app_main.MAX_WS_MESSAGE_BYTES + 1024)}
        )
        await ws.send(oversize)
        code = await ws_closed(ws)
        ok = report_bool(
            code == 1009,
            "сообщение больше 64 КБ закрывает сокет кодом 1009 (%s)" % code,
        ) and ok
        for sock, _ in sockets[1:]:
            await ws_close(sock)
        return ok

    return asyncio.run(scenario())


def check_network_api(port: int) -> bool:
    report("--- 5. /api/network: https-раздача и блок security ---")
    data = http_json("https://127.0.0.1:%d/api/network" % port)
    security = data.get("security") or {}
    ok = True
    ok = report_bool(data.get("shareScheme") == "https", "shareScheme = https (%s)" % data.get("shareScheme")) and ok
    ok = report_bool(security.get("tls") is True, "security.tls = True") and ok
    ok = report_bool(security.get("tlsMin") == "TLSv1.2", "security.tlsMin = TLSv1.2") and ok
    ok = report_bool(security.get("tlsMax") == "TLSv1.3", "security.tlsMax = TLSv1.3") and ok
    ok = report_bool(
        security.get("maxMessageBytes") == app_main.MAX_WS_MESSAGE_BYTES,
        "security.maxMessageBytes = %d" % app_main.MAX_WS_MESSAGE_BYTES,
    ) and ok
    ok = report_bool(security.get("loginAttempts") == 3, "security.loginAttempts = 3") and ok
    ok = report_bool(
        int(security.get("loginBanSeconds") or 0) == 900, "security.loginBanSeconds = 900"
    ) and ok
    ok = report_bool(
        isinstance(security.get("banned"), int),
        "security.banned — число активных блокировок",
    ) and ok
    ok = report_bool(
        isinstance(data.get("ipv6Available"), bool) and isinstance(data.get("ipv6Supported"), bool),
        "ipv6Available и ipv6Supported — флаги",
    ) and ok
    ipv6 = str(data.get("ipv6") or "")
    ok = report_bool(
        not ipv6 or app_main.normalize_ipv6(ipv6) == ipv6,
        "ipv6 — нормализованный адрес или пусто (%s)" % (ipv6 or "нет"),
    ) and ok
    ipv6_url = str(data.get("ipv6Url") or "")
    ok = report_bool(
        (not ipv6 and not ipv6_url) or (ipv6 and ipv6_url.startswith("https://[")),
        "ipv6Url — ссылка IPv6 в скобках (%s)" % (ipv6_url or "нет"),
    ) and ok
    return ok


def check_moderation_kick(port: int, ip: str = "") -> bool:
    report("--- 6. Модерация: кик участника хостом ---")

    async def scenario() -> bool:
        base = "wss://127.0.0.1:%d/ws" % port
        # Гость подключается по LAN IP: иначе loopback-адрес тоже считается хостом.
        guest_base = "wss://%s:%d/ws" % (ip, port) if ip else base
        ok = True
        for _ in range(60):
            if http_json("https://127.0.0.1:%d/api/network" % port).get("peers") == 0:
                break
            await asyncio.sleep(0.25)
        host = await ws_open(base + "?name=host")
        host_hello = await ws_wait(host, "welcome")
        ok = report_bool(
            bool(host_hello) and host_hello.get("isHost") is True,
            "хост (loopback): isHost = True",
        ) and ok
        guest = await ws_open(guest_base + "?name=guest")
        guest_hello = await ws_wait(guest, "welcome")
        guest_id = (guest_hello or {}).get("peerId") or ""
        ok = report_bool(bool(guest_id), "гость получил peerId (%s)" % guest_id) and ok
        joined = await ws_wait(host, "peer-joined")
        ok = report_bool(
            bool(joined) and joined.get("peerId") == guest_id, "хост увидел peer-joined"
        ) and ok
        host_id = (host_hello or {}).get("peerId") or ""
        if ip:
            ok = report_bool(
                (guest_hello or {}).get("isHost") is False, "гость с %s не хост" % ip
            ) and ok
            # Гость пытается кикнуть хоста — сервер обязан игнорировать команду.
            await guest.send(
                json.dumps({"type": "moderate", "action": "kick", "peerId": host_id})
            )
            await asyncio.sleep(0.5)
            await host.send(json.dumps({"type": "chat", "text": "ping"}))
            relayed = await ws_wait(guest, "chat", 5)
            ok = report_bool(
                bool(relayed),
                "команда moderate от гостя проигнорирована (хост на связи)",
            ) and ok
        else:
            report("LAN IP не найден: проверка авторизации moderate пропущена")
        await host.send(json.dumps({"type": "moderate", "action": "kick", "peerId": guest_id}))
        kicked = await ws_wait(guest, "kicked")
        code = await ws_closed(guest)
        ok = report_bool(bool(kicked), "гость получил kicked (%s)" % kicked) and ok
        ok = report_bool(code == 4003, "сокет гостя закрыт кодом 4003 (%s)" % code) and ok
        await ws_close(guest)
        await ws_close(host)
        return ok

    return asyncio.run(scenario())


def check_moderation_ban(port: int, ip: str) -> bool:
    report("--- 6. Модерация: бан участника хостом (IP %s) ---" % ip)

    async def scenario() -> bool:
        base = "wss://127.0.0.1:%d/ws" % port
        remote = "wss://%s:%d/ws" % (ip, port)
        ok = True
        host = await ws_open(base + "?name=host")
        await ws_wait(host, "welcome")
        guest = await ws_open(remote + "?name=intruder")
        guest_hello = await ws_wait(guest, "welcome")
        guest_id = (guest_hello or {}).get("peerId") or ""
        ok = report_bool(bool(guest_id), "гость с %s вошёл в комнату" % ip) and ok
        await ws_wait(host, "peer-joined")
        await host.send(json.dumps({"type": "moderate", "action": "ban", "peerId": guest_id}))
        kicked = await ws_wait(guest, "kicked")
        code = await ws_closed(guest)
        ok = report_bool(bool(kicked), "гость получил kicked (%s)" % kicked) and ok
        ok = report_bool(code == 4003, "сокет гостя закрыт кодом 4003 (%s)" % code) and ok
        await ws_close(guest)
        retry = await ws_open(remote + "?name=intruder")
        banned = await ws_wait(retry, "banned")
        retry_code = await ws_closed(retry)
        ok = report_bool(bool(banned), "повторный вход с забаненного IP отклонён") and ok
        ok = report_bool(
            int((banned or {}).get("retryAfter") or 0) > 86000,
            "бан на 24 часа (retryAfter=%s)" % (banned or {}).get("retryAfter"),
        ) and ok
        ok = report_bool(
            retry_code == 4003, "повторный вход закрыт кодом 4003 (%s)" % retry_code
        ) and ok
        await ws_close(retry)
        await ws_close(host)
        return ok

    return asyncio.run(scenario())


def check_bruteforce_live(port: int, ip: str) -> bool:
    report("--- 6. Brute-force: 3 неверных пароля -> бан IP (%s) ---" % ip)
    response = post_json(
        "https://127.0.0.1:%d/api/room/password" % port, {"password": "S3cret-room"}
    )
    ok = report_bool(response.get("password") is True, "хост задал пароль комнаты")

    async def scenario() -> bool:
        nonlocal ok
        remote = "wss://%s:%d/ws" % (ip, port)
        answers = []
        for attempt in range(1, 4):
            ws = await ws_open(remote + "?name=intruder&pw=wrong%d" % attempt)
            message = await ws_wait(ws, ("bad-password", "banned"), 12)
            code = await ws_closed(ws)
            answers.append((message or {}, code))
            await ws_close(ws)
        first, last = answers[0][0], answers[2][0]
        ok = report_bool(first.get("type") == "bad-password", "1-я попытка: bad-password") and ok
        ok = report_bool(last.get("type") == "banned", "3-я попытка: banned") and ok
        retry_after = int(last.get("retryAfter") or 0)
        ok = report_bool(retry_after >= 890, "бан на 15 минут (retryAfter=%s)" % retry_after) and ok
        ok = report_bool(answers[2][1] == 4003, "close code 4003 (%s)" % answers[2][1]) and ok

        ws = await ws_open(remote + "?name=intruder&pw=S3cret-room")
        banned = await ws_wait(ws, "banned")
        ok = report_bool(bool(banned), "верный пароль с забаненного IP не пускает") and ok
        await ws_close(ws)

        ws = await ws_open("wss://127.0.0.1:%d/ws?name=host&pw=S3cret-room" % port)
        hello = await ws_wait(ws, "welcome")
        ok = report_bool(bool(hello), "хост с loopback по-прежнему входит") and ok
        await ws_close(ws)
        return ok

    return asyncio.run(scenario())


def check_login_guard_unit() -> bool:
    report("--- 4. Brute-force: счётчик ошибок и бан (LoginGuard) ---")
    guard = app_main.LoginGuard()
    ok = True
    ok = report_bool(guard.ban_left("203.0.113.7") == 0, "новый IP не забанен") and ok
    ok = report_bool(guard.register_failure("203.0.113.7") == 0, "ошибка 1: без бана") and ok
    ok = report_bool(guard.register_failure("203.0.113.7") == 0, "ошибка 2: без бана") and ok
    ban = guard.register_failure("203.0.113.7")
    ok = report_bool(
        ban == app_main.LOGIN_BAN_SECONDS, "ошибка 3: бан на %d с" % ban
    ) and ok
    left = guard.ban_left("203.0.113.7")
    ok = report_bool(
        left >= app_main.LOGIN_BAN_SECONDS - 5, "ban_left = %d с" % left
    ) and ok
    guard.unban("203.0.113.7")
    ok = report_bool(guard.ban_left("203.0.113.7") == 0, "unban снимает блокировку") and ok
    guard.register_failure("203.0.113.8")
    guard.register_failure("203.0.113.8")
    guard.register_success("203.0.113.8")
    ok = report_bool(
        guard.register_failure("203.0.113.8") == 0,
        "успешный вход сбрасывает счётчик ошибок",
    ) and ok
    ok = report_bool(guard.register_failure("127.0.0.1") == 0, "loopback не считает ошибки") and ok
    ok = report_bool(guard.ban("127.0.0.1") == 0, "бан loopback (хост) запрещён") and ok
    ok = report_bool(
        guard.ban("203.0.113.9") == app_main.HOST_BAN_SECONDS, "бан хоста: 24 часа"
    ) and ok
    ok = report_bool(
        isinstance(guard.status().get("banned"), dict), "status() отдаёт активные баны"
    ) and ok
    return ok


def check_share_server() -> bool:
    report("--- 7. Файловый HTTPS-раздатчик (белый список file_id) ---")
    sample = ROOT / "tools" / "_security_sample.txt"
    sample.write_text("garnyds-secret-payload", encoding="utf-8")
    ok = True
    try:
        registry = app_main.FileRegistry()
        entry = registry.register(str(sample), "sample.txt")
        second = registry.register(str(sample), "sample2.txt")
        ok = report_bool(len(entry["id"]) >= 40, "file_id длиной %d" % len(entry["id"])) and ok
        ok = report_bool(entry["id"] != second["id"], "file_id уникален для каждого файла") and ok
        ok = report_bool(
            registry.get("../../app/main.py") is None, "registry.get() отвергает путь"
        ) and ok
        ok = report_bool(
            registry.get("A" * 43) is None, "registry.get() отвергает неизвестный id"
        ) and ok
        ok = report_bool(
            registry.get(entry["id"]) is not None, "registry.get() находит известный id"
        ) and ok

        port = free_port()
        server = app_main.start_share_server(port, registry)
        try:
            if not wait_port(port, 25):
                raise RuntimeError("файловый сервер не поднялся")
            base = "https://127.0.0.1:%d" % port
            request = urllib.request.Request(base + "/download/" + entry["id"])
            with urllib.request.urlopen(request, timeout=15, context=SSL_CTX) as response:
                body = response.read()
                status = int(response.status)
            ok = report_bool(
                status == 200 and body == b"garnyds-secret-payload",
                "файл скачан по HTTPS (status=%s, %d байт)" % (status, len(body)),
            ) and ok

            request = urllib.request.Request(
                base + "/media/" + entry["id"], headers={"Range": "bytes=0-6"}
            )
            with urllib.request.urlopen(request, timeout=15, context=SSL_CTX) as response:
                partial = response.read()
                partial_status = int(response.status)
            ok = report_bool(
                partial_status == 206 and partial == b"garnyds",
                "Range для кинозала: status=%s, %r" % (partial_status, partial),
            ) and ok

            code = http_status(base + "/download/" + "A" * 43)
            ok = report_bool(code == 404, "поддельный file_id -> %s" % code) and ok
            code = http_status(base + "/download/..%2F..%2Fapp%2Fmain.py")
            ok = report_bool(code in (400, 404), "Path Traversal -> %s" % code) and ok
            code = http_status(base + "/download/%s/../../app/main.py" % entry["id"])
            ok = report_bool(code in (400, 404), "вложенный переход по пути -> %s" % code) and ok
            plain = http_status("http://127.0.0.1:%d/health" % port, context=None)
            ok = report_bool(plain != 200, "HTTP на HTTPS-порт не обслуживается (%s)" % plain) and ok
        finally:
            server.should_exit = True
            time.sleep(0.5)
    finally:
        try:
            sample.unlink()
        except OSError:
            pass
    return ok


def check_upnp_api(port: int) -> bool:
    report("--- 9. UPnP HTTP API ---")
    base = "https://127.0.0.1:%d" % port
    status = http_json(base + "/api/upnp/status")
    ok = report_bool(isinstance(status, dict), "GET /api/upnp/status отвечает JSON")
    closed = post_json(base + "/api/upnp/close", {})
    ok = report_bool(
        "removed" in closed and "failed" in closed,
        "POST /api/upnp/close возвращает removed/failed (%s)" % closed,
    ) and ok
    ok = report_bool(int(closed.get("failed") or 0) == 0, "закрытие без ошибок") and ok
    return ok


def check_upnp_shutdown() -> bool:
    report("--- 9. UPnP: закрытие правил при любом выходе ---")

    class FakeUpnp:
        def __init__(self) -> None:
            self.closed = 0
            self.configured = None

        def configure(self, host_port, share_port=0, stun_port=0) -> None:
            self.configured = (host_port, share_port)

        def close_udp(self) -> dict:
            return {"ok": True, "removed": 0, "failed": 0, "ports": []}

        def close(self) -> dict:
            self.closed += 1
            ports = [self.configured[0]] if self.configured else []
            return {"ok": True, "removed": 1, "failed": 0, "ports": ports}

        def status(self) -> dict:
            return {"ok": True, "state": "closed" if self.closed else "idle"}

    import uvicorn

    ok = True
    fake = FakeUpnp()
    app = app_main.create_app(host_port=1, host_mode=True, upnp=fake)
    port = free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_port(port, 20)
    ok = report_bool(fake.configured == (1, 0), "create_app настраивает UPnP-контроллер") and ok
    server.should_exit = True
    thread.join(20)
    ok = report_bool(
        fake.closed >= 1, "lifespan shutdown закрыл правила UPnP (%d)" % fake.closed
    ) and ok

    app_main._active_upnp = None  # noqa: SLF001 — сброс глобального состояния теста
    app_main._upnp_closed = False  # noqa: SLF001
    second = FakeUpnp()
    app_main.register_upnp(second)
    app_main.shutdown_upnp("тест")
    app_main.shutdown_upnp("повторный вызов")
    ok = report_bool(
        second.closed == 1,
        "shutdown_upnp идемпотентна: закрытие ровно один раз (%d)" % second.closed,
    ) and ok
    ok = report_bool(
        app_main._upnp_closed is True, "флаг закрытия выставлен (atexit не повторит)"
    ) and ok
    return ok


E2EE_JS = """
(async () => {
  const api = window.GarnyDS;
  if (!api || typeof api.prepareChatCrypto !== "function") {
    return { error: "нет window.GarnyDS.prepareChatCrypto" };
  }
  const ready = await api.prepareChatCrypto("room-pass-42");
  if (!ready) {
    return { error: "prepareChatCrypto вернула false" };
  }
  const text = "привет <b>мир</b>";
  const first = await api.encryptChatText(text);
  const second = await api.encryptChatText(text);
  const decoded = await api.decryptChatText(first);
  await api.prepareChatCrypto("wrong-pass");
  const foreign = await api.decryptChatText(first);
  await api.prepareChatCrypto("room-pass-42");
  return { first, second, decoded, foreign };
})()
"""

XSS_JS = """
(async () => {
  const api = window.GarnyDS;
  if (!api || typeof api.appendChatLine !== "function") {
    return { error: "нет window.GarnyDS.appendChatLine" };
  }
  const log = document.getElementById("chat-log");
  if (!log) {
    return { error: "нет #chat-log" };
  }
  const payload = '<img src=x onerror="window.__gdsXss=1">';
  const line = api.appendChatLine({
    author: payload,
    text: payload + "<svg onload=window.__gdsXss=2></svg>",
    ts: Date.now(),
  });
  await new Promise((resolve) => setTimeout(resolve, 500));
  return {
    injected: Boolean(window.__gdsXss),
    nodes: line ? line.querySelectorAll("img, script, svg, iframe").length : -1,
    author: line ? (line.querySelector(".chat-author") || {}).textContent || "" : "",
    text: line ? (line.querySelector(".chat-text") || {}).textContent || "" : "",
    payload: payload,
  };
})()
"""


async def browser_scenario(debug_port: int) -> bool:
    from websockets.asyncio.client import connect

    socket_conn = await connect(debugger_url(debug_port), max_size=None, open_timeout=40)
    page = Page(socket_conn)
    ok = True
    try:
        await page.send("Runtime.enable")
        ready = await page.wait_ready(45)
        ok = report_bool(ready, "интерфейс GarnyDS загрузился в headless Edge") and ok
        if not ready:
            return False

        e2ee = await page.eval(E2EE_JS) or {}
        if e2ee.get("error"):
            report("E2EE: %s" % e2ee["error"], False)
            return False
        first = str(e2ee.get("first") or "")
        second = str(e2ee.get("second") or "")
        ok = report_bool(first.startswith("gds1."), "шифртекст имеет префикс gds1.") and ok
        ok = report_bool(first != second, "случайный IV: два шифртекста различаются") and ok
        ok = report_bool(
            e2ee.get("decoded") == "привет <b>мир</b>",
            "расшифровка вернула исходный текст (%r)" % e2ee.get("decoded"),
        ) and ok
        ok = report_bool(
            e2ee.get("foreign") is None,
            "чужой пароль не расшифровывает сообщение (%r)" % e2ee.get("foreign"),
        ) and ok

        xss = await page.eval(XSS_JS) or {}
        if xss.get("error"):
            report("XSS: %s" % xss["error"], False)
            return False
        payload = str(xss.get("payload") or "")
        author = str(xss.get("author") or "")
        ok = report_bool(xss.get("injected") is False, "HTML из сообщения не выполнился") and ok
        ok = report_bool(xss.get("nodes") == 0, "в строке чата нет узлов img/script/svg") and ok
        ok = report_bool(
            bool(author) and payload.startswith(author) and "<img" in author,
            "ник с HTML показан текстом (%r)" % author,
        ) and ok
        ok = report_bool(
            payload in str(xss.get("text") or ""),
            "HTML в тексте чата остался текстом (%r)" % xss.get("text"),
        ) and ok
        return ok
    finally:
        try:
            await page.close()
        except Exception:  # noqa: BLE001
            pass


def check_browser(port: int) -> bool:
    report("--- 8. Браузер: E2EE (Web Crypto) и защита от XSS ---")
    edge = find_edge()
    if not edge:
        report("Microsoft Edge не найден — браузерные проверки не выполнены", False)
        return False
    profile = Path(tempfile.mkdtemp(prefix="garnyds-sec-"))
    debug_port = free_port()
    process = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%d/" % port)
    try:
        return asyncio.run(browser_scenario(debug_port))
    except Exception as exc:  # noqa: BLE001
        report("браузерная проверка не удалась: %s" % exc, False)
        return False
    finally:
        try:
            process.terminate()
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    started = time.time()
    report("%s %s — проверка безопасности" % (app_main.APP_NAME, app_main.APP_VERSION))
    ok = static_audit()
    ok = check_certificates() and ok
    ok = check_login_guard_unit() and ok

    ip = lan_ip()
    if ip:
        report("LAN IP для живых проверок: %s" % ip)
    else:
        report("LAN IP не найден: живые проверки бана и brute-force пропущены")

    port, server = start_app_server()
    try:
        ok = check_tls_endpoint(port) and ok
        ok = check_network_api(port) and ok
        ok = check_room_limits(port) and ok
        ok = check_moderation_kick(port, ip) and ok
        ok = check_upnp_api(port) and ok
        ok = check_browser(port) and ok
    finally:
        server.should_exit = True
        time.sleep(0.8)

    if ip:
        brute_port, brute_server = start_app_server()
        try:
            ok = check_bruteforce_live(brute_port, ip) and ok
        finally:
            brute_server.should_exit = True
            time.sleep(0.8)

        ban_port, ban_server = start_app_server()
        try:
            ok = check_moderation_ban(ban_port, ip) and ok
        finally:
            ban_server.should_exit = True
            time.sleep(0.8)

    ok = check_share_server() and ok
    ok = check_upnp_shutdown() and ok

    report("")
    report(
        "ИТОГ: %s (провалов: %d, %.1f c)"
        % ("все проверки пройдены" if ok and not failed else "есть проблемы", failed, time.time() - started)
    )
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("отчёт: %s" % OUT)
    return 0 if ok and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
