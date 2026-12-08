#!/usr/bin/env python3
"""Generate deterministic SVG and PNG plugin icons using Python stdlib only."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "plugins" / "spot-instance" / "assets"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _write_png(path: Path, width: int, height: int, pixels: bytearray) -> None:
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        start = y * stride
        raw.extend(pixels[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")
    path.write_bytes(png)


def _render_icon_rgba(size: int) -> bytearray:
    buf = bytearray(size * size * 4)
    margin = size * 0.10
    r_outer = size * 0.18

    def blend(x: int, y: int, rgba: tuple[int, int, int, int]) -> None:
        if not (0 <= x < size and 0 <= y < size):
            return
        idx = (y * size + x) * 4
        buf[idx] = rgba[0]
        buf[idx + 1] = rgba[1]
        buf[idx + 2] = rgba[2]
        buf[idx + 3] = rgba[3]

    # Rounded square dark slate-sky badge with ~10% transparent margin.
    x0, y0 = margin, margin
    x1, y1 = size - margin, size - margin
    for y in range(size):
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            cx = min(max(px, x0 + r_outer), x1 - r_outer)
            cy = min(max(py, y0 + r_outer), y1 - r_outer)
            dx, dy = px - cx, py - cy
            in_box = x0 <= px <= x1 and y0 <= py <= y1 and (dx * dx + dy * dy <= r_outer * r_outer)
            if not in_box:
                continue
            # Subtle vertical gradient (#0f172a -> #0369a1)
            t = (py - y0) / max(1.0, (y1 - y0))
            r = int(15 * (1 - t) + 3 * t)
            g = int(23 * (1 - t) + 105 * t)
            b = int(42 * (1 - t) + 161 * t)
            blend(x, y, (r, g, b, 255))

            # Draw 3 server/VM nodes + lightning bolt accent
            nx = (px - x0) / max(1.0, (x1 - x0))
            ny = (py - y0) / max(1.0, (y1 - y0))
            # Top & bottom horizontal bars
            if 0.22 <= nx <= 0.78 and (0.24 <= ny <= 0.34 or 0.66 <= ny <= 0.76):
                blend(x, y, (248, 250, 252, 255))
            # Center pulse bar
            if 0.22 <= nx <= 0.60 and 0.45 <= ny <= 0.55:
                blend(x, y, (56, 189, 248, 255))
            # Status dot on right
            ddx, ddy = nx - 0.72, ny - 0.50
            if ddx * ddx + ddy * ddy <= 0.065 * 0.065:
                blend(x, y, (34, 197, 94, 255))
    return buf


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#0369a1"/>
    </linearGradient>
  </defs>
  <rect x="12" y="12" width="104" height="104" rx="22" fill="url(#bg)" stroke="#38bdf8" stroke-width="2.5"/>
  <rect x="30" y="34" width="68" height="12" rx="4" fill="#f8fafc"/>
  <rect x="30" y="58" width="46" height="12" rx="4" fill="#38bdf8"/>
  <circle cx="90" cy="64" r="7" fill="#22c55e"/>
  <rect x="30" y="82" width="68" height="12" rx="4" fill="#f8fafc"/>
</svg>
"""
    (ASSETS / "logo.svg").write_text(svg, encoding="utf-8")
    _write_png(ASSETS / "icon.png", 128, 128, _render_icon_rgba(128))
    _write_png(ASSETS / "logo.png", 256, 256, _render_icon_rgba(256))
    print(f"Generated SVG and PNG icons in {ASSETS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
