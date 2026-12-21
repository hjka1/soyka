"""Models in the window's settings: what is downloaded, sizes, delete only inside the models folder."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import catalog  # noqa: E402
from asr import gigaam  # noqa: E402


def test_every_model_has_a_known_tag_and_speed():
    import results

    for m in catalog.MODELS:
        assert results.tag(m.asr, m.size) == m.key
        assert catalog.speed(m.key) == m.speed > 0
    assert "whisper-tiny" not in [m.key for m in catalog.window_models()]


def test_gigaam_downloaded_only_with_all_cpu_files(tmp_path):
    assert not catalog.downloaded("gigaam-v4-ctc", tmp_path)
    root = tmp_path / "gigaam-v4"
    for f in gigaam.CTCBackend._cpu_files():
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_bytes(b"x" * 1024)
    assert catalog.downloaded("gigaam-v4-ctc", tmp_path)
    assert not catalog.downloaded("gigaam-v4-rnnt", tmp_path)  # тот же репозиторий, другая папка
    assert gigaam.CTCBackend._cpu_files()[-1] == "ctc-e2e/model.int8.onnx"
    row = next(r for r in catalog.rows(tmp_path) if r["key"] == "gigaam-v4-ctc")
    assert row["downloaded"] and row["mb"] == 0  # на диске – 5 КБ
    assert row["full"] == catalog.get("gigaam-v4-ctc").mb  # вся модель – для «скачано / из скольких»
    catalog.delete("gigaam-v4-ctc", tmp_path)
    assert not (root / "ctc-e2e").exists() and root.exists()


def test_whisper_downloaded_by_its_cache_folder(tmp_path):
    snap = tmp_path / "models--Systran--faster-whisper-small" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    assert not catalog.downloaded("whisper-small", tmp_path)
    (snap / "model.bin").write_bytes(b"x")
    assert catalog.downloaded("whisper-small", tmp_path)
    assert catalog.folder("whisper-large-v3-turbo", tmp_path).name == "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"


def test_openvino_cache_listed_only_when_present(tmp_path):
    assert all(r["key"] != catalog.OV_CACHE for r in catalog.rows(tmp_path))
    (tmp_path / catalog.OV_CACHE).mkdir()
    assert any(r["key"] == catalog.OV_CACHE for r in catalog.rows(tmp_path))


def test_delete_refuses_outside_models_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "folder", lambda key, d: tmp_path.parent)
    with pytest.raises(ValueError):
        catalog.delete("whisper-small", tmp_path)
