r"""Переименовать запись вместе с её результатами (окно: ✎ у записи в очереди).

    venv\Scripts\python.exe rename.py "C:\rec\встреча.m4a" "Планёрка 05.12"

Запись лежит в своей папке (results.py): меняются имя записи, её папки и всех результатов в папках
моделей (gigaam-v4-rnnt\встреча – текст.txt, служебные\встреча.review.json...) и служебных файлов
записи (ход распознавания, текст на ходу), а внутри них имя записи: media и stem в данных страницы
правок, заголовок «# встреча.<модель>», имя в месте остановки (иначе страница не найдёт звук, а
продолжение с места остановки не узнает запись). Метки контуров в calibration/contours.json
переходят к новому имени.

Всё или ничего: сначала проверяется, что новые имена свободны, потом файлы переименовываются по
одному, последней – папка записи; если какой-то не поддался (открыт в плеере или редакторе), уже
переименованные возвращаются обратно и ничего не меняется.

Рядом уже есть папка или запись с новым именем – нельзя: результаты перепутались бы. Запись, которая
сейчас распознаётся, переименовывает очередь окна после конца или остановки распознавания.

Несохранённые правки на открытой странице правок (ещё не .review.json) браузер хранит под старым
именем: их надо сохранить до переименования.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import errors
import places
import results
from pipeline import MEDIA_EXT

EMBED = "const EMBEDDED = "  # строка страницы правок с данными (review_template.html)
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
RESERVED = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])(\..*)?",
                      re.IGNORECASE)  # имена устройств Windows
MAX_PATH = 259  # без поддержки длинных путей Windows не даёт больше


class RenameError(Exception):
    """busy: файл открыт в другой программе – можно закрыть её и повторить."""

    def __init__(self, msg: str, busy: bool = False):
        super().__init__(msg)
        self.busy = busy


@dataclass
class Plan:
    recording: Path
    new_recording: Path
    moves: list[tuple[Path, Path]]  # запись первой: её чаще всего держит плеер
    edits: dict[Path, str]  # новое имя файла -> новое содержимое
    old_stem: str
    new_stem: str


def check_name(stem: str) -> str:
    """Ошибка в новом имени записи (без папки и расширения) или пустая строка."""
    if not stem.strip():
        return "Имя не может быть пустым"
    if BAD_CHARS.search(stem):
        return 'В имени файла нельзя \\ / : * ? " < > |'
    if stem.endswith((".", " ")):
        return "Имя не может кончаться точкой или пробелом"
    if RESERVED.fullmatch(stem):
        return f"«{stem}» – имя устройства Windows, файл так назвать нельзя"
    if len(stem) > 200:
        return "Слишком длинное имя"
    return ""


def page_data(html: str) -> tuple[dict, int] | None:
    """Данные страницы правок и номер их строки; None, если строки с данными нет."""
    lines = html.split("\n")
    for i, line in enumerate(lines):
        if line.startswith(EMBED) and line.rstrip("\r").endswith(";"):
            return json.loads(line.rstrip("\r")[len(EMBED):-1].replace("<\\/", "</")), i
    return None


def with_page_data(html: str, data: dict) -> str:
    found = page_data(html)
    if found is None:
        return html
    lines = html.split("\n")
    cr = "\r" if lines[found[1]].endswith("\r") else ""
    lines[found[1]] = EMBED + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ";" + cr
    return "\n".join(lines)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def plan(recording: Path, new_name: str) -> Plan:
    """Что и как переименовать. new_name – имя файла; без расширения – расширение остаётся.
    Запись в своей папке (results.py): переименовываются запись, её результаты и служебные файлы внутри папки,
    последней – сама папка."""
    stem = new_name.strip()
    ext = recording.suffix
    if ext and stem.lower().endswith(ext.lower()):
        stem = stem[: -len(ext)]  # без расширения – оно остаётся; «Планёрка 05.12» – точка не расширение
    bad = check_name(stem)
    if bad:
        raise RenameError(bad)
    new_name = stem + ext
    if not recording.exists():
        raise RenameError(f"Файл записи не найден: {recording}")
    old_stem, new_stem = recording.stem, stem
    if new_name == recording.name:
        return Plan(recording, recording, [], {}, old_stem, new_stem)
    folder = recording.parent
    own = results.placed(recording)  # своя папка – переименуется и она
    final_dir = folder.with_name(new_stem) if own else folder
    inner = folder / new_name  # запись внутри папки до переименования самой папки
    new_rec = final_dir / new_name
    if len(str(new_rec)) > MAX_PATH:  # до exists(): на Linux слишком длинное имя роняет и её
        raise RenameError(f"Слишком длинное имя для этой папки: «{new_rec.name}» не поместится в путь Windows")
    shared =_recordings(folder, old_stem, but=recording)  # рядом запись с тем же именем: чьи результаты – не понять
    if own and shared:
        raise RenameError(f"В папке записи есть ещё «{shared[0].name}»: переименуйте вручную")
    other = _recordings(folder, new_stem, but=recording)
    if other:
        raise RenameError(f"Рядом уже есть запись «{other[0].name}» с этим именем: результаты у них смешались бы")
    if own and final_dir.exists() and not _same_file(folder, final_dir):  # смена регистра букв – та же папка
        raise RenameError(f"Рядом уже есть папка «{final_dir.name}»")
    moves = [(recording, inner)]
    edits: dict[Path, str] = {}
    final = (lambda p: final_dir / p.relative_to(folder)) if own else (lambda p: p)  # noqa: E731
    for kind in () if shared else results.KINDS:
        for res in results.find(folder, old_stem, kind):
            src = res.path(kind)
            dst = results.Result(folder, new_stem, res.tag).path(kind)
            moves.append((src, dst))
            text = _fixed(src, kind, res, recording.name, new_name, new_stem)
            if text is not None:
                edits[final(dst)] = text
    for kind in () if shared else results.RECORDING_FILES:  # ход распознавания, текст на ходу
        p = results.recording_file(recording, kind)
        if p.exists():
            moves.append((p, results.recording_file(inner, kind)))
    if own and final_dir.name != folder.name:  # и смена одного регистра: Path на Windows его не различает
        moves.append((folder, final_dir))
    for src, dst in moves:
        to = dst if src == folder else final(dst)
        if len(str(to)) > MAX_PATH:  # до exists(): на Linux слишком длинное имя роняет и её
            raise RenameError(f"Слишком длинное имя для этой папки: «{to.name}» не поместится в путь Windows")
        if src != folder and dst.exists() and not _same_file(src, dst):
            raise RenameError(f"Рядом уже есть «{dst.name}»")
    return Plan(recording, new_rec, moves, edits, old_stem, new_stem)


def _recordings(folder: Path, stem: str, but: Path) -> list[Path]:
    """Записи (аудио и видео) с этим именем без расширения, кроме but."""
    return [p for p in sorted(folder.glob(glob.escape(stem) + ".*"))
            if p.stem == stem and p.suffix.lower() in MEDIA_EXT and not _same_file(p, but)]


def _fixed(path: Path, kind: str, res: results.Result, old_media: str, new_media: str, new_stem: str) -> str | None:
    """Новое содержимое файла результата с новым именем записи; None – менять нечего."""
    old_base, new_base = res.base, f"{new_stem}.{res.tag}"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):  # не UTF-8 или не читается: переименуется как есть
        return None

    def fix(data: dict) -> dict:
        if data.get("media") == old_media:
            data["media"] = new_media
        if data.get("title") == old_base:
            data["title"] = new_base
        if "stem" in data:
            data["stem"] = new_base
        return data

    try:
        if kind in (results.AUTO, results.REVIEW, results.DRAFT):
            data = fix(json.loads(text))
            return json.dumps(data, ensure_ascii=False, indent=1 if kind == results.REVIEW else None)
        if kind == results.PARTIAL:
            data = json.loads(text)
            if data.get("media") == old_media:
                data["media"] = new_media
            return json.dumps(data, ensure_ascii=False)
        if kind == results.PAGE:
            found = page_data(text)
            return None if found is None else with_page_data(text, fix(found[0]))
    except ValueError:
        return None  # испорчен: переименуется как есть
    if kind in (results.SPEAKERS, results.PROSODY):
        head, nl, rest = text.partition("\n")
        if head.rstrip("\r") == f"# {old_base}":
            return f"# {new_base}" + ("\r" if head.endswith("\r") else "") + nl + rest
    return None


def _busy(e: OSError, name: str) -> RenameError:
    if getattr(e, "winerror", None) in (32, 33):  # занят другим процессом
        return RenameError(f"«{name}» открыт в другой программе (плеер, редактор). Закройте её и повторите – "
                           f"ничего не переименовано.", busy=True)
    if isinstance(e, PermissionError):
        return RenameError(f"Нет прав менять «{name}» в этой папке – ничего не переименовано.")
    if getattr(e, "winerror", None) in (3, 206):  # путь длиннее, чем позволяет Windows
        return RenameError(f"Слишком длинное имя для этой папки («{name}») – ничего не переименовано.")
    if isinstance(e, FileNotFoundError):
        return RenameError(f"«{name}» пропал, пока шло переименование – ничего не переименовано.")
    return RenameError(f"Не удалось переименовать «{name}»: {e} – ничего не переименовано.")


def apply(p: Plan) -> Path:
    """Переименовать по плану; -> новый путь записи. Ошибка – RenameError, всё как было."""
    done: list[tuple[Path, Path]] = []
    written: dict[Path, bytes] = {}
    try:
        for src, dst in p.moves:
            try:
                src.rename(dst)
            except OSError as e:
                raise _busy(e, src.name) from e
            done.append((src, dst))
        for path, text in p.edits.items():
            tmp = path.with_name(path.name + ".tmp")
            try:
                old = path.read_bytes()
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)
            except OSError as e:
                tmp.unlink(missing_ok=True)
                raise _busy(e, path.name) from e
            written[path] = old
    except RenameError as e:
        stuck = []
        for path, old in written.items():
            try:
                path.write_bytes(old)
            except OSError:
                stuck.append(path.name)
        for src, dst in reversed(done):
            try:
                dst.rename(src)
            except OSError:
                stuck.append(f"{dst.name} (было {src.name})")
        if stuck:  # откат тоже не прошёл: сказать, что осталось не как было
            raise RenameError(f"{str(e).split(' – ')[0]}. Вернуть как было не удалось: {', '.join(stuck)}",
                              busy=e.busy) from e
        raise
    _move_contours(p.old_stem, p.new_stem)
    return p.new_recording


def _move_contours(old: str, new: str) -> None:
    """Метки контуров записи – под новым именем. Не вышло – не беда: это подсказка для порогов."""
    store = places.calibration() / "contours.json"
    try:
        if not store.exists():
            return
        db = json.loads(store.read_text(encoding="utf-8"))
        # прежде ключом было имя результата (встреча.gigaam-v4-ctc), как и в apply_review.update_contours
        keys = [k for k in db if results.recording_stem(Path(k + results.REVIEW)) == old]
        if not keys or new in db:
            return
        db[new] = [row for k in keys for row in db.pop(k)]
        store.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        pass


def rename(recording: Path, new_name: str) -> Path:
    return apply(plan(recording, new_name))


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    rec = Path(sys.argv[1])
    try:
        p = plan(rec, sys.argv[2])
        for src, dst in p.moves:
            print(f"  {src.name} -> {dst.name}")
        new = apply(p)
    except RenameError as e:
        print(e)
        return 1
    print(f"Готово: {new}")
    return 0


if __name__ == "__main__":
    sys.exit(errors.cli(main))
