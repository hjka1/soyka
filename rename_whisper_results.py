r"""Один раз: старые результаты Whisper без метки модели -> с меткой, как у остальных моделей.

    venv\Scripts\python.exe rename_whisper_results.py "C:\recordings"           показать, что будет
    venv\Scripts\python.exe rename_whisper_results.py "C:\recordings" --apply   переименовать

встреча.txt, .srt, .speakers.txt, .prosody.md, .review.html, .review.json, .auto.json ->
встреча.whisper-medium.txt и т. д. Берутся только файлы, рядом с которыми лежит запись с тем же
именем (встреча.m4a), папки обходятся вглубь. Размер Whisper – из .auto.json (params.model),
без него medium (размер по умолчанию). Если файл с новым именем уже есть, запись пропускается
целиком. В .auto.json, .review.json и странице .review.html поле stem получает новое имя, чтобы
страница сохраняла правки под ним. Потом результаты раскладываются по папкам: migrate_layout.py.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import errors
import results
from asr.whisper import SIZE, WhisperBackend
from pipeline import MEDIA_EXT

EMBED = "const EMBEDDED = "  # строка страницы правок прежних версий с данными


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


def plan(folder: Path) -> list[tuple[Path, list[tuple[Path, Path]]]]:
    """[(запись, [(старое имя, новое имя)])] для записей со старыми результатами."""
    out = []
    for rec in sorted(p for p in folder.rglob("*") if p.suffix.lower() in MEDIA_EXT):
        old = [rec.with_name(rec.stem + k) for k in results.KINDS if rec.with_name(rec.stem + k).exists()]
        if not old:
            continue
        size = SIZE
        auto = rec.with_name(rec.stem + results.AUTO)
        if auto.exists():
            params = json.loads(auto.read_text(encoding="utf-8")).get("params", {})
            if params.get("asr") not in (None, "whisper"):
                continue  # не Whisper: так не бывает, но лучше не трогать
            size = params.get("model") or SIZE
        t = WhisperBackend.tag(size)  # прежние имена рядом с записью; по папкам их разложит migrate_layout.py
        out.append((rec, [(p, rec.with_name(f"{rec.stem}.{t}{p.name[len(rec.stem):]}")) for p in old]))
    return out


def set_stem(path: Path, stem: str) -> None:
    """Поле stem в .auto.json / .review.json или в данных страницы .review.html."""
    if path.name.endswith(".json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["stem"] = stem
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1 if path.name.endswith(results.REVIEW) else None),
                        encoding="utf-8")
        return
    html = path.read_text(encoding="utf-8")
    found = page_data(html)
    if found:
        found[0]["stem"] = stem
        path.write_text(with_page_data(html, found[0]), encoding="utf-8")
        return
    print(f"  ! в {path.name} не нашлись данные страницы: правки с неё сохранятся под старым именем")


def main() -> int:
    ap = argparse.ArgumentParser(description="Переименовать старые результаты Whisper (без метки модели)")
    ap.add_argument("folder")
    ap.add_argument("--apply", action="store_true", help="переименовать (без него – только показать)")
    args = ap.parse_args()
    todo = plan(Path(args.folder))
    if not todo:
        print("Старых результатов Whisper не найдено")
        return 0
    n = 0
    for rec, pairs in todo:
        busy = [new for _, new in pairs if new.exists()]
        print(f"{rec}" + ("  ПРОПУСК: уже есть " + ", ".join(p.name for p in busy) if busy else ""))
        for old, new in pairs:
            print(f"  {old.name} -> {new.name}")
        if busy or not args.apply:
            continue
        for old, new in pairs:
            old.rename(new)
            if new.name.endswith((results.AUTO, results.REVIEW, results.PAGE)):
                set_stem(new, new.name[: -len(next(k for k in results.KINDS if new.name.endswith(k)))])
            n += 1
    print(f"\nПереименовано файлов: {n}" if args.apply else "\nНичего не изменено. Переименовать: добавьте --apply")
    return 0


if __name__ == "__main__":
    sys.exit(errors.cli(main))
