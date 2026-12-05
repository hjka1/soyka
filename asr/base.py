"""Общий формат распознавания: что любая модель отдаёт остальной программе.

Остальной код (роли, интонация, файлы) видит только Segment и Word и не знает, какая модель
их выдала. Время везде в секундах от начала записи.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


@dataclass
class Word:
    start: float
    end: float
    text: str  # с пробелом впереди, как у Whisper: текст фразы = "".join(слов)


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


# Потоков процессора на распознавание. Больше – не быстрее: на i5-13500H энкодер GigaAM на 8 потоках
# считал 7,6 с, на всех 16 – 13,8 с, Whisper 76 с против 123 с на 4 потоках по умолчанию
# (медленные E-ядра гибридных процессоров тормозят остальные потоки).
THREADS = 8
# папка моделей, если её не передали: models\ рядом с проектом, а не в текущей папке
MODELS = Path(__file__).resolve().parents[1] / "models"


class Backend:
    """Модель распознавания готовой записи.

    Наследник задаёт name (ключ --asr и суффикс файлов), title (для людей), devices
    (на чём умеет считать) и реализует transcribe. Модель загружается в __init__.
    """

    name = ""
    title = ""
    devices: tuple[str, ...] = ("cpu",)
    languages: tuple[str, ...] | None = None  # None: модель принимает любой код языка (Whisper)
    cuda_runtime = "onnxruntime"  # через что модель работает с NVIDIA: onnxruntime или ctranslate2

    @classmethod
    def check_lang(cls, lang: str) -> str:
        """Язык из --lang, приведённый к коду модели. Проверяется до загрузки модели."""
        if cls.languages is not None and lang not in cls.languages:
            raise SystemExit(f"{cls.title} не знает язык «{lang}». Есть: {', '.join(cls.languages)}")
        return lang

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        self.device = device
        self.models_dir = models_dir
        self.model = model
        self.threads = threads

    @classmethod
    def tag(cls, model: str | None = None) -> str:
        """Метка модели в именах файлов результата (см. results.py)."""
        return cls.name

    @property
    def label(self) -> str:
        """Как подписать модель в логе и в params результата: «whisper medium»."""
        return f"{self.name} {self.model}" if self.model else self.name

    def transcribe(self, wav: Path, lang: str, words: bool) -> tuple[Iterator[Segment], float]:
        """wav 16 кГц моно -> (фразы по мере готовности, длина записи в секундах).

        Фразы отдаются генератором, чтобы прогресс шёл по ходу распознавания.
        words=False разрешает не считать время слов, если без него быстрее.
        """
        raise NotImplementedError
