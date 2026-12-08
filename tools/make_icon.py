"""Генератор иконки GarnyDS (чистый Python, без внешних зависимостей).

Рисует скруглённый квадрат с фирменным градиентом и символом видеокамеры,
сохраняет app/static/icon.ico (16..256 px) и app/static/icon.png (256 px).
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
ICO_PATH = STATIC / "icon.ico"
PNG_PATH = STATIC / "icon.png"

# Палитра приложения (styles.css): --blurple + фиолетовый акцент.
BG_TOP = (0x6D, 0x79, 0xFF)
BG_BOTTOM = (0x8B, 0x5C, 0xF6)
MARK = (247, 248, 255)
SIZES = (16, 24, 32, 48, 64, 128, 256)
PNG_SIZE = 256


def _inside_rounded_rect(x, y, x0, y0, x1, y1, r) -> bool:
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    dx = x - cx
    dy = y - cy
    return dx * dx + dy * dy <= r * r


def _inside_convex_polygon(x, y, points) -> bool:
    sign = 0
    count = len(points)
    for index in range(count):
        ax, ay = points[index]
        bx, by = points[(index + 1) % count]
        cross = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
        if abs(cross) < 1e-12:
            continue
        current = 1 if cross > 0 else -1
        if sign == 0:
            sign = current
        elif sign != current:
            return False
    return sign != 0


CAMERA_BODY = (0.185, 0.335, 0.630, 0.665, 0.075)
CAMERA_LENS = (
    (0.655, 0.430),
    (0.822, 0.330),
    (0.822, 0.670),
    (0.655, 0.570),
)


def _shade(x, y, size):
    """Цвет пикселя: сначала градиентный фон, затем символ камеры."""
    ny = y / size
    nx = x / size
    t = min(1.0, max(0.0, nx * 0.45 + ny * 0.55))
    r = BG_TOP[0] + (BG_BOTTOM[0] - BG_TOP[0]) * t
    g = BG_TOP[1] + (BG_BOTTOM[1] - BG_TOP[1]) * t
    b = BG_TOP[2] + (BG_BOTTOM[2] - BG_TOP[2]) * t
    gloss = max(0.0, 0.22 - ny * 0.26)
    r = r + (255 - r) * gloss
    g = g + (255 - g) * gloss
    b = b + (255 - b) * gloss

    x0, y0, x1, y1, radius = CAMERA_BODY
    inside = _inside_rounded_rect(nx, ny, x0, y0, x1, y1, radius)
    if not inside:
        inside = _inside_convex_polygon(nx, ny, CAMERA_LENS)
    if inside:
        r, g, b = MARK
    return r, g, b


def render(size: int) -> bytes:
    """Возвращает RGBA-пиксели сверху вниз (bytes)."""
    samples = 4 if size <= 128 else 3
    step = 1.0 / samples
    radius = 0.225 * size
    total = float(samples * samples)
    rows = []
    for py in range(size):
        row = bytearray()
        for px in range(size):
            acc_r = acc_g = acc_b = acc_a = 0.0
            for sy in range(samples):
                y = py + (sy + 0.5) * step
                for sx in range(samples):
                    x = px + (sx + 0.5) * step
                    if not _inside_rounded_rect(x, y, 0.0, 0.0, size, size, radius):
                        continue
                    r, g, b = _shade(x, y, size)
                    acc_r += r
                    acc_g += g
                    acc_b += b
                    acc_a += 1.0
            alpha = acc_a / total
            if alpha <= 0.0:
                row.extend((0, 0, 0, 0))
                continue
            row.extend(
                (
                    int(round(acc_r / acc_a)),
                    int(round(acc_g / acc_a)),
                    int(round(acc_b / acc_a)),
                    int(round(alpha * 255)),
                )
            )
        rows.append(bytes(row))
    return b"".join(rows)


def _bmp_payload(size, rgba):
    header = struct.pack(
        "<IiiHHIIiiII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        size * size * 4,
        0,
        0,
        0,
        0,
    )
    pixels = bytearray()
    stride = size * 4
    for y in range(size - 1, -1, -1):
        line = rgba[y * stride : (y + 1) * stride]
        for index in range(0, len(line), 4):
            pixels.extend(
                (line[index + 2], line[index + 1], line[index], line[index + 3])
            )
    mask_stride = ((size + 31) // 32) * 4
    mask = bytes(mask_stride * size)
    return header + bytes(pixels) + mask


def _png_payload(size, rgba):
    stride = size * 4
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    def chunk(tag, data):
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def build_ico(frames):
    entries = []
    payloads = []
    offset = 6 + 16 * len(frames)
    for size, rgba in frames:
        payload = _bmp_payload(size, rgba)
        entries.append(
            struct.pack(
                "<BBBBHHII",
                0 if size >= 256 else size,
                0 if size >= 256 else size,
                0,
                0,
                1,
                32,
                len(payload),
                offset,
            )
        )
        payloads.append(payload)
        offset += len(payload)
    return (
        struct.pack("<HHH", 0, 1, len(frames))
        + b"".join(entries)
        + b"".join(payloads)
    )


def main():
    STATIC.mkdir(parents=True, exist_ok=True)
    frames = [(size, render(size)) for size in SIZES]
    ICO_PATH.write_bytes(build_ico(frames))
    png_rgba = dict(frames).get(PNG_SIZE) or render(PNG_SIZE)
    PNG_PATH.write_bytes(_png_payload(PNG_SIZE, png_rgba))
    sizes = ", ".join(str(size) for size in SIZES)
    print(f"icon.ico: {ICO_PATH.stat().st_size} байт, размеры: {sizes}")
    print(f"icon.png: {PNG_PATH.stat().st_size} байт, {PNG_SIZE}x{PNG_SIZE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
