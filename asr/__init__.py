"""Модели распознавания речи за одним интерфейсом (asr.base.Backend).

Новая модель = новый файл в этой папке + строка в BACKENDS. Модуль модели импортируется
только при выборе, поэтому тяжёлые библиотеки одной модели не нужны для другой.
"""
from __future__ import annotations

import importlib
from pathlib import Path

from .base import THREADS, Backend, Segment, Word

# ключ --asr -> (модуль в asr/, класс)
BACKENDS: dict[str, tuple[str, str]] = {
    "whisper": ("whisper", "WhisperBackend"),
    "gigaam-v4-rnnt": ("gigaam", "RNNTBackend"),
    "gigaam-v4-ctc": ("gigaam", "CTCBackend"),
    "gigaam-ml-v2": ("gigaam", "MultilingualBackend"),
}
DEFAULT = "gigaam-v4-rnnt"  # по точности наравне с Whisper medium, в 9 раз быстрее (calibration/bench.md)
# модель, у которой результаты без суффикса: так они назывались до появления выбора моделей.
# Не путать с DEFAULT: если по умолчанию станет другая модель, имена старых файлов не поменяются.
PLAIN = "whisper"


def names() -> list[str]:
    return list(BACKENDS)


def backend_class(name: str) -> type[Backend]:
    if name not in BACKENDS:
        raise SystemExit(f"Нет модели распознавания «{name}». Есть: {', '.join(BACKENDS)}")
    module, cls = BACKENDS[name]
    return getattr(importlib.import_module(f".{module}", __name__), cls)


def create(name: str, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
           lang: str | None = None, threads: int = THREADS) -> Backend:
    """Проверить устройство и язык (до скачивания и загрузки модели) и загрузить модель."""
    cls = backend_class(name)
    if lang is not None:
        cls.check_lang(lang)
    if device not in cls.devices:
        raise SystemExit(f"{cls.title} не работает на «{device}». Можно: {', '.join(cls.devices)}")
    if device != "cpu":  # есть ли оно на этой машине – до скачивания и загрузки модели
        from . import devices

        dev = devices.intel_gpu() if device == devices.INTEL else devices.nvidia_gpu(cls.cuda_runtime)
        if not dev.ok:
            raise SystemExit(f"{dev.title} недоступна: {dev.why}")
        if dev.note:
            print(f"{dev.title}: {dev.note}")
    return cls(device=device, models_dir=models_dir, model=model, threads=threads)


def out_stem(src: Path, name: str) -> Path:
    """Основа имён результатов. У Whisper прежняя (встреча.txt), у остальных моделей
    с суффиксом (встреча.gigaam-v4-ctc.txt), чтобы прогоны разных моделей не затирали друг друга."""
    return src.with_name(src.stem if name == PLAIN else f"{src.stem}.{name}")


__all__ = ["THREADS", "Backend", "Segment", "Word", "BACKENDS", "DEFAULT", "PLAIN", "names", "backend_class", "create", "out_stem"]
