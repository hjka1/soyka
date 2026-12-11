"""Кто говорит на ходу (live_voices.py): участники по голосу, имена из «Людей», правки пользователя."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live_voices as lv  # noqa: E402
import speakers  # noqa: E402


def unit(*v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


A, B, C = unit(1, 0, 0, 0), unit(0, 1, 0, 0), unit(0, 0, 1, 0)
A2 = unit(1, 0.3, 0, 0)  # тот же человек, другая фраза


def test_same_voice_joins_new_voice_is_next_speaker_short_phrase_has_none():
    v = lv.Voices()
    a = v.assign(A)
    assert v.assign(A2) == a and v.label(a) == "Спикер 1"
    b = v.assign(B)
    assert b != a and v.label(b) == "Спикер 2"
    assert v.assign(None) is None
    assert [r["phrases"] for r in v.rows()] == [2, 1]


def test_known_person_named_at_once_and_unknown_named_when_voice_builds_up():
    v = lv.Voices({"Анна": np.stack([A]), "Борис": np.stack([B])})
    assert v.label(v.assign(A2)) == "Анна"
    c = v.assign(unit(0, 0.58, 0.81, 0))  # на Бориса похож меньше порога имени (0,58)
    assert v.label(c) == "Спикер 1"
    assert v.assign(unit(0, 0.58, 0.57, 0.58)) == c  # тоже 0,58, но голос набрался: средний – 0,61
    assert v.label(c) == "Борис"


def test_call_mode_user_is_zero_and_not_matched_by_voice():
    v = lv.Voices({"Миша": np.stack([A])}, me="Миша")
    v.call_mode()
    got = v.assign(A2)
    assert got != lv.ME and v.label(got) == "Спикер 1"  # собеседник с похожим голосом – не пользователь
    assert v.rows()[0] == {"id": 0, "label": "Миша", "named": True, "me": True, "phrases": 0, "known": False,
                           "fixed": True}


def test_rename_merge_add_remove():
    v = lv.Voices({"Анна": np.stack([A])})
    s1, s2 = v.assign(B), v.assign(C)
    assert v.rename(s1, "Пётр") == s1 and v.label(s1) == "Пётр" and v.touched
    assert v.rename(s2, "пётр") == s1  # то же имя – тот же человек: объединены
    assert v.label(s2) == "Пётр" and v.labels()[s2] == "Пётр" and len(v.rows()) == 1
    anna = v.add("Анна")
    assert v.rows()[1]["known"] and v.assign(A2) == anna  # добавленный из «Людей» узнаётся по сохранённому голосу
    empty = v.add("Гость")
    assert v.remove(empty) and not v.remove(anna)  # у Анны уже есть фразы
    v.merge(anna, s1)
    assert v.label(anna) == "Пётр"
    t = v.table()
    assert t[str(anna)] == {"name": "Пётр", "user": True, "me": False} and v.count() == 1


def test_people_for_queue_only_when_user_added_someone():
    v = lv.Voices({"Анна": np.stack([A]), "Борис": np.stack([B])}, me="Миша")
    v.assign(A2)  # Анна узнана сама: «Люди» не сужаются
    assert v.people() == []
    v.add("Вера")  # добавлена руками, ещё молчит
    v.assign(C)  # «Спикер 1» без имени – не в списке
    assert v.people() == ["Миша", "Анна", "Вера"]  # пользователь с микрофоном – в каждой записи
    v.call_mode()
    assert v.people() == ["Миша", "Анна", "Вера"]


def test_hint_names_go_to_speaker_with_most_overlap():
    segs = [{"start": 0, "end": 10, "spk": 0}, {"start": 10, "end": 20, "spk": 1}, {"start": 20, "end": 30, "spk": 2}]
    hints = [(0.5, 9, "Анна", True), (9, 11, "Борис", False), (11, 19, "Борис", False), (21, 22, "Анна", True)]
    assert speakers.hint_names(segs, hints) == {0: ("Анна", True), 1: ("Борис", False)}
    assert speakers.hint_names(segs, hints, skip=0) == {1: ("Борис", False), 2: ("Анна", True)}
