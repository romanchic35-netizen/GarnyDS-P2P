"""Диагностика AudioWorklet: загрузка /static/rnnoise-worklet.js в headless Edge."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import e2e_call as e2e  # noqa: E402


PROBE_JS = """(async () => {
  const log = [];
  let ctx = null;
  try {
    ctx = new AudioContext({ sampleRate: 48000 });
    log.push('ctx=' + ctx.state);
  } catch (error) {
    return 'ctx error: ' + error.message;
  }
  try {
    await ctx.audioWorklet.addModule('/static/rnnoise-worklet.js');
    log.push('addModule ok');
  } catch (error) {
    log.push('addModule error: ' + (error && error.message));
  }
  try {
    const wasmBytes = await fetch('/static/vendor/rnnoise/rnnoise.wasm').then((r) => r.arrayBuffer());
    log.push('wasm bytes: ' + wasmBytes.byteLength);
    const node = new AudioWorkletNode(ctx, 'garnyds-denoise', {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      outputChannelCount: [1],
      processorOptions: { wasm: wasmBytes },
    });
    log.push('node ok');
    node.port.onmessage = (event) => {
      log.push('worklet message: ' + JSON.stringify(event.data));
    };
    const source = ctx.createOscillator();
    const dest = ctx.createMediaStreamDestination();
    source.connect(node);
    node.connect(dest);
    source.start();
    await new Promise((resolve) => setTimeout(resolve, 4000));
    source.stop();
  } catch (error) {
    log.push('node error: ' + (error && error.message));
  }
  try {
    const minimal = 'registerProcessor("gds-minimal", class extends AudioWorkletProcessor { process() { return true; } });';
    const url = URL.createObjectURL(new Blob([minimal], { type: 'text/javascript' }));
    await ctx.audioWorklet.addModule(url);
    new AudioWorkletNode(ctx, 'gds-minimal');
    log.push('minimal ok');
  } catch (error) {
    log.push('minimal error: ' + (error && error.message));
  }
  const check = await fetch('/static/rnnoise-worklet.js').then((r) => r.status + ' ' + r.headers.get('content-type'));
  log.push('static fetch: ' + check);
  const vendor = await fetch('/static/vendor/rnnoise/rnnoise.mjs').then((r) => r.status + ' ' + r.headers.get('content-type'));
  log.push('vendor fetch: ' + vendor);
  return log.join(' || ');
})()"""


ENV_PROBE_JS = """(async () => {
  const source = `
let info = {};
try { info.meta = String(import.meta.url); } catch (error) { info.metaError = String(error); }
try { info.vendor = new URL('./vendor/rnnoise/rnnoise.mjs', import.meta.url).href; } catch (error) { info.urlError = String(error); }
try { globalThis.window = globalThis; info.window = typeof window; } catch (error) { info.windowError = String(error); }
try { globalThis.location = { href: 'http://127.0.0.1/' }; info.location = typeof location; } catch (error) { info.locationError = String(error); }
registerProcessor('gds-env', class extends AudioWorkletProcessor {
  constructor() { super(); this.port.postMessage(info); }
  process() { return true; }
});
`;
  const ctx = new AudioContext({ sampleRate: 48000 });
  const url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
  await ctx.audioWorklet.addModule(url);
  const node = new AudioWorkletNode(ctx, 'gds-env');
  const info = await new Promise((resolve) => {
    node.port.onmessage = (event) => resolve(event.data);
    setTimeout(() => resolve({ timeout: true }), 2000);
  });
  return JSON.stringify(info);
})()"""


WASM_INFO_JS = """(async () => {
  const response = await fetch('/static/vendor/rnnoise/rnnoise.wasm');
  const bytes = await response.arrayBuffer();
  const module = await WebAssembly.compile(bytes);
  return JSON.stringify({
    size: bytes.byteLength,
    imports: WebAssembly.Module.imports(module),
    exports: WebAssembly.Module.exports(module).map((item) => item.name + ':' + item.kind),
  });
})()"""


async def run() -> int:
    edge = e2e.find_edge()
    if edge is None:
        print("Edge не найден")
        return 1
    port = e2e.free_port()
    server = e2e.start_server(port)
    if not e2e.wait_port(port):
        print("сервер не поднялся")
        return 1
    profile = Path(tempfile.mkdtemp(prefix="garnyds_probe_"))
    debug_port = e2e.free_port()
    process = e2e.launch_edge(edge, profile / "browser", debug_port, f"http://127.0.0.1:{port}/")
    lines = []
    try:
        ws = e2e.debugger_url(debug_port)
        page = await e2e.open_page_url(ws)
        try:
            if not await page.wait_ready():
                lines.append("страница не загрузилась")
            else:
                result = await page.eval(PROBE_JS)
                lines.append(str(result))
                env = await page.eval(ENV_PROBE_JS)
                lines.append(str(env))
                wasm = await page.eval(WASM_INFO_JS)
                lines.append(str(wasm))
        finally:
            await page.close()
    except Exception as exc:  # noqa: BLE001
        lines.append(f"сбой: {type(exc).__name__}: {exc}")
    finally:
        import subprocess

        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=e2e.app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.5)

    text = "\n".join(lines) + "\n"
    (ROOT / "tools" / "worklet_probe.txt").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
