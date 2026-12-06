"""Где лежат файлы программы и её данные.

- Файлы программы (review_template.html) – рядом с кодом, в .exe – внутри сборки, только чтение.
- Данные – в папке программы (рядом с кодом или с sayso.exe), так программа переносится одной
  папкой: models\\ (модели, скачиваются сами), voices\\ (профили голосов от apply_review),
  calibration\\ (журнал прогонов, пороги, замеры). Папку моделей можно перенести:
  settings.json в папке программы, {"models_dir": "D:/sayso-models"}; путь без диска считается
  от папки программы. Эту настройку будет менять окно.
- Записи диктофона – в «Документы\\Записи sayso», папку тоже можно сменить: {"recordings_dir": ...}.
- Очередь окна – queue.json в папке программы.
- Имя пользователя («Я») – {"me": "Имя"}: им подписывается микрофон; "" – спросили, но пропустил.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from errors import SaysoError

CODE = Path(__file__).resolve().parent  # в .exe (PyInstaller) – папка сборки
HOME = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else CODE
SETTINGS = "settings.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # ffmpeg и др. из окна – без чёрного окна консоли
PATHS = ("models_dir", "recordings_dir")  # настройки-папки: строка; путь без диска – от папки программы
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
        raise SaysoError(f"{p} не читается ({e}): исправьте или удалите его, тогда будут настройки по умолчанию")


def save_settings(**changes) -> None:
    """Изменить настройки; None убирает ключ (вернуть значение по умолчанию). Испорченный файл
    настроек при этом заменяется: окно должно уметь вернуть всё как было."""
    try:
        old = settings()
    except SaysoError:
        old = {}
    data = {**old, **changes}
    data = {k: v for k, v in data.items() if v is not None}
    (HOME / SETTINGS).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _folder(key: str, default: str | Path) -> Path:
    """Путь с диском (D:/sayso-models) – как есть, без диска – от папки программы, ~ – папка пользователя."""
    p = Path(settings().get(key) or default).expanduser()
    return p if p.is_absolute() else HOME / str(p).lstrip("\\/")


def default_model() -> str:
    """Метка модели по умолчанию (окно и transcribe.bat без --asr); пусто – встроенная (asr.DEFAULT)."""
    return settings().get("default_model") or ""


def me() -> str | None:
    """Имя пользователя («Я»); None – ещё не спрашивали, "" – не захотел называть."""
    return settings().get("me")


def models() -> Path:
    return _folder("models_dir", "models")


def recordings() -> Path:
    """Куда диктофон пишет записи."""
    return _folder("recordings_dir", Path.home() / "Documents" / "Записи sayso")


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


def resource(name: str) -> Path:
    return CODE / name
