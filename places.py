"""Где лежат файлы программы и её данные.

- Файлы программы (ui\\) – рядом с кодом, в .exe – внутри сборки, только чтение. ffmpeg ищется рядом
  с программой (APP: папка кода или soyka.exe).
- Данные (HOME): settings.json, queue.json, models\\ (модели, скачиваются сами), voices\\ (голоса людей),
  calibration\\ (журнал прогонов, замеры). Из исходников – папка кода. У soyka.exe – папка пользователя
  %LOCALAPPDATA%\\soyka: так программа работает и из Program Files без прав администратора; рядом с
  soyka.exe лежит settings.json или portable.txt – данные рядом с ним (переносная, одной папкой).
  Папку моделей можно перенести: {"models_dir": "D:/soyka-models"} в settings.json (окно: Настройки);
  путь без диска считается от папки данных.
- Записи диктофона – в «Документы\\Записи Soyka», папку тоже можно сменить: {"recordings_dir": ...}.
- Имя пользователя («Я») – {"me": "Имя"}: им подписывается микрофон; "" – спросили, но пропустил.
- Вид окна – {"theme": "auto"|"light"|"dark", "lang": "ru"|"en", "calm": true – меньше движения, "glass": false – без стекла}.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from errors import SoykaError

SETTINGS = "settings.json"
PORTABLE = "portable.txt"  # рядом с soyka.exe: данные – рядом с ним


def data_home(frozen: bool, app: Path, local: str | None) -> Path:
    """Папка данных: из исходников – папка кода; soyka.exe – %LOCALAPPDATA%\\soyka, если не переносная."""
    if not frozen or (app / SETTINGS).exists() or (app / PORTABLE).exists():
        return app
    return Path(local or Path.home() / "AppData" / "Local") / "soyka"


CODE = Path(__file__).resolve().parent  # файлы программы; в .exe (PyInstaller) – папка сборки
FROZEN = bool(getattr(sys, "frozen", False))
APP = Path(sys.executable).resolve().parent if FROZEN else CODE  # где лежит soyka.exe (или код)
HOME = data_home(FROZEN, APP, os.environ.get("LOCALAPPDATA"))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # ffmpeg и др. из окна – без чёрного окна консоли
PATHS = ("models_dir", "recordings_dir")  # настройки-папки: строка; путь без диска – от папки данных
STRINGS = (*PATHS, "default_model", "me")  # default_model – метка модели: gigaam-v4-rnnt, whisper-medium


def settings() -> dict:
    p = HOME / SETTINGS
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        if not isinstance(data, dict):
            raise ValueError("ожидается {\"models_dir\": \"путь\"}")
        bad = [k for k in STRINGS if not isinstance(data.get(k, ""), str)]
        if bad:
            raise ValueError(f"{bad[0]} должен быть строкой-путём")
        return data
    except (OSError, ValueError) as e:
        raise SoykaError(f"{p} не читается ({e}): исправьте или удалите его, тогда будут настройки по умолчанию")


def save_settings(**changes) -> None:
    """Изменить настройки; None убирает ключ (вернуть значение по умолчанию). Испорченный файл
    настроек при этом заменяется: окно должно уметь вернуть всё как было. Окно сохраняет из разных
    потоков: по одному, и файл подменяется целиком – чтение посреди записи не примет его за испорченный."""
    with _saving:
        try:
            old = settings()
        except SoykaError:
            old = {}
        data = {**old, **changes}
        data = {k: v for k, v in data.items() if v is not None}
        HOME.mkdir(parents=True, exist_ok=True)
        tmp = HOME / (SETTINGS + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, HOME / SETTINGS)


_saving = threading.Lock()


def _folder(key: str, default: str | Path) -> Path:
    """Путь с диском (D:/soyka-models) – как есть, без диска – от папки данных, ~ – папка пользователя."""
    p = Path(settings().get(key) or default).expanduser()
    return p if p.is_absolute() else HOME / str(p).lstrip("\\/")


def default_model() -> str:
    """Метка модели по умолчанию (окно и transcribe.bat без --asr); пусто – встроенная (asr.DEFAULT)."""
    return settings().get("default_model") or ""


LOOK = {"theme": ("auto", "light", "dark"), "lang": ("ru", "en"), "calm": (False, True), "glass": (True, False)}  # первое – по умолчанию


def look() -> dict:
    """Вид окна: тема, язык, меньше движения, стекло. Непонятное значение или испорченный файл – по умолчанию:
    из-за вида окно не должно не открыться."""
    try:
        s = settings()
    except SoykaError:
        s = {}
    return {k: s[k] if s.get(k) in v and type(s.get(k)) is type(v[0]) else v[0] for k, v in LOOK.items()}


def word(ru: str, en: str) -> str:
    """Слово на языке программы – для имён, что попадают в расшифровки, и окон Windows. Надписи и сообщения
    переводит страница (ui/en.js)."""
    return en if look()["lang"] == "en" else ru


def me() -> str | None:
    """Имя пользователя («Я»); None – ещё не спрашивали, "" – не захотел называть."""
    return settings().get("me")


def models() -> Path:
    return _folder("models_dir", "models")


def recordings() -> Path:
    """Куда диктофон пишет записи."""
    return _folder("recordings_dir", Path.home() / "Documents" / "Записи Soyka")


def queue() -> Path:
    """Очередь окна: записи, их участники и общие настройки."""
    return HOME / "queue.json"


def voices() -> Path:
    return HOME / "voices"


def calibration() -> Path:
    return HOME / "calibration"


def runs() -> Path:
    """Журнал прогонов этой машины: по нему оценивается время следующего прогона."""
    return calibration() / "runs.jsonl"


def recognized() -> Path:
    """Сколько распознано: строка на каждую готовую запись (счётчик в окне, totals.py)."""
    return calibration() / "recognized.jsonl"


def resource(name: str) -> Path:
    return CODE / name
