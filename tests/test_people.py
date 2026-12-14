"""Люди: одно правило имени и одно правило пополнения голоса, имена без учёта регистра."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import people  # noqa: E402


def test_learn_refuses_bad_names_and_matches_names_without_case(tmp_path, monkeypatch):
    monkeypatch.setattr(people.places, "voices", lambda: tmp_path)
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    assert people.learn("CON", a)[0] == "bad" and people.learn("Отдел/Анна", a)[0] == "bad"
    assert list(tmp_path.iterdir()) == []
    assert people.learn("Анна", a)[0] == "new"
    assert people.learn("анна", a)[0] == "repeat"  # тот же файл на Windows – тот же человек
    assert people.learn("анна", np.array([0, 0, 1.0, 0], dtype=np.float32))[0] == "unlike"


def test_broken_voice_file_does_not_hide_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(people.places, "voices", lambda: tmp_path)
    np.save(tmp_path / "Борис.npy", np.ones((2, 4), dtype=np.float32))
    (tmp_path / "Битый.npy").write_bytes(b"oops")
    assert list(people.load()) == ["Борис"]
    assert people.rows("Миша") == [{"name": "Миша", "n": 0, "me": True}, {"name": "Борис", "n": 2, "me": False}]
