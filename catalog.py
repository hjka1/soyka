"""Каталог моделей: всё, что программа знает о модели, кроме самого распознавания (оно в asr/).

- Карточка модели (Model): ключ, название, сколько качать, скорость относительно GigaAM v4 RNN-T
  (оценка времени, estimate.py), показывать ли в окне. Языки и устройства – у класса модели в asr/.
- fit_options: настройки очереди под выбранную модель (устройство, язык) – одно правило для окна
  и для модели по умолчанию.
- missing: чего не хватает для запуска при этих настройках (модель, OpenVINO или cuBLAS, модели разметки
  голоса) – «Старт» не идёт, окно показывает, что скачать.
- Настройки → Модели: что скачано и сколько весит, «Скачать» и «Удалить» (rows, fetch, delete).
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import asr
from errors import SaysoError


@dataclass(frozen=True)
class Model:
    key: str  # метка в именах результатов (results.tag): gigaam-v4-rnnt, whisper-medium
    asr: str  # ключ --asr
    size: str | None  # размер Whisper
    title: str
    mb: int  # сколько скачивать для процессора, МБ (десятичные, как на Hugging Face)
    speed: float  # время текста относительно GigaAM v4 RNN-T на том же устройстве (оценка времени)
    window: bool = True  # в окне; tiny и base – только командной строкой


# скорость: 7 минут встречи, процессор, 8 потоков – RNN-T 84 с, CTC 94, ml-v2 172, Whisper medium 782;
# остальные размеры Whisper не мерили – прикидка по числу слоёв
MODELS = [
    Model("gigaam-v4-rnnt", "gigaam-v4-rnnt", None, "GigaAM v4 RNN-T", 255, 1.0),
    Model("gigaam-v4-rnnt-cpp", "gigaam-v4-rnnt-cpp", None, "GigaAM v4 (Vulkan)", 255, 0.88),  # замер в asr/tcpp.py
    Model("gigaam-v4-ctc", "gigaam-v4-ctc", None, "GigaAM v4 CTC", 243, 1.12),
    Model("gigaam-ml-v2", "gigaam-ml-v2", None, "GigaAM Multilingual-v2", 811, 2.05),
    Model("whisper-small", "whisper", "small", "Whisper small", 484, 3.5),
    Model("whisper-medium", "whisper", "medium", "Whisper medium", 1530, 9.3),
    Model("whisper-large-v3-turbo", "whisper", "large-v3-turbo", "Whisper large-v3-turbo", 1620, 12.0),
    Model("whisper-large-v3", "whisper", "large-v3", "Whisper large-v3", 3090, 18.0),
    Model("whisper-tiny", "whisper", "tiny", "Whisper tiny", 75, 1.0, window=False),
    Model("whisper-base", "whisper", "base", "Whisper base", 145, 1.5, window=False),
]
ROLES = "roles"  # модели разметки голосов (спикеры): сегментация и голосовые отпечатки
ROLES_TITLE = "pyannote segmentation 3.0 и TitaNet-small"  # кто когда говорит; голосовой отпечаток
ROLES_MB = 44
OV_CACHE = "openvino-cache"  # подготовленные для видеокарты Intel модели: удалить можно, соберутся заново
OPENVINO = "openvino"  # сам OpenVINO (asr/ovruntime.py): скачивается, как модель
CUBLAS = "cublas"  # библиотека NVIDIA для Whisper (asr/cudalibs.py): так же


def runtime(key: str):
    """Модуль библиотеки для видеокарты, которая скачивается, как модель; None – это не она."""
    if key == OPENVINO:
        from asr import ovruntime
        return ovruntime
    if key == CUBLAS:
        from asr import cudalibs
        return cudalibs
    return None


def get(key: str) -> Model:
    for m in MODELS:
        if m.key == key:
            return m
    raise KeyError(key)


def window_models() -> list[Model]:
    return [m for m in MODELS if m.window]


def speed(key: str) -> float | None:
    """Скорость модели относительно GigaAM v4 RNN-T; None – модели нет в каталоге."""
    m = next((m for m in MODELS if m.key == key), None)
    return m.speed if m else None


def key_of(opts) -> str:
    """Ключ модели очереди (asr и размер Whisper из настроек)."""
    import results

    return results.tag(opts.asr, opts.model)


def fit_options(key: str, opts, usable: Iterable[str] | None = None) -> dict:
    """Настройки очереди под модель key. Устройство – прежнее, если модель на нём работает (и, когда
    известно, usable – оно есть на этой машине или его можно доставить), иначе процессор. Язык –
    «Автоматически» у моделей, которым язык не задаётся; прежний, если модель его знает; иначе её
    первый. Прежний язык модели без языка – тоже «Автоматически» (его и видно в окне)."""
    m = get(key)
    cls = asr.backend_class(m.asr)
    devices = [d for d in cls.devices if usable is None or d in usable]
    try:
        was_free = asr.backend_class(opts.asr).language_free
    except SaysoError:
        was_free = False
    cur = "auto" if was_free else opts.lang
    lang = "auto" if cls.language_free else cur if cls.languages is None or cur in cls.languages else cls.languages[0]
    return {"asr": m.asr, "model": m.size, "device": opts.device if opts.device in devices else "cpu", "lang": lang}


def missing(opts, models_dir: Path) -> list[dict]:
    """Чего не хватает, чтобы начать: [{key – строка в Настройки → Модели, field – где в окне сказать
    (model, device, speakers), what – что скачать, title – то же для сообщения «Старт»}]."""
    out = []
    key = key_of(opts)
    m = next((m for m in MODELS if m.key == key), None)
    # прежняя GigaAM на видеокарте берёт свою сборку и докачивает её сама при запуске (кнопка качает сборку
    # для процессора); у Whisper и transcribe.cpp файлы одни на все устройства. Модель не из окна (Whisper tiny, base) скачать
    # в окне негде – её скачает сам запуск
    if m and m.window and (opts.device == "cpu" or asr.backend_class(m.asr).one_build) and not downloaded(key, models_dir):
        out.append({"key": key, "field": "model", "what": "модель", "title": f"модель {m.title}", "mb": m.mb})
    for device, lib, title in (("intel", OPENVINO, "OpenVINO"), ("cuda", CUBLAS, "NVIDIA cuBLAS")):
        if opts.device == device and not downloaded(lib, models_dir):
            out.append({"key": lib, "field": "device", "what": title, "title": title, "mb": runtime(lib).MB})
    if opts.speakers and not downloaded(ROLES, models_dir):
        out.append({"key": ROLES, "field": "speakers", "what": "модели разметки голоса", "title": "модели разметки голоса",
                    "mb": ROLES_MB})
    return out


def _role_files(models_dir: Path) -> list[Path]:
    import speakers

    d = models_dir / "diar"
    return [d / speakers.SEG_DIR / "model.int8.onnx", d / "nemo_en_titanet_small.onnx"]


def folder(key: str, models_dir: Path) -> Path:
    if runtime(key):
        return runtime(key).folder(models_dir)
    if key == ROLES:
        return models_dir / "diar"
    if key == OV_CACHE:
        return models_dir / OV_CACHE
    m = get(key)
    return asr.backend_class(m.asr).folder(models_dir, m.size)


def downloaded(key: str, models_dir: Path) -> bool:
    if runtime(key):
        return runtime(key).installed(models_dir)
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


def rows(models_dir: Path, intel: bool = False, nvidia: bool = False) -> list[dict]:
    """Для настроек: скачана ли (для процессора), есть ли что удалить (хоть что-то в папке модели – например,
    только вариант для видеокарты) и сколько весит (на диске, а если пусто – сколько качать); full – вся модель:
    у недокачанной видно, сколько из скольких."""
    def row(key: str, title: str, mb: int, group: str) -> dict:
        on_disk = disk_mb(folder(key, models_dir)) if folder(key, models_dir).exists() else 0
        have = downloaded(key, models_dir)
        return {"key": key, "title": title, "group": group, "downloaded": have, "present": have or on_disk > 0,
                "mb": on_disk if have or on_disk else mb, "full": mb}

    out = [row(m.key, m.title, m.mb, "asr") for m in window_models()]
    # библиотеки – к видеокарте, которая есть (стоящая в системе или окружении – «скачана», удалять нечего)
    for lib, title, card in ((OPENVINO, "OpenVINO", intel), (CUBLAS, "NVIDIA cuBLAS", nvidia)):
        if card:
            rt = runtime(lib)
            mine = rt.downloaded(models_dir)
            out.append({"key": lib, "title": title, "group": "asr", "tool": True,
                        "downloaded": rt.installed(models_dir), "present": mine, "pending": rt.pending(models_dir),
                        "mb": disk_mb(rt.folder(models_dir)) if mine else rt.MB, "full": rt.MB})
    cache = models_dir / OV_CACHE
    if cache.exists():
        out.append({"key": OV_CACHE, "title": "Кэш OpenVINO", "group": "asr",
                    "downloaded": True, "present": True, "mb": disk_mb(cache), "cache": True})
    out.append(row(ROLES, ROLES_TITLE, ROLES_MB, "roles"))
    return out


def progress_base(key: str, models_dir: Path) -> tuple[int, int]:
    """(байт уже на диске, байт всего) – чтобы показать долю скачанного. Недокачанное (.part) не в счёт:
    его докачка сообщает сама."""
    lib = runtime(key)
    mb = lib.MB if lib else ROLES_MB if key == ROLES else get(key).mb if key != OV_CACHE else 0
    if lib or (key not in (ROLES, OV_CACHE) and get(key).asr == "whisper"):  # одним файлом; у Whisper байты считает загрузчик
        return 0, mb * 10 ** 6
    d, had = folder(key, models_dir), 0
    for p in d.rglob("*") if d.exists() else ():
        if p.is_file() and p.suffix != ".part":
            had += p.stat().st_size
    return min(had, mb * 10 ** 6), mb * 10 ** 6


def fetch(key: str, models_dir: Path) -> None:
    if runtime(key):
        runtime(key).fetch(models_dir)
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
    Строка – удаление отложено (OpenVINO или cuBLAS загружены программой), что сказать об этом."""
    if runtime(key):
        return runtime(key).delete(models_dir)
    d = folder(key, models_dir).resolve()
    if models_dir.resolve() not in d.parents:
        raise ValueError(f"{d} не в папке моделей")
    if d.exists():
        shutil.rmtree(d)
