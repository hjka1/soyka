"""OpenVINO для встроенной видеокарты Intel скачивается, как модели: в models/openvino/, а не через pip.

Так он ставится и в собранной программе (там pip нет), не трогает пакеты, которые программа уже
загрузила, и удаляется кнопкой. Это колесо openvino с PyPI ровно этой версии, sha256 закреплены
ниже; из него распаковывается только сам openvino (без openvino-telemetry: он нужен лишь
инструментам конвертации). Если openvino стоит в окружении (pip install -r requirements-intel.txt),
берётся тот.
"""
from __future__ import annotations

import importlib.machinery
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import status
from errors import SoykaError

VERSION, BUILD = "2026.5.0", "23836"
MB = 87  # колесо; распакованный – около 250 МБ
SHA256 = {  # Windows x64, по версии Python
    (3, 11): "cd08d30cc1838dbec03bd5c541a6d5edbf4f6b7ca1b5334b507d101de7ef2049",
    (3, 12): "230875c405c223e425bf979db09637f37e44cefe2897f5909c75a1a07b6a5c36",
    (3, 13): "c1880df70f8ed3cd03b7daf5f6e5c7c7b4cc88f087fc6c0578111c43d35bdaa1",
    (3, 14): "3ea7a6ef158bd7205dde05b6db69ecd6674b0f11632e73bbc0cdd0c9e26e4b93",
}


PENDING = ".delete"  # метка в папке: удалить при следующем запуске (загруженные библиотеки не удаляются)
_added: set[str] = set()  # наши папки в sys.path


def _py() -> tuple[int, int]:
    return sys.version_info[:2]


def wheel() -> str:
    v = "%d%d" % _py()
    return f"openvino-{VERSION}-{BUILD}-cp{v}-cp{v}-win_amd64.whl"


def url() -> str:
    v = "%d%d" % _py()
    return f"https://files.pythonhosted.org/packages/cp{v}/o/openvino/{wheel()}"


def can_download() -> bool:
    import platform

    return sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64") and _py() in SHA256


def folder(models_dir: Path) -> Path:
    """Своя папка на версию Python: колесо собрано под неё."""
    return models_dir / "openvino" / f"{VERSION}-cp{'%d%d' % _py()}"


def _loaded_from(d: Path) -> bool:
    mod = sys.modules.get("openvino")
    return mod is not None and str(d) in str(getattr(mod, "__file__", ""))


def activate(models_dir: Path) -> None:
    """Скачанный OpenVINO – в sys.path (в конец: стоящий в окружении главнее). Папка прежней
    папки моделей оттуда убирается; удаление, отложенное до перезапуска, делается здесь."""
    d = folder(models_dir)
    if (d / PENDING).exists() and not _loaded_from(d):
        shutil.rmtree(d, ignore_errors=True)
    for p in list(_added):
        if p != str(d):
            _added.discard(p)
            if p in sys.path:
                sys.path.remove(p)
    if (d / "openvino").is_dir() and str(d) not in sys.path:
        sys.path.append(str(d))
        _added.add(str(d))


def in_environment() -> bool:
    """Стоит ли openvino в окружении (pip), не считая скачанного. Без импорта."""
    path = [p for p in sys.path if p not in _added]
    return importlib.machinery.PathFinder.find_spec("openvino", path) is not None


def downloaded(models_dir: Path) -> bool:
    d = folder(models_dir)
    return (d / "openvino" / "__init__.py").exists() and not (d / PENDING).exists()


def pending(models_dir: Path) -> bool:
    """Удалится при следующем запуске."""
    return (folder(models_dir) / PENDING).exists()


def installed(models_dir: Path) -> bool:
    """Есть ли (в окружении или скачанный в эту папку моделей). Без импорта: проверка быстрая
    и не держит файлы скачанного, чтобы его можно было удалить."""
    return downloaded(models_dir) or in_environment()


def fetch(models_dir: Path) -> None:
    """Скачать колесо (докачка, sha256), распаковать openvino во временную папку и переложить на место."""
    if not can_download():
        raise SoykaError("OpenVINO скачивается для Windows x64 и Python 3.11–3.14; "
                         "иначе: venv\\Scripts\\pip install -r requirements-intel.txt")
    from .download import download

    dst = folder(models_dir)
    if _loaded_from(dst):
        raise RuntimeError("OpenVINO загружен программой: скачайте его заново после перезапуска")
    dst.parent.mkdir(parents=True, exist_ok=True)
    for old in dst.parent.glob("tmp*"):  # недораспакованное: окно закрыли посреди распаковки
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    status.say(f"Скачивание OpenVINO {VERSION} ({MB} МБ) в {dst.parent}...")
    whl = download(url(), dst.parent / wheel(), SHA256[_py()])
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp, zipfile.ZipFile(whl) as z:
        for m in z.namelist():
            if m.startswith("openvino/"):
                z.extract(m, tmp)
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir()
        Path(tmp, "openvino").rename(dst / "openvino")
    whl.unlink()


def delete(models_dir: Path) -> str:
    """Удалить скачанный. Загруженный в эту программу держит свои библиотеки: тогда папка помечается
    и удаляется при следующем запуске; возвращает, что сказать об этом ("" – удалён сразу)."""
    d = folder(models_dir)
    if _loaded_from(d):
        (d / PENDING).write_text("", encoding="utf-8")
        return "OpenVINO удалится при следующем запуске программы"
    if d.exists():
        shutil.rmtree(d)
    _added.discard(str(d))
    if str(d) in sys.path:
        sys.path.remove(str(d))
    return ""
