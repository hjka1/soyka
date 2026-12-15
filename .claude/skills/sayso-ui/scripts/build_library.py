"""Собирает component-library.html из library.src.html, assets/sayso-ui.css, sayso-ui.js и иконок Lucide.
Так же собирает макеты экранов: mockups/<имя>.src.html -> mockups/<имя>.html.

Запуск: python build_library.py. Интернет не нужен. После правки CSS или образца запускать заново.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "assets" / "icons"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def symbol(p: Path) -> str:
    body = re.search(r"<svg[^>]*>(.*?)</svg>", read(p), re.S).group(1)
    return f'<symbol id="i-{p.stem}" viewBox="0 0 24 24">{"".join(s.strip() for s in body.splitlines())}</symbol>'


def use(name: str, cls: str = "") -> str:
    if not (ICONS / f"{name}.svg").exists():
        raise SystemExit(f"нет иконки {name}")
    body = re.search(r">(.*)</symbol>", symbol(ICONS / f"{name}.svg"), re.S).group(1)  # части внутри: их двигает CSS
    return f'<svg class="{f"s-ic i-{name} {cls}".strip()}" viewBox="0 0 24 24" aria-hidden="true">{body}</svg>'


def build(src: Path, out: Path, fonts: str) -> None:
    files = sorted(ICONS.glob("*.svg"))
    sprite = ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
              + "".join(map(symbol, files)) + "</svg>")
    css = read(ROOT / "assets" / "sayso-ui.css").replace('url("fonts/', f'url("{fonts}')
    html = read(src)
    html = re.sub(r"\[\[([a-z0-9-]+)(?::([a-z-]+))?\]\]", lambda m: use(m[1], m[2] or ""), html)
    html = html.replace("/*CSS*/", css).replace("/*JS*/", read(ROOT / "assets" / "sayso-ui.js"))
    html = html.replace("<!--SPRITE-->", sprite).replace(
        "<!--ICONS-->", "".join(f'<span data-tip="{p.stem}">{use(p.stem)}</span>' for p in files))
    out.write_text(html, encoding="utf-8", newline="\n")
    print(out.relative_to(ROOT), len(html) // 1024, "КБ")


def main() -> None:
    build(Path(__file__).parent / "library.src.html", ROOT / "component-library.html", "assets/fonts/")
    for src in sorted((ROOT / "mockups").glob("*.src.html")):
        build(src, src.with_name(src.name.replace(".src", "")), "../assets/fonts/")


if __name__ == "__main__":
    main()
