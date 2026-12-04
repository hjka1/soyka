"""Whisper через faster-whisper (CTranslate2). Настройки те же, что были в transcribe.py."""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

from .base import Backend, Segment, Word


def convert(seg) -> Segment:
    """Фраза faster-whisper -> общий формат."""
    return Segment(seg.start, seg.end, seg.text.strip(),
                   [Word(w.start, w.end, w.word) for w in (seg.words or [])])


class WhisperBackend(Backend):
    name = "whisper"
    title = "Whisper (faster-whisper)"
    devices = ("cpu", "cuda")

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None):
        super().__init__(device, models_dir, model or "medium")
        from faster_whisper import WhisperModel

        print(f"Загрузка модели {self.model}... (первый раз она скачивается)")
        compute = "int8" if device == "cpu" else "int8_float16"
        self.whisper = WhisperModel(self.model, device=device, compute_type=compute,
                                    download_root=str(models_dir) if models_dir else None)

    def transcribe(self, wav: Path, lang: str, words: bool) -> tuple[Iterator[Segment], float]:
        segments, info = self.whisper.transcribe(
            str(wav),
            language=lang,
            beam_size=5,
            vad_filter=True,
            condition_on_previous_text=False,  # меньше «зацикливаний» на длинных записях
            word_timestamps=words,
        )
        return (convert(s) for s in segments), info.duration
