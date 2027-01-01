"""Движение в настоящем окне: переключатель, столбик настроек, вкладки и вопросик (ui_motion.mjs). Нужны node и Chrome или Edge."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
PLACES = [Path(os.environ[v]) / p for v in ("ProgramFiles", "ProgramFiles(x86)") if v in os.environ
          for p in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
BROWSER = next((p for p in PLACES if p.exists()), None)
pytestmark = pytest.mark.skipif(not NODE or not BROWSER, reason="нет node или браузера")


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    """Обычное движение и «Меньше движения» – разом, в двух браузерах."""
    script = Path(__file__).with_name("ui_motion.mjs")
    runs = [subprocess.Popen([NODE, str(script), str(BROWSER), str(tmp_path_factory.mktemp("browser")), calm],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8") for calm in "01"]
    done = [r.communicate(timeout=90) for r in runs]
    assert all(r.returncode == 0 for r in runs), [e for _, e in done]
    return [json.loads(o) for o, _ in done]


def test_everything_stops_in_its_place(seen):
    for s in seen:
        assert s["errors"] == []
        assert (s["part"], s["pillOff"], s["pill"][2]) == ("models", 0, 42)
        assert (s["on"], s["off"], s["knob"][2]) == ([True, 18], [False, 0], 20)
        assert s["tabsOff"] == 0


def test_changing_the_mind_on_the_way_leaves_nothing_behind(seen):
    for s in seen:
        assert (s["fastOff"], s["fastHeight"], s["left"], s["moving"]) == (0, 42, "", False)


def test_parts_stretch_a_little_and_not_at_all_with_less_motion(seen):
    usual, calm = seen
    assert 50 < usual["pill"][1] <= 82 and 22 < usual["knob"][1] <= 30 and 33 < usual["tabs"][0] < 37.9
    assert [calm["pill"], calm["knob"], calm["tabs"]] == [pytest.approx([n] * 3, abs=.01) for n in (42, 20, 38)]


def test_a_hint_opens_beside_its_button(seen):
    for s in seen:
        assert s["hint"] == [True, True, True, True]  # текст; правее значка; левее ползунка; отступы слева и справа равны и не меньше скругления
        assert s["edge"] == [1, True, True]  # короткая: одна строка; поле сверху как у вопросика; слева и справа поровну


def test_a_long_name_is_never_lost(seen):
    for s in seen:
        assert s["full"] == [True, "ellipsis", True]  # не поместилось; многоточие; подсказка – полное имя
        assert s["few"] == [["+2"], ["Александра Вишневская", "+1"]]
