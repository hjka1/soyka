"""Текст на ходу (live.py): 48 -> 16 кГц, эхо, черновики и закреплённые фразы, черновой текст."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live  # noqa: E402
import recorder  # noqa: E402


def tone(f, sec, sr):
    return np.sin(2 * np.pi * f * np.arange(int(sec * sr)) / sr).astype(np.float32)


def test_resampler_keeps_speech_band_drops_high_and_has_no_seams():
    whole = live.Resampler()(tone(1000, 1, 48000))
    r = live.Resampler()
    x = tone(1000, 1, 48000)
    parts = np.concatenate([r(x[i:i + 4799]) for i in range(0, len(x), 4799)])  # неровные куски
    assert len(whole) == 16000 and np.allclose(parts, whole, atol=1e-5)
    assert abs(np.abs(whole[200:]).max() - 1) < 0.02  # 1 кГц проходит
    assert np.abs(live.Resampler()(tone(12000, 1, 48000))[200:]).max() < 0.01  # 12 кГц не заворачивается в 4


def P(src, a, b, text):
    return live.Phrase(src, a, b, text, "")


def test_echo_is_same_words_at_the_same_time():
    heard = [P("sys", 10, 14, "Про количество проектов можно сказать, потому что")]
    assert live.is_echo(P("mic", 10.3, 14.2, "количество проектов можно сказать"), heard)
    assert not live.is_echo(P("mic", 10.3, 14.2, "Да, согласен, давай так и сделаем"), heard)
    assert not live.is_echo(P("mic", 30, 33, "количество проектов можно сказать"), heard)  # в другое время
    assert not live.is_echo(P("mic", 10, 11, ""), heard)


class FakeSource:
    """Вместо детектора речи: речь – где звук громче 0,1; фраза кончается на тишине."""

    def __init__(self, name, vad_model, t0):
        self.name, self.t0 = name, t0
        self.resample = lambda x: x[::3]
        self.fed, self.speech_from, self.partial, self.next_partial = 0, None, "", 0.0
        self.base, self.closed_to, self.kept_to = 0, 0, 0
        self.audio = np.zeros(0, dtype=np.float32)

    def t(self, sample):
        return self.t0 + sample / live.SR

    def clip(self, lo, hi):
        return self.audio[max(lo, 0):hi]

    def push(self, x):
        out = []
        for v in x:
            loud = abs(v) > 0.1
            if loud and self.speech_from is None:
                self.speech_from = self.fed
            if not loud and self.speech_from is not None:
                out.append((self.speech_from, self.fed))
                self.closed_to = self.fed
                self.speech_from = None
            self.audio = np.append(self.audio, v)
            self.fed += 1
        return out

    def flush(self):
        out = [(self.speech_from, self.fed)] if self.speech_from is not None else []
        self.speech_from = None
        return out


def run_live(monkeypatch, tmp_path, blocks, labels=True):
    monkeypatch.setattr(live, "_Source", FakeSource)
    monkeypatch.setattr(live, "MIN_PARTIAL", 0.0)
    events = []
    say = {0.5: "раз два три", 0.7: "Да, согласен"}  # громкость фразы -> «распознанный» текст
    out = tmp_path / "rec.m4a"
    out.write_bytes(b"m4a")
    L = live.Live(fake_model(lambda x: say.get(round(float(np.abs(x).max()), 1), "")), Path("vad"),
                  {"mic": "Миша", "sys": "Собеседники"}, events.append, out, labels)
    for src, x, pos in blocks:
        L.feed(src, x, pos)
    time.sleep(0.3)
    finals = L.close().phrases
    live.stamp(out)
    return finals, events, live.draft_path(out).read_text(encoding="utf-8")


def fake_model(say):
    """Распознаватель: текст по звуку, слова – по 0,1 с от начала куска."""
    def recognize(x, words=False):
        text = say(x)
        return text, [(i * 0.1, i * 0.1 + 0.1, " " + w) for i, w in enumerate(text.split())] if words else []
    return recognize


def block(level, sec, start):  # звук 48 кГц: фраза громкостью level, потом тишина
    x = np.zeros(int(sec * 48000), dtype=np.float32)
    x[: int(sec * 48000 * 0.7)] = level
    return x, int(start * 48000)


def test_echo_from_speakers_is_dropped_own_words_kept_and_text_in_order(monkeypatch, tmp_path):
    s1, s2, s3 = block(0.5, 2, 0), block(0.7, 2, 2), block(0.5, 2, 4)
    finals, events, text = run_live(monkeypatch, tmp_path, [
        ("sys", *s1), ("mic", s1[0] * 1.0, s1[1]),  # микрофон слышит динамики: эхо
        ("mic", *s2), ("sys", np.zeros_like(s2[0]), s2[1]),  # сказал сам
        ("sys", *s3), ("mic", np.zeros_like(s3[0]), s3[1]),
    ])
    assert [(p.src, p.text) for p in sorted(finals, key=lambda p: p.start)] == [
        ("sys", "раз два три"), ("mic", "Да, согласен"), ("sys", "раз два три")]
    assert text.splitlines() == ["[00:00:00] Собеседники: раз два три", "[00:00:02] Миша: Да, согласен",
                                 "[00:00:04] Собеседники: раз два три"]
    final_events = [e for e in events if e["kind"] == "final"]
    assert {e["who"] for e in final_events} == {"Миша", "Собеседники"}


def test_draft_while_speaking_then_final_on_pause(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "_Source", FakeSource)
    monkeypatch.setattr(live, "MIN_PARTIAL", 0.0)
    events = []
    L = live.Live(fake_model(lambda x: "Да, согласен" if np.abs(x).max() > 0.1 else ""), Path("vad"), {"mic": "Миша"},
                  events.append, None, labels=False)
    L.feed("mic", np.full(48000, 0.7, dtype=np.float32), 0)  # говорит и не замолчал
    time.sleep(0.4)
    assert [(e["kind"], e["text"]) for e in events] == [("partial", "Да, согласен")]
    L.feed("mic", np.zeros(4800, dtype=np.float32), 48000)  # пауза
    L.close()
    assert [(e["kind"], e["text"]) for e in events][1:] == [("partial", ""), ("final", "Да, согласен")]


def test_one_source_no_labels(monkeypatch, tmp_path):
    finals, events, text = run_live(monkeypatch, tmp_path, [("mic", *block(0.7, 2, 3))], labels=False)
    assert text == "[00:00:03] Да, согласен\n" and all(e["who"] == "" for e in events)


def test_recorder_taps_every_written_piece_with_its_place(tmp_path):
    got = []
    t = recorder.Track(tmp_path / "m.wav", t0=0.0, name="mic")
    t.tap = lambda src, a, pos: got.append((src, len(a), pos))
    t.put(np.full(4800, 0.5, dtype=np.float32), now=0.3)  # первый кусок – на своё место: тишина перед ним
    t.put(np.full(4800, 0.5, dtype=np.float32), now=0.4)
    t.close()
    assert got == [("mic", 9600, 0), ("mic", 4800, 9600), ("mic", 4800, 14400)]


def test_tap_failure_does_not_break_recording(tmp_path):
    t = recorder.Track(tmp_path / "m.wav", t0=0.0, name="mic")
    t.tap = lambda *a: 1 / 0
    t.put(np.full(4800, 0.5, dtype=np.float32), now=0.1)
    t.close()
    assert t.written == 4800


@pytest.mark.parametrize("sec,expected", [(0, "00:00:00"), (3725.9, "01:02:05")])
def test_hms(sec, expected):
    assert live.hms(sec) == expected


def test_lagging_or_broken_session_stops_taking_audio(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "_Source", FakeSource)
    monkeypatch.setattr(live, "MAX_BACKLOG", 5)
    events = []
    slow = live.Live(lambda x, words=False: time.sleep(0.5) or ("", []), Path("vad"), {}, events.append)
    for i in range(20):
        slow.feed("mic", np.full(4800, 0.7, dtype=np.float32), i * 4800)
    assert slow.error == live.LAGGING and [e["kind"] for e in events].count("error") == 1
    assert slow.q.qsize() <= 7  # дальше звук не копится
    slow.close()

    events.clear()
    broken = live.Live(lambda x, words=False: 1 / 0, Path("vad"), {}, events.append)
    broken.feed("mic", np.full(4800, 0.7, dtype=np.float32), 0)
    broken.feed("mic", np.zeros(4800, dtype=np.float32), 4800)
    broken.close()
    assert broken.done and "остановился" in broken.error and events[-1]["kind"] == "error"
    left = broken.q.qsize()
    broken.feed("mic", np.zeros(4800, dtype=np.float32), 9600)
    assert broken.q.qsize() == left


def test_words_with_times_and_covered_spans_go_to_live_json(monkeypatch, tmp_path):
    s1, s2 = block(0.5, 2, 0), block(0.7, 2, 2)
    run_live(monkeypatch, tmp_path, [("sys", *s1), ("mic", np.zeros_like(s1[0]), s1[1]),
                                     ("mic", *s2), ("sys", np.zeros_like(s2[0]), s2[1])])
    d = live.load(tmp_path / "rec.m4a")
    assert [(p.src, p.text) for p in d.phrases] == [("sys", "раз два три"), ("mic", "Да, согласен")]
    mic = d.phrases[1]
    assert [w for _, _, w in mic.words] == [" Да,", " согласен"]
    assert mic.words[0][0] == pytest.approx(2.0 - live.PAD, abs=0.01)  # от начала записи: фраза с 2 с, кусок – с полем
    assert sorted(d.covered) == [("mic", 0.0, 4.0), ("sys", 0.0, 4.0)]


def test_second_session_keeps_first_one(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "_Source", FakeSource)
    out = tmp_path / "rec.m4a"
    model = fake_model(lambda x: "Да, согласен" if np.abs(x).max() > 0.1 else "")
    first = live.Live(model, Path("vad"), {}, lambda e: None, out)
    first.feed("mic", block(0.7, 2, 0)[0], 0)
    d1 = first.close()
    second = live.Live(model, Path("vad"), {}, lambda e: None, out, prior=d1)
    second.feed("mic", block(0.7, 2, 10)[0], 10 * 48000)  # переключатель включили снова через 8 с
    second.close()
    out.write_bytes(b"m4a")
    live.stamp(out)
    d = live.load(out)
    assert [p.start for p in d.phrases] == [0.0, 10.0]
    assert sorted(d.covered) == [("mic", 0.0, 2.0), ("mic", 10.0, 12.0)]


def test_broken_or_foreign_live_json_is_ignored(tmp_path):
    rec = tmp_path / "rec.m4a"
    assert live.load(rec) is None
    live.data_path(rec).parent.mkdir()
    live.data_path(rec).write_text("{not json", encoding="utf-8")
    assert live.load(rec) is None
    live.data_path(rec).write_text('{"version": 1, "model": "whisper", "covered": [], "phrases": []}', encoding="utf-8")
    assert live.load(rec) is None


def test_both_engines_of_the_model_are_accepted(tmp_path):
    rec = tmp_path / "rec.m4a"
    rec.write_bytes(b"m4a")
    for key in live.MODELS:
        live.results.prepared(live.data_path(rec)).write_text(json.dumps(live.Draft(model=key).to_json()), encoding="utf-8")
        live.stamp(rec)
        assert live.load(rec).model == key


def test_live_model_prefers_the_new_engine_and_falls_back(monkeypatch, tmp_path):
    import asr
    from errors import SoykaError

    have, broken, asked = set(live.MODELS), set(), []

    def create(key, device, models_dir, threads):
        asked.append((key, device))
        if key in broken:
            raise SoykaError("dll")
        word = SimpleNamespace(start=0.1, end=0.4, text=" Да")
        return SimpleNamespace(start=lambda lang: None,
                               recognize=lambda x, lang, words: [SimpleNamespace(text="Да", words=[word])])
    monkeypatch.setattr(asr, "create", create)
    monkeypatch.setattr(asr, "backend_class", lambda k: SimpleNamespace(downloaded=lambda d: k in have))
    new, old = live.MODELS
    key, recognize = live.model_recognizer(tmp_path, 8)
    assert key == new and asked == [(new, "cpu")] and recognize(np.zeros(16000), True) == ("Да", [(0.1, 0.4, " Да")])
    broken.add(new)
    assert live.model_recognizer(tmp_path, 8)[0] == old  # Windows blocked the library
    have.discard(old)
    with pytest.raises(SoykaError):
        live.model_recognizer(tmp_path, 8)
    broken.clear()
    have.symmetric_difference_update({new, old})
    assert live.model_recognizer(tmp_path, 8)[0] == old  # only the old one is downloaded


def run_voices(monkeypatch, tmp_path, blocks, labels):
    import live_voices

    monkeypatch.setattr(live, "_Source", FakeSource)
    monkeypatch.setattr(live, "MIN_PARTIAL", 0.0)
    say = {0.5: "раз два три", 0.7: "Да, согласен", 0.9: "ну давайте"}
    vec = {0.5: [1, 0, 0], 0.7: [0, 1, 0], 0.9: [0, 0, 1]}  # голос – по громкости фразы

    def embed(x):
        k = round(float(np.abs(x).max()), 1)
        return np.asarray(vec[k], dtype=np.float32) if k in vec else None
    events, out = [], tmp_path / "rec.m4a"
    out.write_bytes(b"m4a")
    voices = live_voices.Voices({"Анна": np.array([[0, 0, 1]], dtype=np.float32)}, me="Миша")
    L = live.Live(fake_model(lambda x: say.get(round(float(np.abs(x).max()), 1), "")), Path("vad"),
                  {"mic": "Миша", "sys": "Собеседники"}, events.append, out, labels, voices=voices, embed=embed)
    for src, x, pos in blocks:
        L.feed(src, x, pos)
    time.sleep(0.3)
    d = L.close()
    live.stamp(out)
    return d, events, voices, out


def test_room_everyone_in_microphone_is_told_apart_by_voice(monkeypatch, tmp_path):
    d, events, voices, out = run_voices(monkeypatch, tmp_path, [
        ("mic", *block(0.5, 2, 0)), ("mic", *block(0.7, 2, 2)), ("mic", *block(0.9, 2, 4)), ("mic", *block(0.5, 2, 6))],
        labels=False)
    who = [e["who"] for e in events if e["kind"] == "final"]
    assert who == ["Спикер 1", "Спикер 2", "Анна", "Спикер 1"]  # Анна – из «Людей» по сохранённому голосу
    assert any(e["kind"] == "voices" for e in events)
    voices.rename(d.phrases[0].voice, "Пётр")
    L2 = live.load(out)
    assert [h[2] for h in L2.hints()] == ["Анна"]  # файл записан при закрытии, до переименования
    assert live.draft_path(out).read_text(encoding="utf-8").splitlines()[0] == "[00:00:00] Спикер 1: раз два три"


def test_call_microphone_is_user_speakers_by_voice(monkeypatch, tmp_path):
    s1, s2, s3 = block(0.5, 2, 0), block(0.7, 2, 2), block(0.9, 2, 4)
    d, events, voices, out = run_voices(monkeypatch, tmp_path, [
        ("sys", *s1), ("mic", np.zeros_like(s1[0]), s1[1]),
        ("mic", *s2), ("sys", np.zeros_like(s2[0]), s2[1]),
        ("sys", *s3), ("mic", np.zeros_like(s3[0]), s3[1])], labels=True)
    finals = sorted((e for e in events if e["kind"] == "final"), key=lambda e: e["start"])
    assert [(e["src"], e["who"], e["voice"]) for e in finals] == [
        ("sys", "Спикер 1", 1), ("mic", "Миша", 0), ("sys", "Анна", 2)]
    data = live.load(out)
    assert data.voices["0"] == {"name": "Миша", "user": True, "me": True}
    assert [h[2] for h in data.hints()] == ["Анна"]  # пользователь созвона – не подсказка: его знает микрофон


def test_failure_inside_a_phrase_does_not_mark_it_heard(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "_Source", FakeSource)
    out = tmp_path / "rec.m4a"
    calls = []

    def model(x, words=False):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("модель упала")
        return "Да, согласен", [(0.0, 0.5, " Да,")] if words else []
    L = live.Live(model, Path("vad"), {}, lambda e: None, out)
    L.feed("mic", block(0.7, 2, 0)[0], 0)  # первая фраза сохранена
    L.feed("mic", block(0.7, 2, 2)[0], 2 * 48000)  # на второй модель падает
    d = L.close()
    assert [p.start for p in d.phrases] == [0.0] and d.covered == [("mic", 0.0, d.covered[0][2])]
    assert d.covered[0][2] <= 2.0  # вторая фраза не считается прослушанной: очередь её распознает


def test_live_json_belongs_to_its_recording_file(tmp_path):
    rec = tmp_path / "rec.m4a"
    rec.write_bytes(b"m4a")
    d = live.Draft([live.Phrase("mic", 0, 1, "Да", "")], [("mic", 0.0, 1.0)])
    live.data_path(rec).parent.mkdir()
    live.data_path(rec).write_text(live.json.dumps(d.to_json()), encoding="utf-8")
    assert live.load(rec) is None  # без отметки о файле не берётся
    live.stamp(rec)
    assert live.load(rec).phrases[0].text == "Да"
    rec.write_bytes(b"other recording")  # запись заменили
    assert live.load(rec) is None
