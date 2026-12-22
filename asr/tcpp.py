"""GigaAM v4 RNN-T через transcribe.cpp (ggml): процессор и любая видеокарта с Vulkan – Intel, NVIDIA, AMD.

Та же модель, что gigaam-v4-rnnt в asr/gigaam.py, но другой движок и другой файл (GGUF, INT8), один на все
устройства. Пока стоит рядом с прежним, для проверки на разных видеокартах; результаты – в своей папке.
Замер на встрече 7 минут, i5-13500H с Iris Xe (2026-12-22): прежний движок на процессоре 24,5 с, этот на
процессоре 21,6 с, на видеокарте 13,7 с; ошибок столько же (WER 18,8, 18,6 и 18,7%), модель загружается за 0,5 с.

Библиотека – пакеты transcribe-cpp и transcribe-cpp-native (MIT), Vulkan уже внутри. Время она отдаёт
по токенам, слова собираются здесь.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np

import status
from errors import SaysoError
from . import chunks
from .base import THREADS, Backend, Segment, Word, default_models

REPO, REV = "handy-computer/gigaam-v4-e2e-rnnt-gguf", "442d9ac7b0e71f6db48ad8021600a51bf48509c8"
FILE = "gigaam-v4-e2e-rnnt-Q8_0.gguf"
SHA256 = "debd6179b9948beba5c60c0944285e577f732610dd50dee1233884e4b46e3e29"
MIN_SAMPLES = 400  # 25 мс, окно спектра: короче библиотека не принимает


def library():
    """Модуль transcribe_cpp; без технических сообщений библиотеки. SaysoError, если она не загрузилась."""
    try:
        import transcribe_cpp as tc
    except ImportError as e:
        raise SaysoError("не установлен transcribe.cpp: venv\\Scripts\\pip install -r requirements.txt") from e
    except (OSError, RuntimeError) as e:  # Windows не дала загрузить её dll или файлы повреждены
        raise SaysoError(f"transcribe.cpp не загрузился: {e}") from e
    tc.set_log_callback(None)
    return tc


def vulkan_card(devices: Iterable):
    """Видеокарта, на которой считать: дискретная важнее встроенной, из равных – та, где больше памяти.
    None – подходящей нет. Программные карты (device_type "cpu") не в счёт."""
    cards = [d for d in devices if d.kind == "vulkan" and d.device_type in ("gpu", "igpu")]
    return max(cards, key=lambda d: (d.device_type == "gpu", d.memory_total), default=None)


def token_words(tokens: Iterable[tuple[str, float, float]]) -> list[Word]:
    """[(токен, начало, конец)] -> слова: токен с пробелом (или «▁») в начале открывает новое слово.
    Конец слова – конец последнего токена с буквой или цифрой: знак препинания модель часто выдаёт уже в паузе."""
    groups: list[list[tuple[str, float, float]]] = []
    for text, start, end in tokens:
        text = text.replace("▁", " ")
        if not groups or text.startswith(" "):
            groups.append([])
        groups[-1].append((text, start, end))
    words = []
    for g in groups:
        text = "".join(t for t, _, _ in g).strip()
        if text:
            last = max((e for t, _, e in g if any(ch.isalnum() for ch in t)), default=g[-1][2])
            words.append(Word(g[0][1], last, " " + text))
    return words


class GGMLBackend(Backend):
    name = "gigaam-v4-rnnt-cpp"
    title = "GigaAM v4 (Vulkan)"
    devices = ("cpu", "vulkan")
    languages = ("auto", "ru", "en")  # как у GigaAM v4: русский и английский модель различает сама
    language_free = True
    one_build = True
    FOLDER = "gigaam-v4-cpp"

    @classmethod
    def folder(cls, models_dir: Path, model: str | None = None) -> Path:
        return models_dir / cls.FOLDER

    @classmethod
    def downloaded(cls, models_dir: Path, model: str | None = None) -> bool:
        return (cls.folder(models_dir) / FILE).exists()

    @classmethod
    def fetch_files(cls, models_dir: Path, model: str | None = None) -> None:
        from .download import download, hf_url

        dst = cls.folder(models_dir) / FILE
        if not dst.exists():
            status.say(f"Скачивание {cls.title} в {dst.parent} (один раз)...")
            download(hf_url(REPO, REV, FILE), dst, SHA256)

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        if model:
            raise SaysoError(f"Ключ --model только для Whisper, у {self.title} размер один")
        super().__init__(device, models_dir or default_models(), None, threads)
        tc = library()
        self.fetch_files(self.models_dir)
        status.say(f"Загрузка модели {self.title} в память...")
        card = vulkan_card(tc.backends()) if device == "vulkan" else None
        if device == "vulkan" and card is None:  # была при проверке устройства, теперь нет
            raise SaysoError("Видеокарта с Vulkan не найдена. Выберите устройство «Процессор»")
        self.error = tc.TranscribeError
        try:
            self.ggml = tc.Model(self.folder(self.models_dir) / FILE, **({"device": card} if card else {"backend": "cpu"}))
            self.session = self.ggml.session(n_threads=threads)
        except self.error as e:
            raise SaysoError(self._failed("не загрузилась", e)) from e

    def _failed(self, what: str, e: Exception) -> str:
        return f"{self.title}: модель {what} ({e})" + (
            ". Выберите устройство «Процессор»" if self.device != "cpu" else "")

    def recognize(self, samples: np.ndarray, lang: str, words: bool) -> list[Segment]:
        if len(samples) < MIN_SAMPLES:
            return []
        try:
            r = self.session.run(samples, timestamps="token")
        except self.error as e:
            raise SaysoError(self._failed("остановилась с ошибкой", e)) from e
        return chunks.to_segments(token_words((t.text, t.t0_ms / 1000, t.t1_ms / 1000) for t in r.tokens))
