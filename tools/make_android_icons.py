# -*- coding: utf-8 -*-
"""Готовит иконки запуска Android-сборки GarnyDS.

Источник — app/bear_ico.png (тот же медвежонок, что у настольной версии).
Результат — android/app/src/main/res/mipmap-*/ic_launcher.png под все плотности.

Запуск из корня проекта: python tools/make_android_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "app" / "bear_ico.png"
RES_DIR = ROOT / "android" / "app" / "src" / "main" / "res"

# Плотности экрана Android и соответствующий размер иконки запуска в пикселях.
DENSITIES = (
    ("mdpi", 48),
    ("hdpi", 72),
    ("xhdpi", 96),
    ("xxhdpi", 144),
    ("xxxhdpi", 192),
)


def main() -> int:
    if not SOURCE.is_file():
        raise SystemExit(f"нет исходника: {SOURCE}")
    image = Image.open(SOURCE).convert("RGBA")
    for density, size in DENSITIES:
        target = RES_DIR / f"mipmap-{density}" / "ic_launcher.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        resized = image.resize((size, size), Image.LANCZOS)
        resized.save(target, format="PNG", optimize=True)
        print(
            "mipmap-%s/ic_launcher.png: %sx%s, %s байт"
            % (density, size, size, target.stat().st_size)
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
