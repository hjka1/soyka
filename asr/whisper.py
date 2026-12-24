"""Whisper через faster-whisper (CTranslate2).

Запись режется на куски тем же детектором речи, что и для GigaAM (asr/chunks.py), каждый кусок
распознаётся отдельно со своим VAD faster-whisper выключенным. Встроенный VAD faster-whisper на
записях встреч выкидывал до половины речи: на тестовой встрече текст начинался с 33-й секунды,
хотя говорили с первой. Заодно обе модели получают одни и те же куски, сравнение честное.
"""
from __future__ import annotations

import re
from pathlib import Path

import status
from errors import SoykaError
from .base import THREADS, Backend, Segment, Word, default_models
from .devices import full_speed, thread_ids


def convert(seg) -> Segment:
    """Фраза faster-whisper -> общий формат."""
    return Segment(seg.start, seg.end, seg.text.strip(),
                   [Word(w.start, w.end, w.word) for w in (seg.words or [])])


SIZE = "medium"  # размер по умолчанию
FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]  # как у faster_whisper.download_model


CUDA_TYPES = ("int8_float16", "float16", "int8_float32", "float32")  # на NVIDIA: первый, который карта умеет


def cuda_type() -> str:
    """Точность вычислений на NVIDIA. На RTX 50 (Blackwell) CTranslate2 int8 не даёт – там float16."""
    import ctranslate2

    have = ctranslate2.get_supported_compute_types("cuda")
    return next((t for t in CUDA_TYPES if t in have), "default")


# NVIDIA не завелась из-за библиотеки: (что сказать, модель). Второе обращение к CTranslate2 после такой
# ошибки повисает навсегда внутри самой библиотеки, и прервать его нечем. Поэтому до перезапуска программы
# видеокарту больше не трогаем, а модель держим: её выгрузка тоже обращается к карте.
_broken: tuple[str, object] | None = None


class WhisperBackend(Backend):
    name = "whisper"
    title = "Whisper (faster-whisper)"
    devices = ("cpu", "cuda")
    one_build = True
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
            raise SoykaError(f"Нет такого размера Whisper: {size}. Есть: {', '.join(_MODELS)}")
        return _MODELS[size]

    @classmethod
    def folder(cls, models_dir: Path, model: str | None = None) -> Path:
        return models_dir / ("models--" + cls.repo(model).replace("/", "--"))

    @classmethod
    def downloaded(cls, models_dir: Path, model: str | None = None) -> bool:
        return any(cls.folder(models_dir, model).glob("snapshots/*/model.bin"))

    @classmethod
    def fetch_files(cls, models_dir: Path, model: str | None = None) -> None:
        """Файлы сборки из Hugging Face в models/ (как их кладёт faster-whisper); проценты – в status."""
        import huggingface_hub

        size = model or SIZE
        status.say(f"Скачивание Whisper {size} в {models_dir}...")
        name, got = f"Whisper {size}", [0, 0]
        try:
            huggingface_hub.snapshot_download(cls.repo(size), cache_dir=str(models_dir), allow_patterns=FILES,
                                              tqdm_class=_counter(name, got))
        except Exception:
            status.check()  # отменили: загрузчик сообщает об этом своей ошибкой
            raise
        status.check()
        if got[1]:
            status.bar(name, got[1], got[1])

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        super().__init__(device, models_dir, model or SIZE, threads)
        from faster_whisper import WhisperModel
        from faster_whisper.utils import _MODELS

        if models_dir and self.model in _MODELS and not self.downloaded(models_dir, self.model):
            self.fetch_files(models_dir, self.model)  # сам faster-whisper качает молча, без процентов
        if device == "cuda" and _broken:
            raise SoykaError(_broken[0])
        status.say(f"Загрузка модели {self.model} в память...")
        compute = "int8"
        if device == "cuda":
            from . import cudalibs

            cudalibs.load(models_dir or default_models())
            compute = cuda_type()
        before = thread_ids()
        self.whisper = WhisperModel(self.model, device=device, compute_type=compute, cpu_threads=threads,
                                    download_root=str(models_dir) if models_dir else None)
        self._threads = thread_ids() - before  # свои потоки; остальные – с первым куском (recognize)
        self._all_threads = False
        if device == "cuda":
            self._try_card()

    def _try_card(self) -> None:
        """Секунда тишины через видеокарту: cuBLAS CTranslate2 ищет только при первом вычислении. Лучше
        узнать об ошибке здесь, один раз и до начала очереди, чем на каждой записи."""
        global _broken
        import numpy as np

        try:
            list(self.whisper.transcribe(np.zeros(16000, dtype=np.float32), language="ru", beam_size=1,
                                         temperature=0.0, vad_filter=False)[0])
        except RuntimeError as e:
            text = f"Whisper не запустился на видеокарте NVIDIA: {e}. "
            if "not found" in str(e) or "cannot be loaded" in str(e):
                text += ("Скачайте NVIDIA cuBLAS (Настройки → Модели) и перезапустите программу "
                         "или выберите устройство «Процессор»")
                _broken = text, self.whisper
            else:
                text += "Выберите устройство «Процессор» или модель поменьше"
            raise SoykaError(text) from e

    def start(self, lang: str | None = None) -> None:
        self.language = None if lang == "auto" else lang  # без языка он определяется один раз, по первому куску

    def recognize(self, samples, lang: str, words: bool) -> list[Segment]:
        before = None if self._all_threads else thread_ids()
        segments, info = self.whisper.transcribe(
            samples,
            language=self.language,
            beam_size=5,
            vad_filter=False,  # кусок уже вырезан по речи, см. начало файла
            condition_on_previous_text=False,  # меньше «зацикливаний»
            word_timestamps=words,
        )
        out = [convert(seg) for seg in segments]
        if before is not None:  # потоки Whisper появляются с первым вычислением: теперь они все есть. Только
            # свои: между загрузкой и первым куском мог загрузиться GigaAM текста на ходу, ему это во вред
            full_speed(self._threads | (thread_ids() - before))
            self._all_threads = True
        self.language = self.language or info.language
        return out


def _counter(name: str, got: list[int]):
    """Класс «полоски» для huggingface_hub: ничего не рисует, байты сборки отдаёт в status.bar,
    got – [скачано, всего]. Байтов у загрузчика две полоски: из сети и записанные на диск;
    считаются вторые (у старых версий она одна). Всего растёт по мере того, как узнаются размеры
    файлов, поэтому 100% – только в конце, от fetch_files."""
    from tqdm.auto import tqdm

    cancelled = status.cancelling()  # update приходит из потоков загрузчика

    class Counter(tqdm):
        def __init__(self, *args, **kwargs):
            self._bytes = kwargs.get("unit") == "B" and not str(kwargs.get("desc", "")).startswith("Downloading bytes")
            self._done = kwargs.get("initial") or 0
            super().__init__(*args, **{**kwargs, "disable": True})

        def update(self, n=1):
            if self._bytes and n:
                self._done += n
                got[:] = int(self._done), int(self.total or 0)
                if cancelled and cancelled():  # исключение hf_xet проглотил бы и докачал файл до конца
                    _abort()
                    raise status.Cancelled
                if got[0] < got[1]:
                    status.bar(name, *got)

    return Counter


def _abort() -> None:
    try:
        from huggingface_hub.utils._xet import abort_xet_session
    except ImportError:  # другая версия: отмена сработает после текущего файла
        return
    abort_xet_session()
