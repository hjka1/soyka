"""Окно берёт эталон sayso-ui копией: копии в ui/ не отстают от .claude/skills/sayso-ui, а страница – от файлов."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
BUILD = ROOT / ".claude" / "skills" / "sayso-ui" / "scripts" / "build_library.py"


@pytest.mark.skipif(not BUILD.exists(), reason="эталона рядом нет")
def test_ui_holds_the_current_design_files():
    spec = importlib.util.spec_from_file_location("build_library", BUILD)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    for name, body in build.ui_files().items():  # git на Windows меняет переводы строк
        assert (UI / name).read_bytes().replace(b"\r\n", b"\n") == body.replace(b"\r\n", b"\n"), f"{name}: запустите {BUILD.name}"


def test_page_files_exist_and_go_into_the_build():
    page, spec = (UI / "app.html").read_text(encoding="utf-8"), (ROOT / "sayso.spec").read_text(encoding="utf-8")
    names = re.findall(r"[\w-]+\.(?:css|js)\b", re.search(r"const FILES = (.+?);", page, re.S)[1])
    assert names and all((UI / n).exists() for n in names)
    for n in ["app.html", *names]:
        assert f"ui/{n}" in spec


def test_icons_used_by_the_window_exist():
    have = set(re.findall(r'id="i-([a-z0-9-]+)"', (UI / "icons.js").read_text(encoding="utf-8")))
    used = set(re.findall(r'data-ic="([a-z0-9-]+)', (UI / "app.html").read_text(encoding="utf-8")))
    for js in ("app.js", "side.js", "queue.js", "player.js"):
        text = (UI / js).read_text(encoding="utf-8")
        used |= set(re.findall(r'\b(?:I|saysoUI\.icon)\("([a-z0-9-]+)"', text)) | set(re.findall(r'\bicon: "([a-z0-9-]+)"', text))
    assert used and used <= have
