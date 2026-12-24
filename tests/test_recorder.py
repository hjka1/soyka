"""The recorder without devices: tracks, silence for muted sources and gaps, names, mixing."""
import datetime as dt
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import audio  # noqa: E402
import recorder  # noqa: E402

SR = recorder.SR


def test_muted_source_writes_silence_of_the_same_length(tmp_path):
    t = recorder.Track(tmp_path / "a.wav", t0=0.0)
    tone = np.full(SR // 10, 0.5, dtype=np.float32)
    t.put(tone, now=0.1)
    t.on = False
    t.put(tone, now=0.2)
    t.close()
    a, _ = sf.read(tmp_path / "a.wav", dtype="float32")
    assert len(a) == SR // 5 and abs(a[: SR // 10].mean() - 0.5) < 0.01 and not a[SR // 10:].any()


def test_system_sound_gap_filled_by_clock_but_microphone_not(tmp_path):
    chunk = np.full(SR // 10, 0.5, dtype=np.float32)
    sys_t = recorder.Track(tmp_path / "s.wav", t0=0.0, fill_gaps=True)
    mic_t = recorder.Track(tmp_path / "m.wav", t0=0.0)
    for t in (sys_t, mic_t):
        t.put(chunk, now=0.1)
        t.put(chunk, now=3.1)  # 3 s nothing came
        t.pad_to(int(3.1 * SR))
        t.close()
    s, _ = sf.read(tmp_path / "s.wav", dtype="float32")
    m, _ = sf.read(tmp_path / "m.wav", dtype="float32")
    assert len(s) == len(m) == int(3.1 * SR)
    assert s[-SR // 10:].mean() > 0.4  # the second chunk sits at 3 s, where it was heard
    assert m[SR // 10: SR // 5].mean() > 0.4  # the microphone keeps its own flow; silence only at the end


def test_new_name_in_own_folder_skips_taken_folders(tmp_path):
    now = dt.datetime(2026, 12, 5, 14, 30)
    stem = "Диктофон 2026-12-05 14-30"
    assert recorder.new_name(tmp_path, now) == tmp_path / stem / f"{stem}.m4a"
    (tmp_path / stem).mkdir()
    (tmp_path / f"{stem} (2)").mkdir()  # упавшая запись: в папке остались дорожки
    assert recorder.new_name(tmp_path, now) == tmp_path / f"{stem} (3)" / f"{stem} (3).m4a"


class FakeInput:
    def __init__(self, track):
        self.track = track
        track.put(np.full(SR // 10, 0.3, dtype=np.float32))

    def close(self):
        pass


def test_one_source_missing_records_the_other_and_mix_is_called(tmp_path, monkeypatch):
    def broken(track):
        raise RuntimeError("нет устройства")

    mixed = []
    monkeypatch.setattr(recorder, "_Mic", FakeInput)
    monkeypatch.setattr(recorder, "_System", broken)
    monkeypatch.setattr(audio, "mix", lambda parts, out, names=None: (mixed.append([p.name for p in parts]), out.write_bytes(b"m4a")))
    r = recorder.Recorder()
    r.set_source("sys", False)
    path = r.start(tmp_path)
    st = r.state()
    assert st["recording"] and st["missing"] == {"sys": "нет устройства"} and st["on"] == {"mic": True, "sys": False}
    with pytest.raises(recorder.RecorderError):
        r.start(tmp_path)
    assert r.stop() == path and path.exists()
    assert mixed == [[path.stem + ".mic.part.wav"]]
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]  # дорожки убраны
    assert not r.recording and r.on == {"mic": True, "sys": False}  # кнопки помнятся


def test_nothing_to_record(tmp_path, monkeypatch):
    r = recorder.Recorder()
    r.set_source("mic", False)
    r.set_source("sys", False)
    with pytest.raises(recorder.RecorderError, match="хотя бы один"):
        r.start(tmp_path)


def test_failed_mix_keeps_the_tracks(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "_Mic", FakeInput)
    monkeypatch.setattr(recorder, "_System", FakeInput)

    def fail(parts, out, names=None):
        raise audio.AudioError("ffmpeg не собрал запись")

    monkeypatch.setattr(audio, "mix", fail)
    r = recorder.Recorder()
    path = r.start(tmp_path)
    with pytest.raises(recorder.RecorderError):
        r.stop()
    assert {p.name for p in path.parent.iterdir()} == {path.stem + ".mic.part.wav", path.stem + ".sys.part.wav"}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="нет ffmpeg")
def test_mix_two_tracks_into_one_m4a(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    sf.write(a, np.full(SR, 0.2, dtype=np.float32), SR)
    sf.write(b, np.zeros(SR * 2, dtype=np.float32), SR)
    audio.mix([a, b], tmp_path / "out.m4a")
    assert abs(audio.duration(tmp_path / "out.m4a") - 2.0) < 0.1  # по самой длинной дорожке


def test_both_sources_heard_keep_their_own_tracks(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(recorder, "_Mic", FakeInput)
    monkeypatch.setattr(recorder, "_System", FakeInput)
    monkeypatch.setattr(audio, "mix", lambda parts, out, names=None: (calls.append(names), out.write_bytes(b"m")))
    r = recorder.Recorder()
    r.start(tmp_path)
    r.stop()
    r.set_source("sys", False)  # звук компьютера выключен всю запись: его дорожка пустая, хранить незачем
    r.start(tmp_path)
    r.stop()
    r.set_source("sys", True)
    monkeypatch.setattr(recorder, "_System", lambda track: Silent(track))  # включён, но молчал: встреча в комнате
    r.start(tmp_path)
    r.stop()
    assert calls == [["mic", "sys"], None, None]


class Silent(FakeInput):
    def __init__(self, track):
        self.track = track
        track.put(np.zeros(SR // 10, dtype=np.float32))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="нет ffmpeg")
def test_three_track_m4a_mix_first_sources_marked(tmp_path):
    t = np.arange(SR * 2) / SR
    mic, sys_ = tmp_path / "mic.wav", tmp_path / "sys.wav"
    sf.write(mic, (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), SR)
    sf.write(sys_, (0.3 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32), SR)
    out = tmp_path / "rec.m4a"
    audio.mix([mic, sys_], out, names=["mic", "sys"])
    assert audio.tracks(out) == {"mix": 0, "mic": 1, "sys": 2}
    old = tmp_path / "old.m4a"  # запись, сделанная до переименования программы
    marks = [a for i, n in enumerate(("mix", "mic", "sys")) for a in (f"-metadata:s:a:{i}", f"handler_name=sayso-{n}")]
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-map", "0", "-c", "copy", *marks, str(old)], check=True)
    assert audio.tracks(old) == {"mix": 0, "mic": 1, "sys": 2}

    def level(track):  # сила тонов 440 и 1000 Гц в дорожке (окно 1 с: номер отсчёта спектра = Гц)
        w = tmp_path / f"{track}.wav"
        audio.to_wav(out, w, track)
        a, sr = sf.read(w, dtype="float32")
        spec = np.abs(np.fft.rfft(a[sr // 2: sr // 2 + sr]))
        return spec[435:446].max(), spec[995:1006].max()

    (m4, m10), (s4, s10), (x4, x10) = level(1), level(2), level(None)
    assert m4 > 50 * m10 and s10 > 50 * s4  # микрофон и звук компьютера – каждый своё
    assert x4 > 0.3 * m4 and x10 > 0.3 * s10  # по умолчанию – общая
    audio.mix([mic, sys_], tmp_path / "plain.m4a")
    assert audio.tracks(tmp_path / "plain.m4a") == {}  # обычная запись


def test_first_chunk_lands_where_it_was_heard(tmp_path):
    t = recorder.Track(tmp_path / "m.wav", t0=0.0)  # микрофон: пропуски не заполняются, но начало – на место
    t.put(np.full(SR // 10, 0.5, dtype=np.float32), now=0.7)  # устройство открылось через 0,6 с
    t.close()
    a, _ = sf.read(tmp_path / "m.wav", dtype="float32")
    assert len(a) == int(0.7 * SR) and not a[: int(0.6 * SR) - 10].any()


def test_source_lost_midway_is_reported(tmp_path, monkeypatch):
    class Dying(FakeInput):
        error = ""

    monkeypatch.setattr(recorder, "_Mic", FakeInput)
    monkeypatch.setattr(recorder, "_System", Dying)
    monkeypatch.setattr(audio, "mix", lambda parts, out, names=None: out.write_bytes(b"m4a"))
    r = recorder.Recorder()
    r.start(tmp_path)
    r.inputs["sys"].error = "устройство отключено"
    assert r.state()["missing"] == {"sys": "устройство отключено"}
    r.stop()
    assert r.state()["missing"] == {}


def test_part_tracks_are_not_recordings(tmp_path):
    import jobqueue

    (tmp_path / "Диктофон.mic.part.wav").write_bytes(b"x")
    (tmp_path / "встреча.wav").write_bytes(b"x")
    assert [p.name for p in jobqueue.media_files([tmp_path])] == ["встреча.wav"]


@pytest.mark.skipif(sys.platform != "win32", reason="ffmpeg.exe – имя на Windows")
def test_ffmpeg_is_found_next_to_the_program_first(tmp_path, monkeypatch):
    monkeypatch.setattr(audio.places, "APP", tmp_path)
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    assert audio.exe("ffmpeg") is None
    with pytest.raises(audio.AudioError, match="ffmpeg не найден"):
        audio.to_wav(tmp_path / "a.m4a", tmp_path / "a.wav")
    assert audio.duration(tmp_path / "a.m4a") is None  # без ffprobe длина просто неизвестна
    (tmp_path / "ffmpeg").mkdir()
    (tmp_path / "ffmpeg" / "ffprobe.exe").write_bytes(b"")
    assert audio.exe("ffprobe") == str(tmp_path / "ffmpeg" / "ffprobe.exe")
    (tmp_path / "ffmpeg" / "bin").mkdir()
    (tmp_path / "ffmpeg" / "bin" / "ffmpeg.exe").write_bytes(b"")  # архив gyan.dev
    assert audio.exe("ffmpeg") == str(tmp_path / "ffmpeg" / "bin" / "ffmpeg.exe")
    with pytest.raises(audio.AudioError, match="не запустился"):  # пустой файл – не программа
        audio.to_wav(tmp_path / "a.m4a", tmp_path / "a.wav")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="нет ffmpeg")
def test_ffmpeg_error_says_why(tmp_path):
    bad = tmp_path / "битый.m4a"
    bad.write_bytes(b"not audio")
    with pytest.raises(audio.AudioError, match="битый.m4a"):
        audio.to_wav(bad, tmp_path / "a.wav")


def test_stop_kills_ffmpeg_instead_of_waiting_for_it():
    import time
    sleep = [sys.executable, "-c", "import time; time.sleep(30)"]
    t = time.monotonic()
    with pytest.raises(audio.Cancelled):
        audio._cancellable(sleep, lambda: True)
    assert time.monotonic() - t < 5
    r = audio._cancellable([sys.executable, "-c", "import sys; sys.stderr.write('why'); sys.exit(3)"], lambda: False)
    assert (r.returncode, r.stderr) == (3, "why")


def test_wave_shows_loudness_and_pauses(tmp_path):  # то же, что в rust/src/tests/files.rs
    def shape(parts):  # (кусочков по 25 мс, сила)
        x = np.concatenate([a * np.sin(np.arange(n * SR // 40) * 0.3) for n, a in parts] or [np.zeros(0)])
        sf.write(tmp_path / "a.wav", x.astype(np.float32), SR, subtype="FLOAT")
        return audio.shape(tmp_path / "a.wav")
    w = shape([(80, 0.5), (80, 0), (80, 0.05), (80, 0.5)])
    assert (len(w), w[:80], w[80:160], w[240:]) == (320, "z" * 80, "0" * 80, "z" * 80) and set(w[160:240]) <= set("ijk")
    w = shape([(1, 0.5), (1, 0)] * 2000 + [(4000, 0.5)])  # длинная: столбик – часть времени, когда говорили
    assert set(w[:200]) <= set("hi") and w[200:] == "z" * 200 and len(w) == 400
    assert set(shape([(40, 0)])) == {"0"} and shape([]) == ""
