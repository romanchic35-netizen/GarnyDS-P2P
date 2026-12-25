"""Проверка синтаксиса app.js (Edge headless), структуры index.html и зависимостей."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "app.js"
HTML = ROOT / "app" / "static" / "index.html"
OUT = ROOT / "tools" / "assets_check.txt"

lines: list[str] = []

src = JS.read_text(encoding="utf-8")
lines.append(f"app.js: {len(src)} символов, {src.count(chr(10)) + 1} строк")


# ------------------------------- синтаксис JS ------------------------------- #
def find_edge() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def runtime_syntax_check() -> str:
    edge = find_edge()
    if edge is None:
        return "Edge не найден, проверка синтаксиса пропущена"

    harness = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>jscheck</title></head>
<body>
<script type="text/plain" id="src">
__SOURCE__
</script>
<pre id="out">pending</pre>
<script>
  var out = document.getElementById('out');
  try {
    new Function(document.getElementById('src').textContent);
    out.textContent = 'SYNTAX_OK';
  } catch (error) {
    out.textContent = 'SYNTAX_ERROR: ' + (error && error.message ? error.message : String(error));
  }
</script>
</body></html>
"""

    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / "jscheck.html"
        page.write_text(harness.replace("__SOURCE__", src), encoding="utf-8")
        command = [
            edge,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--allow-file-access-from-files",
            "--dump-dom",
            page.as_uri(),
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, timeout=90, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"Не удалось запустить Edge: {exc}"

    raw = completed.stdout or b""
    text = raw.decode("utf-8", errors="ignore")
    match = re.search(r'id="out">([^<]*)<', text)
    if not match:
        stderr = (completed.stderr or b"").decode("utf-8", errors="ignore")[:300]
        return f"Не удалось прочитать результат (stderr: {stderr})"
    return match.group(1).strip()


lines.append(f"JS: {runtime_syntax_check()}")

# --------------------------- структура index.html --------------------------- #
html = HTML.read_text(encoding="utf-8")
for tag in ("section", "div", "button", "article", "header", "footer", "svg", "symbol", "select", "video"):
    opened = len(re.findall(rf"<{tag}\b", html))
    closed = len(re.findall(rf"</{tag}>", html))
    state = "OK" if opened == closed else "НЕ СОВПАДАЕТ"
    lines.append(f"<{tag}>: открыто {opened}, закрыто {closed} -> {state}")

ids_html = set(re.findall(r'id="([^"]+)"', html))
ids_js = set(re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", src))
missing = sorted(ids_js - ids_html)
lines.append(f"ID в app.js: {len(ids_js)}, отсутствуют в html: {missing if missing else 'нет'}")

selectors_js = set(re.findall(r"querySelector\('([^']+)'\)", src))
lines.append(f"querySelector в app.js: {sorted(selectors_js)}")
css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
missing_classes = [
    selector for selector in selectors_js if selector.lstrip(".") not in css
]
lines.append(f"Селекторы без правил в styles.css: {missing_classes if missing_classes else 'нет'}")

# --------------------------- шумодав и вендор-файлы -------------------------- #
worklet = ROOT / "app" / "static" / "rnnoise-worklet.js"
vendor = ROOT / "app" / "static" / "vendor" / "rnnoise"
worklet_ok = worklet.is_file()
lines.append(f"rnnoise-worklet.js: {'есть' if worklet_ok else 'ОТСУТСТВУЕТ'}")
if worklet_ok:
    worklet_src = worklet.read_text(encoding="utf-8")
    registered = "registerProcessor(\"garnyds-denoise\"" in worklet_src
    lines.append(f"процессор garnyds-denoise зарегистрирован: {registered}")
    for forbidden in ("new URL(", "await import("):
        if forbidden in worklet_src:
            lines.append(f"ВНИМАНИЕ: в worklet используется {forbidden} (недоступно в AudioWorkletGlobalScope)")

for name in ("rnnoise.wasm", "LICENSE", "README.md"):
    path = vendor / name
    size = path.stat().st_size if path.is_file() else 0
    lines.append(f"vendor/rnnoise/{name}: {'есть, ' + str(size) + ' байт' if size else 'ОТСУТСТВУЕТ'}")

app_js_wasm = "/static/vendor/rnnoise/rnnoise.wasm" in src
lines.append(f"app.js загружает rnnoise.wasm: {app_js_wasm}")

# ---------------------- очиститель звука демонстрации ----------------------- #
screen_worklet = ROOT / "app" / "static" / "screen-audio-worklet.js"
screen_ok = screen_worklet.is_file()
lines.append(f"screen-audio-worklet.js: {'есть' if screen_ok else 'ОТСУТСТВУЕТ'}")
if screen_ok:
    screen_src = screen_worklet.read_text(encoding="utf-8")
    screen_registered = "registerProcessor(\"garnyds-screen-mix\"" in screen_src
    lines.append(f"процессор garnyds-screen-mix зарегистрирован: {screen_registered}")
    for forbidden in ("new URL(", "await import(", "document.", "window."):
        if forbidden in screen_src:
            lines.append(
                f"ВНИМАНИЕ: в screen-audio-worklet.js используется {forbidden} "
                "(недоступно в AudioWorkletGlobalScope)"
            )
lines.append(
    "app.js подключает screen-audio-worklet.js: "
    f"{'/static/screen-audio-worklet.js' in src}"
)

# -------------------------------- зависимости ------------------------------- #
deps = []
for module in (
    "fastapi",
    "uvicorn",
    "websockets",
    "psutil",
    "webview",
    "clr",
    "cryptography",
    "PyInstaller",
):
    try:
        imported = __import__(module)
    except Exception as exc:  # noqa: BLE001
        deps.append(f"{module}: ОТСУТСТВУЕТ ({exc})")
    else:
        version = getattr(imported, "__version__", "")
        deps.append(f"{module}: OK {version}")

lines.append("Зависимости:")
lines.extend(f"  {item}" for item in deps)

report = "\n".join(lines) + "\n"
print(report)

target = OUT
try:
    target.write_text(report, encoding="utf-8")
except OSError:
    target = OUT.with_name(f"assets_check_{time.strftime('%H%M%S')}.txt")
    target.write_text(report, encoding="utf-8")
print(f"отчёт сохранён: {target}")

