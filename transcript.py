"""Какая расшифровка со спикерами действует у результата и её отпечаток.

У результата две версии: автоматическая (.auto.json – что сделала программа) и правки (.review.json – что
исправил человек поверх неё). Правки действуют, пока запись не распознали заново: в них отметка той
автоматической версии, к которой они сделаны (поле "auto": время слов и кто их говорит, без имён). У правок
прежних версий отметки нет – тогда действуют, если не старше автоматической.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import results

AUTO_SIG = "auto"  # поле правок: отметка автоматической версии, к которой они сделаны (auto_mark)
EDITOR_ONLY = ("saved", "edits", AUTO_SIG)  # поля правок, которых нет у самой расшифровки


def signature(data: dict) -> str:
    """Отпечаток слов (время каждого слова): распознали заново – другой; имена и текст правок его не меняют."""
    times = [(w.get("s"), w.get("e")) for tr in data.get("turns", []) for w in tr.get("words", [])]
    return hashlib.sha1(json.dumps(times).encode()).hexdigest()[:16]


def auto_mark(auto: dict) -> str:
    """Отметка автоматической версии: время слов и номер говорящего у реплик. Распознали заново, хоть
    только спикеров (другое число участников), – другая; переименование человека её не меняет."""
    turns = [(tr.get("spk"), [(w.get("s"), w.get("e")) for w in tr.get("words", [])]) for tr in auto.get("turns", [])]
    return hashlib.sha1(json.dumps(turns).encode()).hexdigest()[:16]


def read(p: Path) -> dict | None:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("turns"), list) else None


def _edits_fresh(review: dict, auto: dict, res: results.Result) -> bool:
    mark = review.get(AUTO_SIG)
    if mark:
        return mark == auto_mark(auto)
    try:
        return os.path.getmtime(res.path(results.REVIEW)) >= os.path.getmtime(res.path(results.AUTO))
    except OSError:
        return False


def current(res: results.Result) -> dict | None:
    """Действующая расшифровка (правки или автоматическая); None – спикеров у результата нет."""
    auto, review = read(res.path(results.AUTO)), read(res.path(results.REVIEW))
    if review and (auto is None or _edits_fresh(review, auto, res)):
        data = {k: v for k, v in review.items() if k not in EDITOR_ONLY}
    else:
        data = auto
    return data


def edits_body(body: str, res: results.Result) -> str:
    """Правки из окна – в файл .review.json: с отметкой автоматической версии, к которой они сделаны."""
    data = json.loads(body)
    auto = read(res.path(results.AUTO))
    if auto is not None:
        data[AUTO_SIG] = auto_mark(auto)
    return json.dumps(data, ensure_ascii=False, indent=1)


def rename_speaker(p: Path, old: str, new: str) -> None:
    """У всех говорящих с именем old – имя new. Время изменения файла прежнее: у правок прежних версий
    по нему решается, действуют ли они (_edits_fresh)."""
    st = p.stat()
    data = json.loads(p.read_text(encoding="utf-8"))
    for s in data["speakers"]:
        if s["name"].strip() == old:
            s["name"] = new
    review = p.name.endswith(results.REVIEW)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1 if review else None), encoding="utf-8")
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


def write_speakers(res: results.Result, data: dict) -> int:
    """«– спикеры.txt» результата по расшифровке data; файлы старых версий – прочь. -> реплик."""
    import speakers

    turns, names = speakers.import_turns(data)
    results.prepared(res.path(results.SPEAKERS)).write_text(speakers.render(turns, names, data["title"]),
                                                           encoding="utf-8")
    results.drop_legacy(res)
    return len(turns)


def with_person(name: str, recordings: list[Path], home: Path | None = None) -> list[results.Result]:
    """Готовые расшифровки, где говорит name: у записей recordings (их папки моделей) и в папке записей
    home со вложенными. Папки записей вне home смотрятся только на уровень моделей: там может быть что угодно."""
    files: dict[str, list[Path]] = {kind: [] for kind in (results.REVIEW, results.AUTO)}
    for kind, found in files.items():
        if home is not None:
            try:
                found += home.rglob(f"*{kind}")
            except OSError:
                pass
        for d in recordings:
            if home is not None and d.is_relative_to(home):
                continue
            try:
                found += d.glob(f"*/{results.SERVICE_DIR}/*{kind}")
            except OSError:
                pass
    out: dict[str, results.Result] = {}
    for kind, found in files.items():
        for p in found:
            parsed = results.parse(p)
            if not parsed:
                continue
            res = parsed[0]
            rid = f"{str(res.folder).casefold()}|{res.stem.casefold()}|{res.tag}"
            if rid in out:
                continue
            data = read(p)
            if data and any(str(s.get("name", "")).strip() == name for s in data.get("speakers", [])):
                out[rid] = res
    return sorted(out.values(), key=lambda r: (str(r.folder), r.stem, r.tag))


def rename_person(res: results.Result, old: str, new: str) -> None:
    """Человек old -> new во всех версиях расшифровки (и в черновике правок), «– спикеры.txt» пересобирается."""
    for kind in (results.AUTO, results.REVIEW, results.DRAFT):
        if res.path(kind).exists():
            rename_speaker(res.path(kind), old, new)
    data = current(res)
    if data:
        write_speakers(res, data)
