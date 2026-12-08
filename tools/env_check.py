import importlib
import json
import sys
from pathlib import Path

MODULES = ["chess", "pystray", "PIL", "webview", "fastapi", "uvicorn", "PyInstaller"]

result = {}
for name in MODULES:
    try:
        module = importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001
        result[name] = "MISSING: %s" % exc
    else:
        result[name] = getattr(module, "__version__", "?") or "?"

lines = ["python: %s" % sys.version.replace("\n", " ")]
lines.append(json.dumps(result, ensure_ascii=False, indent=2))
Path(__file__).with_name("env_check.txt").write_text("\n".join(lines), encoding="utf-8")
print("\n".join(lines))
