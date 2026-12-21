"""Where data lives (places.py) and the lazy download of role models. No network."""
import io
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from errors import SaysoError  # noqa: E402

import places  # noqa: E402
import people  # noqa: E402
import speakers  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(places, "HOME", tmp_path)
    return tmp_path


def test_data_folder_from_sources_portable_exe_and_installed_exe(tmp_path):
    app = tmp_path / "Program Files" / "sayso"
    app.mkdir(parents=True)
    local = str(tmp_path / "Local")
    assert places.data_home(False, app, local) == app  # из исходников – рядом с кодом
    assert places.data_home(True, app, local) == tmp_path / "Local" / "sayso"  # sayso.exe – у пользователя
    (app / "portable.txt").write_text("", encoding="utf-8")
    assert places.data_home(True, app, local) == app  # переносная – рядом с sayso.exe
    (app / "portable.txt").unlink()
    (app / "settings.json").write_text("{}", encoding="utf-8")  # данные уже лежат рядом – там и остаются
    assert places.data_home(True, app, local) == app


def test_settings_create_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(places, "HOME", tmp_path / "Local" / "sayso")
    places.save_settings(me="Миша")
    assert places.me() == "Миша"


def test_data_next_to_program_models_folder_from_settings(home, tmp_path_factory):
    assert places.models() == home / "models" and places.runs() == home / "calibration" / "runs.jsonl"
    assert places.voices() == home / "voices"
    elsewhere = tmp_path_factory.mktemp("big-disk")
    places.save_settings(models_dir=str(elsewhere))
    assert places.models() == elsewhere
    places.save_settings(models_dir="shared/models")  # relative: from the program folder
    assert places.models() == home / "shared" / "models"
    places.save_settings(models_dir=None)
    assert places.models() == home / "models" and places.settings() == {}
    assert places.resource("ui/review.js").exists()


def test_broken_settings_say_what_to_do(home):
    (home / "settings.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(SaysoError, match="settings.json"):
        places.models()


def test_role_models_download_once_and_only_the_model_is_unpacked(home, monkeypatch):
    import asr.download

    got = []

    def fake_download(url, dst, sha256=None, **k):
        got.append((url, sha256))
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.name.endswith(".tar.bz2"):
            with tarfile.open(dst, "w:bz2") as t:
                for name in ["model.int8.onnx", "LICENSE", "model.onnx", "run.sh"]:
                    data = name.encode()
                    info = tarfile.TarInfo(f"{speakers.SEG_DIR}/{name}")
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
        else:
            dst.write_bytes(b"onnx")
        return dst
    monkeypatch.setattr(asr.download, "download", fake_download)
    seg = speakers.seg_model()
    assert seg == home / "models" / "diar" / speakers.SEG_DIR / "model.int8.onnx" and seg.read_bytes() == b"model.int8.onnx"
    assert sorted(p.name for p in seg.parent.iterdir()) == ["LICENSE", "model.int8.onnx"]  # no archive, no extras
    assert speakers.emb_model().read_bytes() == b"onnx"
    speakers.seg_model(), speakers.emb_model()
    assert [s for _, s in got] == [speakers.SEG_ARCHIVE[1], speakers.EMB_FILE[1]]  # checked by sha256, only once


def test_settings_shapes_and_paths(home):
    (home / "settings.json").write_text('{"models_dir": 5}', encoding="utf-8")
    with pytest.raises(SaysoError, match="удалите"):
        places.models()
    places.save_settings(models_dir=None)  # the window can always reset a broken file
    assert places.settings() == {}
    if sys.platform == "win32":  # путь без диска – правило Windows; на Linux /sayso-models – корень
        places.save_settings(models_dir="/sayso-models")  # no drive: from the program folder, not the disk root
        assert places.models() == home / "sayso-models"


def test_runner_fetches_role_models_before_recognition(home, monkeypatch):
    import asr
    import pipeline

    order = []
    monkeypatch.setattr(asr, "create", lambda *a, **k: order.append("asr") or object())
    monkeypatch.setattr(speakers, "seg_model", lambda d=None: order.append(("seg", d)))
    monkeypatch.setattr(speakers, "emb_model", lambda d=None: order.append(("emb", d)))
    r = pipeline.Runner(pipeline.Options(threads=2, speakers=True), runs=False)
    r.load()
    assert order == ["asr", ("seg", home / "models"), ("emb", home / "models")] and r.runs is None


def test_recordings_folder_from_settings_and_voice_list(home, monkeypatch):
    import numpy as np

    assert places.recordings().name == "Записи sayso"
    folder = "D:/Диктофон" if sys.platform == "win32" else "/mnt/Диктофон"  # путь с диском – как есть
    places.save_settings(recordings_dir=folder)
    assert places.recordings() == Path(folder) and places.queue() == home / "queue.json"
    (home / "settings.json").write_text('{"recordings_dir": 5}', encoding="utf-8")
    with pytest.raises(SaysoError, match="recordings_dir"):
        places.recordings()
    (home / "voices").mkdir()
    np.save(home / "voices" / "Борис.npy", np.ones((3, 4), dtype=np.float32))
    np.save(home / "voices" / "анна.npy", np.ones(4, dtype=np.float32))
    (home / "voices" / "Битый.npy").write_bytes(b"oops")
    assert people.listing() == [("анна", 1), ("Борис", 3)]
    assert people.delete("Борис") and not people.delete("Борис")
    assert not people.delete("../settings") and (home / "settings.json").exists()
    assert people.name_error("CON") and people.name_error("А/Б") and not people.name_error("Анна К.")


def test_default_model_setting(home):
    assert places.default_model() == ""
    places.save_settings(default_model="whisper-medium")
    assert places.default_model() == "whisper-medium"
    places.save_settings(default_model=None)
    assert places.default_model() == ""


def test_saving_from_several_threads_keeps_every_setting():
    import threading

    places.save_settings(models_dir="D:/m", me="Анна")
    go = threading.Barrier(8)

    def save(k):
        go.wait()
        for _ in range(20):
            places.save_settings(theme=("light", "dark")[k % 2], font="segoe")
    ts = [threading.Thread(target=save, args=(k,)) for k in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    s = places.settings()
    assert s["models_dir"] == "D:/m" and s["me"] == "Анна" and s["font"] == "segoe"
    assert not (places.HOME / "settings.json.tmp").exists()
