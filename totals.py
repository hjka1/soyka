"""Сколько всего распознано: минуты по дням для счётчика в углу окна.

Строка журнала (places.recognized) – одна готовая запись: {"date", "sec"}. Журнал прогонов
(runs.jsonl) для этого не подходит: в нём нет записей, продолженных после остановки и взятых из
текста на ходу. До появления этого журнала считать больше не из чего, поэтому старые дни – из него.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import places


def add(sec: float, file: Path | None = None) -> None:
    file = file or places.recognized()
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a", encoding="utf-8") as f:
            f.write(json.dumps({"date": datetime.now().isoformat(timespec="seconds"), "sec": round(sec, 1)}) + "\n")
    except OSError:
        pass  # счётчик: без него расшифровка не должна падать


def _read(file: Path, key: str) -> list[tuple[str, float]]:
    out = []
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return out
    for line in lines:
        try:
            r = json.loads(line)
            day, sec = datetime.fromisoformat(r["date"]).isoformat(), float(r[key])
        except (ValueError, KeyError, TypeError):
            continue
        if sec > 0:
            out.append((day, sec))
    return out


def by_day(file: Path | None = None, runs: Path | None = None) -> dict[str, float]:
    """{"2026-12-16": секунд записей, распознанных в этот день}."""
    rows = _read(file or places.recognized(), "sec")
    first = min((d for d, _ in rows), default="9")
    days: dict[str, float] = {}
    for when, sec in [*(r for r in _read(runs or places.runs(), "audio_sec") if r[0] < first), *rows]:
        days[when[:10]] = days.get(when[:10], 0.0) + sec
    return days
