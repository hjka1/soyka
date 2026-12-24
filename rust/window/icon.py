"""Значок программы «Два голоса»: плашка разрезана буквой S, коралловая и мятная реплики входят друг в друга.
python icon.py -> icons/icon.ico (окно, exe, установщик, Python-версия), icons/icon.png и icons/icon.svg"""
import struct
import zlib
from concurrent.futures import ProcessPoolExecutor
from math import hypot, sqrt
from pathlib import Path

# Поле 512 × 512, середина – (256, 256). Просвет S: ширина, радиус изгибов, половина средней черты
LARGE, SMALL = (34, 66, 34), (50, 68, 30)   # мелкий (до 32 точек) – с просветом шире, иначе S теряется
TILE = [((256, 12), (420, 12), (500, 92), (500, 256)), ((500, 256), (500, 420), (420, 500), (256, 500)),
        ((256, 500), (92, 500), (12, 420), (12, 256)), ((12, 256), (12, 92), (92, 12), (256, 12))]
CORAL = ((40, 20), (330, 470), [(0, "#ffbf85"), (.42, "#ff5f87"), (1, "#9c46c4")])
MINT = ((230, 90), (430, 500), [(0, "#c9ffe9"), (.45, "#62d6ac"), (1, "#2a86c8")])
RIM = [(0, .7), (.4, .05), (1, .3)]   # блик по краю: сила белого от левого верхнего угла к правому нижнему
EDGE = 4.5

rgb = lambda c: [int(c[i:i + 2], 16) for i in (1, 3, 5)]
CORAL, MINT = ((a, b, [(t, rgb(c)) for t, c in stops]) for a, b, stops in (CORAL, MINT))


def between(stops, t):
    """Значение на отрезке: stops – [(место, число или цвет)]."""
    t = min(max(t, 0), 1)
    for (a, u), (b, v) in zip(stops, stops[1:]):
        if t <= b:
            k = (t - a) / (b - a)
            return u + (v - u) * k if isinstance(u, float) else [p + (q - p) * k for p, q in zip(u, v)]


def edges(k=1.0, steps=160):
    """Левый и правый край плашки, уменьшенной в k раз: y -> (x, x). Плашка выпуклая и симметричная."""
    points = []
    for p in TILE[:2]:   # правая половина, сверху вниз
        for i in range(steps):
            t = i / steps
            w = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3)
            points.append([256 + (sum(a * q[j] for a, q in zip(w, p)) - 256) * k for j in (0, 1)])
    points.append([256, 256 + 244 * k])

    def at(y):
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if y0 <= y <= y1 and y1 > y0:
                x = x0 + (x1 - x0) * (y - y0) / (y1 - y0)
                return 512 - x, x
        return 512, 0
    return at


def off(x, y, q, m):
    """Расстояние до середины просвета S."""
    line = lambda y0, a, b: hypot(x - min(max(x, a), b), y - y0)
    near = min(line(256 - 2 * q, 256 - m, 999), line(256, 256 - m, 256 + m), line(256 + 2 * q, -999, 256 + m))
    if x < 256 - m:
        near = min(near, abs(hypot(x - 256 + m, y - 256 + q) - q))
    if x > 256 + m:
        near = min(near, abs(hypot(x - 256 - m, y - 256 - q) - q))
    return near


def first(x, y, q, m):
    """Точка – в первой реплике: выше и левее S."""
    if y < 256 - 2 * q or y > 256 + 2 * q:
        return y < 256
    c, side = (256 - q, -1) if y < 256 else (256 + q, 1)
    return x < 256 + side * (m + sqrt(max(q * q - (y - c) ** 2, 0)))


def tint(x, y, grad):
    (x0, y0), (x1, y1), stops = grad
    dx, dy = x1 - x0, y1 - y0
    return between(stops, ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy))


def png(n):
    width, q, m = SMALL if n <= 32 else LARGE
    k = 6 if n <= 64 else 4   # сглаживание: k × k проб на точку
    rows = [(j + .5) / (n * k) * 512 for j in range(n * k)]
    outer, inner = edges(), edges(1 - EDGE / 244)
    spans = [(y, outer(y), inner(y)) for y in rows]
    raw = bytearray()
    for py in range(n):
        raw.append(0)
        for px in range(n):
            total, hits = [0, 0, 0], 0
            for y, (a, b), (c, d) in spans[py * k:py * k + k]:
                for x in rows[px * k:px * k + k]:
                    if not a <= x <= b or off(x, y, q, m) < width / 2:
                        continue
                    hits += 1
                    color = tint(x, y, CORAL if first(x, y, q, m) else MINT)
                    if not c <= x <= d:
                        w = between(RIM, (x + y) / 1024)
                        color = [u + (255 - u) * w for u in color]
                    total = [u + v for u, v in zip(total, color)]
            raw += bytes(round(u / hits) for u in total) + bytes([round(255 * hits / k / k)]) if hits else bytes(4)
    part = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(bytes(raw), 9)) + part(b"IEND", b"")


def svg():
    width, q, m = LARGE
    tile = "M256 12" + "".join("C" + " ".join(f"{x} {y}" for x, y in p[1:]) for p in TILE) + "Z"
    s = f"M560 {256 - 2 * q}H{256 - m}A{q} {q} 0 0 0 {256 - m} 256H{256 + m}A{q} {q} 0 0 1 {256 + m} {256 + 2 * q}H-48"
    grad = lambda i, g: (f'<linearGradient id="{i}" gradientUnits="userSpaceOnUse" x1="{g[0][0]}" y1="{g[0][1]}" x2="{g[1][0]}" y2="{g[1][1]}">'
                         + "".join(f'<stop offset="{a}" stop-color="rgb({c[0]} {c[1]} {c[2]})"/>' for a, c in g[2]) + "</linearGradient>")
    rim = '<linearGradient id="r" x1="0" y1="0" x2="1" y2="1">' + "".join(f'<stop offset="{a}" stop-color="#fff" stop-opacity="{w}"/>' for a, w in RIM) + "</linearGradient>"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs>{grad("a", CORAL)}{grad("b", MINT)}{rim}'
            f'<mask id="s"><path d="{tile}" fill="#fff"/><path d="{s}" fill="none" stroke="#000" stroke-width="{width}"/></mask></defs>'
            f'<g mask="url(#s)"><path d="M0 0H512V512H0Z" fill="url(#b)"/><path d="{s}V-48H560Z" fill="url(#a)"/>'
            f'<path d="{tile}" fill="none" stroke="url(#r)" stroke-width="{2 * EDGE:g}"/></g></svg>\n')


if __name__ == "__main__":
    sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256)   # 20 и 40 – экраны с масштабом 125 %
    with ProcessPoolExecutor(4) as pool:
        images = list(zip(sizes, pool.map(png, sizes)))
    at, head, body = 6 + 16 * len(images), struct.pack("<HHH", 0, 1, len(images)), b""
    for n, d in images:
        head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(d), at + len(body))
        body += d
    out = Path(__file__).parent / "icons"
    out.mkdir(exist_ok=True)
    (out / "icon.ico").write_bytes(head + body)
    (out / "icon.png").write_bytes(images[-1][1])
    (out / "icon.svg").write_text(svg(), encoding="utf-8", newline="\n")
