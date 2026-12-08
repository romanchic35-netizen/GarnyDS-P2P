"""Строгая проверка синтаксиса app.js современным парсером (esprima).

esprima 4 не знает optional chaining (`?.`) и nullish (`??`) из ES2020,
поэтому перед разбором они заменяются на эквиваленты без потери структуры
скобок: `?.` -> `.` (или `[` для `?.[`), `??` -> `||`. Проверяется именно
синтаксис и парность конструкций.

Запуск: python tools\\js_check_modern.py
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET = ROOT / "app" / "static" / "app.js"
OUT = ROOT / "tools" / "js_check_modern.txt"


def normalize(src: str) -> str:
    text = src.replace("?.[", "[")
    text = text.replace("?.(", "(")
    text = text.replace("?.", ".")
    text = text.replace("??=", "=")
    text = text.replace("??", "||")
    return text


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    lines = ["opt-chain=%d nullish=%d" % (src.count("?."), src.count("??"))]
    ok = True
    try:
        import esprima
    except Exception as exc:  # noqa: BLE001
        lines.append("esprima missing: %r" % (exc,))
        OUT.write_text("\n".join(lines), encoding="utf-8")
        print("\n".join(lines))
        return 1
    try:
        esprima.parseScript(normalize(src))
        lines.append("PARSE OK (%d bytes)" % len(src))
    except Exception as exc:  # noqa: BLE001
        ok = False
        lines.append("PARSE FAIL: %r" % (exc,))
    # Дополнительно: нет пустых заголовков функций и висящих блоков.
    orphans = [
        (index + 1, line.strip())
        for index, line in enumerate(src.splitlines())
        if re.match(r"^\s*function\s*\(", line)
    ]
    lines.append("orphan function headers: %s" % (orphans or "нет"))
    if orphans:
        ok = False
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
