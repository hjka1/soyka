"""Редактор правок (ui/review.js): сопоставление нового текста реплики со старыми словами. Через node, если он есть."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "review.js"
NODE = shutil.which("node")


def align(words, text, a=0.0, b=None):
    script = (f"global.window = {{}}; require({json.dumps(str(UI))});"
              f"process.stdout.write(JSON.stringify(window.SoykaReview.align({json.dumps(words)}, {json.dumps(text)}, "
              f"{a}, {a if b is None else b})));")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


W = [{"w": " раз", "s": 0.0, "e": 1.0}, {"w": " два", "s": 1.0, "e": 2.0, "sure": False}, {"w": " три", "s": 2.0, "e": 3.0}]

pytestmark = pytest.mark.skipif(NODE is None, reason="нет node")


def test_unchanged_words_keep_their_time():
    assert align(W, "раз два три") == W


def test_replaced_words_share_the_time_of_old_ones():
    got = align(W, "раз два с половиной три")
    assert [w["w"] for w in got] == [" раз", " два", " с", " половиной", " три"]
    assert got[0] == W[0] and got[-1] == W[2]
    assert (got[2]["s"], got[3]["e"]) == (2.0, 2.0)  # вставка между «два» (до 2,0) и «три» (с 2,0)


def test_several_words_replaced_at_once():
    got = align(W, "один два-три")
    assert [(w["w"], w["s"], w["e"]) for w in got] == [(" один", 0.0, 1.5), (" два-три", 1.5, 3.0)]
    assert all("sure" not in w for w in got)  # набранное человеком – без отметки «не уверены», даже на месте неуверенного «два»
    assert "sure" not in align(W, "раз пять три")[1]


def test_deleted_and_inserted_at_edges():
    assert align(W, "два") == [W[1]]
    got = align(W, "ну раз два три", 0.0)
    assert got[0] == {"w": " ну", "s": 0.0, "e": 0.0} and got[1:] == W
    got = align(W, "раз два три вот", 0.0, 4.0)
    assert got[-1] == {"w": " вот", "s": 3.0, "e": 4.0}
    assert align(W, "  ") == []


@pytest.mark.parametrize("text, before, after", [
    ("вот...|Не,", "вот...", "Не,"),           # слиплись: режется там, где курсор
    ("вот... |Не,", "вот...", "Не,"),
    ("вот... Н|е,", "вот...", "Не,"),           # внутри последнего слова – перед ним
    ("раз д|ва три", "раз два", "три"),          # внутри слова – после него
    ("раз два|", "раз два", ""),
    ("|раз два", "", "раз два"),
    ("ра|з", "", "раз"),
    ("цена 0,|9 рубля", "цена 0,9", "рубля"),  # число не режется
    ("кое-|как так", "кое-как", "так"),
])
def test_enter_cuts_at_the_cursor(text, before, after):
    c = text.index("|")
    script = (f"global.window = {{}}; require({json.dumps(str(UI))});"
              f"process.stdout.write(JSON.stringify(window.SoykaReview.cutAt({json.dumps(text.replace('|', ''))}, {c})));")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    assert [s.strip() for s in json.loads(out.stdout)] == [before, after]
