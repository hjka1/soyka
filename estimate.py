"""Сколько займёт прогон: по журналу прогонов этой машины (calibration/runs.jsonl).

- Текст: секунды работы на секунду записи у этой модели на этом устройстве – по прошлым прогонам.
  Если этой модели на устройстве ещё не было, но была другая – пересчёт через скорость моделей
  относительно друг друга (замер на одной записи, этап 3). Прогоны с другого устройства не
  переносятся: видеокарта и процессор ведут себя по-разному.
- Роли: по прошлым прогонам с ролями (они всегда на процессоре).
- Прогонов нет – прикидка по замеру этапа 3 (i5-13500H, 8 потоков), с пометкой «примерно».
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import places

# время текста относительно GigaAM v4 RNN-T (7 минут встречи, процессор, 8 потоков: 84, 94, 172, 782 с)
SPEED = {"gigaam-v4-rnnt": 1.0, "gigaam-v4-ctc": 1.12, "gigaam-ml-v2": 2.05, "whisper-medium": 9.3,
         # остальные размеры Whisper не мерили: прикидка по числу слоёв
         "whisper-small": 3.5, "whisper-base": 1.5, "whisper-tiny": 1.0, "whisper-large-v3": 18.0,
         "whisper-large-v3-turbo": 12.0}
PRIOR_TEXT = 84 / 420  # RNN-T на процессоре: секунд работы на секунду записи
PRIOR_ROLES = 81 / 420  # разметка голосов с уточнением, число людей неизвестно
KNOWN_PEOPLE = 0.85  # число людей известно: без уточнения голосов
ONE_PERSON = 0.05  # один участник: без разметки, остаются интонация и подпись по голосу
AUDIO = 0.01  # извлечение звука


@dataclass
class Estimate:
    sec: float
    basis: str  # runs – по прогонам этой модели; scaled – пересчёт с другой модели; prior – прикидка


def load_runs(path: Path | None = None) -> list[dict]:
    path = path or places.runs()
    out = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
            if r.get("audio_sec", 0) > 0 and r.get("text_sec") is not None:
                out.append(r)
        except ValueError:
            continue
    return out


def _tag(r: dict) -> str:
    """Метка модели прогона, как в именах результатов (whisper с размером, папка модели – по имени)."""
    import results

    try:
        return results.tag(r.get("asr", ""), r.get("model"))
    except Exception:  # noqa: BLE001 – модель, которой больше нет
        return r.get("asr", "")


def text_rate(tag: str, device: str, runs: list[dict]) -> tuple[float, str]:
    """(секунд работы на секунду записи, основание) для текста."""
    here = [r for r in runs if r.get("device") == device]
    same = [r["text_sec"] / r["audio_sec"] for r in here if _tag(r) == tag]
    if same:
        return median(same), "runs"
    other = [r["text_sec"] / r["audio_sec"] / SPEED[_tag(r)] for r in here if _tag(r) in SPEED]
    k = SPEED.get(tag, 1.0)
    if other:
        return median(other) * k, "scaled"
    return PRIOR_TEXT * k, "prior"


def roles_rate(clusters: int, runs: list[dict]) -> tuple[float, str]:
    """Роли: прогоны с одним участником (без разметки голосов) считаются отдельно от остальных."""
    one = clusters == 1
    got = [r["roles_sec"] / r["audio_sec"] for r in runs
           if r.get("roles_sec") is not None and (r.get("clusters") == 1) == one]
    if got:
        return median(got), "runs"
    return PRIOR_ROLES * (ONE_PERSON if one else KNOWN_PEOPLE if clusters > 1 else 1.0), "prior"


def estimate(audio_sec: float, tag: str, device: str, speakers: bool, clusters: int = -1, done: float = 0.0,
             runs: list[dict] | None = None) -> Estimate:
    """Сколько секунд осталось на запись длиной audio_sec; done – доля уже распознанного текста
    (продолжение с места остановки)."""
    runs = load_runs() if runs is None else runs
    t, basis = text_rate(tag, device, runs)
    sec = audio_sec * (AUDIO + t * (1 - done))
    if speakers:
        r, rb = roles_rate(clusters, runs)
        sec += audio_sec * r
        if rb == "prior" or basis == "prior":
            basis = "prior"
    return Estimate(sec, basis)
