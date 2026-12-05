"""Имена файлов результата: <запись>.<метка модели><вид>, рядом с записью.

Метка модели – ключ --asr (встреча.gigaam-v4-rnnt.txt), у Whisper с размером
(встреча.whisper-medium.txt): прогоны small и medium – разные результаты. Здесь же обратное:
по любому файлу результата узнать запись и модель. Шаблон «встреча.*» для этого не годится,
он захватывает и результаты записи «встреча.v2».

Старые результаты Whisper без метки (встреча.txt) переименовывает rename_whisper_results.py.
"""
from __future__ import annotations

import glob
import re
from dataclasses import dataclass
from pathlib import Path

import asr

TEXT, SRT = ".txt", ".srt"
SPEAKERS, PROSODY = ".speakers.txt", ".prosody.md"
PAGE, REVIEW, AUTO = ".review.html", ".review.json", ".auto.json"
PARTIAL = ".partial.json"  # место остановки распознавания, чтобы продолжить (pipeline.py)
# длинные раньше коротких: «.speakers.txt» тоже кончается на «.txt»
KINDS = (SPEAKERS, PROSODY, PAGE, REVIEW, AUTO, PARTIAL, TEXT, SRT)
WHISPER_TAG = re.compile(r"whisper-[\w-]+")


def tag(asr_name: str, model: str | None = None) -> str:
    """Метка модели в именах файлов: gigaam-v4-rnnt, whisper-medium."""
    return asr.backend_class(asr_name).tag(model)


def from_tag(t: str) -> tuple[str, str | None] | None:
    """Метка -> (ключ --asr, размер Whisper): whisper-small -> ("whisper", "small"); не метка – None."""
    if WHISPER_TAG.fullmatch(t):
        return "whisper", t[len("whisper-"):]
    return (t, None) if is_tag(t) else None


def is_tag(s: str) -> bool:
    return bool(WHISPER_TAG.fullmatch(s)) or (s in asr.names() and s != "whisper")


@dataclass(frozen=True)
class Result:
    """Результат одной модели для одной записи."""
    folder: Path
    stem: str  # имя записи без расширения
    tag: str

    @classmethod
    def of(cls, recording: Path, tag: str) -> Result:
        return cls(recording.parent, recording.stem, tag)

    @property
    def base(self) -> str:
        """встреча.gigaam-v4-rnnt: с этим именем страница правок сохраняет .review.json."""
        return f"{self.stem}.{self.tag}"

    def path(self, kind: str) -> Path:
        return self.folder / (self.base + kind)


def parse(path: Path) -> tuple[Result, str] | None:
    """Файл результата -> (результат, вид файла); None, если имя не по правилу."""
    for kind in KINDS:
        if path.name.endswith(kind):
            stem, dot, t = path.name[: -len(kind)].rpartition(".")
            return (Result(path.parent, stem, t), kind) if dot and stem and is_tag(t) else None
    return None


def find(folder: Path, stem: str, kind: str) -> list[Result]:
    """Результаты всех моделей записи stem, у которых есть файл вида kind."""
    out = []
    for p in sorted(folder.glob(f"{glob.escape(stem)}.*{kind}")):
        got = parse(p)
        if got and got[1] == kind and got[0].stem == stem:
            out.append(got[0])
    return out


def recording_stem(path: Path, data: dict | None = None) -> str:
    """Имя записи без расширения по файлу результата: из поля media его данных (.review.json,
    .auto.json), иначе из имени файла; имя не по правилу – без последнего вида файла."""
    if data and data.get("media"):
        return Path(data["media"]).stem
    parsed = parse(path)
    if parsed:
        return parsed[0].stem
    kind = next((k for k in KINDS if path.name.endswith(k)), path.suffix)
    return path.name[: -len(kind)] if kind else path.name
