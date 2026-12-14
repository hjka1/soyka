"""Применяет правки из .review.json (вкладка «Правки» в окне программы, кнопка «Применить»).

1. Пересобирает «– спикеры.txt» по исправленным данным.
2. Запоминает голоса людей с настоящими именами (не "Спикер N") в voices/<Имя>.npy.
   В следующих прогонах их подписывают по голосу.
"""
import json
from pathlib import Path

import audio
import results
import speakers as sp
from errors import SaysoError

MIN_VOICE_SEC = 3.0
SAME_PERSON = sp.SAME_PERSON  # ниже этого новый голос под старым именем считаем ошибкой и не сохраняем


def rebuild(data: dict, res: results.Result, log=print) -> list[dict]:
    """«– спикеры.txt» результата res по данным правок."""
    turns, names = sp.import_turns(data)
    results.prepared(res.path(results.SPEAKERS)).write_text(sp.render(turns, names, data["title"]), encoding="utf-8")
    results.drop_legacy(res)
    log(f"Пересобраны {res.base}: спикеры, реплик {len(turns)}, людей {len(names)}")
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
        log("Голоса: настоящих имён нет, профили не обновлены (имена задаются в карточках сверху правок)")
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


def apply(js: Path, threads: int = 8, voices: bool = True, log=print, same: frozenset = frozenset(),
          ask: bool = False) -> list[dict]:
    """Всё по одному .review.json (лежит на своём месте у результата): пересборка спикеров, голоса.
    log – куда писать (окно: во вкладку правок). same и ask – как у update_voices;
    -> голоса, не похожие на сохранённые под тем же именем."""
    data = json.loads(js.read_text(encoding="utf-8"))
    parsed = results.parse(js)
    if parsed is None:
        raise SaysoError(f"{js} лежит не у своего результата")
    res = parsed[0]
    media = res.folder / (data.get("media") or "")
    log(f"Правки: {res.base}, сохранены {data.get('saved', '?')}, правок {data.get('edits', '?')}")
    rebuild(data, res, log)
    unlike = update_voices(data, media, threads, log, same, ask) if voices else []
    return unlike
