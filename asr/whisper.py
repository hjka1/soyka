"""Whisper через faster-whisper (CTranslate2).

Запись режется на куски тем же детектором речи, что и для GigaAM (asr/chunks.py), каждый кусок
распознаётся отдельно со своим VAD faster-whisper выключенным. Встроенный VAD faster-whisper на
записях встреч выкидывал до половины речи: на тестовой встрече текст начинался с 33-й секунды,
хотя говорили с первой. Заодно обе модели получают одни и те же куски, сравнение честное.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator

from .base import MODELS, THREADS, Backend, Segment, Word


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

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        super().__init__(device, models_dir, model or SIZE, threads)
        from faster_whisper import WhisperModel

        print(f"Загрузка модели {self.model}... (первый раз она скачивается)")
        compute = "int8" if device == "cpu" else "int8_float16"
        self.whisper = WhisperModel(self.model, device=device, compute_type=compute, cpu_threads=threads,
                                    download_root=str(models_dir) if models_dir else None)

    def transcribe(self, wav: Path, lang: str, words: bool) -> tuple[Iterator[Segment], float]:
        import soundfile as sf

        from . import chunks

        samples, sr = sf.read(str(wav), dtype="float32")
        if sr != chunks.SR:
            raise ValueError(f"Ожидается 16 кГц, а в {wav} {sr} Гц")
        total = len(samples) / sr
        spans = chunks.group(chunks.speech_spans(samples, chunks.vad_model(self.models_dir or MODELS)), total)

        def run() -> Iterator[Segment]:
            language = lang
            for lo, hi in spans:
                segments, info = self.whisper.transcribe(
                    samples[int(lo * sr):int(hi * sr)],
                    language=language,
                    beam_size=5,
                    vad_filter=False,  # кусок уже вырезан по речи, см. начало файла
                    condition_on_previous_text=False,  # меньше «зацикливаний»
                    word_timestamps=words,
                )
                language = language or info.language  # язык определяется один раз, по первому куску
                for seg in segments:
                    yield shift(convert(seg), lo)

        return run(), total


def shift(seg: Segment, by: float) -> Segment:
    """Время куска -> время записи."""
    return Segment(seg.start + by, seg.end + by, seg.text, [Word(w.start + by, w.end + by, w.text) for w in seg.words])
