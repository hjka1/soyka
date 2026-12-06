"""Звук через ffmpeg: дорожка для распознавания (wav 16 кГц моно), длина записи, сведение дорожек
диктофона. ffmpeg и ffprobe ищутся здесь и только здесь (exe): рядом с программой – в папке ffmpeg\\
(или ffmpeg\\bin, как в архиве gyan.dev) или в самой папке программы (так их положит сборка .exe),
иначе – в PATH.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import places
from errors import SaysoError

INSTALL = "установите его (winget install Gyan.FFmpeg) и перезапустите программу"


class AudioError(SaysoError):
    """ffmpeg не найден или не справился; текст – для человека, с объяснением самого ffmpeg."""


def exe(name: str) -> str | None:
    """Путь к ffmpeg или ffprobe; None – нет ни рядом с программой, ни в PATH."""
    file = f"{name}.exe" if os.name == "nt" else name
    for d in (places.HOME / "ffmpeg", places.HOME / "ffmpeg" / "bin", places.HOME):
        if (d / file).is_file():
            return str(d / file)
    return shutil.which(name)


def _run(name: str, args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    path = exe(name)
    if not path:
        raise AudioError(f"{name} не найден: {INSTALL}")
    try:
        return subprocess.run([path, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=places.NO_WINDOW)
    except OSError as e:  # нашёлся, но не запускается: испорчен, заблокирован антивирусом
        raise AudioError(f"{name} не запустился ({path}): {e}") from e


def _why(r: subprocess.CompletedProcess, last_line: bool = True) -> str:
    err = r.stderr.strip()
    if not err:
        return f"код {r.returncode}"
    return err.splitlines()[-1] if last_line else err[-300:]


def to_wav(src: Path, dst: Path) -> None:
    """Звук записи (любой формат, и видео) -> wav 16 кГц моно."""
    r = _run("ffmpeg", ["-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)])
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


def mix(parts: list[Path], out: Path) -> None:
    """Дорожки -> один моно .m4a (AAC). Источники складываются без ослабления, пики срезает лимитер."""
    args = ["-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for p in parts:
        args += ["-i", str(p)]
    if len(parts) > 1:
        args += ["-filter_complex", f"amix=inputs={len(parts)}:duration=longest:normalize=0,alimiter=limit=0.97"]
    args += ["-ac", "1", "-c:a", "aac", "-b:a", "96k", str(out)]
    r = _run("ffmpeg", args)
    if r.returncode:
        raise AudioError(f"ffmpeg не собрал запись: {_why(r, last_line=False)}")
