"""Нарезка длинной записи на куски по паузам и сборка слов обратно во фразы.

GigaAM распознаёт за раз не больше 30 секунд. Детектор речи (Silero VAD из sherpa-onnx)
находит, где говорят; соседние куски речи склеиваются в отрезки до MAX_CHUNK секунд,
границы проходят по паузам, а не посреди слова. Время слов потом сдвигается на начало отрезка.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

import numpy as np

import status
from .base import Segment, Word

SR = 16000
MAX_CHUNK = 25.0  # с запасом до предела модели в 30 с: к отрезку добавляются поля по PAD
MIN_CHUNK = 10.0  # короче отрезок режется, только если длинной паузы дальше нет
PAD = 0.3
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
VAD_SHA256 = "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"  # файл в релизе может смениться
SENTENCE_END = (".", "?", "!", "…")


def vad_model(models_dir: Path) -> Path:
    path = models_dir / "vad" / "silero_vad.onnx"
    if not path.exists():
        status.say(f"Скачивание детектора речи Silero VAD (0,6 МБ) в {path}...")
        from .download import download

        download(VAD_URL, path, VAD_SHA256,
                 mismatch="Если повторится, файл в релизе sherpa-onnx заменили: нужна новая версия sayso "
                          "(VAD_SHA256 в asr/chunks.py)")
        status.clear()
    return path


def speech_spans(samples: np.ndarray, model: Path, tick: Callable[[float], None] | None = None
                 ) -> list[tuple[float, float]]:
    """Где в записи речь: [(начало, конец)] в секундах. Куски длиннее 20 с VAD режет сам.
    tick(доля) – примерно на каждую минуту записи; исключение из него прерывает поиск."""
    import sherpa_onnx

    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(model)
    cfg.silero_vad.min_silence_duration = 0.3
    cfg.silero_vad.min_speech_duration = 0.1  # короткое «да» между паузами не должно пропасть
    cfg.silero_vad.max_speech_duration = 20.0
    cfg.sample_rate = SR
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
    win = cfg.silero_vad.window_size
    spans = []

    def drain():
        while not vad.empty():
            seg = vad.front
            spans.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
            vad.pop()

    for n, i in enumerate(range(0, len(samples), win)):
        if tick and n % 2000 == 0:
            tick(i / len(samples))
        vad.accept_waveform(samples[i:i + win])
        drain()
    vad.flush()
    drain()
    return spans


def group(spans: list[tuple[float, float]], total: float, max_len: float = MAX_CHUNK,
          pad: float = PAD, min_len: float = MIN_CHUNK) -> list[tuple[float, float]]:
    """Склеить соседние куски речи в отрезки не длиннее max_len (+ поля pad с каждой стороны,
    но не дальше середины паузы до соседа). Слишком длинный кусок делится поровну.

    Граница отрезка ставится по самой длинной паузе среди тех, что дают отрезок от min_len
    до max_len секунд: на короткой паузе посреди фразы модель ставит лишнюю точку."""
    parts = []
    for s, e in spans:
        n = max(1, math.ceil((e - s) / max_len))
        step = (e - s) / n
        parts += [(s + k * step, s + (k + 1) * step) for k in range(n)]
    merged: list[list[float]] = []
    i = 0
    while i < len(parts):
        start = parts[i][0]
        last = i  # последний кусок, который ещё помещается в отрезок
        while last + 1 < len(parts) and parts[last + 1][1] - start <= max_len:
            last += 1
        if last == len(parts) - 1:
            j = last
        else:
            fits = [j for j in range(i, last + 1) if parts[j][1] - start >= min_len] or list(range(i, last + 1))
            j = max(fits, key=lambda j: (parts[j + 1][0] - parts[j][1], j))  # самая длинная пауза после куска j
        merged.append([start, parts[j][1]])
        i = j + 1
    out = []
    for i, (s, e) in enumerate(merged):
        lo = max(0.0, s - pad, (merged[i - 1][1] + s) / 2 if i else 0.0)
        hi = min(total, e + pad, (e + merged[i + 1][0]) / 2 if i + 1 < len(merged) else total)
        out.append((lo, hi))
    return out


def to_segments(words: list[Word], max_gap: float = 1.0, max_len: float = 20.0) -> list[Segment]:
    """Слова -> фразы для .txt и .srt: конец предложения, пауза дольше max_gap или фраза
    длиннее max_len секунд начинают новую фразу."""
    segs: list[Segment] = []
    cur: list[Word] = []

    def flush():
        if cur:
            segs.append(Segment(cur[0].start, cur[-1].end, "".join(w.text for w in cur).strip(), list(cur)))
            cur.clear()

    for w in words:
        if cur and (w.start - cur[-1].end > max_gap or w.end - cur[0].start > max_len):
            flush()
        cur.append(w)
        if w.text.rstrip().endswith(SENTENCE_END):
            flush()
    flush()
    return segs
