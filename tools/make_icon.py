#!/usr/bin/env python3
"""Draw assets/icon.png (512x512 RGBA map-pin-on-a-photo glyph) with the Python standard library only.

What it does: paints a rounded photo frame (sky, two green hills, a sun) with a red map pin on top into a
pixel buffer and writes it as a PNG through zlib (IHDR + IDAT + IEND chunks).
Why stdlib: the repo has no dependencies, and the icon must be reproducible by anyone with Python 3.9+.
Usage: python tools/make_icon.py [out.png]   (default: assets/icon.png next to this repo)
Does NOT: anti-alias, read fonts, or need Pillow.
"""
import os
import struct
import sys
import zlib

W = H = 512
BG = (0, 0, 0, 0)
FRAME = (255, 255, 255, 255)
SKY = (116, 185, 255, 255)
SUN = (255, 204, 77, 255)
HILL_FAR = (72, 160, 110, 255)
HILL_NEAR = (38, 120, 82, 255)
PIN = (220, 53, 69, 255)
PIN_HOLE = (255, 255, 255, 255)


def inside_round_rect(x, y, x0, y0, x1, y1, r):
    """True if pixel (x, y) is inside the rectangle [x0, x1) x [y0, y1) with corner radius r."""
    if not (x0 <= x < x1 and y0 <= y < y1):
        return False
    cx = min(max(x, x0 + r), x1 - 1 - r)
    cy = min(max(y, y0 + r), y1 - 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def inside_circle(x, y, cx, cy, r):
    """True if pixel (x, y) is inside the circle with centre (cx, cy) and radius r."""
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def inside_pin(x, y):
    """True if pixel (x, y) is inside the map pin: a round head at (256, 200) and a tip at (256, 372)."""
    if inside_circle(x, y, 256, 200, 84):
        return True
    if 200 <= y <= 372:  # the body narrows linearly from the head's width to the tip
        return abs(x - 256) <= 80 * (372 - y) / 172
    return False


def pixel(x, y):
    """Colour of one pixel of the glyph (layers from top to bottom)."""
    if inside_circle(x, y, 256, 200, 32):
        return PIN_HOLE
    if inside_pin(x, y):
        return PIN
    if not inside_round_rect(x, y, 40, 72, 472, 456, 44):
        return BG
    if not inside_round_rect(x, y, 64, 96, 448, 432, 24):
        return FRAME
    if inside_circle(x, y, 380, 160, 34):
        return SUN
    if inside_circle(x, y, 330, 560, 230):   # near hill: the top of a big circle below the frame
        return HILL_NEAR
    if inside_circle(x, y, 130, 600, 290):   # far hill
        return HILL_FAR
    return SKY


def png(width, height, rows):
    """Encode RGBA rows (lists of 4-tuples) as PNG bytes."""
    raw = b"".join(b"\x00" + bytes(c for px in r for c in px) for r in rows)  # filter type 0 per row

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main():
    """Write the icon to the path given as the first argument, or to assets/icon.png of this repo."""
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon.png")
    with open(out, "wb") as f:
        f.write(png(W, H, [[pixel(x, y) for x in range(W)] for y in range(H)]))
    print(out)


if __name__ == "__main__":
    main()
