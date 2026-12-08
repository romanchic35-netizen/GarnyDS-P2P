"""Графика установщика GarnyDS в палитре логотипа (Pillow).

Что рисует:
  * tools/installer/wizard-large.png  — 164x314, левая панель мастера:
    тёмно-синий градиент, бирюзовое свечение, медвежонок-логотип и рамка;
  * tools/installer/wizard-small.png  — 55x55, логотип в заголовке страниц;
  * tools/installer/back-dark.png     — фон страниц для тёмной темы Windows;
  * tools/installer/back-light.png    — тот же фон для светлой темы.

Палитра — ровно та, что в app/static/styles.css (снята с логотипа
app/static/bear_*.png): #081734, #0d2240, #112c48, #1a5769, #2a9fa6,
#4bcad1, #bcefe6, #e9fbfd. Медвежонок берётся из app/static/bear_ico.png
(тот же файл, из которого tools/make_bear_assets.py делает icon.ico).

Запуск: python tools/make_installer_assets.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover - подсказка вместо трассировки
    print("нужен Pillow: python -m pip install pillow")
    raise SystemExit(1)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "tools" / "installer"
# Мастер-исходник медвежонка (app/bear_ico.png, прозрачный фон) и его готовая
# копия app/static/icon.png, которую делает tools/make_bear_assets.py.
LOGO_CANDIDATES = (ROOT / "app" / "bear_ico.png", ROOT / "app" / "static" / "icon.png")

LARGE_PATH = OUT_DIR / "wizard-large.png"
SMALL_PATH = OUT_DIR / "wizard-small.png"
BACK_DARK_PATH = OUT_DIR / "back-dark.png"
BACK_LIGHT_PATH = OUT_DIR / "back-light.png"

# Фирменная палитра (styles.css).
INK = (0x08, 0x17, 0x34)          # --logo-dark / --bg-main
CARD = (0x0D, 0x22, 0x40)         # --bg-card
MID = (0x2A, 0x9F, 0xA6)          # --logo-mid
GLOW = (0x4B, 0xCA, 0xD1)         # --logo-light / --accent
BLINK = (0xBC, 0xEF, 0xE6)        # --logo-glow
PAPER = (0xF4, 0xFB, 0xFC)        # фон для светлой темы

LARGE = (164, 314)
SMALL = (55, 55)
# Фон страниц: Inno масштабирует его в область с пропорцией 497:360 и
# рекомендует не меньше 596x432 — рисуем 2x от 150% DPI (1193x864).
BACK = (1193, 864)

LARGE_LOGO_RATIO = 0.74
SMALL_LOGO_RATIO = 0.80
BACK_LOGO_RATIO = 0.46

# Устаревшие BMP-картинки blurple-палитры: удаляются при сборке ассетов.
LEGACY = ("wizard-large.bmp", "wizard-small.bmp")


def logo_path() -> Path:
    """Первый существующий источник логотипа."""
    for candidate in LOGO_CANDIDATES:
        if candidate.is_file():
            return candidate
    return LOGO_CANDIDATES[-1]


def load_logo() -> Image.Image:
    """Медвежонок с прозрачным фоном (исходник иконки приложения)."""
    path = logo_path()
    with Image.open(path) as source:
        return source.convert("RGBA")


def fit_square(image: Image.Image, size: int) -> Image.Image:
    """Вписывает картинку в прозрачный квадрат, сохраняя пропорции."""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    copy = image.copy()
    copy.thumbnail((size, size), Image.LANCZOS)
    canvas.alpha_composite(copy, ((size - copy.width) // 2, (size - copy.height) // 2))
    return canvas


def with_opacity(image: Image.Image, percent: int) -> Image.Image:
    """Умножает альфу картинки на percent/100."""
    factor = max(0, min(100, percent)) / 100.0
    result = image.copy()
    alpha = result.getchannel("A").point(lambda value: int(value * factor))
    result.putalpha(alpha)
    return result


def vertical_gradient(
    size: tuple[int, int],
    top: tuple[int, int, int],
    bottom: tuple[int, int, int],
) -> Image.Image:
    """Вертикальный градиент: RGB-картинка нужного размера."""
    width, height = size
    strip = Image.new("RGB", (1, height))
    pixels = strip.load()
    for y in range(height):
        t = y / max(1, height - 1)
        pixels[0, y] = tuple(int(round(top[i] + (bottom[i] - top[i]) * t)) for i in range(3))
    return strip.resize((width, height), Image.BILINEAR)


def _mask_layer(
    size: tuple[int, int],
    value_at: "object",
) -> Image.Image:
    """Строит RGBA-слой белого цвета по функции яркости от координат.

    Маска считается на уменьшенной сетке (не длиннее 256 px по ширине) и
    растягивается бикубически: так градиенты остаются гладкими и без швов,
    а сам расчёт быстрый.
    """
    width, height = size
    grid_w = min(256, width)
    grid_h = max(2, round(grid_w * height / width))
    step_x = width / grid_w
    step_y = height / grid_h
    mask = Image.new("L", (grid_w, grid_h))
    pixels = mask.load()
    for y in range(grid_h):
        py = y * step_y
        for x in range(grid_w):
            pixels[x, y] = value_at(x * step_x, py)
    mask = mask.resize(size, Image.BICUBIC)
    layer = Image.new("RGBA", size, (255, 255, 255, 0))
    layer.putalpha(mask)
    return layer


def radial_glow(
    size: tuple[int, int],
    color: tuple[int, int, int],
    strength: int,
    center: tuple[float, float],
    radius: float,
) -> Image.Image:
    """Мягкое круглое свечение заданного цвета (RGBA-слой)."""
    peak = max(0, min(100, strength)) * 255 / 100
    cx, cy = center

    def value_at(x: float, y: float) -> int:
        distance = math.hypot(x - cx, y - cy) / radius
        return int(peak * max(0.0, 1.0 - distance) ** 1.8)

    layer = _mask_layer(size, value_at)
    tint = Image.new("RGBA", size, color + (0,))
    tint.putalpha(layer.getchannel("A"))
    return tint


def diagonal_band(
    size: tuple[int, int],
    strength: int = 20,
    offset: float = 0.0,
    thickness: float = 0.25,
) -> Image.Image:
    """Мягкая диагональная «лента» — узнаваемый акцент интерфейса."""
    width, height = size
    peak = max(0, min(100, strength)) * 255 / 100
    half = max(1e-3, thickness)

    def value_at(x: float, y: float) -> int:
        nx = x / width - 0.5
        ny = y / height - 0.5
        distance = (nx * 0.74 - ny * 0.67) - offset
        return int(peak * math.exp(-((distance / half) ** 2)))

    return _mask_layer(size, value_at)


def rounded_plate(
    size: tuple[int, int],
    color: tuple[int, int, int],
    radius: int,
) -> Image.Image:
    """Скруглённая плашка (для маленькой картинки заголовка)."""
    scale = 4
    big = Image.new("RGBA", (size[0] * scale, size[1] * scale), color + (0,))
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle(
        (0, 0, size[0] * scale - 1, size[1] * scale - 1),
        radius=radius * scale,
        fill=color + (255,),
    )
    return big.resize(size, Image.LANCZOS)


def thin_border(size: tuple[int, int], color: tuple[int, int, int], alpha: int) -> Image.Image:
    """Тонкая рамка по краю картинки."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rectangle((0, 0, size[0] - 1, size[1] - 1), outline=color + (alpha,), width=1)
    return layer


def build_wizard_large(logo: Image.Image) -> Image.Image:
    """Левая панель мастера: градиент, свечение, медвежонок, рамка."""
    base = vertical_gradient(LARGE, CARD, INK).convert("RGBA")
    base = Image.alpha_composite(
        base,
        radial_glow(LARGE, MID, 30, (LARGE[0] * 0.5, LARGE[1] * 0.40), LARGE[0] * 1.15),
    )
    base = Image.alpha_composite(base, diagonal_band(LARGE, strength=12, offset=-0.10, thickness=0.26))

    side = int(min(LARGE) * LARGE_LOGO_RATIO)
    mark = fit_square(logo, side)
    base.alpha_composite(mark, ((LARGE[0] - side) // 2, int(LARGE[1] * 0.42 - side * 0.5)))
    base = Image.alpha_composite(base, thin_border(LARGE, GLOW, 46))
    return base


def build_wizard_small(logo: Image.Image) -> Image.Image:
    """Маленькая картинка заголовка: медвежонок на тёмной плашке."""
    base = rounded_plate(SMALL, CARD, radius=12)
    base = Image.alpha_composite(base, thin_border(SMALL, GLOW, 90))
    side = int(min(SMALL) * SMALL_LOGO_RATIO)
    mark = fit_square(logo, side)
    base.alpha_composite(mark, ((SMALL[0] - side) // 2, (SMALL[1] - side) // 2))
    return base


def build_background(logo: Image.Image, light: bool) -> Image.Image:
    """Фон страниц мастера: тёмный и светлый варианты."""
    if light:
        base = vertical_gradient(BACK, PAPER, (0xDF, 0xEF, 0xF1)).convert("RGBA")
        base = Image.alpha_composite(
            base,
            radial_glow(BACK, BLINK, 55, (BACK[0] * 0.10, BACK[1] * 0.04), BACK[1] * 0.85),
        )
        base = Image.alpha_composite(base, diagonal_band(BACK, strength=12, offset=0.06, thickness=0.30))
        logo_opacity = 12
    else:
        base = vertical_gradient(BACK, INK, CARD).convert("RGBA")
        base = Image.alpha_composite(
            base,
            radial_glow(BACK, MID, 20, (BACK[0] * 0.08, BACK[1] * 0.02), BACK[1] * 0.95),
        )
        base = Image.alpha_composite(base, diagonal_band(BACK, strength=10, offset=0.06, thickness=0.30))
        logo_opacity = 26

    side = int(min(BACK) * BACK_LOGO_RATIO)
    mark = with_opacity(fit_square(logo, side), logo_opacity)
    base.alpha_composite(mark, (BACK[0] - side + side // 6, BACK[1] - side + side // 5))
    return base


def remove_legacy() -> list[str]:
    """Удаляет старые BMP-картинки, если они остались от прошлых сборок."""
    removed = []
    for name in LEGACY:
        path = OUT_DIR / name
        if path.is_file():
            path.unlink()
            removed.append(name)
    return removed


def save(image: Image.Image, path: Path) -> None:
    """Сохраняет картинку в PNG и печатает размеры."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image.convert("RGBA").save(path, format="PNG", optimize=True)
    print(f"{path.relative_to(ROOT)}: {image.width}x{image.height}, {path.stat().st_size} байт")


def main() -> int:
    source = logo_path()
    if not source.is_file():
        print("нет файла логотипа: " + " или ".join(str(path.relative_to(ROOT)) for path in LOGO_CANDIDATES))
        return 1
    print(f"источник логотипа: {source.relative_to(ROOT)}")
    logo = load_logo()
    removed = remove_legacy()
    if removed:
        print("удалены устаревшие BMP: " + ", ".join(removed))
    save(build_wizard_large(logo), LARGE_PATH)
    save(build_wizard_small(logo), SMALL_PATH)
    save(build_background(logo, light=False), BACK_DARK_PATH)
    save(build_background(logo, light=True), BACK_LIGHT_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
