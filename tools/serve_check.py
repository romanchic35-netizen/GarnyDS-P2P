"""Поднимает приложение на 127.0.0.1:8011, чтобы проверить JS в headless-браузере."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import uvicorn  # noqa: E402
import main as app_main  # noqa: E402


def main() -> int:
    application = app_main.create_app(host_port=8011, host_mode=False)
    uvicorn.run(application, host="127.0.0.1", port=8011, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
