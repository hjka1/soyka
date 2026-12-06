"""Применяет правки оператора из .review.json (сохранён со страницы .review.html).

    apply_review.bat "C:\\path\\встреча\\gigaam-v4-rnnt\\служебные\\встреча.review.json"   (или запись, или её папка)

Что делает:
1. Пересобирает .speakers.txt, .prosody.md и .review.html по исправленным данным.
2. Запоминает голоса людей с настоящими именами (не "Спикер N") в voices/<Имя>.npy.
   В следующих прогонах transcribe.bat --speakers подписывает их по голосу, без --names.
3. Складывает метки контуров интонации в calibration/contours.json и, когда меток >= 30,
   подбирает пороги (calibration/contour_thresholds.json), которые лучше сходятся с оператором.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

import audio
import errors
import places
import results
import speakers as sp
from errors import SaysoError

MIN_LABELS = 30
MIN_VOICE_SEC = 3.0
SAME_PERSON = sp.SAME_PERSON  # ниже этого новый голос под старым именем считаем ошибкой и не сохраняем


def find_json(arg: Path) -> Path:
    """Сам .review.json, запись или её папка: правки одной из моделей (<модель>/служебные/<запись>.review.json)."""
    if arg.name.endswith(results.REVIEW):
        return arg
    folder, stem = (arg, arg.name) if arg.is_dir() else (arg.parent, arg.stem)
    found = results.find(folder, stem, results.REVIEW)
    if len(found) == 1:
        return found[0].path(results.REVIEW)
    if found:
        raise SaysoError("Рядом несколько файлов правок, укажите нужный:\n"
                         + "\n".join(f"  {r.path(results.REVIEW)}" for r in found))
    raise SaysoError(f"Нет файла правок у {arg.name}: <модель>\\{results.SERVICE_DIR}\\{stem}{results.REVIEW}")


def rebuild(data: dict, res: results.Result, log=print) -> list[dict]:
    """Файлы результата res по данным правок: спикеры, интонация, страница правок."""
    turns, f0, names = sp.import_turns(data)
    txt, md = sp.render(turns, f0, names, data["title"])
    out = lambda kind: results.prepared(res.path(kind))  # noqa: E731
    out(results.SPEAKERS).write_text(txt, encoding="utf-8")
    with_prosody = (data.get("params") or {}).get("prosody", True)  # прогон без интонации – без .prosody.md
    if with_prosody:
        out(results.PROSODY).write_text(md, encoding="utf-8")
    clean = dict(data)
    clean.pop("saved", None)
    clean.pop("edits", None)
    clean["stem"] = res.base  # страница сохранит правки под этим же именем
    out(results.PAGE).write_text(sp.review_html(clean), encoding="utf-8")
    kinds = "спикеры, интонация, правки" if with_prosody else "спикеры, правки"
    log(f"Пересобраны {res.base}: {kinds}, реплик {len(turns)}, людей {len(names)}")
    return turns


def update_voices(data: dict, media: Path, threads: int, log=print, same: frozenset = frozenset(),
                  ask: bool = False) -> list[dict]:
    """Пополнить профили голосов людей с настоящими именами. Голос не похож на сохранённый под тем же
    именем – другой человек с тем же именем или ошибка разметки: такой образец не записывается, кроме
    имён из same (оператор подтвердил: тот же человек). ask – при таких голосах не записывать ничего
    и вернуть их [{"name", "score"}]: окно спросит, кто это."""
    names = [s["name"].strip() for s in data["speakers"]]
    spans: dict[int, list] = {}
    for tr in data["turns"]:
        if tr["words"]:
            spans.setdefault(tr["spk"], []).append((tr["words"][0]["s"], tr["words"][-1]["e"]))
    todo = {k: v for k, v in spans.items() if names[k] and not sp.GENERIC.match(names[k])
            and sum(b - a for a, b in v) >= MIN_VOICE_SEC}
    if not todo:
        log("Голоса: настоящих имён нет, профили не обновлены (имена задаются в карточках сверху страницы)")
        return []
    if not media.exists():
        log(f"Голоса: запись {media} не найдена, профили не обновлены")
        return []
    samples, sr = audio.read(media)
    ext = sp.extractor(threads)
    old = sp.load_profiles()
    got = {k: e for k, v in todo.items() if (e := sp.span_embedding(ext, samples, sr, v)) is not None}
    score = {k: float((old[names[k]] @ e).max()) for k, e in got.items() if names[k] in old}
    unlike = [{"name": names[k], "score": round(s, 2)} for k, s in score.items()
              if s < SAME_PERSON and names[k] not in same]
    if unlike and ask:
        log("Голоса не записаны: " + ", ".join(f"{u['name']} не похож на сохранённый голос" for u in unlike))
        return unlike
    for k, e in got.items():
        name = names[k]
        if k not in score:
            sp.save_profile(name, e)
            log(f"Голоса: {name}: новый профиль, {sum(b - a for a, b in todo[k]):.0f} с речи")
        elif score[k] < SAME_PERSON and name not in same:
            log(f"Голоса: {name}: новый голос не похож на сохранённый (косинус {score[k]:.2f}), "
                f"не записан. Другой человек с тем же именем? Удали voices/{name}.npy, если профиль устарел")
        else:
            n = sp.save_profile(name, e)
            log(f"Голоса: {name}: добавлен образец (сходство со старыми {score[k]:.2f}), всего {n}")
    return unlike


def update_contours(data: dict, key: str, log=print) -> None:
    """key – запись (не результат модели): правки одной встречи на страницах двух моделей
    не должны считаться дважды, последние заменяют прежние."""
    calib = places.calibration()
    calib.mkdir(parents=True, exist_ok=True)
    store = calib / "contours.json"
    db = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}
    rows = [{"k": tr["slope"], "end": tr["end_semi"], "label": tr.get("contour_fix") or tr["contour"],
             "fixed": bool(tr.get("contour_fix"))}
            for tr in data["turns"] if tr.get("slope") is not None and tr.get("end_semi") is not None]
    # прежде ключом было имя результата (встреча.gigaam-v4-ctc): такие строки этой же записи заменяются
    for old in [k for k in db if k != key and results.recording_stem(Path(k + results.REVIEW)) == key]:
        del db[old]
    db[key] = rows
    store.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    allrows = [r for v in db.values() for r in v]
    fixed = sum(r["fixed"] for r in allrows)
    log(f"Контуры: {len(rows)} меток из этого файла ({sum(r['fixed'] for r in rows)} исправлено), всего {len(allrows)}")
    if len(allrows) < MIN_LABELS or fixed == 0:
        return
    th0 = sp.contour_thresholds()
    acc = lambda th: np.mean([sp.contour_label(r["k"], r["end"], th) == r["label"] for r in allrows])  # noqa: E731
    best, best_th = acc(th0), th0
    for k_hi in np.arange(3, 16.1, 1.0):
        for k_lo in np.arange(0.5, k_hi, 0.5):
            for end in np.arange(0.0, 3.1, 0.25):
                th = {"k_hi": float(k_hi), "k_lo": float(k_lo), "end": float(end)}
                a = acc(th)
                if a > best + 1e-9:
                    best, best_th = a, th
    if best_th is not th0:
        (calib / "contour_thresholds.json").write_text(json.dumps(best_th), encoding="utf-8")
        log(f"Контуры: пороги подстроены {th0} -> {best_th}, совпадение с оператором {acc(th0):.0%} -> {best:.0%}")
    else:
        log(f"Контуры: текущие пороги {th0} лучшие, совпадение с оператором {best:.0%}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Применить правки оператора к расшифровке")
    ap.add_argument("path", help=".review.json или файл записи, рядом с которым он лежит")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--no-voices", action="store_true", help="не трогать профили голосов")
    args = ap.parse_args()

    apply(find_json(Path(args.path)), args.threads, not args.no_voices)
    return 0


def apply(js: Path, threads: int = 8, voices: bool = True, log=print, same: frozenset = frozenset(),
          ask: bool = False) -> list[dict]:
    """Всё по одному .review.json: пересборка файлов, голоса, контуры. log – куда писать (окно: в страницу).
    same и ask – как у update_voices; -> голоса, не похожие на сохранённые под тем же именем."""
    data = json.loads(js.read_text(encoding="utf-8"))
    res = _result_of(js, data, log)
    media = res.folder / (data.get("media") or "")
    log(f"Правки: {res.base}, сохранены {data.get('saved', '?')}, правок на странице {data.get('edits', '?')}")
    rebuild(data, res, log)
    unlike = update_voices(data, media, threads, log, same, ask) if voices else []
    update_contours(data, results.recording_stem(js, data), log)
    return unlike


def _result_of(js: Path, data: dict, log) -> results.Result:
    """Чей результат правки js. Сохранённые из браузера (встреча.<модель>.review.json) в папку записи или
    в папку модели кладутся на своё место – <модель>/служебные/, где их найдут окно и apply_review."""
    parsed = results.parse(js)
    if parsed and not parsed[0].stem.endswith("." + parsed[0].tag):  # «встреча.<модель>» – имя из браузера
        return parsed[0]
    flat = results.parse_flat(js)
    media = data.get("media")
    if flat and media:
        stem, tag = flat[0].stem, flat[0].tag
        for folder in js.parents[:3]:  # папка записи, модели или служебные
            rec = folder / media
            if rec.is_file():
                if not results.placed(rec):
                    raise SaysoError(f"{rec.name} ещё не в своей папке (прежняя раскладка): разложите результаты – "
                                     f"migrate_layout.py \"{folder}\" --apply – и повторите")
                res = results.Result(folder, stem, tag)
                dst = results.prepared(res.path(results.REVIEW))
                if dst != js:
                    dst.write_text(js.read_text(encoding="utf-8"), encoding="utf-8")
                    log(f"Правки положены на место: {dst}")
                return res
    where = (f"<папка записи>\\{flat[0].tag}\\{results.SERVICE_DIR}\\{flat[0].stem}{results.REVIEW}" if flat
             else f"<папка записи>\\<модель>\\{results.SERVICE_DIR}\\<запись>{results.REVIEW}")
    raise SaysoError(f"{js.name}: не найдена запись, к которой относятся правки. Положите файл в папку записи "
                     f"или на его место – {where} (или сохраните правки кнопкой в окне программы) и повторите")


def rename_speaker(js: Path, old: str, new: str) -> None:
    """Другой человек с тем же именем: у всех говорящих с именем old в правках – имя new."""
    data = json.loads(js.read_text(encoding="utf-8"))
    for s in data["speakers"]:
        if s["name"].strip() == old:
            s["name"] = new
    js.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(errors.cli(main))
