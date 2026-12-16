"""生成桌面图标 scripts/daizhang.ico（与网页小图标同样的四格图案）。只用标准库。

    python scripts/make_icon.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

BLUE = (43, 95, 217, 255)
WHITE = (255, 255, 255, 255)
SOFT = (170, 191, 240, 255)
CLEAR = (0, 0, 0, 0)


def _in_round_rect(x, y, x0, y0, x1, y1, r):
    if not (x0 <= x < x1 and y0 <= y < y1):
        return False
    cx = min(max(x, x0 + r), x1 - r - 1)
    cy = min(max(y, y0 + r), y1 - r - 1)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def pixel(x: float, y: float) -> tuple:
    # 32×32 设计坐标
    if not _in_round_rect(x, y, 2, 2, 30, 30, 6):
        return CLEAR
    cells = [(7, 8, WHITE), (17, 8, SOFT), (7, 17, SOFT), (17, 17, WHITE)]
    for cx, cy, color in cells:
        if _in_round_rect(x, y, cx, cy, cx + 8, cy + 7, 1.5):
            return color
    return BLUE


def png(size: int) -> bytes:
    rows = []
    ss = 4  # 超采样抗锯齿
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    x = (px + (sx + 0.5) / ss) * 32 / size
                    y = (py + (sy + 0.5) / ss) * 32 / size
                    c = pixel(x, y)
                    for i in range(4):
                        acc[i] += c[i]
            row += bytes(v // (ss * ss) for v in acc)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def ico(sizes=(16, 24, 32, 48, 64, 256)) -> bytes:
    images = [png(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for s, data in zip(sizes, images, strict=True):
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return header + entries + b"".join(images)


if __name__ == "__main__":
    out = Path(__file__).with_name("daizhang.ico")
    out.write_bytes(ico())
    print(f"已生成 {out}")
