"""Модели в окне: список для выбора, что скачано и сколько весит, «Скачать» и «Удалить».

Сами модели по-прежнему скачиваются при первой нужде (asr/, speakers.py); здесь – то же самое
заранее, по кнопке в настройках, и удаление папки модели, чтобы освободить место.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import asr


@dataclass(frozen=True)
class Model:
    key: str  # метка в именах результатов (results.tag): gigaam-v4-rnnt, whisper-medium
    asr: str  # ключ --asr
    size: str | None  # размер Whisper
    title: str
    note: str  # подсказка под выбором модели
    mb: int  # сколько скачивать для процессора, МБ (десятичные, как на Hugging Face)


MODELS = [
    Model("gigaam-v4-rnnt", "gigaam-v4-rnnt", None, "GigaAM v4 RNN-T", "Быстрая, по точности как Whisper medium", 255),
    Model("gigaam-v4-ctc", "gigaam-v4-ctc", None, "GigaAM v4 CTC", "Чуть медленнее RNN-T, точность та же", 243),
    Model("gigaam-ml-v2", "gigaam-ml-v2", None, "GigaAM Multilingual-v2", "Для других языков; вдвое медленнее", 811),
    Model("whisper-small", "whisper", "small", "Whisper small", "Втрое быстрее medium, ошибок заметно больше", 484),
    Model("whisper-medium", "whisper", "medium", "Whisper medium",
          "Лучше с латиницей и аббревиатурами, в 9 раз медленнее", 1530),
    Model("whisper-large-v3-turbo", "whisper", "large-v3-turbo", "Whisper large-v3-turbo",
          "Точнее medium, медленнее его; лучше с видеокартой NVIDIA", 1620),
    Model("whisper-large-v3", "whisper", "large-v3", "Whisper large-v3",
          "Самая точная Whisper, вдвое медленнее medium; лучше с видеокартой NVIDIA", 3090),
]
ROLES = "roles"  # модели разметки голосов (спикеры): сегментация и голосовые отпечатки
ROLES_TITLE = "pyannote segmentation 3.0 и TitaNet-small"  # кто когда говорит; голосовой отпечаток
ROLES_MB = 44
OV_CACHE = "openvino-cache"  # подготовленные для видеокарты Intel модели: удалить можно, соберутся заново
OPENVINO = "openvino"  # сам OpenVINO (asr/ovruntime.py): скачивается, как модель


def get(key: str) -> Model:
    for m in MODELS:
        if m.key == key:
            return m
    raise KeyError(key)


def _role_files(models_dir: Path) -> list[Path]:
    import speakers

    d = models_dir / "diar"
    return [d / speakers.SEG_DIR / "model.int8.onnx", d / "nemo_en_titanet_small.onnx"]


def folder(key: str, models_dir: Path) -> Path:
    if key == OPENVINO:
        from asr import ovruntime

        return ovruntime.folder(models_dir)
    if key == ROLES:
        return models_dir / "diar"
    if key == OV_CACHE:
        return models_dir / OV_CACHE
    m = get(key)
    return asr.backend_class(m.asr).folder(models_dir, m.size)


def downloaded(key: str, models_dir: Path) -> bool:
    if key == OPENVINO:
        from asr import ovruntime

        return ovruntime.installed(models_dir)
    if key == ROLES:
        return all(p.exists() for p in _role_files(models_dir))
    if key == OV_CACHE:
        return (models_dir / OV_CACHE).exists()
    m = get(key)
    return asr.backend_class(m.asr).downloaded(models_dir, m.size)


def disk_mb(path: Path) -> int:
    """Сколько занимает папка (ссылки кэша Hugging Face не считаются дважды)."""
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return round(total / 10 ** 6)


def rows(models_dir: Path, intel: bool = False) -> list[dict]:
    """Для настроек: скачана ли (для процессора), есть ли что удалить (хоть что-то в папке модели – например,
    только вариант для видеокарты) и сколько весит (на диске, а если пусто – сколько качать)."""
    def row(key: str, title: str, mb: int, group: str) -> dict:
        on_disk = disk_mb(folder(key, models_dir)) if folder(key, models_dir).exists() else 0
        have = downloaded(key, models_dir)
        return {"key": key, "title": title, "group": group, "downloaded": have, "present": have or on_disk > 0,
                "mb": on_disk if have or on_disk else mb}

    out = [row(m.key, m.title, m.mb, "asr") for m in MODELS]
    if intel:  # есть видеокарта Intel: OpenVINO для неё (стоящий в окружении – «скачан», удалять нечего)
        from asr import ovruntime

        mine = ovruntime.downloaded(models_dir)
        out.append({"key": OPENVINO, "title": "OpenVINO", "group": "asr", "tool": True,
                    "downloaded": ovruntime.installed(models_dir), "present": mine,
                    "pending": ovruntime.pending(models_dir),
                    "mb": disk_mb(ovruntime.folder(models_dir)) if mine else ovruntime.MB})
    cache = models_dir / OV_CACHE
    if cache.exists():
        out.append({"key": OV_CACHE, "title": "Кэш OpenVINO", "group": "asr",
                    "downloaded": True, "present": True, "mb": disk_mb(cache), "cache": True})
    out.append(row(ROLES, ROLES_TITLE, ROLES_MB, "roles"))
    return out


def fetch(key: str, models_dir: Path) -> None:
    if key == OPENVINO:
        from asr import ovruntime

        ovruntime.fetch(models_dir)
        return
    if key == ROLES:
        import speakers

        speakers.seg_model(models_dir)
        speakers.emb_model(models_dir)
        return
    m = get(key)
    asr.backend_class(m.asr).fetch_files(models_dir, m.size)


def delete(key: str, models_dir: Path) -> str | None:
    """Удалить папку модели. Только из папки моделей: чужое по ошибке не тронуть.
    Строка – удаление отложено (OpenVINO, загруженный программой), что сказать об этом."""
    if key == OPENVINO:
        from asr import ovruntime

        return ovruntime.delete(models_dir)
    d = folder(key, models_dir).resolve()
    if models_dir.resolve() not in d.parents:
        raise ValueError(f"{d} не в папке моделей")
    if d.exists():
        shutil.rmtree(d)
