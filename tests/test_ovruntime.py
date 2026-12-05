"""OpenVINO, скачиваемый как модель: имя колеса, папка, распаковка только openvino/, удаление."""
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from asr import ovruntime  # noqa: E402


def test_wheel_url_and_folder_follow_python_version(monkeypatch, tmp_path):
    monkeypatch.setattr(ovruntime, "_py", lambda: (3, 12))
    assert ovruntime.wheel() == "openvino-2026.5.0-23836-cp312-cp312-win_amd64.whl"
    assert ovruntime.url().endswith("/packages/cp312/o/openvino/" + ovruntime.wheel())
    assert ovruntime.folder(tmp_path) == tmp_path / "openvino" / "2026.5.0-cp312"
    monkeypatch.setattr(ovruntime, "_py", lambda: (3, 10))
    assert not ovruntime.can_download()


def test_fetch_unpacks_only_openvino_and_removes_the_wheel(monkeypatch, tmp_path):
    if not ovruntime.can_download():
        pytest.skip("колесо только для Windows x64")
    from asr import download as dl

    def fake(url, dst, sha256):
        assert url == ovruntime.url() and sha256 == ovruntime.SHA256[ovruntime._py()]
        with zipfile.ZipFile(dst, "w") as z:
            z.writestr("openvino/__init__.py", "")
            z.writestr("openvino/libs/x.dll", "x")
            z.writestr("openvino_telemetry/__init__.py", "")
            z.writestr("openvino-2026.5.0.dist-info/METADATA", "")
        return dst

    monkeypatch.setattr(dl, "download", fake)
    ovruntime.fetch(tmp_path)
    d = ovruntime.folder(tmp_path)
    assert ovruntime.downloaded(tmp_path) and (d / "openvino" / "libs" / "x.dll").exists()
    assert sorted(p.name for p in d.iterdir()) == ["openvino"]
    assert sorted(p.name for p in d.parent.iterdir()) == [d.name]  # колесо убрано
    ovruntime.fetch(tmp_path)  # повторно – поверх
    assert ovruntime.downloaded(tmp_path)


def _fake_download(d: Path) -> Path:
    (d / "openvino").mkdir(parents=True)
    (d / "openvino" / "__init__.py").write_text("")
    return d


def test_activate_appends_and_delete_removes(monkeypatch, tmp_path):
    d = _fake_download(ovruntime.folder(tmp_path))
    path = list(sys.path)
    monkeypatch.setattr(sys, "path", path)
    ovruntime.activate(tmp_path)
    assert path[-1] == str(d) and ovruntime.installed(tmp_path)
    assert ovruntime.delete(tmp_path) == ""
    assert not d.exists() and str(d) not in path


def test_other_models_folder_drops_the_old_copy(monkeypatch, tmp_path):
    old = _fake_download(ovruntime.folder(tmp_path / "a"))
    path = list(sys.path)
    monkeypatch.setattr(sys, "path", path)
    monkeypatch.setattr(ovruntime, "_added", set())
    monkeypatch.setattr(ovruntime, "in_environment", lambda: False)
    ovruntime.activate(tmp_path / "a")
    ovruntime.activate(tmp_path / "b")
    assert str(old) not in path and not ovruntime.installed(tmp_path / "b")


def test_delete_while_loaded_waits_for_the_next_start(monkeypatch, tmp_path):
    d = _fake_download(ovruntime.folder(tmp_path))

    class Mod:
        __file__ = str(d / "openvino" / "__init__.py")

    monkeypatch.setitem(sys.modules, "openvino", Mod)
    assert "следующем запуске" in ovruntime.delete(tmp_path)
    assert d.exists() and ovruntime.pending(tmp_path) and not ovruntime.downloaded(tmp_path)
    ovruntime.activate(tmp_path)  # в этой же программе – ещё загружен, не трогать
    assert d.exists()
    monkeypatch.delitem(sys.modules, "openvino")
    monkeypatch.setattr(sys, "path", list(sys.path))
    ovruntime.activate(tmp_path)  # следующий запуск
    assert not d.exists()


def test_fetch_clears_a_half_unpacked_leftover(monkeypatch, tmp_path):
    if not ovruntime.can_download():
        pytest.skip("колесо только для Windows x64")
    from asr import download as dl

    left = ovruntime.folder(tmp_path).parent / "tmpabc"
    (left / "openvino").mkdir(parents=True)

    def fake(url, dst, sha256):
        with zipfile.ZipFile(dst, "w") as z:
            z.writestr("openvino/__init__.py", "")
        return dst

    monkeypatch.setattr(dl, "download", fake)
    ovruntime.fetch(tmp_path)
    assert not left.exists() and ovruntime.downloaded(tmp_path)
