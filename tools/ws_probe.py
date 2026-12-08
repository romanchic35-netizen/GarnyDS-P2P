"""Проверка доступных реализаций websocket-протокола в uvicorn."""

from __future__ import annotations

import pathlib

import uvicorn

BASE = pathlib.Path(uvicorn.__file__).parent / "protocols" / "websockets"
print("uvicorn:", uvicorn.__version__)
print("impl:", sorted(item.name for item in BASE.glob("*.py")))

import importlib

for name in (
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.websockets_sansio_impl",
):
    try:
        importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001
        print(f"{name}: FAIL {type(exc).__name__}: {exc}")
    else:
        print(f"{name}: OK")
