"""Whisper через faster-whisper (CTranslate2).

Запись режется на куски тем же детектором речи, что и для GigaAM (asr/chunks.py), каждый кусок
распознаётся отдельно со своим VAD faster-whisper выключенным. Встроенный VAD faster-whisper на
записях встреч выкидывал до половины речи: на тестовой встрече текст начинался с 33-й секунды,
хотя говорили с первой. Заодно обе модели получают одни и те же куски, сравнение честное.
"""
from __future__ import annotations

import re
from pathlib import Path

from errors import SaysoError
from .base import THREADS, Backend, Segment, Word


def convert(seg) -> Segment:
    """Фраза faster-whisper -> общий формат."""
    return Segment(seg.start, seg.end, seg.text.strip(),
                   [Word(w.start, w.end, w.word) for w in (seg.words or [])])


SIZE = "medium"  # размер по умолчанию


class WhisperBackend(Backend):
    name = "whisper"
    title = "Whisper (faster-whisper)"
    devices = ("cpu", "cuda")
    cuda_runtime = "ctranslate2"

    @classmethod
    def tag(cls, model: str | None = None) -> str:
        """whisper-medium; --model может быть и папкой модели – берётся её имя, только буквы, цифры и «-»."""
        size = re.sub(r"[^\w-]+", "-", Path(model or SIZE).resolve().name.lower()).strip("-") or "model"
        return f"whisper-{size}"

    @staticmethod
    def repo(size: str | None = None) -> str:
        """Репозиторий сборки размера на Hugging Face (так его кладёт faster-whisper в models/)."""
        from faster_whisper.utils import _MODELS

        size = size or SIZE
        if size not in _MODELS:
            raise SaysoError(f"Нет такого размера Whisper: {size}. Есть: {', '.join(_MODELS)}")
        return _MODELS[size]

    @classmethod
    def folder(cls, models_dir: Path, model: str | None = None) -> Path:
        return models_dir / ("models--" + cls.repo(model).replace("/", "--"))

    @classmethod
    def downloaded(cls, models_dir: Path, model: str | None = None) -> bool:
        return any(cls.folder(models_dir, model).glob("snapshots/*/model.bin"))

    @classmethod
    def fetch_files(cls, models_dir: Path, model: str | None = None) -> None:
        from faster_whisper import download_model

        print(f"Скачивание Whisper {model or SIZE} в {models_dir}...")
        download_model(model or SIZE, cache_dir=str(models_dir))

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        super().__init__(device, models_dir, model or SIZE, threads)
        from faster_whisper import WhisperModel

        print(f"Загрузка модели {self.model}... (первый раз она скачивается)")
        compute = "int8" if device == "cpu" else "int8_float16"
        self.whisper = WhisperModel(self.model, device=device, compute_type=compute, cpu_threads=threads,
                                    download_root=str(models_dir) if models_dir else None)

    def start(self, lang: str | None = None) -> None:
        self.language = None if lang == "auto" else lang  # без языка он определяется один раз, по первому куску

    def recognize(self, samples, lang: str, words: bool) -> list[Segment]:
        segments, info = self.whisper.transcribe(
            samples,
            language=self.language,
            beam_size=5,
            vad_filter=False,  # кусок уже вырезан по речи, см. начало файла
            condition_on_previous_text=False,  # меньше «зацикливаний»
            word_timestamps=words,
        )
        out = [convert(seg) for seg in segments]
        self.language = self.language or info.language
        return out
