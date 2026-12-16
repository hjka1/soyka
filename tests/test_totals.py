"""Счётчик распознанного (totals.py): дни из своего журнала, до него – из журнала прогонов."""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import totals  # noqa: E402


def lines(p, rows):
    p.write_text("".join(json.dumps(r) + "\n" for r in rows) + "битая строка\n", encoding="utf-8")


def test_days_from_both_logs_without_counting_twice(tmp_path):
    done, runs = tmp_path / "recognized.jsonl", tmp_path / "runs.jsonl"
    assert totals.by_day(done, runs) == {}
    lines(runs, [{"date": "2026-12-05T08:00:00", "audio_sec": 100}, {"date": "2026-12-05T09:00:00", "audio_sec": 20.5},
                 {"date": "2026-12-16T10:00:01", "audio_sec": 60}])
    assert totals.by_day(done, runs) == {"2026-12-05": 120.5, "2026-12-16": 60}
    lines(done, [{"date": "2026-12-16T10:00:00", "sec": 60}, {"date": "2026-12-16T11:00:00", "sec": 30}])
    assert totals.by_day(done, runs) == {"2026-12-05": 120.5, "2026-12-16": 90}


def test_add_appends_today(tmp_path):
    done = tmp_path / "calibration" / "recognized.jsonl"
    totals.add(61.26, done)
    totals.add(10, done)
    assert totals.by_day(done, tmp_path / "нет") == {date.today().isoformat(): 71.3}
