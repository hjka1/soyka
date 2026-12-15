"""Собирает component-library.html из library.src.html, assets/sayso-ui.css, sayso-ui.js и иконок Lucide.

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


def main() -> None:
    files = sorted(ICONS.glob("*.svg"))
    sprite = ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
              + "".join(map(symbol, files)) + "</svg>")
    css = read(ROOT / "assets" / "sayso-ui.css").replace('url("fonts/', 'url("assets/fonts/')
    html = read(Path(__file__).parent / "library.src.html")
    html = re.sub(r"\[\[([a-z0-9-]+)(?::([a-z-]+))?\]\]", lambda m: use(m[1], m[2] or ""), html)
    html = html.replace("/*CSS*/", css).replace("/*JS*/", read(ROOT / "assets" / "sayso-ui.js"))
    html = html.replace("<!--SPRITE-->", sprite).replace(
        "<!--ICONS-->", "".join(f'<span data-tip="{p.stem}">{use(p.stem)}</span>' for p in files))
    (ROOT / "component-library.html").write_text(html, encoding="utf-8", newline="\n")
    print("component-library.html", len(html) // 1024, "КБ")


if __name__ == "__main__":
    main()
