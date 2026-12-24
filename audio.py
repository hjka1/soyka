"""Звук через ffmpeg: дорожка для распознавания (wav 16 кГц моно), длина записи, сведение дорожек
диктофона.

Запись диктофона с микрофоном и звуком компьютера – .m4a с тремя дорожками: общая (её играют плееры
и берёт ffmpeg по умолчанию), микрофон, звук компьютера. Дорожки помечены handler_name soyka-mix,
soyka-mic, soyka-sys (в записях до переименования программы – sayso-…): по ним распознавание знает,
кто говорил в микрофон. ffmpeg и ffprobe ищутся здесь и только здесь (exe): рядом с программой – в папке ffmpeg\\
(или ffmpeg\\bin, как в архиве gyan.dev) или в самой папке программы (так их положит сборка .exe),
иначе – в PATH.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

import places
from errors import SoykaError

INSTALL = "установите его (winget install Gyan.FFmpeg) и перезапустите программу"


class AudioError(SoykaError):
    """ffmpeg не найден или не справился; текст – для человека, с объяснением самого ffmpeg."""


class Cancelled(Exception):
    """ffmpeg прерван: нажали «Стоп»."""


def exe(name: str) -> str | None:
    """Путь к ffmpeg или ffprobe; None – нет ни рядом с программой, ни в PATH."""
    file = f"{name}.exe" if os.name == "nt" else name
    for d in (places.APP / "ffmpeg", places.APP / "ffmpeg" / "bin", places.APP):  # рядом с программой, не с данными
        if (d / file).is_file():
            return str(d / file)
    return shutil.which(name)


def _run(name: str, args: list[str], timeout: float | None = None,
         cancel: Callable[[], bool] | None = None) -> subprocess.CompletedProcess:
    path = exe(name)
    if not path:
        raise AudioError(f"{name} не найден: {INSTALL}")
    try:
        if cancel:
            return _cancellable([path, *args], cancel)
        return subprocess.run([path, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=places.NO_WINDOW)
    except OSError as e:  # нашёлся, но не запускается: испорчен, заблокирован антивирусом
        raise AudioError(f"{name} не запустился ({path}): {e}") from e


def _cancellable(cmd: list[str], cancel: Callable[[], bool]) -> subprocess.CompletedProcess:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", creationflags=places.NO_WINDOW)
    while True:
        try:
            out, err = p.communicate(timeout=0.2)
            return subprocess.CompletedProcess(cmd, p.returncode, out, err)
        except subprocess.TimeoutExpired:
            if cancel():
                p.kill()
                p.communicate()
                raise Cancelled from None


def _why(r: subprocess.CompletedProcess, last_line: bool = True) -> str:
    err = r.stderr.strip()
    if not err:
        return f"код {r.returncode}"
    return err.splitlines()[-1] if last_line else err[-300:]


TRACK = "soyka-"  # метка дорожек диктофона: soyka-mix, soyka-mic, soyka-sys
OLD_TRACK = "sayso-"  # прежнее имя программы: такими помечены записи до 24.12.2026


def to_wav(src: Path, dst: Path, track: int | None = None, cancel: Callable[[], bool] | None = None) -> None:
    """Звук записи (любой формат, и видео) -> wav 16 кГц моно. track – номер звуковой дорожки
    (tracks()); без него – дорожка, которую ffmpeg выберет сам (у записи диктофона – общая).
    cancel() вернула True – ffmpeg прерывается, Cancelled."""
    pick = ["-map", f"0:a:{track}"] if track is not None else []
    r = _run("ffmpeg", ["-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *pick,
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)], cancel=cancel)
    if r.returncode:
        raise AudioError(f"ffmpeg не смог прочитать звук из {src.name}: {_why(r)}")


def to_m4a(src: Path, dst: Path) -> None:
    """Звук записи (любой формат, и видео) -> .m4a (AAC) для плеера окна; каналы не сводятся."""
    r = _run("ffmpeg", ["-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                        "-vn", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4", str(dst)])
    if r.returncode:
        raise AudioError(f"ffmpeg не смог прочитать звук из {src.name}: {_why(r)}")


def read(src: Path):
    """Звук записи в память: (отсчёты float32, частота 16000)."""
    import soundfile as sf

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        to_wav(src, wav)
        return sf.read(str(wav), dtype="float32")


def duration(path: Path) -> float | None:
    """Длина записи в секундах; None – не узнать (не медиа, нет ffprobe)."""
    try:
        r = _run("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                 timeout=30)
        return float(r.stdout.strip()) if not r.returncode else None
    except (AudioError, OSError, subprocess.SubprocessError, ValueError):
        return None


def shape(wav: Path) -> str:
    """Рисунок громкости для полосы хода (rust/src/audio.rs, shape): до 400 столбиков на всю запись, высота – знак 0–z.
    Столбик – средняя громкость своих кусочков по 25 мс, пауза – ноль; тихо и громко – по этой записи."""
    import numpy as np
    import soundfile as sf

    db = []
    with sf.SoundFile(str(wav)) as f:
        frame = f.samplerate // 40
        for part in f.blocks(frame * 2400, dtype="float32"):  # по минуте: часы звука целиком в память не нужны
            x = np.pad(part, (0, -len(part) % frame)).reshape(-1, frame)
            db.append(10 * np.log10((x ** 2).mean(1) + 1e-10))
    if not db:
        return ""
    db = np.concatenate(db)
    loud = max(float(np.percentile(db, 95)), -50.0)  # тише – не речь, а тишина в микрофоне
    quiet = min(max(float(np.percentile(db, 10)), loud - 45), loud - 25)
    high = np.clip((db - quiet) / (loud - quiet), 0, 1)
    return "".join(np.base_repr(round(float(p.mean()) * 35), 36).lower() for p in np.array_split(high, min(400, len(high))))


def tracks(path: Path) -> dict[str, int]:
    """Дорожки записи диктофона: {"mix": 0, "mic": 1, "sys": 2}; {} – обычная запись или не узнать."""
    try:
        r = _run("ffprobe", ["-v", "error", "-select_streams", "a", "-show_entries", "stream_tags=handler_name",
                             "-of", "csv=p=0", str(path)], timeout=30)
    except (AudioError, OSError, subprocess.SubprocessError):
        return {}
    if r.returncode:
        return {}
    names = [line.strip() for line in r.stdout.splitlines()]
    out = {n[len(TRACK):]: i for i, n in enumerate(names) if n.startswith((TRACK, OLD_TRACK))}  # длина одна
    return out if {"mix", "mic", "sys"} <= set(out) else {}


def mix(parts: list[Path], out: Path, names: list[str] | None = None) -> None:
    """Дорожки -> .m4a (AAC). Источники складываются без ослабления, пики срезает лимитер.
    names (mic, sys) – сохранить и сами дорожки, помеченными, после общей (запись с двух источников)."""
    args = ["-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for p in parts:
        args += ["-i", str(p)]
    if len(parts) > 1:
        pads = "".join(f"[{i}:a]" for i in range(len(parts))) if names else ""  # дорожки нужны и сами
        args += ["-filter_complex", f"{pads}amix=inputs={len(parts)}:duration=longest:normalize=0,alimiter=limit=0.97"
                 + ("[mix]" if names else "")]
    if names and len(parts) > 1:
        args += ["-map", "[mix]"]
        for i in range(len(parts)):
            args += ["-map", f"{i}:a"]
        args += ["-ac", "1", "-c:a", "aac", "-b:a:0", "96k", "-metadata:s:a:0", f"handler_name={TRACK}mix",
                 "-disposition:a:0", "default"]
        for i, n in enumerate(names, 1):
            args += [f"-b:a:{i}", "64k", f"-metadata:s:a:{i}", f"handler_name={TRACK}{n}", f"-disposition:a:{i}", "0"]
        args += [str(out)]
    else:
        args += ["-ac", "1", "-c:a", "aac", "-b:a", "96k", str(out)]
    r = _run("ffmpeg", args)
    if r.returncode:
        raise AudioError(f"ffmpeg не собрал запись: {_why(r, last_line=False)}")
