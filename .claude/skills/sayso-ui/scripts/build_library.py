"""Собирает component-library.html из library.src.html, assets/sayso-ui.css, sayso-ui.js и иконок Lucide.
Так же собирает макеты экранов: mockups/<имя>.src.html -> mockups/<имя>.html.
И кладёт эталон в программу: ui/sayso-ui.css, ui/sayso-ui.js, ui/icons.js, ui/fonts/ и лицензии. Там их не править:
правки – в assets/, потом запустить это (tests/test_ui_assets.py проверяет, что копии не разошлись).

Запуск: python build_library.py. Интернет не нужен. После правки CSS или образца запускать заново.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "assets" / "icons"
UI = ROOT.parents[2] / "ui"  # окно программы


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


def sprite() -> str:
    return ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
            + "".join(map(symbol, sorted(ICONS.glob("*.svg")))) + "</svg>")


def build(src: Path, out: Path, fonts: str) -> None:
    files = sorted(ICONS.glob("*.svg"))
    css = read(ROOT / "assets" / "sayso-ui.css").replace('url("fonts/', f'url("{fonts}')
    html = read(src)
    html = re.sub(r"\[\[([a-z0-9-]+)(?::([a-z-]+))?\]\]", lambda m: use(m[1], m[2] or ""), html)
    html = html.replace("/*CSS*/", css).replace("/*JS*/", read(ROOT / "assets" / "sayso-ui.js"))
    html = html.replace("<!--SPRITE-->", sprite()).replace(
        "<!--ICONS-->", "".join(f'<span data-tip="{p.stem}">{use(p.stem)}</span>' for p in files))
    out.write_text(html, encoding="utf-8", newline="\n")
    print(out.relative_to(ROOT), len(html) // 1024, "КБ")


def ui_files() -> dict[str, bytes]:
    """Что из эталона лежит в ui/: путь внутри неё -> содержимое."""
    assets, note = ROOT / "assets", "/* Копия из .claude/skills/sayso-ui, править там: scripts/build_library.py */\n"
    icons = f"""// Иконки Lucide (licenses/lucide.txt). Собирает .claude/skills/sayso-ui/scripts/build_library.py, здесь не править.
// В странице: <i data-ic="mic"></i> или <i data-ic="play solid"></i> заменяется иконкой, в коде – saysoUI.icon("mic").
document.body.insertAdjacentHTML("afterbegin", `{sprite()}`);
document.querySelectorAll("[data-ic]").forEach(e => {{ const [name, cls = ""] = e.dataset.ic.split(" "); e.outerHTML = saysoUI.icon(name, cls); }});
"""
    out = {"sayso-ui.css": note + read(assets / "sayso-ui.css"), "sayso-ui.js": note + read(assets / "sayso-ui.js"), "icons.js": icons,
           "licenses/coss-ui.txt": read(assets / "COSS-UI-LICENSE.txt"), "licenses/lucide.txt": read(ICONS / "LICENSE.txt"),
           "licenses/manrope.txt": read(assets / "fonts" / "OFL-manrope.txt")}
    return {**{k: v.encode("utf-8") for k, v in out.items()},
            **{f"fonts/{p.name}": p.read_bytes() for p in sorted((assets / "fonts").glob("*.woff2"))}}


def main() -> None:
    build(Path(__file__).parent / "library.src.html", ROOT / "component-library.html", "assets/fonts/")
    for src in sorted((ROOT / "mockups").glob("*.src.html")):
        build(src, src.with_name(src.name.replace(".src", "")), "../assets/fonts/")
    for name, body in ui_files().items():
        (UI / name).parent.mkdir(parents=True, exist_ok=True)
        (UI / name).write_bytes(body)
        print("ui/" + name, len(body) // 1024, "КБ")


if __name__ == "__main__":
    main()
