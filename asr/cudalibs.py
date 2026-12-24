"""cuBLAS от NVIDIA: без неё Whisper (CTranslate2) видит видеокарту, но не считает на ней.

Библиотека большая (568 МБ), нужна только с NVIDIA и только Whisper, поэтому в программу не входит,
а скачивается кнопкой, как модели: в models/cublas/. Берётся колесо nvidia-cublas-cu12 с PyPI ровно
этой версии (той же CUDA 12.8, под которую собран CTranslate2), sha256 закреплён; из него – только две
библиотеки. cuDNN не нужен: CTranslate2 с 4.6.3 обходится без него. Если CUDA 12 установлена в
системе (cublas64_12.dll есть в PATH), берётся она.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import status
from errors import SoykaError

VERSION = "12.8.4.1"
WHEEL = f"nvidia_cublas_cu12-{VERSION}-py3-none-win_amd64.whl"
URL = f"https://files.pythonhosted.org/packages/py3/n/nvidia-cublas-cu12/{WHEEL}"
SHA256 = "47e9b82132fa8d2b4944e708049229601448aaad7e6f296f630f2d1a32de35af"
MB = 568  # колесо; распакованные библиотеки – около 770 МБ
DLLS = ("cublasLt64_12.dll", "cublas64_12.dll")  # по порядку загрузки: вторая зависит от первой
PENDING = ".delete"  # метка в папке: удалить при следующем запуске (загруженные библиотеки не удаляются)
_loaded: dict[str, list] = {}  # папка -> загруженные из неё библиотеки


def folder(models_dir: Path) -> Path:
    return models_dir / "cublas" / VERSION


def downloaded(models_dir: Path) -> bool:
    d = folder(models_dir)
    return all((d / n).exists() for n in DLLS) and not (d / PENDING).exists()


def pending(models_dir: Path) -> bool:
    """Удалится при следующем запуске."""
    return (folder(models_dir) / PENDING).exists()


def in_system() -> bool:
    """Есть ли в PATH библиотека установленной CUDA 12 (и Linux, где её ставят сами)."""
    if sys.platform != "win32":
        return True
    return any(p and (Path(p) / DLLS[-1]).exists() for p in os.environ.get("PATH", "").split(os.pathsep))


def installed(models_dir: Path) -> bool:
    return downloaded(models_dir) or in_system()


def clean(models_dir: Path) -> None:
    """Доделать удаление, отложенное до перезапуска."""
    d = folder(models_dir)
    if (d / PENDING).exists() and str(d) not in _loaded:
        shutil.rmtree(d, ignore_errors=True)


def load(models_dir: Path) -> None:
    """Загрузить скачанные библиотеки до модели: CTranslate2 ищет cuBLAS по имени и возьмёт уже загруженную."""
    d = folder(models_dir)
    if str(d) in _loaded or not downloaded(models_dir):
        return  # уже загружены; не скачаны – CTranslate2 найдёт системные
    try:
        _loaded[str(d)] = [ctypes.CDLL(str(d / n)) for n in DLLS]
    except OSError as e:
        raise SoykaError(f"cuBLAS не загрузилась ({e}): удалите её в Настройки → Модели и скачайте заново")


def fetch(models_dir: Path) -> None:
    """Скачать колесо (докачка, sha256), распаковать две библиотеки во временную папку и переложить на место."""
    if sys.platform != "win32":
        raise SoykaError("cuBLAS скачивается только для Windows; на Linux установите CUDA 12")
    from .download import download

    dst = folder(models_dir)
    if str(dst) in _loaded:
        raise RuntimeError("cuBLAS загружена программой: скачайте её заново после перезапуска")
    dst.parent.mkdir(parents=True, exist_ok=True)
    for old in dst.parent.glob("tmp*"):  # недораспакованное: окно закрыли посреди распаковки
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    status.say(f"Скачивание NVIDIA cuBLAS {VERSION} ({MB} МБ) в {dst.parent}...")
    whl = download(URL, dst.parent / WHEEL, SHA256)
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp, zipfile.ZipFile(whl) as z:
        ready = Path(tmp) / "ready"
        ready.mkdir()
        for n in DLLS:
            with z.open(f"nvidia/cublas/bin/{n}") as src, open(ready / n, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 22)
        if dst.exists():
            shutil.rmtree(dst)
        ready.rename(dst)
    whl.unlink()


def delete(models_dir: Path) -> str:
    """Удалить скачанную. Загруженную в эту программу Windows не даёт удалить: папка помечается и
    удаляется при следующем запуске; возвращает, что сказать об этом ("" – удалена сразу)."""
    d = folder(models_dir)
    if str(d) in _loaded:
        (d / PENDING).write_text("", encoding="utf-8")
        return "cuBLAS удалится при следующем запуске программы"
    if d.exists():
        shutil.rmtree(d)
    return ""
