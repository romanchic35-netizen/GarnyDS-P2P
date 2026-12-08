"""Проверка запущенной сборки GarnyDS: страница, шумодав и статика.

Запуск: python tools/exe_probe.py https://127.0.0.1:8451/
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import e2e_call as e2e  # noqa: E402

PROBE_JS = """(async () => {
  const log = [];
  log.push('GarnyDS=' + Boolean(window.GarnyDS));
  const version = await fetch('/api/network').then((r) => r.json()).then((d) => d.version);
  log.push('version=' + version + ', maxPeers=' + (await fetch('/api/network').then((r) => r.json())).maxPeers);
  const ctx = new AudioContext({ sampleRate: 48000 });
  await ctx.audioWorklet.addModule('/static/rnnoise-worklet.js');
  const wasm = await fetch('/static/vendor/rnnoise/rnnoise.wasm').then((r) => r.arrayBuffer());
  log.push('wasm=' + wasm.byteLength);
  const node = new AudioWorkletNode(ctx, 'garnyds-denoise', {
    numberOfInputs: 1,
    numberOfOutputs: 1,
    outputChannelCount: [1],
    processorOptions: { wasm: wasm },
  });
  const message = await new Promise((resolve) => {
    node.port.onmessage = (event) => resolve(JSON.stringify(event.data));
    setTimeout(() => resolve('timeout'), 5000);
  });
  log.push('worklet=' + message);
  const ids = ['chat-input', 'chat-send-btn', 'attach-btn', 'file-input', 'stage',
    'stage-close', 'mic-select', 'switch-mic-btn', 'screen-btn', 'share-hint'];
  log.push('ui=' + ids.map((id) => id + (document.getElementById(id) ? '+' : '-')).join(','));
  log.push(
    'chatOpen=' + window.GarnyDS.state.chatOpen +
    ', sharePort=' + window.GarnyDS.state.sharePort +
    ', chatBadgeVisible=' + !document.getElementById('chat-badge').hidden +
    ', inviteBtn=' + Boolean(document.getElementById('invite-btn')) +
    ', https=' + (location.protocol === 'https:')
  );
  return log.join(' | ');
})()"""


async def run(url: str) -> int:
    edge = e2e.find_edge()
    if edge is None:
        print("Edge не найден")
        return 1
    profile = Path(tempfile.mkdtemp(prefix="garnyds_exe_"))
    debug_port = e2e.free_port()
    process = e2e.launch_edge(edge, profile / "browser", debug_port, url)
    lines: list[str] = []
    try:
        ws = e2e.debugger_url(debug_port)
        page = await e2e.open_page_url(ws)
        try:
            if not await page.wait_ready():
                lines.append("страница не загрузилась")
            else:
                lines.append(str(await page.eval(PROBE_JS)))
        finally:
            await page.close()
    except Exception as exc:  # noqa: BLE001
        lines.append(f"сбой: {type(exc).__name__}: {exc}")
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=e2e.app_main.CREATE_NO_WINDOW,
        )
        time.sleep(0.3)

    text = "\n".join(lines) + "\n"
    (ROOT / "tools" / "exe_probe.txt").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://127.0.0.1:8451/"
    sys.exit(asyncio.run(run(target)))
