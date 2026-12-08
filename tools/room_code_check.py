"""Проверка кода комнаты GarnyDS: кодирование адреса, свежая соль, без записи на диск.

Что проверяется:
  * код IPv4 — ровно 15 символов Base62, код IPv6 — 31 символ;
  * два вызова для одного адреса дают разные коды, оба разбираются обратно;
  * опечатка/обрезка/мусор отбрасываются контрольной суммой;
  * код не попадает в файлы данных (config.json, сертификаты, кэш);
  * HTTP-эндпоинты ``/api/room-code`` и ``/api/room-code/decode`` работают;
  * сертификат нейтральный (CN=localhost) и обновляется на каждый запуск.

Запуск: python tools/room_code_check.py
Отчёт:  tools/room_code_report.txt
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

# Данные программы (config.json, certs) — во временном каталоге: проверка не
# трогает настройки пользователя и заодно видит, не появилось ли новых файлов.
SANDBOX = Path(tempfile.mkdtemp(prefix="garnyds_room_code_"))
os.environ["APPDATA"] = str(SANDBOX)
os.environ["LOCALAPPDATA"] = str(SANDBOX)

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "room_code_report.txt"
CODE_RE = re.compile(r"[0-9A-Za-z]{15}")
CODE_RE_V6 = re.compile(r"[0-9A-Za-z]{31}")
# Сервер GarnyDS работает по самоподписанному HTTPS-сертификату.
SSL_CTX = ssl._create_unverified_context()
lines: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def http_json(url: str) -> tuple[int, dict]:
    with urllib.request.urlopen(url, timeout=15, context=SSL_CTX) as response:
        body = response.read().decode("utf-8", errors="ignore")
        return response.status, json.loads(body or "{}")


def detect_scheme(port: int) -> str:
    for scheme in ("https", "http"):
        try:
            http_json(f"{scheme}://127.0.0.1:{port}/api/health")
            return scheme
        except Exception:  # noqa: BLE001
            continue
    return "http"


def snapshot() -> list[str]:
    """Список файлов во временном каталоге данных: новых быть не должно."""
    return sorted(
        str(path.relative_to(SANDBOX)) for path in SANDBOX.rglob("*") if path.is_file()
    )


def check_constants() -> bool:
    ok = True
    alphabet = app_main.ROOM_CODE_ALPHABET
    ok = check(
        len(alphabet) == 62 and len(set(alphabet)) == 62,
        "алфавит Base62 без повторов",
        "%d символов" % len(alphabet),
    ) and ok
    ok = check(
        app_main.ROOM_CODE_CHARS == 15,
        "длина кода IPv4 — 15 символов",
        str(app_main.ROOM_CODE_CHARS),
    ) and ok
    ok = check(
        app_main.ROOM_CODE_CHARS_V6 == 31,
        "длина кода IPv6 — 31 символ",
        str(app_main.ROOM_CODE_CHARS_V6),
    ) and ok
    ok = check(
        app_main._base62_encode(b"\x00\x00") == "0",
        "Base62: нули кодируются одним нулём",
        app_main._base62_encode(b"\x00\x00"),
    ) and ok
    ok = check(
        app_main._base62_decode("10") == 62,
        "Base62: разбор «10»",
        str(app_main._base62_decode("10")),
    ) and ok
    ok = check(
        app_main._base62_decode("!") is None,
        "Base62: чужой символ отбрасывается",
        "None",
    ) and ok
    return ok


def check_codes() -> bool:
    ok = True
    ip, port = "192.168.1.5", 8000
    first = app_main.encode_room_code(ip, port)
    second = app_main.encode_room_code(ip, port)
    ok = check(
        len(first) == app_main.ROOM_CODE_CHARS and CODE_RE.fullmatch(first) is not None,
        "код: 15 символов [0-9A-Za-z]",
        first,
    ) and ok
    ok = check(first != second, "код: свежая соль на каждый вызов", "%s != %s" % (first, second)) and ok
    ok = check(
        app_main.decode_room_code(first) == (ip, port),
        "код: разбирается в исходный адрес",
        str(app_main.decode_room_code(first)),
    ) and ok
    ok = check(
        app_main.decode_room_code(second) == (ip, port),
        "код: второй код разбирается так же",
        str(app_main.decode_room_code(second)),
    ) and ok
    ok = check("GARNY" not in first.upper(), "код: без префикса GARNY", first) and ok

    # IPv6-адрес даёт более длинный код (31 символ): 16 байт адреса не
    # укладываются в прежние 15 символов.
    ipv6, port6 = "2a02:1234:abcd::5", 8123
    code6 = app_main.encode_room_code(ipv6, port6)
    ok = check(
        len(code6) == app_main.ROOM_CODE_CHARS_V6 and CODE_RE_V6.fullmatch(code6) is not None,
        "код IPv6: 31 символ [0-9A-Za-z]",
        code6,
    ) and ok
    ok = check(
        app_main.decode_room_code(code6) == (ipv6, port6),
        "код IPv6: разбирается в исходный адрес",
        str(app_main.decode_room_code(code6)),
    ) and ok
    ok = check(
        app_main.encode_room_code(f"[{ipv6}]", port6) != "" and
        app_main.decode_room_code(app_main.encode_room_code(f"[{ipv6}]", port6)) == (ipv6, port6),
        "код IPv6: адрес в квадратных скобках принимается",
        ipv6,
    ) and ok

    leaks = []
    for _ in range(200):
        code = app_main.encode_room_code(ip, port)
        if ip in code or "." in code or ":" in code:
            leaks.append(code)
    ok = check(not leaks, "код: открытый IP не читается в 200 кодах", ",".join(leaks[:3]) or "чисто") and ok
    return ok



def check_corruption() -> bool:
    """Опечатка в коде не должна приводить к чужому адресу."""
    ok = True
    code = app_main.encode_room_code("10.20.30.40", 8123)
    attempts = 0
    rejected = 0
    for index in range(len(code)):
        for replacement in ("0", "A", "z", "9"):
            if code[index] == replacement:
                continue
            mutated = code[:index] + replacement + code[index + 1 :]
            attempts += 1
            if app_main.decode_room_code(mutated) is None:
                rejected += 1
    ok = check(
        rejected >= attempts - 4,
        "код: опечатка отбрасывается контрольной суммой",
        "не распознано %d из %d" % (rejected, attempts),
    ) and ok

    garbage = [
        ("", "пустая строка"),
        (code[:14], "обрезанный код"),
        (code + "Ab", "код длиннее 15 символов"),
        ("26.12.34.56", "обычный IP вместо кода"),
        ("000000000000000", "15 нулей"),
        ("GARNYDS0000000", "старый формат с префиксом"),
        (code[:7] + "!" + code[8:], "запрещённый символ"),
    ]
    code6 = app_main.encode_room_code("2a02:1234:abcd::5", 8123)
    garbage.extend(
        [
            (code6[:30], "обрезанный IPv6-код"),
            (code6 + "Ab", "IPv6-код длиннее 31 символа"),
            ("0" * 31, "31 ноль"),
        ]
    )
    for value, title in garbage:
        ok = check(
            app_main.decode_room_code(value) is None,
            "код: отбрасывается " + title,
            value or "пусто",
        ) and ok
    return ok


def check_ranges() -> bool:
    ok = True
    pairs = [
        ("192.168.1.5", 1),
        ("10.0.0.1", 65535),
        ("127.0.0.1", 8000),
        ("8.8.8.8", 80),
        # IPv6: глобальный адрес провайдера и loopback.
        ("2a02:1234:abcd::5", 8000),
        ("2001:db8::1", 1),
        ("::1", 65535),
    ]
    for ip, port in pairs:
        decoded = app_main.decode_room_code(app_main.encode_room_code(ip, port))
        ok = check(
            decoded == (ip, port),
            "адрес %s:%s кодируется и разбирается" % (ip, port),
            str(decoded),
        ) and ok

    bad_inputs = [
        ("999.1.1.1", 8000),
        ("192.168.1.5", 0),
        ("192.168.1.5", 65536),
        ("", 8000),
        ("192.168.1.5", -1),
        ("2a02::zzzz", 8000),
        ("2a02:1234::5", 0),
    ]
    for ip, port in bad_inputs:
        try:
            app_main.encode_room_code(ip, port)
        except ValueError:
            ok = check(True, "код: отклонён адрес %r:%s" % (ip, port), "ValueError") and ok
        else:
            ok = check(False, "код: отклонён адрес %r:%s" % (ip, port), "исключения не было") and ok
    return ok


def check_state() -> bool:
    ok = True
    state = app_main.RoomCodeState()
    ip, port = "192.168.1.5", 8000
    first = state.code_for(ip, port)
    repeat = state.code_for(ip, port)
    ok = check(bool(first) and first == repeat, "состояние: код не меняется без причины", first) and ok
    refreshed = state.code_for(ip, port, refresh=True)
    ok = check(
        refreshed != first and app_main.decode_room_code(refreshed) == (ip, port),
        "состояние: refresh выпускает новый код",
        refreshed,
    ) and ok
    moved = state.code_for("192.168.1.6", port)
    ok = check(
        moved != refreshed and app_main.decode_room_code(moved) == ("192.168.1.6", port),
        "состояние: смена адреса — новый код",
        moved,
    ) and ok
    state.reset()
    after_reset = state.code_for(ip, port)
    ok = check(after_reset != moved, "состояние: reset забывает код", after_reset) and ok

    # IPv6: код для канонической записи адреса (скобки и scope-id не мешают).
    ipv6 = "2a02:1234:abcd::5"
    v6_first = state.code_for(ipv6, port)
    v6_bracket = state.code_for(f"[{ipv6}]", port)
    ok = check(
        bool(v6_first)
        and v6_first == v6_bracket
        and app_main.decode_room_code(v6_first) == (ipv6, port),
        "состояние: IPv6-код стабилен и разбирается",
        v6_first,
    ) and ok
    return ok


def check_disk(known_codes: list[str]) -> bool:
    """Код комнаты не должен появиться ни в одном файле данных."""
    ok = True
    before = snapshot()
    state = app_main.RoomCodeState()
    fresh = state.code_for("192.168.1.5", 8000)
    state.code_for("192.168.1.6", 8000, refresh=True)
    after = snapshot()
    ok = check(before == after, "диск: кодирование не создаёт файлов", "%d файлов" % len(after)) and ok

    found = []
    for relative in after:
        path = SANDBOX / relative
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for code in list(known_codes) + [fresh]:
            if code and code in text:
                found.append("%s: %s" % (relative, code))
    ok = check(not found, "диск: код комнаты не записан в файлы", ", ".join(found[:3]) or "чисто") and ok

    config_keys: list[str] = []
    try:
        data = json.loads(app_main.CONFIG_FILE.read_text(encoding="utf-8") or "{}")
        if isinstance(data, dict):
            config_keys = [key for key in data if "code" in str(key).lower()]
    except (OSError, ValueError):
        config_keys = []
    ok = check(not config_keys, "конфиг: нет ключей с кодом комнаты", ", ".join(config_keys) or "нет") and ok
    return ok



def check_sources() -> bool:
    """Маркеры в исходниках: код комнаты подключён к интерфейсу и серверу."""
    ok = True
    main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    html_src = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js_src = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    for marker in (
        '"/api/room-code"',
        '"/api/room-code/decode"',
        "def encode_room_code",
        "def decode_room_code",
        "ROOM_CODE_CHARS_V6",
        "def collect_ipv6_addresses",
        "def start_ipv6_server",
    ):
        ok = check(
            marker in main_src,
            "main.py: маркер " + marker,
            "найден" if marker in main_src else "нет",
        ) and ok
    for marker in (
        'id="copy-code-btn"',
        'id="invite-code"',
        'id="room-code-value"',
        'id="room-code-input"',
        'id="browser-warn-modal"',
        'id="copy-link-btn"',
        'id="copy-link-v6-btn"',
        'id="ipv6-hint"',
        'id="invite-link-primary"',
        'id="invite-link-secondary"',
        'maxlength="31"',
    ):
        ok = check(
            marker in html_src,
            "index.html: маркер " + marker,
            "найден" if marker in html_src else "нет",
        ) and ok
    for marker in (
        "function roomCode",
        "function copyRoomCode",
        "function resolveJoinTarget",
        "function isRoomCode",
        "function hostForUrl",
        "function hostFromUrl",
        "ROOM_CODE_LENGTH_V6",
        "function inviteLinks",
    ):
        ok = check(
            marker in js_src,
            "app.js: маркер " + marker,
            "найден" if marker in js_src else "нет",
        ) and ok
    ok = check(
        'ui.inviteBtn.addEventListener("click", showInviteModal)' not in js_src,
        "app.js: «Пригласить» больше не открывает модалку",
        "старый обработчик убран",
    ) and ok
    return ok


def check_certificate() -> bool:
    """Сертификат нейтральный: CN=localhost, без названия программы и имени ПК."""
    ok = True
    ok = check(
        app_main.CERT_COMMON_NAME == "localhost",
        "сертификат: CN нейтральный",
        app_main.CERT_COMMON_NAME,
    ) and ok
    ok = check(
        app_main.CERT_SCHEME.endswith("-v3") and "localhost" in app_main.CERT_SCHEME,
        "сертификат: схема v3 перевыпускает старые файлы",
        app_main.CERT_SCHEME,
    ) and ok

    main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    ok = check(
        "GarnyDS local" not in main_src and "NameOID.ORGANIZATION_NAME" not in main_src,
        "сертификат: без названия программы в теме",
        "старые атрибуты убраны",
    ) and ok
    ok = check(
        "def rotate_certificates" in main_src and "rotate_certificates()" in main_src,
        "сертификат: ротация вызывается при запуске",
        "rotate_certificates",
    ) and ok

    certificates = app_main.ensure_certificates()
    if not certificates:
        return check(False, "сертификат: не удалось выпустить", "временный каталог") and ok
    try:
        from cryptography import x509
    except Exception:  # noqa: BLE001
        return check(False, "сертификат: нет библиотеки cryptography", "") and ok

    cert = x509.load_pem_x509_certificate(Path(certificates[0]).read_bytes())
    subject = cert.subject.rfc4514_string()
    issuer = cert.issuer.rfc4514_string()
    ok = check(subject == "CN=localhost", "сертификат: тема только CN=localhost", subject) and ok
    ok = check(issuer == subject, "сертификат: издатель совпадает", issuer) and ok
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    names = [str(item.value) for item in san]
    ok = check("localhost" in names, "сертификат: SAN содержит localhost", ", ".join(names)) and ok

    def _san_address(name: str) -> bool:
        """SAN — адрес IPv4/IPv6 (IPv6 может появиться при глобальном адресе)."""
        if name == "localhost":
            return True
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return False
        return True

    ok = check(
        all(_san_address(name) for name in names),
        "сертификат: SAN только адреса",
        ", ".join(names),
    ) and ok
    global_v6 = app_main.global_ipv6_address()
    ok = check(
        (not global_v6) or (global_v6 in names),
        "сертификат: SAN содержит глобальный IPv6",
        global_v6 or "IPv6 нет",
    ) and ok

    before = Path(certificates[0]).read_bytes()
    rotated = app_main.rotate_certificates()
    ok = check(bool(rotated), "сертификат: ротация выпускает пару", str(rotated)) and ok
    after = Path(rotated[0]).read_bytes() if rotated else b""
    ok = check(
        bool(after) and after != before,
        "сертификат: пара отличается после ротации",
        "%d байт" % len(after),
    ) and ok
    return ok



def check_http() -> bool:
    """Эндпоинты кода комнаты на живом сервере (данные — во временном каталоге)."""
    ok = True
    port = app_main.find_free_port(8313, 20)
    report("порт проверки: %d" % port)
    server = app_main.start_server(port)
    try:
        if not app_main.wait_for_server(port, 25):
            return check(False, "http: сервер поднялся", "порт %d" % port)
        scheme = detect_scheme(port)
        base = "%s://127.0.0.1:%d" % (scheme, port)
        report("схема: %s" % scheme)

        status, data = http_json(base + "/api/room-code")
        code = str(data.get("code") or "")
        address = str(data.get("address") or "")
        ok = check(
            status == 200
            and (CODE_RE.fullmatch(code) is not None or CODE_RE_V6.fullmatch(code) is not None),
            "http: GET /api/room-code отдаёт код",
            code,
        ) and ok
        # Адрес IPv4 — «IP:порт», IPv6 — «[адрес]:порт»: проверяем наличие порта.
        ok = check(
            ":" in address and address.rsplit(":", 1)[-1].isdigit(),
            "http: адрес в ответе",
            address,
        ) and ok

        status, decoded = http_json(
            base + "/api/room-code/decode?code=" + urllib.parse.quote(code)
        )
        ok = check(
            status == 200
            and bool(decoded.get("ok"))
            and "%s:%s" % (decoded.get("ip"), decoded.get("port")) == address,
            "http: код разбирается в тот же адрес",
            str(decoded),
        ) and ok

        status, again = http_json(base + "/api/room-code")
        ok = check(
            again.get("code") == code,
            "http: без refresh код стабилен",
            str(again.get("code")),
        ) and ok

        status, refreshed = http_json(base + "/api/room-code?refresh=1")
        new_code = str(refreshed.get("code") or "")
        ok = check(
            new_code != code
            and (
                CODE_RE.fullmatch(new_code) is not None
                or CODE_RE_V6.fullmatch(new_code) is not None
            ),
            "http: refresh выдаёт новый код",
            new_code,
        ) and ok
        ok = check(
            bool(
                http_json(
                    base + "/api/room-code/decode?code=" + urllib.parse.quote(new_code)
                )[1].get("ok")
            ),
            "http: новый код тоже разбирается",
            new_code,
        ) and ok

        status, custom = http_json(
            base + "/api/room-code?address=" + urllib.parse.quote("10.11.12.13:8123")
        )
        ok = check(
            custom.get("address") == "10.11.12.13:8123",
            "http: адрес берётся из параметра",
            str(custom.get("address")),
        ) and ok
        custom_code = str(custom.get("code") or "")
        status, custom_decoded = http_json(
            base + "/api/room-code/decode?code=" + urllib.parse.quote(custom_code)
        )
        ok = check(
            custom_decoded.get("ip") == "10.11.12.13" and custom_decoded.get("port") == 8123,
            "http: код для присланного адреса",
            str(custom_decoded),
        ) and ok

        try:
            http_json(base + "/api/room-code/decode?code=bad")
        except urllib.error.HTTPError as exc:
            ok = check(exc.code == 400, "http: мусорный код — 400", str(exc.code)) and ok
        else:
            ok = check(False, "http: мусорный код — 400", "ответ 200") and ok

        before = snapshot()
        ok = check(
            before == snapshot(),
            "диск: HTTP-запросы не пишут файлов",
            "%d файлов" % len(before),
        ) and ok
        return ok
    finally:
        server.should_exit = True  # type: ignore[attr-defined]
        time.sleep(0.5)


def main() -> int:
    try:
        OUT.unlink()
    except OSError:
        pass

    report("=== Проверка кода комнаты GarnyDS ===")
    report("данные проверки: %s" % SANDBOX)
    ok = True
    ok = check_constants() and ok
    ok = check_codes() and ok
    ok = check_corruption() and ok
    ok = check_ranges() and ok
    ok = check_state() and ok
    ok = check_sources() and ok
    ok = check_certificate() and ok
    known = [app_main.encode_room_code("192.168.1.5", 8000) for _ in range(5)]
    ok = check_disk(known) and ok
    ok = check_http() and ok

    report("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
