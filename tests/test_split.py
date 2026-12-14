"""Запись диктофона с двух источников: чьи слова – по громкости дорожек микрофона и звука компьютера."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import speakers  # noqa: E402

SR = 16000
rng = np.random.default_rng(0)


def noise(level, sec):
    return (level * rng.standard_normal(int(sec * SR))).astype(np.float32)


def W(a, b, text="слово"):
    return {"start": a, "end": b, "word": " " + text}


def tracks(parts):
    """[(сек, громкость микрофона, громкость динамиков)] -> (mic, sys); эхо добавляется к микрофону."""
    mic, sys_ = [], []
    for sec, m, s in parts:
        sys_part = noise(s, sec) + noise(0.001, sec)
        mic.append(noise(m, sec) + 0.2 * sys_part + noise(0.001, sec))  # без наушников: динамики в 5 раз тише
        sys_.append(sys_part)
    return np.concatenate(mic), np.concatenate(sys_)


def test_own_words_echo_and_talking_over():
    # 0–4 с говорит пользователь, 4–8 – собеседник (в микрофоне эхо), 8–10 – оба, 10–12 – тишина
    mic, sys_ = tracks([(4, 0.3, 0), (4, 0, 0.3), (2, 0.3, 0.3), (2, 0, 0)])
    words = [W(0.5, 1.5), W(2, 3.5), W(4.5, 5.5), W(6, 7.5), W(8.5, 9.5)]
    assert speakers.mic_words(words, mic, sys_, SR) == [True, True, False, False, True]


def test_with_headphones_any_mic_speech_is_users():
    mic, sys_ = [np.concatenate(x) for x in zip(*[(noise(0.3, 3), noise(0, 3)), (noise(0.0005, 3), noise(0.3, 3))])]
    assert speakers.mic_words([W(1, 2), W(4, 5)], mic, sys_, SR) == [True, False]


def test_split_segments_user_first_heard_gets_his_number(monkeypatch):
    mic, sys_ = tracks([(4, 0, 0.3), (4, 0.3, 0), (4, 0, 0.3)])
    words = [W(0.5, 3.5, "привет"), W(4.5, 7.5, "да"), W(8.5, 11.5, "пока")]
    segs, me, labeled = speakers.split_segments(words, mic, sys_, SR, clusters=2, threshold=0.9, threads=1)
    assert me == 1 and sorted({s["spk"] for s in segs}) == [0, 1]  # собеседник заговорил первым – он 0
    assert [w["spk"] for w in labeled] == [0, 1, 0]
    called = {}

    def diarize(x, sr, threads, clusters, threshold, progress=None, models_dir=None):
        called["clusters"] = clusters
        return [{"start": 0.0, "end": 4.0, "spk": 0}, {"start": 8.0, "end": 12.0, "spk": 1}]
    monkeypatch.setattr(speakers, "diarize", diarize)
    segs, me, labeled = speakers.split_segments(words, mic, sys_, SR, clusters=3, threshold=0.9, threads=1)
    assert called["clusters"] == 2 and me == 1 and len({s["spk"] for s in segs}) == 3  # собеседников – без пользователя
    assert [w["spk"] for w in labeled] == [0, 1, 2]
    segs, me, labeled = speakers.split_segments(words, mic, sys_, SR, clusters=1, threshold=0.9, threads=1)
    assert me == 0 and {s["spk"] for s in segs} == {0} and {w["spk"] for w in labeled} == {0}  # один участник – всё его
    segs, me, labeled = speakers.split_segments([words[0]], mic, sys_, SR, clusters=-1, threshold=0.9, threads=1)
    assert me is None and labeled[0]["spk"] == 0  # пользователь молчал


def test_their_word_without_their_segment_never_goes_to_user(monkeypatch):
    # разметка голосов не дала отрезка на слове собеседника у стыка – ближайший отрезок здесь пользователя
    mic, sys_ = tracks([(4, 0, 0.3), (4, 0.3, 0)])
    words = [W(0.5, 1.5, "раз"), W(3.2, 3.9, "два"), W(4.2, 5.0, "мои")]
    monkeypatch.setattr(speakers, "diarize", lambda *a, **k: [{"start": 0.0, "end": 2.0, "spk": 0},
                                                              {"start": 0.0, "end": 0.0, "spk": 1}])
    segs, me, labeled = speakers.split_segments(words, mic, sys_, SR, clusters=-1, threshold=0.9, threads=1)
    assert [w["spk"] == me for w in labeled] == [False, False, True]


def test_silent_speakers_are_not_a_two_source_recording():
    assert speakers.has_speech(noise(0.3, 5), SR)
    assert not speakers.has_speech(np.concatenate([noise(0.0005, 60), noise(0.3, 1)]), SR)  # один «дзынь»


def test_users_voice_learns_only_similar_and_not_repeats(tmp_path, monkeypatch):
    import people
    monkeypatch.setattr(people.places, "voices", lambda: tmp_path)
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    far = np.array([0, 0, 1.0, 0], dtype=np.float32)
    assert people.learn("Миша", a)[0] == "new"
    assert people.learn("Миша", a)[0] == "repeat"
    near = np.array([0.9, 0.43, 0, 0], dtype=np.float32)
    assert people.learn("Миша", near) == ("added", "добавлен образец (сходство 0.90), образцов 2")
    assert people.learn("Миша", far)[0] == "unlike" and people.load()["Миша"].shape[0] == 2
    assert people.learn("Миша", far, trust=True)[0] == "added"  # человек сказал «тот же»


def test_short_recording_without_voice_segments_is_one_speaker(tmp_path, monkeypatch):
    import soundfile as sf
    wav = tmp_path / "a.wav"
    sf.write(wav, noise(0.1, 7), SR)
    monkeypatch.setattr(speakers, "diarize", lambda *a, **k: [])  # 7 с: разметка ничего не нашла
    monkeypatch.setattr(speakers.voices_db, "load", lambda: {})
    words = [W(0.5, 1.0, "раз"), W(2.0, 2.5, "два")]
    r = speakers.run(wav, words, [], "a", threads=1, clusters=-1)
    assert r["n"] == 1 and "раз два" in r["txt"]
    assert speakers.assign_words(words, [])[0]["spk"] == 0
