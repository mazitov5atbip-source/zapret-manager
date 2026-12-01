"""Генерация assets/app.ico без сторонних библиотек (stdlib only)."""

from __future__ import annotations

import math
import struct
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
SUPERSAMPLE = 4
TOP = (52, 211, 153)
BOTTOM = (21, 128, 61)
WHITE = (255, 255, 255)
RADIUS = 0.465
CHECK_POINTS = ((0.29, 0.51), (0.43, 0.66), (0.72, 0.35))
CHECK_RADIUS = 0.084


def _segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _inside_circle(x: float, y: float) -> bool:
    return math.hypot(x - 0.5, y - 0.5) <= RADIUS


def _inside_check(x: float, y: float) -> bool:
    return (
        min(
            _segment_distance(x, y, *CHECK_POINTS[0], *CHECK_POINTS[1]),
            _segment_distance(x, y, *CHECK_POINTS[1], *CHECK_POINTS[2]),
        )
        <= CHECK_RADIUS
    )


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))  # type: ignore[return-value]


def render_rgba(size: int) -> list[list[tuple[int, int, int, int]]]:
    samples = SUPERSAMPLE if size <= 128 else 3
    total = samples * samples
    rows: list[list[tuple[int, int, int, int]]] = []
    for py in range(size):
        row: list[tuple[int, int, int, int]] = []
        for px in range(size):
            shape_hits = 0
            check_hits = 0
            y_accum = 0.0
            for sy in range(samples):
                y = (py + (sy + 0.5) / samples) / size
                for sx in range(samples):
                    x = (px + (sx + 0.5) / samples) / size
                    if not _inside_circle(x, y):
                        continue
                    shape_hits += 1
                    y_accum += y
                    if _inside_check(x, y):
                        check_hits += 1
            if shape_hits == 0:
                row.append((0, 0, 0, 0))
                continue

            avg_y = y_accum / shape_hits
            base = _lerp(TOP, BOTTOM, min(1.0, max(0.0, (avg_y - 0.05) / 0.9)))
            check_ratio = check_hits / shape_hits
            # Смешиваем зелёный с белым по покрытию галочки.
            color = tuple(
                int(round(base[i] + (WHITE[i] - base[i]) * check_ratio)) for i in range(3)
            )
            alpha = int(round(255 * shape_hits / total))
            row.append((color[0], color[1], color[2], alpha))
        rows.append(row)
    return rows


def ico_image(size: int) -> bytes:
    pixels = render_rgba(size)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        size,  # biWidth
        size * 2,  # biHeight (XOR + AND)
        1,  # biPlanes
        32,  # biBitCount
        0,  # biCompression
        size * size * 4,  # biSizeImage
        0,
        0,
        0,
        0,
    )
    bitmap = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            r, g, b, a = pixels[y][x]
            bitmap.extend((b, g, r, a))

    mask_row = ((size + 31) // 32) * 4
    mask = bytearray(mask_row * size)
    for y in range(size):
        for x in range(size):
            if pixels[y][x][3] == 0:
                index = (size - 1 - y) * mask_row + (x // 8)
                mask[index] |= 0x80 >> (x % 8)

    return header + bytes(bitmap) + bytes(mask)


def build_ico(path: Path) -> None:
    images = [(size, ico_image(size)) for size in SIZES]
    entries = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    payload = bytearray()
    for size, data in images:
        width = 0 if size == 256 else size
        height = 0 if size == 256 else size
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                width,
                height,
                0,
                0,
                1,
                32,
                len(data),
                offset,
            )
        )
        payload.extend(data)
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(entries) + bytes(payload))


if __name__ == "__main__":
    target = Path(__file__).resolve().parent.parent / "assets" / "app.ico"
    build_ico(target)
    print(f"Иконка создана: {target} ({target.stat().st_size} байт)")
