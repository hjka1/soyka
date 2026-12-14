"""Действующая расшифровка результата: правки, пока не распознали заново, иначе автоматическая."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import results  # noqa: E402
import transcript  # noqa: E402


def put(p: Path, data: dict) -> None:
    results.prepared(p).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def words(*times):
    return [{"spk": 0, "words": [{"w": " да", "s": s, "e": s + 0.5} for s in times]}]


def test_edits_hold_until_the_recording_is_recognized_again(tmp_path):
    res = results.Result(tmp_path / "a", "a", "gigaam-v4-rnnt")
    assert transcript.current(res) is None
    auto = {"title": "a", "speakers": [{"name": "Спикер 1"}], "turns": words(0.0)}
    put(res.path(results.AUTO), auto)
    assert transcript.current(res) == auto
    edited = {**auto, "speakers": [{"name": "Анна"}], "edits": 2, "saved": "сегодня"}
    res.path(results.REVIEW).write_text(transcript.edits_body(json.dumps(edited), res), encoding="utf-8")
    got = transcript.current(res)
    assert got["speakers"] == [{"name": "Анна"}] and not {"edits", "saved", "auto"} & set(got)
    transcript.rename_speaker(res.path(results.AUTO), "Спикер 1", "Борис")  # переименовали – правки в силе
    assert transcript.current(res)["speakers"] == [{"name": "Анна"}]
    other = [{"spk": 1, "words": tr["words"]} for tr in words(0.0)]
    put(res.path(results.AUTO), {**auto, "turns": other})  # спикеров посчитали заново, слова те же
    assert transcript.current(res)["turns"] == other
    put(res.path(results.AUTO), {**auto, "turns": words(1.0)})  # распознали заново
    assert transcript.current(res)["turns"] == words(1.0)


def test_old_edits_without_mark_hold_by_file_time_and_rename_keeps_it(tmp_path):
    res = results.Result(tmp_path / "a", "a", "gigaam-v4-rnnt")
    auto = {"title": "a", "speakers": [{"name": "Анна"}], "turns": words(0.0)}
    put(res.path(results.AUTO), auto)
    put(res.path(results.REVIEW), {**auto, "turns": words(0.0, 1.0)})
    t = os.path.getmtime(res.path(results.AUTO))
    os.utime(res.path(results.REVIEW), (t - 100, t - 100))  # правки старше автоматической – не действуют
    assert transcript.current(res)["turns"] == words(0.0)
    transcript.rename_speaker(res.path(results.REVIEW), "Анна", "Аня")
    assert os.path.getmtime(res.path(results.REVIEW)) == t - 100  # переименование не делает их новее
    assert transcript.current(res)["turns"] == words(0.0)
    os.utime(res.path(results.REVIEW), (t + 100, t + 100))
    assert transcript.current(res)["speakers"] == [{"name": "Аня"}]
