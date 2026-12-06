"""Progress reporting: terminal line, log mode and the .progress.txt file. No models, no audio."""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import progress as pg  # noqa: E402
import pipeline as tr  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, tty, stages=("A", "B"), **kw):
    clock, out = Clock(), io.StringIO()
    media = tmp_path / "meeting.m4a"
    p = pg.Progress(media, list(stages), tty=tty, out=out, clock=clock, **kw)
    return p, clock, out, pg.results.recording_file(media, pg.results.PROGRESS)


def test_hms_and_eta():
    assert pg.hms(0) == "0:00:00"
    assert pg.hms(3725) == "1:02:05"
    assert pg.eta(100, 0.25) == 300
    assert pg.eta(100, 0.005) is None  # too early to guess
    assert pg.eta(2, 0.5) is None


def test_file_shows_stage_fraction_and_eta(tmp_path):
    p, clock, _, f = make(tmp_path, tty=True, file_every=0)
    p.stage("A")
    clock.t += 600
    p.update(25, 100, "00:25 / 01:40")
    text = f.read_text(encoding="utf-8")
    assert "meeting.m4a" in text
    assert "[>] A (этап 1 из 2)" in text
    assert "00:25 / 01:40 | 25% | прошло 0:10:00 | осталось ~0:30:00" in text
    assert "[ ] B" in text


def test_file_writes_are_throttled(tmp_path):
    p, clock, _, f = make(tmp_path, tty=True, file_every=3)
    p.stage("A")
    clock.t += 10
    p.update(1, 10)
    clock.t += 1
    p.update(5, 10)  # within 3 s of the last write: file keeps 10%
    assert "10%" in f.read_text(encoding="utf-8")
    clock.t += 3
    p.update(6, 10)
    assert "60%" in f.read_text(encoding="utf-8")


def test_finish_lists_stage_times(tmp_path):
    p, clock, _, f = make(tmp_path, tty=True)
    p.stage("A")
    clock.t += 65
    p.stage("B")
    clock.t += 5
    p.finish()
    text = f.read_text(encoding="utf-8")
    assert "[x] A — 0:01:05" in text
    assert "[x] B — 0:00:05" in text
    assert "Готово" in text


def test_fail_names_the_stage(tmp_path):
    p, _, _, f = make(tmp_path, tty=True)
    p.stage("B")
    p.fail(RuntimeError("нет памяти"))
    assert "Ошибка на этапе «B»: RuntimeError: нет памяти" in f.read_text(encoding="utf-8")
    p.fail(KeyboardInterrupt())
    assert "остановлено вручную" in f.read_text(encoding="utf-8")


def test_tty_redraws_line_and_breaks_before_messages(tmp_path):
    p, clock, out, _ = make(tmp_path, tty=True)
    p.stage("A")
    p.update(1, 4)
    p.update(2, 4)
    p.note("Текст готов")
    s = out.getvalue()
    assert s.count("\r") == 2
    assert "50% | прошло 0:00:00   \nТекст готов\n" in s


def test_log_mode_prints_full_lines_once_a_minute(tmp_path):
    p, clock, out, _ = make(tmp_path, tty=False)
    p.stage("A")
    p.update(1, 100)
    clock.t += 30
    p.update(2, 100)  # skipped: less than a minute since the last line
    clock.t += 31
    p.update(3, 100)
    s = out.getvalue()
    assert "\r" not in s
    assert "1%" in s and "2%" not in s and "3%" in s


def test_update_returns_zero_for_sherpa_callback(tmp_path):
    p, *_ = make(tmp_path, tty=False)
    p.stage("A")
    assert p.update(3, 7) == 0


def test_no_media_means_no_file(tmp_path):
    p = pg.Progress(None, ["A"], tty=False, out=io.StringIO())
    p.stage("A")
    p.update(1, 2)
    p.finish()
    assert not list(tmp_path.iterdir())


def test_stage_list_follows_options():
    assert tr.stages(False) == [tr.STAGE_AUDIO, tr.STAGE_TEXT]
    full = tr.stages(True)
    assert full[:2] == [tr.STAGE_AUDIO, tr.STAGE_TEXT] and "Уточнение голосов" in full
    assert "Уточнение голосов" not in tr.stages(True, clusters=3)  # fixed count skips the merge
