"""E2E-проверка группового звонка: три headless Edge (фейковые камера/микрофон) через CDP.

Хост занимает комнату, два гостя подключаются по адресу 127.0.0.1:<port>,
затем проверяются статусы WebRTC-соединений и дорожки каждого участника.
Дополнительно проверяется переключение шумодава и локальный мут собеседника.

Запуск: python tools/e2e_call.py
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
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import uvicorn  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402

import main as app_main  # noqa: E402

REPORT = ROOT / "tools" / "e2e_report.txt"
lines: list[str] = []

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

SNAPSHOT_JS = """(() => {
  const g = window.GarnyDS;
  if (!g) {
    return { ready: false, api: false };
  }
  const info = g.info();
  const peers = g.peers();
  const local = g.state.localStream
    ? g.state.localStream.getTracks().map((t) => t.kind + ':' + t.enabled)
    : [];
  return {
    ready: true,
    api: true,
    inCall: info.inCall,
    mode: info.mode,
    peerId: info.peerId,
    name: info.name,
    noiseMode: info.noiseMode,
    local,
    count: peers.length,
    peers,
    muted: Array.from(g.state.mutedPeers || []),
    status: g.ui.statusText ? g.ui.statusText.textContent : '',
  };
})()"""


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def find_edge() -> str | None:
    for candidate in EDGE_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_port(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def server_files(port: int) -> list:
    """Читает список файлов, которые сервер принял от браузера."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    url = f"https://127.0.0.1:{port}/api/files"
    try:
        with urllib.request.urlopen(url, timeout=8, context=context) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return [str(item.get("name") or "") for item in (data.get("files") or [])]


def start_server(port: int) -> uvicorn.Server:
    app = app_main.create_app(host_port=port, host_mode=True)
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
        "--enable-usermedia-screen-capturing",
        "--allow-http-screen-capture",
        "--auto-select-desktop-capture-source=Entire screen",
        "--autoplay-policy=no-user-gesture-required",
        # Проверки читают русские подписи: фиксируем язык браузера, иначе
        # автоопределение языка интерфейса включит английский на en-US системе.
        "--lang=ru-RU",
        "--accept-lang=ru-RU",
        "--window-size=1280,800",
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


def new_tab(debug_port: int, url: str) -> str:
    """Открывает новую вкладку в том же Edge и возвращает её CDP-адрес."""
    endpoint = f"http://127.0.0.1:{debug_port}/json/new?{urllib.parse.quote(url, safe='')}"
    for method in ("PUT", "GET"):
        try:
            request = urllib.request.Request(endpoint, method=method)
            with urllib.request.urlopen(request, timeout=10) as response:
                target = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if target.get("webSocketDebuggerUrl"):
            return str(target["webSocketDebuggerUrl"])
    raise RuntimeError("не удалось открыть новую вкладку через /json/new")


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
            raw = await asyncio.wait_for(self._ws.recv(), 60)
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

    async def snapshot(self) -> dict:
        return await self.eval(SNAPSHOT_JS) or {}

    async def prepare_clipboard(self, origin: str) -> None:
        """Разрешает буфер обмена и включает эмуляцию фокуса (для копирования)."""
        try:
            await self.send(
                "Browser.grantPermissions",
                origin=origin,
                permissions=["clipboardReadWrite", "clipboardSanitizedWrite"],
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.send("Emulation.setFocusEmulationEnabled", enabled=True)
        except Exception:  # noqa: BLE001
            pass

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


async def open_page_url(ws_url: str) -> Page:
    return Page(await connect(ws_url, max_size=None, open_timeout=30))


def mesh_ok(snapshot: dict, expected: int) -> bool:
    if not snapshot.get("inCall"):
        return False
    peers = snapshot.get("peers") or []
    if len(peers) != expected:
        return False
    for peer in peers:
        if peer.get("status") != "connected":
            return False
        kinds = {str(item).split(":")[0] for item in (peer.get("tracks") or [])}
        if not {"audio", "video"} <= kinds:
            return False
    return True


def mesh_brief(snapshot: dict) -> str:
    peers = snapshot.get("peers") or []
    parts = []
    for peer in peers:
        kinds = "+".join(
            sorted({str(item).split(":")[0] for item in (peer.get("tracks") or [])})
        )
        parts.append(
            "{name}:{status}[{kinds}]".format(
                name=peer.get("name"),
                status=peer.get("status"),
                kinds=kinds or "-",
            )
        )
    return ", ".join(parts) or "нет участников"


async def wait_mesh(page: Page, label: str, expected: int, timeout: float = 90.0):
    deadline = time.time() + timeout
    snapshot: dict = {}
    while time.time() < deadline:
        try:
            snapshot = await page.snapshot()
        except Exception as exc:  # noqa: BLE001
            report(f"{label}: сбой снимка ({type(exc).__name__}: {exc})")
            snapshot = {}
        if mesh_ok(snapshot, expected):
            return True, snapshot
        await asyncio.sleep(0.7)
    return False, snapshot


async def wait_peers_count(page: Page, expected: int, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    snapshot: dict = {}
    while time.time() < deadline:
        try:
            snapshot = await page.snapshot()
        except Exception:  # noqa: BLE001
            snapshot = {}
        if len(snapshot.get("peers") or []) == expected:
            return snapshot
        await asyncio.sleep(0.5)
    return snapshot


def start_js(name: str, mode: str, target: str | None = None) -> str:
    parts = [
        "(() => {",
        "  const nameInput = document.getElementById('name-input');",
        f"  if (nameInput) {{ nameInput.value = {json.dumps(name)};",
        "    nameInput.dispatchEvent(new Event('input', { bubbles: true })); }",
    ]
    if target:
        host, _, port = str(target).rpartition(":")
        parts.extend(
            [
                # Код комнаты из сохранённых настроек хоста перебил бы адрес,
                # переданный проверкой: startCall сначала разворачивает код.
                "  const codeInput = document.getElementById('room-code-input');",
                "  if (codeInput) { codeInput.value = ''; }",
                "  window.GarnyDS.state.allowSelf = true;",
                # Адрес задаём программно: поля с IP на экране больше нет.
                f"  return Promise.resolve("
                f"window.GarnyDS.joinByAddress({json.dumps(host)}, {json.dumps(port)})"
                ").then(() => 'ok')",
                "    .catch((error) => 'err: ' + (error && error.message));",
                "})()",
            ]
        )
        return "\n".join(parts)
    parts.extend(
        [
            f"  return window.GarnyDS.startCall({{ mode: {json.dumps(mode)} }})",
            "    .then(() => 'ok')",
            "    .catch((error) => 'err: ' + (error && error.message));",
            "})()",
        ]
    )
    return "\n".join(parts)


CAM_ON_JS = """(async () => {
  const g = window.GarnyDS;
  if (!g) { return 'нет API'; }
  // Камера по умолчанию выключена: включаем её явно, чтобы e2e проверил видео.
  g.toggleCam();
  const deadline = Date.now() + 8000;
  let track = null;
  while (Date.now() < deadline) {
    track = g.state.localStream ? g.state.localStream.getVideoTracks()[0] : null;
    if (track && track.readyState === 'live') { break; }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  return JSON.stringify({
    ok: Boolean(track && track.readyState === 'live'),
    camOn: Boolean(g.state.camOn),
    track: track ? track.kind + ':' + track.readyState : 'none',
  });
})()"""


MUTE_JS = """(async () => {
  const card = document.querySelector('#peer-grid .peer-card.is-remote');
  if (!card) { return 'нет карточек участников'; }
  const button = card.querySelector('.peer-audio-toggle');
  if (!button) { return 'нет кнопки мута собеседника'; }
  const id = card.dataset.peerId;
  const peerAudio = () =>
    Array.from(document.querySelectorAll('audio[data-role="peer-audio-track"]'))
      .filter((el) => el.dataset.peer === id);
  const peer = window.GarnyDS.state.peers.get(id) || {};
  button.click();
  await new Promise((resolve) => setTimeout(resolve, 300));
  const muted = window.GarnyDS.isPeerMuted(id);
  const audioEls = peerAudio();
  const allMuted = audioEls.length > 0 && audioEls.every((el) => el.muted);
  const videosMuted = Array.from(document.querySelectorAll('video'))
    .filter((el) => el.id !== 'cinema-video')
    .every((el) => el.muted);
  const payload = {
    id: id,
    muted: muted,
    peerMutedFlag: Boolean(peer.muted),
    hasSlider: Boolean(card.querySelector('.volume-slider')),
    audioEls: audioEls.length,
    allMuted: allMuted,
    mapped: peer.audioEls ? peer.audioEls.size : 0,
    detail: audioEls.map((el) => String(el.dataset.trackId || '').slice(0, 6) + ':' + el.muted),
    videosMuted: videosMuted,
  };
  button.click();
  await new Promise((resolve) => setTimeout(resolve, 150));
  payload.restored = Boolean(
    window.GarnyDS.isPeerMuted(id) === false
    && peerAudio().every((el) => !el.muted)
  );
  return JSON.stringify(payload);
})()"""

SCREEN_START_JS = """(async () => {
  const g = window.GarnyDS;
  if (!g) { return 'нет API'; }
  await g.toggleScreenShare();
  const info = g.info();
  const senders = [];
  for (const peer of g.state.peers.values()) {
    const kinds = peer.pc
      .getSenders()
      .filter((sender) => sender.track)
      .map((sender) => sender.track.kind);
    senders.push(kinds.join('+'));
  }
  return JSON.stringify({
    screenOn: info.screenOn,
    screenAudio: info.screenAudio,
    senders: senders,
  });
})()"""

SCREEN_STATE_JS = """(() => {
  const peers = window.GarnyDS.peers();
  const screenCards = document.querySelectorAll(
    '#peer-grid .peer-card.is-remote.is-screen'
  ).length;
  return JSON.stringify({
    screenPeers: peers.filter((peer) => peer.screenOn).map((peer) => peer.id),
    screenCards: screenCards,
    peers: peers.map((peer) => ({ id: peer.id, tracks: peer.tracks })),
  });
})()"""

SCREEN_STOP_JS = """(async () => {
  const g = window.GarnyDS;
  if (!g) { return 'нет API'; }
  await g.toggleScreenShare();
  const info = g.info();
  return JSON.stringify({ screenOn: info.screenOn, camOn: info.camOn });
})()"""

CHAT_SEND_JS = """(() => {
  const sent = window.GarnyDS.sendChat('e2e: привет из чата');
  return JSON.stringify({ sent: sent, lines: document.querySelectorAll('#chat-log .chat-line').length });
})()"""

CHAT_READ_JS = """(() => {
  const lines = Array.from(document.querySelectorAll('#chat-log .chat-line'));
  return JSON.stringify(
    lines.map((line) => {
      const text = line.querySelector('.chat-text');
      const author = line.querySelector('.chat-author');
      return { author: author ? author.textContent : '', text: text ? text.textContent : '' };
    })
  );
})()"""

STAGE_JS = """(() => {
  const card = document.querySelector('#peer-grid .peer-card.is-remote');
  const button = card && card.querySelector('.peer-expand');
  const stage = document.getElementById('stage');
  if (!button || !stage) { return 'нет кнопки разворота или сцены'; }
  button.click();
  const opened = stage.classList.contains('is-visible');
  const name = document.getElementById('stage-name').textContent;
  const close = document.getElementById('stage-close');
  if (close) { close.click(); }
  const closed = !stage.classList.contains('is-visible');
  return JSON.stringify({ opened: opened, name: name, closed: closed });
})()"""

UPLOAD_JS = """(async () => {
  // Загрузка на сервер осталась только для фильма кинозала хоста.
  const response = await fetch('/api/files/upload?name=e2e.txt&kind=cinema', {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: 'e2e file body',
  });
  const data = await response.json();
  return JSON.stringify({
    status: response.status,
    fileId: data.fileId,
    name: data.name,
    size: data.size,
    sharePort: data.sharePort,
  });
})()"""

CHAT_WAIT_JS = """(() => {
  const lines = Array.from(document.querySelectorAll('#chat-log .chat-line'));
  return lines.some((line) => (line.textContent || '').indexOf('привет из чата') >= 0);
})()"""

CHAT_MENU_JS = """(async () => {
  const lines = Array.from(document.querySelectorAll('#chat-log .chat-line'));
  const line = lines.slice().reverse().find((item) => item.querySelector('.chat-text'));
  if (!line) { return 'нет сообщений с текстом'; }
  const message = line.querySelector('.chat-text').textContent;
  const dispatched = line.dispatchEvent(new MouseEvent('contextmenu', {
    bubbles: true,
    cancelable: true,
    clientX: 160,
    clientY: 220,
  }));
  const menu = document.getElementById('chat-menu');
  const opened = Boolean(menu && menu.classList.contains('is-visible'));
  const items = menu
    ? Array.from(menu.querySelectorAll('.chat-menu-item')).map((btn) => btn.dataset.action)
    : [];
  const copy = menu ? menu.querySelector('[data-action="copy"]') : null;
  if (copy) { copy.click(); }
  await new Promise((resolve) => setTimeout(resolve, 250));
  const toast = document.getElementById('toast');
  let clipboard = '';
  try {
    clipboard = await navigator.clipboard.readText();
  } catch (error) {
    clipboard = 'err: ' + (error && error.message);
  }
  return JSON.stringify({
    message: message,
    prevented: !dispatched,
    opened: opened,
    items: items,
    toast: toast ? toast.textContent : '',
    closed: Boolean(menu && !menu.classList.contains('is-visible')),
    clipboard: clipboard,
  });
})()"""

CHAT_DROP_JS = """(async () => {
  const makeData = () => {
    const data = new DataTransfer();
    data.items.add(new File(['e2e drop body'], 'drop-e2e.txt', { type: 'text/plain' }));
    return data;
  };
  document.dispatchEvent(new DragEvent('dragenter', {
    bubbles: true,
    cancelable: true,
    dataTransfer: makeData(),
  }));
  const zone = document.getElementById('chat-drop');
  const highlighted = Boolean(zone && zone.classList.contains('is-visible'));
  document.dispatchEvent(new DragEvent('drop', {
    bubbles: true,
    cancelable: true,
    dataTransfer: makeData(),
  }));
  const hiddenAfter = Boolean(zone && !zone.classList.contains('is-visible'));
  const deadline = Date.now() + 12000;
  let names = [];
  while (Date.now() < deadline) {
    names = Array.from(document.querySelectorAll('#chat-log .chat-file-name')).map(
      (node) => node.textContent
    );
    if (names.indexOf('drop-e2e.txt') >= 0) {
      return JSON.stringify({
        highlighted: highlighted,
        hiddenAfter: hiddenAfter,
        ok: true,
        names: names,
        toast: document.getElementById('toast').textContent,
      });
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  return JSON.stringify({
    highlighted: highlighted,
    hiddenAfter: hiddenAfter,
    ok: false,
    names: names,
    toast: document.getElementById('toast').textContent,
  });
})()"""


def save_report() -> None:
    text = "\n".join(lines) + "\n"
    try:
        REPORT.write_text(text, encoding="utf-8")
    except OSError:
        pass


SMART_PROBE_JS = """(async () => {
  const log = [];
  const g = window.GarnyDS;
  const ctx = g.state.audioContext;
  log.push('ctx=' + (ctx ? ctx.state : 'none'));
  log.push('workletReady=' + g.state.workletReady);
  if (!ctx) { return log.join(' | '); }
  try {
    await ctx.audioWorklet.addModule('/static/rnnoise-worklet.js');
    log.push('addModule ok');
  } catch (error) {
    log.push('addModule error: ' + (error && error.message));
  }
  try {
    const wasm = await fetch('/static/vendor/rnnoise/rnnoise.wasm').then((r) => r.arrayBuffer());
    const node = new AudioWorkletNode(ctx, 'garnyds-denoise', {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      outputChannelCount: [1],
      processorOptions: { wasm: wasm },
    });
    const message = await new Promise((resolve) => {
      node.port.onmessage = (event) => resolve(JSON.stringify(event.data));
      setTimeout(() => resolve('timeout'), 4000);
    });
    log.push('node ok: ' + message);
    try { node.disconnect(); } catch (error) { /* уже */ }
  } catch (error) {
    log.push('node error: ' + (error && error.message));
  }
  const source = await fetch('/static/rnnoise-worklet.js').then((r) => r.text());
  log.push('worklet source tail: ' + source.slice(-90).replace(/\\s+/g, ' '));
  return log.join(' | ');
})()"""


async def drive(port: int, host_ws: str, guest1_ws: str, guest2_ws: str) -> bool:
    host = await open_page_url(host_ws)
    guest1 = await open_page_url(guest1_ws)
    guest2 = await open_page_url(guest2_ws)
    try:
        pages = ((host, "хост"), (guest1, "гость-1"), (guest2, "гость-2"))
        for page, label in pages:
            if not await page.wait_ready():
                report(f"{label}: страница не загрузилась")
                return False

        ips = await host.eval("window.GarnyDS.ui.ipSelect.options.length")
        report(f"хост: адресов в списке {ips}")
        target = f"127.0.0.1:{port}"

        await guest1.prepare_clipboard(f"https://127.0.0.1:{port}")

        report(f"хост startCall -> {await host.eval(start_js('Хост', 'host'))}")
        await wait_peers_count(host, 0, timeout=20)
        host_snapshot = await host.snapshot()
        report(f"хост: режим {host_snapshot.get('mode')}, статус «{host_snapshot.get('status')}»")

        report(f"гость-1 startCall -> {await guest1.eval(start_js('Гость 1', 'guest', target))}")
        # Пауза нужна, чтобы хост успел согласовать offer/answer с гостем-1:
        # иначе два гостя одновременно уходят в glare и ICE может сорваться.
        await asyncio.sleep(4.0)
        report(f"гость-2 startCall -> {await guest2.eval(start_js('Гость 2', 'guest', target))}")

        # Камера по умолчанию выключена, а mesh проверяет и видео: включаем её
        # у всех троих, иначе прогон всегда будет падать на «connected[audio]».
        for page, label in pages:
            cam = await page.eval(CAM_ON_JS)
            report(f"{label}: включение камеры -> {cam}")

        checks = []
        for page, label in pages:
            ok, snapshot = await wait_mesh(page, label, 2)
            checks.append(ok)
            report(f"{label}: {'OK' if ok else 'ПРОВАЛ'} — {mesh_brief(snapshot)}")
            report(
                f"{label}: статус «{snapshot.get('status')}», свои дорожки {snapshot.get('local')}"
            )

        mute = await host.eval(MUTE_JS)
        report(f"хост: локальный мут первого участника -> {mute}")
        mute_data: dict = {}
        try:
            mute_data = json.loads(str(mute))
        except ValueError:
            mute_data = {}
        mute_ok = bool(
            mute_data.get("muted")
            and mute_data.get("allMuted")
            and mute_data.get("videosMuted")
            and mute_data.get("restored")
        )
        report(f"хост: мьют участника глушит все его <audio> -> {mute_ok}")
        checks.append(mute_ok)

        mic = await host.eval(
            " (async () => { const g = window.GarnyDS;"
            " const sleep = (ms) => new Promise((r) => setTimeout(r, ms));"
            " const peers = Array.from(g.state.peers.values());"
            " const withSender = peers.filter((peer) => Boolean(peer.micSender));"
            " const live = withSender.filter((peer) => Boolean(peer.pc)"
            "   && (peer.pc.connectionState === 'connected' || peer.status === 'connected'));"
            " const pool = live.length > 0 ? live : withSender;"
            " const silent = (peer) => {"
            "   const sender = peer.micSender;"
            "   if (!sender) { return true; }"
            "   return !sender.track || sender.track.enabled === false;"
            " };"
            " const loud = (peer) => Boolean(peer.micSender"
            "   && peer.micSender.track && peer.micSender.track.enabled !== false);"
            " g.toggleMic(); const off = g.info().micOn === false;"
            " const offDeadline = Date.now() + 3000;"
            " while (Date.now() < offDeadline && !pool.every(silent)) { await sleep(50); }"
            " const detached = pool.length > 0 && pool.every(silent);"
            " const detail = peers.map((peer) => ({"
            "   state: peer.pc ? peer.pc.connectionState : '?',"
            "   sender: Boolean(peer.micSender),"
            "   track: peer.micSender && peer.micSender.track"
            "     ? peer.micSender.track.kind : 'none',"
            "   enabled: peer.micSender && peer.micSender.track"
            "     ? peer.micSender.track.enabled : null }));"
            " g.toggleMic();"
            " const backDeadline = Date.now() + 3000;"
            " while (Date.now() < backDeadline && !pool.every(loud)) { await sleep(50); }"
            " const back = g.info().micOn === true && pool.every(loud);"
            " return JSON.stringify({ off: off, back: back, detached: detached,"
            "   live: live.length, senders: withSender.length, detail: detail }); })()"
        )
        mic_data: dict = {}
        try:
            mic_data = json.loads(str(mic))
        except ValueError:
            mic_data = {}
        mic_ok = bool(
            mic_data.get("off") and mic_data.get("back") and mic_data.get("detached")
        )
        report(f"хост: свой мьют отключает микрофонный сендер -> {mic} ({mic_ok})")
        checks.append(mic_ok)

        screen_start = await host.eval(SCREEN_START_JS)
        report(f"хост: демонстрация экрана -> {screen_start}")

        screen_ok = False
        screen_deadline = time.time() + 25
        screen_state = ""
        while time.time() < screen_deadline:
            screen_state = await guest1.eval(SCREEN_STATE_JS)
            if "screenPeers" in str(screen_state):
                try:
                    data = json.loads(str(screen_state))
                except ValueError:
                    data = {}
                if data.get("screenPeers") and data.get("screenCards"):
                    screen_ok = True
                    break
            await asyncio.sleep(1.0)
        report(f"гость-1: экран хоста -> {screen_state} (получен: {screen_ok})")

        screen_stop = await host.eval(SCREEN_STOP_JS)
        report(f"хост: остановка демонстрации -> {screen_stop}")

        chat_send = await host.eval(CHAT_SEND_JS)
        report(f"хост: отправка сообщения -> {chat_send}")

        chat_ok = False
        chat_deadline = time.time() + 15
        while time.time() < chat_deadline:
            if await guest1.eval(CHAT_WAIT_JS):
                chat_ok = True
                break
            await asyncio.sleep(0.5)
        report(f"гость-1: сообщение получено -> {chat_ok}")
        report(f"гость-1: история чата -> {await guest1.eval(CHAT_READ_JS)}")

        menu_raw = await guest1.eval(CHAT_MENU_JS)
        menu_data: dict = {}
        try:
            menu_data = json.loads(str(menu_raw))
        except ValueError:
            menu_data = {}
        menu_ok = bool(
            menu_data.get("opened")
            and menu_data.get("closed")
            and menu_data.get("prevented")
            and "copy" in (menu_data.get("items") or [])
            and (
                "Сообщение скопировано" in str(menu_data.get("toast") or "")
                or str(menu_data.get("clipboard") or "") == str(menu_data.get("message") or "")
            )
        )
        report(f"гость-1: контекстное меню сообщения -> {menu_raw} (проверка: {menu_ok})")

        drop_raw = await guest1.eval(CHAT_DROP_JS)
        drop_data: dict = {}
        try:
            drop_data = json.loads(str(drop_raw))
        except ValueError:
            drop_data = {}
        uploaded = server_files(port)
        drop_ok = bool(
            drop_data.get("highlighted")
            and drop_data.get("hiddenAfter")
            and "drop-e2e.txt" in uploaded
        )
        report(
            f"гость-1: drag&drop файла в чат -> {drop_raw} "
            f"(на сервере: {uploaded}, проверка: {drop_ok})"
        )

        checks.append(menu_ok)
        checks.append(drop_ok)

        stage = await guest1.eval(STAGE_JS)
        report(f"гость-1: разворот участника -> {stage}")

        upload = await guest1.eval(UPLOAD_JS)
        report(f"гость-1: загрузка файла на сервер -> {upload}")

        smart_probe = await guest2.eval(SMART_PROBE_JS)
        report(f"гость-2 диагностика: {smart_probe}")

        smart = await guest2.eval("window.GarnyDS.setNoiseMode('smart').then((mode) => mode)")
        noise_after = await guest2.eval("window.GarnyDS.info().noiseMode")
        noise_error = await guest2.eval("window.GarnyDS.info().denoiseError")
        report(f"гость-2: setNoiseMode('smart') -> {smart}, фактический режим {noise_after}")
        if smart != "smart":
            report(f"гость-2: причина fallback -> {noise_error}")

        await host.eval("(() => { window.GarnyDS.endCall(); return 'ok'; })()")
        left = await wait_peers_count(guest1, 1, timeout=40)
        report(f"гость-1 после ухода хоста: участников {len(left.get('peers') or [])}")

        for page in (guest1, guest2):
            await page.eval("(() => { window.GarnyDS.endCall(); return 'ok'; })()")

        checks.append(chat_ok)
        checks.append(screen_ok)
        ok = all(checks)
        report("ИТОГ: групповой звонок установлен" if ok else "ИТОГ: групповой звонок НЕ установлен")
        return ok
    finally:
        for page in (host, guest1, guest2):
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    edge = find_edge()
    if edge is None:
        report("Microsoft Edge не найден — E2E пропущен")
        save_report()
        return 1

    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("локальный сервер не поднялся")
        save_report()
        return 1
    report(f"сервер: https://127.0.0.1:{port}")

    profiles = Path(tempfile.mkdtemp(prefix="garnyds_e2e_"))
    debug_port = free_port()
    processes: list[subprocess.Popen] = []
    ok = False
    try:
        base = f"https://127.0.0.1:{port}/"
        processes.append(launch_edge(edge, profiles / "browser", debug_port, base))
        host_ws = debugger_url(debug_port)
        guest1_ws = new_tab(debug_port, base)
        guest2_ws = new_tab(debug_port, base)
        ok = asyncio.run(
            asyncio.wait_for(drive(port, host_ws, guest1_ws, guest2_ws), timeout=280)
        )
    except Exception as exc:  # noqa: BLE001
        report(f"сбой: {type(exc).__name__}: {exc}")
    finally:
        for process in processes:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=app_main.CREATE_NO_WINDOW,
            )
        server.should_exit = True
        time.sleep(0.5)
        save_report()

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
