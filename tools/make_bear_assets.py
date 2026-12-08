# -*- coding: utf-8 -*-
"""Готовит ассеты медвежонка-маскота GarnyDS.

Что делает:
  * app/bear_*.png -> app/static/bear_*.png (256x256, RGBA, оптимизированы);
  * app/bear_ico.png -> app/static/icon.ico — иконка приложения
    (16/24/32/48/64/128/256), прозрачный фон без тёмной плашки;
  * app/bear_ico.png -> app/static/icon.png — та же иконка в 256x256
    (запас для favicon/pywebview).

Запуск из корня проекта: python tools/make_bear_assets.py
Скрипт не пересобирает .exe — только изображения.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
STATIC_DIR = APP_DIR / "static"

BEARS = ("bear_icon", "bear_sleep", "bear_awake", "bear_chat")
# Иконкой приложения служит bear_ico.png — тот же медвежонок, но на прозрачном
# фоне, без тёмной плашки (у bear_icon.png фон тёмно-синий).
ICON_SOURCE_NAME = "bear_ico"
WEB_SIZE = 256
ICON_SIZE = 256
ICO_SIZES = ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256))


def report(message: str) -> None:
    print(message)


def load_rgba(path: Path) -> Image.Image:
    with Image.open(path) as source:
        return source.convert("RGBA")


def fit_square(image: Image.Image, size: int) -> Image.Image:
    """Вписывает картинку в прозрачный квадрат, сохраняя пропорции."""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    copy = image.copy()
    copy.thumbnail((size, size), Image.LANCZOS)
    left = (size - copy.width) // 2
    top = (size - copy.height) // 2
    canvas.paste(copy, (left, top), copy)
    return canvas


def prepare_bears() -> Image.Image:
    """Готовит PNG для интерфейса и возвращает картинку-источник иконки.

    Иконка берётся из app/bear_ico.png (прозрачный фон). Если этого файла нет,
    используется app/bear_icon.png — иначе иконку взять неоткуда.
    """
    icon_source = None
    for name in BEARS:
        source = APP_DIR / f"{name}.png"
        if not source.is_file():
            raise SystemExit(f"нет исходника: {source}")
        image = load_rgba(source)
        resized = fit_square(image, WEB_SIZE)
        target = STATIC_DIR / f"{name}.png"
        resized.save(target, format="PNG", optimize=True)
        report(
            "bear %-10s %sx%s -> %sx%s, %s байт"
            % (
                name,
                image.width,
                image.height,
                resized.width,
                resized.height,
                target.stat().st_size,
            )
        )
        if name == "bear_icon":
            icon_source = image
    preferred = APP_DIR / f"{ICON_SOURCE_NAME}.png"
    if preferred.is_file():
        icon_source = load_rgba(preferred)
        report(
            "источник иконки: %s %sx%s, прозрачный фон"
            % (preferred.name, icon_source.width, icon_source.height)
        )
    if icon_source is None:
        raise SystemExit(f"не найден ни {ICON_SOURCE_NAME}.png, ни bear_icon.png")
    return icon_source


def build_icons(icon_source: Image.Image) -> None:
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    icon_png = fit_square(icon_source, ICON_SIZE)
    png_path = STATIC_DIR / "icon.png"
    icon_png.save(png_path, format="PNG", optimize=True)
    report("иконка PNG %sx%s -> %s байт" % (icon_png.width, icon_png.height, png_path.stat().st_size))

    ico_path = STATIC_DIR / "icon.ico"
    icon_png.save(ico_path, format="ICO", sizes=list(ICO_SIZES))
    report(
        "иконка ICO (%s) -> %s байт"
        % (", ".join(str(size[0]) for size in ICO_SIZES), ico_path.stat().st_size)
    )


def main() -> int:
    if not STATIC_DIR.is_dir():
        raise SystemExit(f"нет каталога статики: {STATIC_DIR}")
    report(f"проект: {ROOT}")
    icon_source = prepare_bears()
    build_icons(icon_source)
    report("готово")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
