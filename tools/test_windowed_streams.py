"""Проверка запуска сервера при отсутствующих stdout/stderr (как в --windowed сборке)."""

from __future__ import annotations

import pathlib
import socket
import sys
import threading
import time

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

REAL_STDERR = sys.stderr
sys.stdout = None  # type: ignore[assignment]
sys.stderr = None  # type: ignore[assignment]

import uvicorn  # noqa: E402

import main as app_main  # noqa: E402


def out(message: str) -> None:
    REAL_STDERR.write(message + "\n")
    REAL_STDERR.flush()


app_main.ensure_standard_streams()
out(f"stdout подменён: {type(sys.stdout).__name__}")
out(f"stderr подменён: {type(sys.stderr).__name__}")
out(f"stderr.isatty() -> {sys.stderr.isatty()}")

port = 8399
app = app_main.create_app(host_port=port, host_mode=True)
config = uvicorn.Config(
    app,
    host="127.0.0.1",
    port=port,
    log_level="warning",
    access_log=False,
    ws="websockets-sansio",
    loop="asyncio",
    lifespan="on",
)
server = uvicorn.Server(config)
server.install_signal_handlers = lambda: None  # type: ignore[assignment]
threading.Thread(target=server.run, daemon=True).start()

deadline = time.time() + 15
started = False
while time.time() < deadline:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            started = True
            break
    time.sleep(0.15)

out(f"сервер поднялся: {started}")
server.should_exit = True
time.sleep(0.5)
out("ИТОГ: " + ("ок" if started else "ошибка"))
sys.exit(0 if started else 1)
