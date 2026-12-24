"""Применяет правки из .review.json (вкладка «Правки» в окне программы, кнопка «Применить»).

1. Пересобирает «– спикеры.txt» по исправленным данным.
2. Запоминает голоса людей с настоящими именами (не "Спикер N") в voices/<Имя>.npy.
   В следующих прогонах их подписывают по голосу.
"""
import json
from pathlib import Path

import audio
import people
import results
import speakers as sp
import transcript
from errors import SoykaError

MIN_VOICE_SEC = 3.0


def rebuild(data: dict, res: results.Result, log=print) -> None:
    """«– спикеры.txt» результата res по данным правок."""
    n = transcript.write_speakers(res, data)
    log(f"Пересобраны {res.base}: спикеры, реплик {n}, людей {len(data['speakers'])}")


def update_voices(data: dict, media: Path, threads: int, log=print, same: frozenset = frozenset(),
                  ask: bool = False) -> list[dict]:
    """Пополнить голоса людей с настоящими именами (people.learn: непохожий не записывается, повтор не
    копится). Непохожие записываются только для имён из same (человек подтвердил: тот же). ask – при
    непохожих не записывать ничего и вернуть их [{"name", "score"}]: окно спросит, кто это."""
    names = [s["name"].strip() for s in data["speakers"]]
    spans: dict[int, list] = {}
    for tr in data["turns"]:
        if tr["words"]:
            spans.setdefault(tr["spk"], []).append((tr["words"][0]["s"], tr["words"][-1]["e"]))
    todo = {k: v for k, v in spans.items() if names[k] and not sp.GENERIC.match(names[k])
            and sum(b - a for a, b in v) >= MIN_VOICE_SEC}
    if not todo:
        log("Голоса: настоящих имён нет, голоса не пополнены (имена задаются в карточках сверху правок)")
        return []
    if not media.exists():
        log(f"Голоса: запись {media} не найдена, голоса не пополнены")
        return []
    samples, sr = audio.read(media)
    ext = sp.extractor(threads)
    saved = people.load()
    got = {k: e for k, v in todo.items() if (e := sp.span_embedding(ext, samples, sr, v)) is not None}
    score = {k: people.similarity(names[k], e, saved) for k, e in got.items()}
    unlike = [{"name": names[k], "score": round(s, 2)} for k, s in score.items()
              if s is not None and s < people.SAME_PERSON and names[k] not in same]
    if unlike and ask:
        log("Голоса не записаны: " + ", ".join(f"{u['name']} не похож на сохранённый голос" for u in unlike))
        return unlike
    for k, e in got.items():
        _, said = people.learn(names[k], e, trust=names[k] in same)  # сам перечитает: имя могло повториться
        log(f"Голоса: {names[k]}: {said}" + (f", {sum(b - a for a, b in todo[k]):.0f} с речи" if score[k] is None else ""))
    return unlike


def apply(js: Path, threads: int = 8, voices: bool = True, log=print, same: frozenset = frozenset(),
          ask: bool = False) -> list[dict]:
    """Всё по одному .review.json (лежит на своём месте у результата): пересборка спикеров, голоса.
    log – куда писать (окно: во вкладку правок). same и ask – как у update_voices;
    -> голоса, не похожие на сохранённые под тем же именем."""
    data = json.loads(js.read_text(encoding="utf-8"))
    parsed = results.parse(js)
    if parsed is None:
        raise SoykaError(f"{js} лежит не у своего результата")
    res = parsed[0]
    media = res.folder / (data.get("media") or "")
    log(f"Правки: {res.base}, сохранены {data.get('saved', '?')}, правок {data.get('edits', '?')}")
    rebuild(data, res, log)
    unlike = update_voices(data, media, threads, log, same, ask) if voices else []
    return unlike
