"""Проверка скачивания файлов с компьютеров участников (самоподписанный TLS).

Сценарий жалобы «Не удалось скачать: certificate verify failed:
self-signed certificate»: раздатчик файлов у каждого участника работает по
своему самоподписанному сертификату, а клиент проверял его строго.

Проверяет:
  * строгий контекст для «чужого» адреса падает на самоподписанном сертификате;
  * open_peer_url() после такой ошибки повторяет запрос без проверки и
    скачивает те же байты, пишет в лог строку про принятый сертификат;
  * обычные ошибки (404) не приводят к повтору и не маскируются;
  * is_certificate_error() распознаёт обёрнутую urllib-ошибку;
  * для внешних адресов ssl_context_for_url() по-прежнему строгий,
    для localhost — без проверки.

Запуск: python tools\\peer_download_check.py
Отчёт: tools\\peer_download_report.txt
"""

from __future__ import annotations

import pathlib
import socket
import ssl
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

REPORT = ROOT / "tools" / "peer_download_report.txt"
LINES = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    mark = "OK  " if condition else "FAIL"
    LINES.append("%s %s%s" % (mark, name, (" — " + detail) if detail and not condition else ""))
    return bool(condition)


def can_connect(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout) as sock:
            sock.settimeout(timeout)
            return True
    except OSError:
        return False


def pick_peer_host(port: int, local_ips: list[str]) -> str:
    """Адрес, который клиент считает «чужим» (его нет в списке своих IP)."""
    for host in ("127.0.0.2", "127.0.0.3"):
        if can_connect(host, port):
            return host
    for host in local_ips:
        if host.startswith("127."):
            continue
        if can_connect(host, port):
            return host
    return "127.0.0.1"


def main() -> int:
    ok = True
    import main as app_main

    temp_root = pathlib.Path(tempfile.mkdtemp(prefix="garnyds_peer_check_"))
    payload = b"GarnyDS peer download check: " + bytes(range(0, 64)) * 4
    source = temp_root / "sample.bin"
    source.write_bytes(payload)

    registry = app_main.FileRegistry()
    entry = registry.register(str(source), "sample.bin")
    port = app_main.find_free_port(app_main.SHARE_PORT_BASE, 20)
    server = app_main.start_share_server(port, registry)
    log_lines: list[str] = []
    original_log = app_main.log
    try:
        if not app_main.wait_for_server(port, 25):
            LINES.append("FAIL файловый сервер не поднялся на порту %d" % port)
            return 1

        host = pick_peer_host(port, app_main.collect_ipv4_addresses())
        ok = check(
            "адрес участника считается «чужим»",
            host not in {"localhost", "127.0.0.1", "::1"},
            host,
        ) and ok

        # Свои адреса не должны мешать: адрес участника — заведомо чужой.
        app_main.collect_ipv4_addresses = lambda: []  # type: ignore[assignment]
        app_main.log = lambda message: log_lines.append(str(message))  # type: ignore[assignment]

        base = "https://%s:%d" % (host, port)
        url = base + "/download/" + entry["id"]

        peer_context = app_main.ssl_context_for_url(url)
        ok = check(
            "чужой адрес: контекст строгий (CERT_REQUIRED)",
            peer_context.verify_mode == ssl.CERT_REQUIRED,
            str(peer_context.verify_mode),
        ) and ok
        ok = check(
            "localhost: контекст без проверки (CERT_NONE)",
            app_main.ssl_context_for_url("https://127.0.0.1:%d/x" % port).verify_mode
            == ssl.CERT_NONE,
        ) and ok
        ok = check(
            "внешний сайт остаётся строгим (CERT_REQUIRED)",
            app_main.ssl_context_for_url("https://example.com/video.mp4").verify_mode
            == ssl.CERT_REQUIRED,
        ) and ok

        strict_error: Exception | None = None
        try:
            urllib.request.urlopen(url, timeout=20, context=peer_context).close()
        except Exception as exc:  # noqa: BLE001
            strict_error = exc
        ok = check(
            "строгая проверка падает на самоподписанном сертификате",
            strict_error is not None
            and app_main.is_certificate_error(strict_error),
            "%s: %s" % (type(strict_error).__name__, strict_error),
        ) and ok
        ok = check(
            "is_certificate_error не считает обычную ошибку сертификатной",
            not app_main.is_certificate_error(ValueError("boom")),
        ) and ok

        log_lines.clear()
        downloaded = b""
        if strict_error is not None:
            with app_main.open_peer_url(url, timeout=20) as response:
                downloaded = response.read()
        ok = check(
            "open_peer_url скачивает файл с пира без ошибки сертификата",
            downloaded == payload,
            "%d байт вместо %d" % (len(downloaded), len(payload)),
        ) and ok
        ok = check(
            "в лог записан принятый самоподписанный сертификат",
            any("самоподписанный сертификат участника" in line for line in log_lines),
            " / ".join(log_lines[:3]),
        ) and ok

        log_lines.clear()
        missing_status = 0
        try:
            with app_main.open_peer_url(base + "/download/" + "A" * 43, timeout=20):
                pass
        except urllib.error.HTTPError as exc:
            missing_status = int(exc.code)
        except Exception as exc:  # noqa: BLE001
            missing_status = -1
            log_lines.append("unexpected: %s" % exc)
        ok = check(
            "отсутствующий файл: 404 не маскируется повтором",
            missing_status == 404
            and sum(
                1 for line in log_lines if "самоподписанный сертификат" in line
            )
            == 1,
            "status=%s, лог: %s" % (missing_status, " / ".join(log_lines[:2])),
        ) and ok
    finally:
        app_main.log = original_log  # type: ignore[assignment]
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass

    LINES.append("")
    LINES.append("ИТОГ: " + ("всё ок" if ok else "есть ошибки"))
    text = "\n".join(LINES)
    print(text)
    REPORT.write_text(text + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
