"""Где лежат файлы программы и её данные.

- Файлы программы (review_template.html) – рядом с кодом, в .exe – внутри сборки, только чтение.
- Данные – в папке программы (рядом с кодом или с sayso.exe), так программа переносится одной
  папкой: models\\ (модели, скачиваются сами), voices\\ (профили голосов от apply_review),
  calibration\\ (журнал прогонов, пороги, замеры). Папку моделей можно перенести:
  settings.json в папке программы, {"models_dir": "D:/sayso-models"}; путь без диска считается
  от папки программы. Эту настройку будет менять окно.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent  # в .exe (PyInstaller) – папка сборки
HOME = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else CODE
SETTINGS = "settings.json"


def settings() -> dict:
    p = HOME / SETTINGS
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        if not isinstance(data, dict) or not isinstance(data.get("models_dir", ""), str):
            raise ValueError("ожидается {\"models_dir\": \"путь\"}")
        return data
    except (OSError, ValueError) as e:
        raise SystemExit(f"{p} не читается ({e}): исправьте или удалите его, тогда будут настройки по умолчанию")


def save_settings(**changes) -> None:
    """Изменить настройки; None убирает ключ (вернуть значение по умолчанию). Испорченный файл
    настроек при этом заменяется: окно должно уметь вернуть всё как было."""
    try:
        old = settings()
    except SystemExit:
        old = {}
    data = {**old, **changes}
    data = {k: v for k, v in data.items() if v is not None}
    (HOME / SETTINGS).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def models() -> Path:
    """Путь с диском (D:/sayso-models) – как есть, без диска – от папки программы, ~ – папка пользователя."""
    p = Path(settings().get("models_dir") or "models").expanduser()
    return p if p.is_absolute() else HOME / str(p).lstrip("\\/")


def voices() -> Path:
    return HOME / "voices"


def calibration() -> Path:
    return HOME / "calibration"


def runs() -> Path:
    """Журнал прогонов этой машины: по нему оценивается время следующего прогона."""
    return calibration() / "runs.jsonl"


def resource(name: str) -> Path:
    return CODE / name
