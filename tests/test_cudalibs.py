"""cuBLAS, скачиваемая как модель: распаковка двух библиотек, загрузка до модели, удаление; точность на NVIDIA."""
import sys
import types
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from asr import cudalibs, whisper  # noqa: E402
from errors import SoykaError  # noqa: E402


@pytest.fixture
def libs(tmp_path, monkeypatch):
    monkeypatch.setattr(cudalibs.sys, "platform", "win32")
    monkeypatch.setattr(cudalibs, "_loaded", {})
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    def download(url, dst, sha256):
        assert url == cudalibs.URL and sha256 == cudalibs.SHA256
        dst.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dst, "w") as z:
            for n in (*cudalibs.DLLS, "nvblas64_12.dll"):
                z.writestr(f"nvidia/cublas/bin/{n}", n)
        return dst
    import asr.download
    monkeypatch.setattr(asr.download, "download", download)
    return tmp_path


def test_fetch_keeps_only_two_libraries_and_removes_the_wheel(libs):
    assert not cudalibs.installed(libs)
    left = cudalibs.folder(libs).parent / "tmpabc"  # недораспакованное в прошлый раз
    left.mkdir(parents=True)
    cudalibs.fetch(libs)
    d = cudalibs.folder(libs)
    assert cudalibs.downloaded(libs) and sorted(p.name for p in d.iterdir()) == sorted(cudalibs.DLLS)
    assert [p.name for p in d.parent.iterdir()] == [cudalibs.VERSION]
    cudalibs.fetch(libs)  # повторно – поверх
    assert cudalibs.delete(libs) == "" and not cudalibs.installed(libs)


def test_cuda_installed_in_the_system_is_enough(libs):
    (libs / "bin").mkdir()
    (libs / "bin" / "cublas64_12.dll").write_text("")
    assert cudalibs.installed(libs) and not cudalibs.downloaded(libs)


def test_loaded_library_is_deleted_at_the_next_start(libs, monkeypatch):
    cudalibs.fetch(libs)
    seen = []
    monkeypatch.setattr(cudalibs.ctypes, "CDLL", lambda p: seen.append(Path(p).name) or p)
    cudalibs.load(libs)
    cudalibs.load(libs)
    assert seen == ["cublasLt64_12.dll", "cublas64_12.dll"]  # один раз, зависимость – первой
    assert "следующем запуске" in cudalibs.delete(libs) and cudalibs.pending(libs)
    cudalibs.clean(libs)
    assert cudalibs.folder(libs).exists()  # ещё загружена
    monkeypatch.setattr(cudalibs, "_loaded", {})  # следующий запуск
    cudalibs.clean(libs)
    assert not cudalibs.folder(libs).exists()


def test_broken_library_says_what_to_do(libs, monkeypatch):
    cudalibs.fetch(libs)

    def broken(p):
        raise OSError("не библиотека")
    monkeypatch.setattr(cudalibs.ctypes, "CDLL", broken)
    with pytest.raises(SoykaError, match="скачайте заново"):
        cudalibs.load(libs)


def test_rtx50_without_int8_gets_float16(monkeypatch):
    def card(types_):
        monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(
            get_supported_compute_types=lambda device: types_))
    card({"int8", "int8_float16", "float16", "float32"})
    assert whisper.cuda_type() == "int8_float16"  # RTX 4070
    card({"float16", "bfloat16", "float32"})
    assert whisper.cuda_type() == "float16"  # RTX 50: int8 в CTranslate2 для неё выключен


def test_card_is_tried_once_and_left_alone_after_a_missing_library(monkeypatch):
    """Второе обращение к CTranslate2 после такой ошибки повисает: до перезапуска – только сказать."""
    loads = []

    class Model:
        error = "Library cublas64_12.dll is not found or cannot be loaded"

        def __init__(self, *a, **kw):
            loads.append(kw["compute_type"])

        def transcribe(self, samples, **kw):
            raise RuntimeError(self.error)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", types.SimpleNamespace(_MODELS={}))
    monkeypatch.setattr(whisper, "_broken", None)
    monkeypatch.setattr(whisper, "cuda_type", lambda: "float16")
    monkeypatch.setattr(cudalibs, "load", lambda d: None)
    Model.error, missing = "CUDA out of memory", Model.error
    with pytest.raises(SoykaError, match="поменьше"):
        whisper.WhisperBackend("cuda", Path("m"), "medium")
    Model.error = missing  # не хватило памяти – пробовать снова можно
    for _ in range(2):
        with pytest.raises(SoykaError, match="перезапустите"):
            whisper.WhisperBackend("cuda", Path("m"), "medium")
    assert loads == ["float16", "float16"]
    whisper.WhisperBackend("cpu", Path("m"), "medium")  # на процессоре – как обычно
