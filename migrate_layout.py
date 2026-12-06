r"""Разложить прежние результаты по папкам (results.py): запись – в своей папке, результаты – в папках моделей.

    venv\Scripts\python.exe migrate_layout.py                     показать, что будет сделано
    venv\Scripts\python.exe migrate_layout.py "C:\rec" --apply    сделать

Прежде всё лежало рядом с записью: встреча.m4a, встреча.gigaam-v4-rnnt.txt, встреча.progress.txt...
Теперь:  встреча\встреча.m4a, встреча\gigaam-v4-rnnt\встреча – текст.txt, встреча\служебные\встреча.progress.txt.

Смотрятся указанные папки (без папок – папка диктофона) и папки записей из очереди окна. Для каждой
записи с прежними результатами (а в папке диктофона и из очереди – для каждой):
- запись копируется в свою папку, сама остаётся где была; записи диктофона переносятся – они свои;
- результаты и служебные файлы записи переносятся в папки моделей и в служебные;
- страницы правок пересобираются из своих же данных: звук они берут из папки записи;
- очередь окна переходит на запись в её папке.
Ничего не перезаписывается: занятое место – запись пропускается и называется в отчёте.
Окно sayso на это время закройте: при закрытии оно записало бы очередь со старыми путями.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import errors
import places
import results
from pipeline import MEDIA_EXT

AUDIO_UP = 'au.src = "../"'  # страница нынешнего шаблона ищет запись на уровень выше (review_template.html)


@dataclass
class Item:
    recording: Path
    home: Path  # где запись будет лежать
    move: bool  # перенести (запись диктофона), иначе копировать
    files: list[tuple[Path, Path]] = field(default_factory=list)  # результаты и служебные: откуда -> куда
    problem: str = ""  # не раскладывается: почему


@dataclass
class Plan:
    items: list[Item]
    orphans: list[Path]  # прежние результаты без записи рядом – не трогаются
    queue_file: Path | None = None


def _key(p: Path) -> str:
    try:
        return os.path.normcase(str(p.resolve()))
    except OSError:
        return os.path.normcase(str(p))


def queue_paths(queue_file: Path) -> list[Path]:
    try:
        data = json.loads(queue_file.read_text(encoding="utf-8"))
        return [Path(i["path"]) for i in data.get("items", []) if isinstance(i, dict) and isinstance(i.get("path"), str)]
    except (OSError, ValueError, AttributeError):
        return []


def plan(folders: list[Path], own: Path | None, queue_file: Path | None) -> Plan:
    """own – папка диктофона: её записи переносятся (и раскладываются все, даже без результатов)."""
    queued = queue_paths(queue_file) if queue_file else []
    dirs = {_key(d): d for d in [*folders, *(p.parent for p in queued)] if d.is_dir()}
    queued_keys = {_key(p) for p in queued}
    own_key = _key(own) if own else None
    items, orphans = [], []
    for d in dirs.values():
        files = sorted(p for p in d.iterdir() if p.is_file())
        recs = [p for p in files if p.suffix.lower() in MEDIA_EXT and not p.name.endswith(".part.wav")]
        by_stem: dict[str, list[Path]] = {}
        for r in recs:
            by_stem.setdefault(r.stem.casefold(), []).append(r)
        flat: dict[str, list[tuple[Path, str, str | None]]] = {}  # имя записи -> [(файл, вид, метка)]
        for p in files:
            parsed = results.parse_flat(p)
            if parsed:
                res, kind = parsed
                flat.setdefault(res.stem.casefold(), []).append((p, kind, res.tag))
                continue
            for kind in results.RECORDING_FILES:
                if p.name.endswith(kind) and len(p.name) > len(kind):
                    flat.setdefault(p.name[: -len(kind)].casefold(), []).append((p, kind, None))
                    break
        for stem, found in flat.items():
            if stem not in by_stem:
                orphans += [p for p, _, _ in found]
        is_own = own_key is not None and _key(d) == own_key
        for r in recs:
            mine = flat.get(r.stem.casefold(), [])
            if not mine and not is_own and _key(r) not in queued_keys:
                continue
            if results.placed(r) and not mine:
                continue  # уже в своей папке
            items.append(_item(r, mine, move=is_own, twins=by_stem[r.stem.casefold()]))
    return Plan(sorted(items, key=lambda i: str(i.recording).casefold()), orphans, queue_file)


def _item(r: Path, mine: list[tuple[Path, str, str | None]], move: bool, twins: list[Path]) -> Item:
    home = r if results.placed(r) else r.parent / r.stem / r.name
    it = Item(r, home, move and home != r)
    if len(twins) > 1:
        it.problem = "рядом записи с тем же именем: " + ", ".join(p.name for p in twins) + " – чьи результаты, не понять"
        return it
    if home != r and home.exists() and not results._same(r, home):
        it.problem = f"в «{home.parent.name}» уже лежит другая «{home.name}»"
        return it
    if home != r and home.parent.exists() and not home.exists():
        others = [p for p in home.parent.iterdir() if p.is_file() and p.stem.casefold() == r.stem.casefold()]
        if others:
            it.problem = f"в «{home.parent.name}» уже есть «{others[0].name}»"
            return it
    for p, kind, tag in mine:
        dst = (results.Result(home.parent, r.stem, tag).path(kind) if tag
               else results.recording_file(home, kind))
        if dst.exists():
            it.problem = f"уже есть {dst.relative_to(home.parent)}"
            return it
        it.files.append((p, dst))
    return it


def show(p: Plan) -> str:
    lines = []
    for it in p.items:
        what = "на месте" if it.home == it.recording else ("перенос" if it.move else "копия")
        head = f"{it.recording}  ->  {it.home.parent.name}\\{it.home.name} ({what})"
        if it.problem:
            lines.append(f"ПРОПУСК {head}: {it.problem}")
            continue
        lines.append(head)
        tags: dict[str, int] = {}
        for _, dst in it.files:
            rel = dst.relative_to(it.home.parent).parts[0]
            tags[rel] = tags.get(rel, 0) + 1
        if tags:
            lines.append("    " + ", ".join(f"{t}: {n}" for t, n in sorted(tags.items())))
    if p.orphans:
        lines.append(f"Без записи рядом, не трогаются ({len(p.orphans)}):")
        lines += [f"    {o}" for o in p.orphans]
    return "\n".join(lines) if lines else "Раскладывать нечего: прежних результатов нет."


def apply(p: Plan, log=print) -> tuple[int, list[str]]:
    """-> (сколько записей разложено, ошибки). Ошибка у записи – она остаётся как была (что успело – откатывается)."""
    done, errs = 0, []
    moved_recordings: dict[str, Path] = {}
    try:
        for it in p.items:
            if it.problem:
                continue
            if _one(it, errs):
                moved_recordings[_key(it.recording)] = it.home
                done += 1
                log(f"Разложено: {it.home}")
    finally:  # и после неожиданной ошибки очередь – на уже разложенные записи
        if p.queue_file and moved_recordings:
            _fix_queue(p.queue_file, moved_recordings, errs)
    return done, errs


def _one(it: Item, errs: list[str]) -> bool:
    """Разложить одну запись; не вышло – всё как было, причина в errs."""
    undo: list[tuple[Path, Path]] = []  # перенесённые: откуда -> куда
    copied: Path | None = None
    dirs: list[Path] = []  # созданные папки, родитель раньше вложенной
    try:
        if it.home != it.recording:
            if not it.home.parent.exists():
                it.home.parent.mkdir()
                dirs.append(it.home.parent)
            if it.move:
                it.recording.rename(it.home)
                undo.append((it.recording, it.home))
            elif not it.home.exists():
                if results.home_of(it.recording) != it.home:  # план устарел: место заняли
                    raise OSError(f"«{it.home.parent.name}» занята")
                results.place(it.recording)
                copied = it.home
        for src, dst in it.files:
            for d in reversed(dst.relative_to(it.home.parent).parents[:-1]):
                full = it.home.parent / d
                if not full.exists():
                    full.mkdir()
                    dirs.append(full)
            src.rename(dst)
            undo.append((src, dst))
    except OSError as e:
        for src, dst in reversed(undo):
            try:
                dst.rename(src)
            except OSError:
                pass
        if copied:
            copied.unlink(missing_ok=True)
        for d in reversed(dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        errs.append(f"{it.recording}: {e}")
        return False
    for _, dst in it.files:
        if dst.name.endswith(results.NAMES[results.PAGE]):
            try:
                rebuild_page(dst)
            except (OSError, ValueError) as e:  # испорчена: файлы уже на месте, страница – как была
                errs.append(f"{dst}: страница правок не пересобрана ({e})")
    return True


def rebuild_page(page: Path) -> None:
    """Страница правок старого шаблона искала запись рядом с собой: пересобрать из её же данных."""
    import rename
    import speakers

    html = page.read_text(encoding="utf-8")
    if AUDIO_UP in html:
        return
    found = rename.page_data(html)
    if found is not None:
        tmp = page.with_name(page.name + ".tmp")
        try:
            tmp.write_text(speakers.review_html(found[0]), encoding="utf-8")
            os.replace(tmp, page)
        finally:
            tmp.unlink(missing_ok=True)


def _fix_queue(queue_file: Path, moved: dict[str, Path], errs: list[str]) -> None:
    try:
        data = json.loads(queue_file.read_text(encoding="utf-8"))
        n = 0
        for i in data.get("items", []):
            if isinstance(i, dict) and isinstance(i.get("path"), str) and _key(Path(i["path"])) in moved:
                i["path"] = str(moved[_key(Path(i["path"]))].resolve())
                n += 1
        if n:
            tmp = queue_file.with_name(queue_file.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, queue_file)
    except (OSError, ValueError, AttributeError) as e:
        errs.append(f"очередь окна {queue_file}: {e}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Разложить прежние результаты sayso по папкам записей и моделей")
    ap.add_argument("folders", nargs="*", help="папки с записями (без них – папка диктофона)")
    ap.add_argument("--apply", action="store_true", help="сделать; без него – только показать")
    args = ap.parse_args()
    own = places.recordings()
    folders = [Path(f) for f in args.folders] or [own]
    for f in folders:
        if not f.is_dir():
            print(f"Нет папки: {f}")
            return 1
    p = plan(folders, own, places.queue())
    print(show(p))
    if not args.apply:
        if any(not i.problem for i in p.items):
            print("\nЭто только план. Закройте окно sayso и запустите с --apply, чтобы разложить.")
        return 0
    done, errs = apply(p)
    print(f"\nГотово: разложено записей {done}." + (f" Не вышло ({len(errs)}):" if errs else ""))
    for e in errs:
        print(f"  {e}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(errors.cli(main))
