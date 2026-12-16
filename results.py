r"""Где лежат запись и её результаты.

    Записи\
      Планёрка\                          папка записи: её имя = имя записи без расширения
        Планёрка.m4a
        служебные\                        файлы самой записи: ход распознавания, текст на ходу
          Планёрка.progress.txt, Планёрка.live.txt, Планёрка.live.json
        gigaam-v4-rnnt\                   папка модели: метка модели (results.tag)
          Планёрка – текст.txt, – субтитры.srt, – спикеры.txt
          служебные\                      файлы этого результата: автоматическая разметка, правки, место остановки
            Планёрка.auto.json, Планёрка.review.json, Планёрка.partial.json
        whisper-medium\ ...

Метка модели – ключ --asr, у Whisper с размером (whisper-small и whisper-medium – разные результаты).
Вид файла (TEXT, SPEAKERS...) – по-прежнему расширение из прежних имён: так его зовёт весь код.
Запись не в своей папке (файл, перетащенный из любой папки) копируется в неё: place().

Прежде всё лежало рядом с записью: встреча.gigaam-v4-rnnt.txt. parse_flat() разбирает такие имена –
для раскладки старых результатов (migrate_layout.py).
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import asr

TEXT, SRT = ".txt", ".srt"
SPEAKERS = ".speakers.txt"
PROSODY = ".prosody.md"  # «– интонация.md» старых версий: интонацию больше не считают, файл переносят и убирают вместе с записью
PAGE = ".review.html"  # «– правки.html» старых версий (страница правок для браузера): переносят и убирают, как PROSODY
REVIEW, AUTO = ".review.json", ".auto.json"
PARTIAL = ".partial.json"  # место остановки распознавания, чтобы продолжить (pipeline.py)
DRAFT = ".draft.json"  # несохранённые правки вкладки «Правки» (формат .review.json)
# длинные раньше коротких: «.speakers.txt» тоже кончается на «.txt»
KINDS = (SPEAKERS, PROSODY, PAGE, REVIEW, AUTO, PARTIAL, DRAFT, TEXT, SRT)
WHISPER_TAG = re.compile(r"whisper-[\w-]+")
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')  # нельзя в именах файлов Windows
RESERVED = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])(\..*)?",
                      re.IGNORECASE)  # имена устройств Windows

SERVICE_DIR = "служебные"
# результаты, которые читает человек: «<запись> – текст.txt»; остальное – в служебные
NAMES = {TEXT: " – текст.txt", SRT: " – субтитры.srt", SPEAKERS: " – спикеры.txt", PROSODY: " – интонация.md",
         PAGE: " – правки.html"}
SERVICE_KINDS = (REVIEW, AUTO, PARTIAL, DRAFT)
# файлы самой записи, не модели: в <папка записи>/служебные/<запись><вид>
PROGRESS, LIVE_TEXT, LIVE_DATA = ".progress.txt", ".live.txt", ".live.json"
RECORDING_FILES = (PROGRESS, LIVE_TEXT, LIVE_DATA)
LEGACY = (PROSODY, PAGE)  # файлы старых версий: новые спикеры или правки их убирают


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
    """Результат одной модели для одной записи. folder – папка записи."""
    folder: Path
    stem: str  # имя записи без расширения
    tag: str

    @classmethod
    def of(cls, recording: Path, tag: str) -> Result:
        return cls(recording.parent, recording.stem, tag)

    @property
    def base(self) -> str:
        """встреча.gigaam-v4-rnnt: заголовок расшифровки и имя результата на странице правок."""
        return f"{self.stem}.{self.tag}"

    @property
    def dir(self) -> Path:
        return self.folder / self.tag

    def path(self, kind: str) -> Path:
        if kind in NAMES:
            return self.dir / (self.stem + NAMES[kind])
        return self.dir / SERVICE_DIR / (self.stem + kind)


def recording_file(recording: Path, kind: str) -> Path:
    """Файл самой записи (PROGRESS, LIVE_TEXT, LIVE_DATA): <папка записи>/служебные/<запись><вид>."""
    return recording.parent / SERVICE_DIR / (recording.stem + kind)


def prepared(path: Path) -> Path:
    """Тот же путь, папки до него созданы: перед записью файла результата."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def parse(path: Path) -> tuple[Result, str] | None:
    """Файл результата -> (результат, вид файла); None, если он лежит не по правилу."""
    d = path.parent
    if d.name == SERVICE_DIR and is_tag(d.parent.name):
        for kind in SERVICE_KINDS:
            if path.name.endswith(kind) and len(path.name) > len(kind):
                return Result(d.parent.parent, path.name[: -len(kind)], d.parent.name), kind
        return None
    if is_tag(d.name):
        for kind, tail in NAMES.items():
            if path.name.endswith(tail) and len(path.name) > len(tail):
                return Result(d.parent, path.name[: -len(tail)], d.name), kind
    return None


def find(folder: Path, stem: str, kind: str) -> list[Result]:
    """Результаты всех моделей записи stem из папки записи folder, у которых есть файл вида kind."""
    try:
        dirs = sorted(p for p in folder.iterdir() if p.is_dir() and is_tag(p.name))
    except OSError:
        return []
    return [r for r in (Result(folder, stem, d.name) for d in dirs) if r.path(kind).exists()]


def parse_flat(path: Path) -> tuple[Result, str] | None:
    """Прежнее имя рядом с записью (встреча.gigaam-v4-rnnt.txt) -> (результат в новой раскладке, вид); иначе None.
    folder результата – папка, где запись будет лежать после раскладки: <папка>/<запись>."""
    for kind in KINDS:
        if path.name.endswith(kind):
            stem, dot, t = path.name[: -len(kind)].rpartition(".")
            return (Result(path.parent / stem, stem, t), kind) if dot and stem and is_tag(t) else None
    return None


def recording_stem(path: Path, data: dict | None = None) -> str:
    """Имя записи без расширения по файлу результата: из поля media его данных (.review.json,
    .auto.json), иначе из пути файла (новая раскладка или прежнее имя); иначе – без последнего вида файла."""
    if data and data.get("media"):
        return Path(data["media"]).stem
    parsed = parse(path) or parse_flat(path)
    if parsed:
        return parsed[0].stem
    kind = next((k for k in KINDS if path.name.endswith(k)), path.suffix)
    return path.name[: -len(kind)] if kind else path.name


# ---------------------------------------------------------------- запись в своей папке

def placed(recording: Path) -> bool:
    """Запись лежит в своей папке: папка называется как она (без расширения)."""
    return recording.parent.name.casefold() == recording.stem.casefold()


def _same(a: Path, b: Path) -> bool:
    """b – копия a (размер и время изменения: copy2 сохраняет время)."""
    try:
        sa, sb = a.stat(), b.stat()
    except OSError:
        return False
    return sa.st_size == sb.st_size and int(sa.st_mtime) == int(sb.st_mtime)


def home_of(recording: Path) -> Path:
    """Где будет лежать запись в своей папке, ничего не создавая: она сама, если уже в своей папке;
    иначе <папка>/<имя>/<имя.расш>, а занято другой записью – <имя> (2), (3)... Копия уже есть
    (и переименованная потом в окне) – она."""
    if placed(recording):
        return recording
    for n in range(1, 1000):
        stem = recording.stem if n == 1 else f"{recording.stem} ({n})"
        d = recording.parent / stem
        target = d / (stem + recording.suffix)
        if target.exists():
            if _same(recording, target):
                return target  # уже скопирована раньше
            continue
        try:
            other = [p for p in d.iterdir() if p.is_file() and p.stem.casefold() == stem.casefold()]
        except OSError:
            other = []
        if not other:  # папки нет или в ней нет записи с этим именем
            return _renamed_copy(recording) or target
    raise OSError(f"Не нашлось свободного имени папки для {recording.name}")


def _renamed_copy(recording: Path) -> Path | None:
    """Копия записи в своей папке рядом, переименованная потом в окне (встреча.m4a -> Планёрка\\Планёрка.m4a)."""
    try:
        size = recording.stat().st_size
        dirs = [d for d in recording.parent.iterdir() if d.is_dir()]
    except OSError:
        return None
    for d in dirs:
        p = d / (d.name + recording.suffix)
        try:
            if p.stat().st_size == size and _same(recording, p) and _ends(recording) == _ends(p):
                return p
        except OSError:
            continue
    return None


def _ends(p: Path, n: int = 1 << 16) -> bytes:
    """Начало и конец файла: копию из соседней папки (где имя уже другое) – не по одному размеру и времени."""
    with open(p, "rb") as f:
        head = f.read(n)
        f.seek(max(0, f.seek(0, os.SEEK_END) - n))
        return head + f.read(n)


def place(recording: Path) -> Path:
    """Запись в своей папке (см. home_of): файл из другого места копируется, сам он остаётся где был.
    -> путь записи в её папке."""
    target = home_of(recording)
    if target == recording or target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    try:
        shutil.copy2(recording, tmp)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def delete(res: Result) -> None:
    """Удалить расшифровку: только свои файлы этой записи, а папку модели – если в ней больше ничего нет.
    Всё или ничего: занят один файл (открыт в другой программе) – остаются все, с правками."""
    moved: list[tuple[Path, Path]] = []
    try:
        for kind in KINDS:
            path = res.path(kind)
            if path.exists():
                gone = path.with_name(path.name + ".del")
                os.replace(path, gone)
                moved.append((path, gone))
    except OSError:
        for path, gone in moved:
            os.replace(gone, path)
        raise
    for _, gone in moved:
        gone.unlink(missing_ok=True)
    for d in (res.dir / SERVICE_DIR, res.dir):
        try:
            d.rmdir()
        except OSError:  # в папке есть что-то чужое, или её нет
            pass


def drop_legacy(res: Result) -> None:
    """Убрать файлы старых версий (интонацию, страницу правок): они не к новым спикерам. Занят – не беда."""
    for kind in LEGACY:
        try:
            res.path(kind).unlink(missing_ok=True)
        except OSError:
            pass
