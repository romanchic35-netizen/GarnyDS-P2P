"""Проверка автопроброса портов UPnP и подсказок интерфейса GarnyDS.

Запуск: python tools/upnp_check.py
Отчёт:  tools/upnp_report.txt

Проверяется:
  * классификация «белый»/«серый» IP и выбор локального адреса (юнит-тесты);
  * SSDP-поиск шлюза не падает в изолированной среде;
  * эндпоинты /api/upnp/status, /api/upnp/open, /api/upnp/close;
  * наличие UI-блоков UPnP и российских STUN-серверов (HTML/JS/CSS);
  * загрузка интерфейса в headless Edge и работа openUpnp/closeUpnp.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import uvicorn  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402

import main as app_main  # noqa: E402
import upnp_helper  # noqa: E402

REPORT = ROOT / "tools" / "upnp_report.txt"
SSL_CTX = ssl._create_unverified_context()
lines: list[str] = []

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

PANEL_JS = """(() => {
  const g = window.GarnyDS;
  const hint = document.getElementById('upnp-hint');
  const panel = document.getElementById('upnp-panel');
  const memo = document.getElementById('net-memo');
  const ice = g && g.rtcConfig && g.rtcConfig.iceServers;
  const urls = [];
  (ice || []).forEach((server) => {
    const list = Array.isArray(server.urls) ? server.urls : [server.url];
    list.filter(Boolean).forEach((item) => urls.push(String(item)));
  });
  return {
    api: Boolean(g),
    openUpnp: Boolean(g && typeof g.openUpnp === 'function'),
    closeUpnp: Boolean(g && typeof g.closeUpnp === 'function'),
    upnpAddress: Boolean(g && typeof g.upnpAddress === 'function'),
    stun: urls,
    panel: Boolean(panel),
    panelVisible: Boolean(panel && !panel.hidden),
    hint: hint ? hint.textContent.trim() : '',
    memo: memo ? memo.textContent.replace(/\\s+/g, ' ').trim() : '',
    browserLinkBtn: Boolean(document.getElementById('browser-link-btn')),
    warnModal: Boolean(document.getElementById('browser-warn-modal')),
    upnpPill: Boolean(document.getElementById('upnp-pill')),
  };
})()"""


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(condition: bool, title: str, details: str = "") -> bool:
    report(("ОК   " if condition else "ОШИБКА ") + title + (": " + details if details else ""))
    return bool(condition)


def http_get(url: str, timeout: float = 30.0):
    with urllib.request.urlopen(url, timeout=timeout, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", errors="ignore")


def http_post(url: str, payload=None, timeout: float = 60.0):
    data = b"" if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout, context=SSL_CTX) as response:
        return response.status, response.read().decode("utf-8", errors="ignore")


def detect_scheme(port: int) -> str:
    for scheme in ("https", "http"):
        try:
            http_get(f"{scheme}://127.0.0.1:{port}/api/health", timeout=8)
            return scheme
        except Exception:  # noqa: BLE001
            continue
    return "http"


def find_edge() -> str:
    for candidate in EDGE_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return ""


def wait_port(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def start_server(port: int, controller) -> uvicorn.Server:
    app = app_main.create_app(host_port=port, host_mode=True, upnp=controller)
    certificates = app_main.ensure_certificates()
    options: dict = {
        "app": app,
        "host": "127.0.0.1",
        "port": port,
        "log_level": "warning",
        "access_log": False,
        "ws": "websockets-sansio",
        "loop": "asyncio",
        "lifespan": "on",
    }
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    config = uvicorn.Config(**options)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    threading.Thread(target=server.run, daemon=True).start()
    return server


GATEWAY_XML = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <friendlyName>Test Router</friendlyName>
    <deviceList>
      <device>
        <friendlyName>WANDevice</friendlyName>
        <deviceList>
          <device>
            <serviceList>
              <service>
                <serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>
                <controlURL>/ctl/IPConn</controlURL>
                <eventSubURL>/evt/IPConn</eventSubURL>
                <SCPDURL>/IPConn.xml</SCPDURL>
              </service>
            </serviceList>
          </device>
        </deviceList>
      </device>
    </deviceList>
  </device>
</root>"""

FAULT_XML = """<?xml version="1.0"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
  <s:Body>
    <s:Fault>
      <faultcode>s:Client</faultcode>
      <faultstring>UPnPError</faultstring>
      <detail>
        <UPnPError xmlns="urn:schemas-upnp-org:control-1-0">
          <errorCode>718</errorCode>
          <errorDescription>ConflictInMappingEntry</errorDescription>
        </UPnPError>
      </detail>
    </s:Fault>
  </s:Body>
</s:Envelope>"""


def unit_checks() -> bool:
    report("--- Юнит-проверки upnp_helper ---")
    ok = True
    ok &= check(not upnp_helper.is_public_ipv4("100.64.1.2"), "CGNAT 100.64.x не публичный")
    ok &= check(not upnp_helper.is_public_ipv4("192.168.0.10"), "192.168.x не публичный")
    ok &= check(upnp_helper.is_public_ipv4("8.8.8.8"), "8.8.8.8 публичный")
    ok &= check(upnp_helper.is_cgnat("100.64.0.1"), "is_cgnat(100.64.0.1)")
    ok &= check(not upnp_helper.is_cgnat("8.8.8.8"), "is_cgnat(8.8.8.8) = False")
    ok &= check(
        upnp_helper.pick_local_ip("192.168.0.1", ["26.1.2.3", "192.168.0.7", "10.1.1.2"])
        == "192.168.0.7",
        "выбор домашнего IPv4 (192.168.x)",
    )
    ok &= check(
        upnp_helper.pick_local_ip("10.0.0.1", ["26.1.2.3", "10.0.0.42"]) == "10.0.0.42",
        "выбор домашнего IPv4 (10.x)",
    )
    white, reason = upnp_helper.describe_ip_kind("8.8.8.8", "8.8.8.8")
    ok &= check(white, "белый IP при совпадении с публичным", reason or "ok")
    grey, reason = upnp_helper.describe_ip_kind("8.8.8.8", "77.88.8.8")
    ok &= check(not grey, "серый IP при несовпадении с публичным", reason or "ok")
    grey2, reason2 = upnp_helper.describe_ip_kind("192.168.1.2", "77.88.8.8")
    ok &= check(not grey2, "серый IP при приватном WAN-адресе", reason2 or "ok")
    cgnat_reason = upnp_helper.describe_ip_kind("100.64.5.6", "77.88.8.8")[1]
    ok &= check("CGNAT" in cgnat_reason, "серый IP для CGNAT 100.64.x", cgnat_reason)
    gateway = upnp_helper.parse_gateway(GATEWAY_XML, "http://192.168.0.1:5000/rootDesc.xml")
    ok &= check(
        gateway is not None
        and gateway.control_url == "http://192.168.0.1:5000/ctl/IPConn"
        and gateway.service_type.endswith("WANIPConnection:1"),
        "парсинг XML-описания роутера",
        gateway.control_url if gateway else "нет",
    )
    code, text = upnp_helper._fault_details(FAULT_XML)
    ok &= check(code == "718" and "Conflict" in text, "разбор SOAP Fault", f"{code} {text}")
    started = time.time()
    locations = upnp_helper.ssdp_search(["192.168.0.5"], 0.8)
    elapsed = time.time() - started
    ok &= check(
        isinstance(locations, list) and elapsed < 5,
        "SSDP-поиск выполняется без ошибок",
        f"{len(locations)} ответов за {elapsed:.1f} c",
    )
    return ok


def static_checks() -> bool:
    report("--- Статика: HTML/JS/CSS ---")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    ok = True
    ok &= check('id="upnp-panel"' in html, "HTML: панель UPnP на главной")
    ok &= check('id="upnp-pill"' in html, "HTML: статус UPnP в комнате")
    ok &= check('id="browser-warn-modal"' in html, "HTML: предупреждение о раскрытии IP")
    ok &= check('id="net-memo"' in html, "HTML: памятка в главном меню")
    ok &= check(
        "UPnP" in html and "виртуальной локальной сети" in html,
        "HTML: памятка упоминает UPnP и виртуальную локальную сеть",
    )
    ok &= check("stun:stun.sipnet.ru:3478" in js, "JS: STUN stun.sipnet.ru")
    ok &= check("stun:stun.yandex.ru:3478" in js, "JS: STUN stun.yandex.ru")
    ok &= check('fetch("/api/upnp/open"' in js, "JS: вызов /api/upnp/open")
    ok &= check('fetch("/api/upnp/close"' in js, "JS: вызов /api/upnp/close")
    ok &= check("function openUpnp" in js and "function closeUpnp" in js, "JS: openUpnp/closeUpnp")
    ok &= check(
        "function renderAddressOptions" in js and "Интернет (внешний IP через UPnP)" in js,
        "JS: внешний IP в списке адресов",
    )
    ok &= check("openUpnp(true)" in js, "JS: автопроверка UPnP при запуске")
    ok &= check(".upnp-panel" in css and ".upnp-dot" in css and ".memo" in css, "CSS: стили UPnP")
    return ok


# --------------------------------------------------------------------------- #
#  Интерфейс в headless Edge через CDP
# --------------------------------------------------------------------------- #
def launch_edge(edge: str, profile: Path, debug_port: int, url: str) -> subprocess.Popen:
    args = [
        edge,
        "--headless=new",
        f"--remote-debugging-port={debug_port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--ignore-certificate-errors",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required",
        # Русские подписи в проверках: фиксируем язык браузера.
        "--lang=ru-RU",
        "--accept-lang=ru-RU",
        "--window-size=1280,900",
        url,
    ]
    return subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=app_main.CREATE_NO_WINDOW,
    )


def debugger_url(debug_port: int, timeout: float = 25.0) -> str:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{debug_port}/json/list"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        time.sleep(0.3)
    raise RuntimeError(f"DevTools не отвечает на порту {debug_port}")


class Page:
    """Минимальный клиент CDP: один запрос за раз, события пропускаются."""

    def __init__(self, socket_conn) -> None:
        self._ws = socket_conn
        self._id = 0

    async def send(self, method: str, **params):
        self._id += 1
        message_id = self._id
        await self._ws.send(json.dumps({"id": message_id, "method": method, "params": params}))
        while True:
            raw = await asyncio.wait_for(self._ws.recv(), 90)
            message = json.loads(raw)
            if message.get("id") != message_id:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message.get("result", {})

    async def eval(self, expression: str):
        result = await self.send(
            "Runtime.evaluate",
            expression=expression,
            awaitPromise=True,
            returnByValue=True,
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text")
            raise RuntimeError(f"JS: {text}")
        return result.get("result", {}).get("value")

    async def wait_ready(self, timeout: float = 40.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                ok = await self.eval(
                    "document.readyState === 'complete' && !!(window.GarnyDS && window.GarnyDS.state)"
                )
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                return True
            await asyncio.sleep(0.4)
        return False

    async def close(self) -> None:
        await self._ws.close()


async def ui_checks(edge: str, base: str) -> bool:
    report("--- Интерфейс (headless Edge, CDP) ---")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        debug_port = int(probe.getsockname()[1])
    profile = Path(tempfile.mkdtemp(prefix="garnyds-upnp-"))
    process = launch_edge(edge, profile, debug_port, base + "/")
    ok = True
    page = None
    try:
        ws_url = debugger_url(debug_port)
        page = Page(await connect(ws_url, max_size=None, open_timeout=30))
        ready = await page.wait_ready(45)
        ok &= check(ready, "страница GarnyDS загрузилась")
        if ready:
            data = await page.eval(PANEL_JS) or {}
            stun = [str(item) for item in (data.get("stun") or [])]
            ok &= check(bool(data.get("api")), "window.GarnyDS доступен")
            ok &= check(
                bool(data.get("openUpnp")) and bool(data.get("closeUpnp")),
                "функции openUpnp/closeUpnp экспортированы",
            )
            ok &= check(
                "stun:stun.sipnet.ru:3478" in stun and "stun:stun.yandex.ru:3478" in stun,
                "российские STUN-серверы в RTC_CONFIG",
                ", ".join(stun) or "нет",
            )
            ok &= check(
                bool(data.get("panel"))
                and bool(data.get("browserLinkBtn"))
                and bool(data.get("upnpPill"))
                and bool(data.get("warnModal")),
                "UI-блоки UPnP и вход через браузер на месте",
            )
            memo = str(data.get("memo") or "")
            ok &= check(
                "UPnP" in memo and "виртуальной локальной сети" in memo,
                "памятка на стартовом экране обновлена",
                memo[:90],
            )
            started = time.time()
            result = await page.eval("window.GarnyDS.openUpnp()")
            elapsed = time.time() - started
            if not isinstance(result, dict):
                result = {}
            ok &= check(
                result.get("tried") is True and isinstance(result.get("message"), str),
                "openUpnp из интерфейса",
                f"{elapsed:.1f} c, ok={result.get('ok')}, message={result.get('message')}",
            )
            hint = await page.eval("document.getElementById('upnp-hint').textContent.trim()")
            ok &= check(bool(hint), "подсказка UPnP заполнена", str(hint or ""))
            ok &= check(
                not (await page.eval("document.getElementById('upnp-panel').hidden")),
                "панель UPnP видна на главной",
            )
            await page.eval("window.GarnyDS.closeUpnp()")
            await asyncio.sleep(0.5)
            state_after = await page.eval("window.GarnyDS.state.upnp")
            ok &= check(state_after is None, "closeUpnp сбрасывает состояние", str(state_after))

            external = await page.eval(
                "(() => {"
                "const g = window.GarnyDS;"
                "g.state.network = {ips: ['26.1.2.3'], labels: {'26.1.2.3': 'виртуальная сеть / VPN'}, port: 8000};"
                "g.state.upnp = {tried: true, ok: true, whiteIp: true, publicIp: '203.0.113.7'};"
                "g.state.addressPinned = false;"
                "g.renderAddressOptions();"
                "const select = document.getElementById('ip-select');"
                "return {"
                "items: [...select.options].map((o) => o.textContent),"
                "value: select.value,"
                "address: g.upnpAddress()"
                "};"
                "})()"
            ) or {}
            options_text = " ".join(str(item) for item in (external.get("items") or []))
            ok &= check(
                "внешний IP" in options_text
                and external.get("value") == "203.0.113.7"
                and str(external.get("address") or "").startswith("203.0.113.7:"),
                "внешний IP появляется в списке адресов",
                json.dumps(external, ensure_ascii=False),
            )
    except Exception as exc:  # noqa: BLE001
        ok &= check(False, "проверка интерфейса", f"{type(exc).__name__}: {exc}")
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass
        process.terminate()
        try:
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            process.kill()
    return ok


def server_checks() -> bool:
    report("--- HTTP API автопроброса ---")
    edge = find_edge()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    controller = app_main.UpnpController()
    server = start_server(port, controller)
    ok = True
    if not wait_port(port, 25):
        return check(False, "локальный сервер поднялся", f"порт {port}")
    scheme = detect_scheme(port)
    base = f"{scheme}://127.0.0.1:{port}"
    report(f"сервер: {base}, порты UPnP: {controller.ports}")
    try:
        status, body = http_get(base + "/api/upnp/status")
        data = json.loads(body)
        ok &= check(
            status == 200 and isinstance(data, dict) and data.get("tried") is False,
            "GET /api/upnp/status",
            f"status={status}, tried={data.get('tried')}",
        )
        started = time.time()
        status, body = http_post(base + "/api/upnp/open")
        elapsed = time.time() - started
        result = json.loads(body)
        message = str(result.get("message") or "")
        ok &= check(
            status == 200 and bool(message),
            "POST /api/upnp/open отвечает",
            f"{elapsed:.1f} c, ok={result.get('ok')}, message={message}",
        )
        ok &= check(elapsed < 45, "проброс не подвешивает сервер", f"{elapsed:.1f} c")
        ok &= check(
            isinstance(result.get("whiteIp"), bool)
            and isinstance(result.get("publicIp"), str)
            and isinstance(result.get("ports"), list),
            "ответ содержит whiteIp/publicIp/ports",
            f"whiteIp={result.get('whiteIp')}, publicIp={result.get('publicIp') or '-'}",
        )
        status, body = http_post(base + "/api/upnp/close")
        closed = json.loads(body)
        ok &= check(
            status == 200 and int(closed.get("failed") or 0) == 0,
            "POST /api/upnp/close",
            body[:120],
        )
        status, body = http_get(base + "/api/network")
        network = json.loads(body)
        ok &= check(
            isinstance(network.get("upnp"), dict),
            "GET /api/network отдаёт состояние UPnP",
            str((network.get("upnp") or {}).get("message") or "нет"),
        )
        if edge:
            ok &= asyncio.run(ui_checks(edge, base))
        else:
            report("ПРЕДУПРЕЖДЕНИЕ: Edge не найден, проверка интерфейса пропущена")
    except Exception as exc:  # noqa: BLE001
        ok &= check(False, "HTTP-проверки", f"{type(exc).__name__}: {exc}")
    finally:
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        controller.close()
    return ok


def main() -> int:
    report(f"Python {sys.version.split()[0]}; upnp_helper: {'импортирован' if upnp_helper else 'нет'}")
    report(f"main.UPNP_IMPORT_ERROR: {app_main.UPNP_IMPORT_ERROR or 'нет'}")
    ok = True
    ok &= unit_checks()
    ok &= static_checks()
    ok &= server_checks()
    report("ИТОГ: ок" if ok else "ИТОГ: есть ошибки")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.exit(code)
