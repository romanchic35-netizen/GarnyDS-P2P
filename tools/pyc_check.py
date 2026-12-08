"""Быстрая проверка синтаксиса Python-модулей приложения."""

from __future__ import annotations

import py_compile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    for name in ("main.py", "games.py", "upnp_helper.py"):
        target = ROOT / "app" / name
        try:
            py_compile.compile(str(target), doraise=True)
        except py_compile.PyCompileError as exc:  # noqa: PERF203
            print("FAIL %s: %s" % (name, exc))
            return 1
        print("OK %s" % name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
