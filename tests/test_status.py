"""Ход подготовки моделей (status.py): в консоль, как раньше, и событиями в окно."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import status  # noqa: E402

MB = 1 << 20


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(status, "_listener", None)
    monkeypatch.setattr(status, "_shown", {})
    monkeypatch.setattr(status, "_open", False)
    status.listen(got.append)
    yield got
    status.listen(None)


def test_percent_once_a_second_but_the_end_always(events, monkeypatch, capsys):
    clock = iter([0.0, 0.3, 0.6, 1.2, 1.3])
    monkeypatch.setattr(status.time, "monotonic", lambda: next(clock))
    for done in (10, 20, 30, 40, 50):
        status.bar("model.onnx", done * MB, 50 * MB)
    assert [e["text"] for e in events] == ["model.onnx: 20% (10 из 50 МБ)", "model.onnx: 80% (40 из 50 МБ)",
                                           "model.onnx: 100% (50 из 50 МБ)"]
    assert events[-1]["done"] == events[-1]["total"] == 50 * MB
    assert capsys.readouterr().out.endswith("model.onnx: 100% (50 из 50 МБ)\n")  # консоль: строка закрыта


def test_small_files_have_no_percent_and_messages_start_a_new_line(events, capsys):
    status.bar("tokens.txt", 100, 1000)
    assert events == []
    status.bar("model.onnx", MB, 10 * MB)
    status.say("  связь прервалась, продолжаю...")
    assert events[-1] == {"text": "связь прервалась, продолжаю..."}
    assert capsys.readouterr().out == "\r  model.onnx: 10% (1 из 10 МБ)\n  связь прервалась, продолжаю...\n"


def test_without_window_only_the_console(capsys, monkeypatch):
    monkeypatch.setattr(status, "_listener", None)
    monkeypatch.setattr(status, "_open", False)
    status.say("Загрузка модели GigaAM v4 RNN-T...")
    assert capsys.readouterr().out == "Загрузка модели GigaAM v4 RNN-T...\n"
