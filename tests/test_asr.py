"""Tests for the recognition layer (asr/) and file naming: no models, no audio, no network."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from errors import SaysoError  # noqa: E402

import apply_review  # noqa: E402
import asr  # noqa: E402
import speakers as sp  # noqa: E402
import transcribe  # noqa: E402
from asr import whisper  # noqa: E402


def test_registry_and_device_check():
    assert asr.DEFAULT in asr.names()
    assert asr.backend_class("whisper") is whisper.WhisperBackend
    with pytest.raises(SaysoError, match="Нет модели"):
        asr.create("no-such-model")
    with pytest.raises(SaysoError, match="не работает"):
        asr.create("whisper", device="npu")  # проверка до загрузки модели


def test_whisper_segment_converts_to_common_format():
    seg = SimpleNamespace(start=1.0, end=2.5, text="  Привет всем ",
                          words=[SimpleNamespace(start=1.0, end=1.4, word=" Привет"),
                                 SimpleNamespace(start=1.5, end=2.5, word=" всем")])
    s = whisper.convert(seg)
    assert (s.start, s.end, s.text) == (1.0, 2.5, "Привет всем")
    assert [(w.start, w.text) for w in s.words] == [(1.0, " Привет"), (1.5, " всем")]
    assert whisper.convert(SimpleNamespace(start=0, end=1, text="a", words=None)).words == []


def test_export_carries_stem_for_review_page():
    data = sp.export([], {}, ["Анна"], "встреча.gigaam-v4-ctc", "встреча.m4a", stem="встреча.gigaam-v4-ctc")
    assert data["stem"] == "встреча.gigaam-v4-ctc" and data["media"] == "встреча.m4a"
    assert "stem" not in sp.export([], {}, ["Анна"], "x", "x.m4a")


def test_apply_review_finds_json_of_any_model(tmp_path):
    media = tmp_path / "встреча.m4a"
    with pytest.raises(SaysoError, match="Нет файла правок"):
        apply_review.find_json(media)
    (tmp_path / "встреча.part2.whisper-medium.review.json").write_text("{}", encoding="utf-8")  # another recording
    with pytest.raises(SaysoError, match="Нет файла правок"):
        apply_review.find_json(media)
    one = tmp_path / "встреча.gigaam-v4-ctc.review.json"
    one.write_text("{}", encoding="utf-8")
    assert apply_review.find_json(media) == one
    (tmp_path / "встреча.whisper-medium.review.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SaysoError, match="несколько"):
        apply_review.find_json(media)


def test_whisper_shift_moves_segment_and_words_to_record_time():
    from asr.base import Segment, Word
    from asr.base import shift

    seg = Segment(1.0, 2.0, "да нет", [Word(1.0, 1.4, " да"), Word(1.5, 2.0, " нет")])
    out = shift(seg, 30.0)
    assert (out.start, out.end, out.text) == (31.0, 32.0, "да нет")
    assert [(w.start, w.end, w.text) for w in out.words] == [(31.0, 31.4, " да"), (31.5, 32.0, " нет")]


def test_default_model_and_whisper_size_flag():
    assert transcribe.pick_asr(None, None) == asr.DEFAULT == "gigaam-v4-rnnt"
    assert transcribe.pick_asr(None, "small") == "whisper"  # old habit: --model small means Whisper small
    assert transcribe.pick_asr("gigaam-v4-ctc", None) == "gigaam-v4-ctc"
    assert transcribe.pick_asr("whisper", "small") == "whisper"
    with pytest.raises(SaysoError, match="размер Whisper"):
        transcribe.pick_asr("gigaam-v4-rnnt", "small")


def test_default_falls_back_to_whisper_for_what_gigaam_cannot_do(capsys):
    assert transcribe.pick_asr(None, None, "ja", "cpu") == "whisper"
    assert transcribe.pick_asr(None, None, "ru", "cuda") == "whisper"
    assert "Whisper" in capsys.readouterr().out
    assert transcribe.pick_asr(None, None, "en", "cpu") == asr.DEFAULT
    with pytest.raises(SaysoError):  # chosen explicitly: no silent switch
        asr.create("gigaam-v4-rnnt", lang="de")


def test_contours_of_a_meeting_counted_once(tmp_path, monkeypatch):
    import json

    ROW = {"k": 1.0, "end": 0.0, "label": "ровно", "fixed": False}
    import places

    monkeypatch.setattr(places, "HOME", tmp_path)
    tmp_path = tmp_path / "calibration"
    tmp_path.mkdir()
    (tmp_path / "contours.json").write_text(json.dumps({"встреча.gigaam-v4-ctc": [ROW], "другая": [ROW]}),
                                            encoding="utf-8")
    data = {"turns": [{"slope": 9.0, "end_semi": 1.0, "contour": "подъём"}]}
    apply_review.update_contours(data, "встреча")
    db = json.loads((tmp_path / "contours.json").read_text(encoding="utf-8"))
    assert sorted(db) == ["встреча", "другая"]


def test_default_model_from_window_settings():
    import results

    assert results.from_tag("whisper-small") == ("whisper", "small")
    assert results.from_tag("gigaam-v4-ctc") == ("gigaam-v4-ctc", None)
    assert results.from_tag("") is None and results.from_tag("whisper") is None
    assert transcribe.pick_asr(None, None, default="gigaam-v4-ctc") == "gigaam-v4-ctc"
    assert transcribe.pick_asr(None, None, "ja", "cpu", default="gigaam-v4-ctc") == "whisper"  # still falls back
