"""Значок окна: звуковая волна на скруглённом квадрате (цвет – --accent из ui/sayso-ui.css). python icon.py -> icons/icon.ico"""
import struct
import zlib
from pathlib import Path

BARS = [(-0.27, 0.10), (-0.135, 0.22), (0.0, 0.32), (0.135, 0.17), (0.27, 0.08)]  # середина и половина высоты, доли стороны
BLUE, WHITE = (0, 115, 169), (255, 255, 255)


def inside(x, y, w, h, r):
    """Точка от середины – в прямоугольнике 2w × 2h со скруглением r."""
    dx, dy = max(abs(x) - w + r, 0), max(abs(y) - h + r, 0)
    return dx * dx + dy * dy <= r * r and abs(x) <= w and abs(y) <= h


def pixel(px, py, n, k=4):
    back = bar = 0
    for i in range(k * k):  # сглаживание: k × k проб на точку
        x, y = (px + (i % k + 0.5) / k) / n - 0.5, (py + (i // k + 0.5) / k) / n - 0.5
        if inside(x, y, 0.48, 0.48, 0.22):
            back += 1
            bar += any(inside(x - c, y, 0.042, h, 0.042) for c, h in BARS)
    if not back:
        return bytes(4)
    return bytes(round(a + (b - a) * bar / back) for a, b in zip(BLUE, WHITE)) + bytes([round(255 * back / k / k)])


def png(n):
    raw = b"".join(b"\0" + b"".join(pixel(x, y, n) for x in range(n)) for y in range(n))
    part = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(raw, 9)) + part(b"IEND", b"")


images = [(n, png(n)) for n in (16, 24, 32, 48, 64, 256)]
at, head, body = 6 + 16 * len(images), struct.pack("<HHH", 0, 1, len(images)), b""
for n, d in images:
    head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(d), at + len(body))
    body += d
out = Path(__file__).parent / "icons"
out.mkdir(exist_ok=True)
(out / "icon.ico").write_bytes(head + body)
(out / "icon.png").write_bytes(images[-1][1])
