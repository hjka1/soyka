"""Файлы окна зовут функции друг друга по общим именам: каждое имя где-то объявлено (ui_names.mjs). Иначе забытое
переименование видно только по нажатию на ту самую кнопку. Нужен node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "ui"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="нет node")

# Имена браузера, которыми пользуется окно. Понадобилось ещё одно – допишите сюда
BROWSER = set("""
    AbortController CSS Highlight MouseEvent NodeFilter Path2D ResizeObserver URLSearchParams
    addEventListener removeEventListener setTimeout clearTimeout setInterval clearInterval
    requestAnimationFrame cancelAnimationFrame requestIdleCallback getComputedStyle getSelection matchMedia
    devicePixelRatio document history innerHeight innerWidth localStorage location navigator performance sessionStorage window
""".split())


def missing(ui, lang):
    out = subprocess.run([NODE, "--expose-internals", str(Path(__file__).with_name("ui_names.mjs")), str(ui), lang],
                         capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    assert {"app.html", "app.js", "queue.js"} <= set(seen["files"])
    return {name: at for name, at in seen["missing"].items() if name not in BROWSER}


def test_every_name_in_the_window_is_declared():
    for lang in ("ru", "en"):  # en.js есть только в английском окне
        assert missing(UI, lang) == {}


def test_a_forgotten_rename_is_noticed(tmp_path):
    for f in [*UI.glob("*.js"), UI / "app.html"]:
        shutil.copy(f, tmp_path)
    queue = tmp_path / "queue.js"
    text = queue.read_text(encoding="utf-8")
    assert "function renderRunning(" in text
    queue.write_text(text.replace("renderRunning", "drawRunning"), encoding="utf-8")
    found = missing(tmp_path, "ru")
    assert set(found) == {"renderRunning"} and all(at.startswith("app.js:") for at in found["renderRunning"])
