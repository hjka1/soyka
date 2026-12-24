"""Общий формат распознавания: что любая модель отдаёт остальной программе.

Остальной код (роли, файлы) видит только Segment и Word и не знает, какая модель
их выдала. Время везде в секундах от начала записи.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from errors import SoykaError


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
    src: str = ""  # источник записи диктофона ("mic", "sys"), если фраза взята из текста на ходу


@dataclass
class Chunk:
    """Распознанный кусок записи: номер, границы и фразы (время – от начала записи)."""
    index: int
    start: float
    end: float
    segments: list[Segment]


@dataclass
class Transcript:
    duration: float  # длина записи, с
    spans: list[tuple[float, float]]  # границы всех кусков: по ним прогон продолжается после паузы
    chunks: Iterator[Chunk]  # с первого запрошенного куска


# Потоков процессора на распознавание. Больше – не быстрее: на i5-13500H энкодер GigaAM на 8 потоках
# считал 7,6 с, на всех 16 – 13,8 с, Whisper 76 с против 123 с на 4 потоках по умолчанию
# (медленные E-ядра гибридных процессоров тормозят остальные потоки).
THREADS = 8


def default_models() -> Path:
    """Папка моделей, если её не передали: из настроек программы (places.py), не текущая папка."""
    import places

    return places.models()


class Backend:
    """Модель распознавания готовой записи.

    Наследник задаёт name (ключ --asr и суффикс файлов), title (для людей), devices
    (на чём умеет считать) и реализует transcribe. Модель загружается в __init__.
    """

    name = ""
    title = ""
    devices: tuple[str, ...] = ("cpu",)
    languages: tuple[str, ...] | None = None  # None: модель принимает любой код языка (Whisper)
    language_free = False  # язык модели не задаётся: распознаёт свои языки сама (GigaAM v4 – русский и английский)
    one_build = False  # файлы модели одни на все устройства; иначе сборку для видеокарты докачивает сам запуск
    cuda_runtime = "onnxruntime"  # через что модель работает с NVIDIA: onnxruntime или ctranslate2

    @classmethod
    def check_lang(cls, lang: str) -> str:
        """Язык из --lang, приведённый к коду модели. Проверяется до загрузки модели."""
        if cls.languages is not None and lang not in cls.languages:
            raise SoykaError(f"{cls.title} не знает язык «{lang}». Есть: {', '.join(cls.languages)}")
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

    # ---- файлы модели без её загрузки (окно: Настройки → Модели)
    @classmethod
    def folder(cls, models_dir: Path, model: str | None = None) -> Path:
        """Папка модели в models/: её и удаляет «Удалить»."""
        raise NotImplementedError

    @classmethod
    def downloaded(cls, models_dir: Path, model: str | None = None) -> bool:
        """Скачана ли модель для процессора."""
        raise NotImplementedError

    @classmethod
    def fetch_files(cls, models_dir: Path, model: str | None = None) -> None:
        """Скачать модель для процессора, не загружая её в память."""
        raise NotImplementedError

    @property
    def label(self) -> str:
        """Как подписать модель в логе и в params результата: «whisper medium»."""
        return f"{self.name} {self.model}" if self.model else self.name

    def transcribe(self, wav: Path, lang: str, words: bool, spans: list[tuple[float, float]] | None = None,
                   first: int = 0,
                   ready: Callable[[list[tuple[float, float]], int], list[Segment] | None] | None = None,
                   tick: Callable[[float], None] | None = None
                   ) -> Transcript:
        """wav 16 кГц моно -> куски по паузам (до 25 с, asr/chunks.py), распознанные по одному.

        Куски независимы, поэтому распознавание можно продолжить с любого: spans – границы кусков
        прошлого прогона (иначе их найдёт детектор речи), first – с какого куска начать.
        Куски отдаются генератором, чтобы прогресс шёл по ходу распознавания.
        words=False разрешает не считать время слов, если без него быстрее.
        ready(границы всех кусков, номер куска) – уже готовые фразы куска (время – от начала записи)
        или None: тогда кусок распознаётся (текст на ходу прослушал не всё).
        tick(доля) – ход поиска речи, до первого куска (на час записи – около 1,5 мин)."""
        import soundfile as sf

        from . import chunks

        lang = self.check_lang(lang)
        samples, sr = sf.read(str(wav), dtype="float32")
        if sr != chunks.SR:
            raise ValueError(f"Ожидается 16 кГц, а в {wav} {sr} Гц")
        total = len(samples) / sr
        if spans is None:
            vad = chunks.vad_model(self.models_dir or default_models())
            spans = chunks.group(chunks.speech_spans(samples, vad, tick), total)
        self.start(lang)

        def run() -> Iterator[Chunk]:
            for i in range(first, len(spans)):
                lo, hi = spans[i]
                got = ready(spans, i) if ready else None
                if got is not None:
                    yield Chunk(i, lo, hi, got)
                    continue
                segs = self.recognize(samples[int(lo * sr):int(hi * sr)], lang, words)
                yield Chunk(i, lo, hi, [shift(s, lo) for s in segs])

        return Transcript(total, list(spans), run())

    def start(self, lang: str | None = None) -> None:
        """Перед каждой записью (сбросить то, что модель помнит о прошлой)."""

    def recognize(self, samples, lang: str, words: bool) -> list[Segment]:
        """Кусок до 30 с (numpy float32, 16 кГц) -> фразы со временем от начала куска."""
        raise NotImplementedError


def shift(seg: Segment, by: float) -> Segment:
    """Время куска -> время записи."""
    return Segment(seg.start + by, seg.end + by, seg.text, [Word(w.start + by, w.end + by, w.text) for w in seg.words])
