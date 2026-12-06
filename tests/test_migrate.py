"""Раскладка прежних результатов по папкам (migrate_layout.py): копия или перенос записи, результаты в папки
моделей, пересборка страниц правок, очередь окна; занятое место – пропуск, ничего не перезаписывается."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import migrate_layout as mig  # noqa: E402
import rename  # noqa: E402
import results  # noqa: E402

OLD_PAGE = "<html>\n<script>\nconst EMBEDDED = {};\nif (data.media) au.src = encodeURI(data.media);\n</script>\n"


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def old_results(folder: Path, stem: str, tag: str = "gigaam-v4-rnnt") -> None:
    """Результаты прежней раскладки рядом с записью."""
    data = {"title": f"{stem}.{tag}", "media": f"{stem}.m4a", "stem": f"{stem}.{tag}", "speakers": [], "turns": []}
    (folder / f"{stem}.{tag}.txt").write_text("[00:00:00] Раз.\n", encoding="utf-8")
    (folder / f"{stem}.{tag}.speakers.txt").write_text(f"# {stem}.{tag}\n", encoding="utf-8")
    (folder / f"{stem}.{tag}.auto.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (folder / f"{stem}.{tag}.review.html").write_text(
        OLD_PAGE.replace("{}", json.dumps(data, ensure_ascii=False)), encoding="utf-8")


@pytest.fixture
def ext(tmp_path):
    """Чужая папка с записями (как C:\\recordings) и папка диктофона."""
    d, own = tmp_path / "recs", tmp_path / "own"
    d.mkdir()
    own.mkdir()
    (d / "встреча.m4a").write_bytes(b"audio")
    old_results(d, "встреча")
    old_results(d, "встреча", "whisper-medium")
    (d / "встреча.progress.txt").write_text("Готово", encoding="utf-8")
    (d / "встреча.live.json").write_text("{}", encoding="utf-8")
    (d / "без результатов.m4a").write_bytes(b"x")
    (d / "пропала.gigaam-v4-rnnt.txt").write_text("записи нет", encoding="utf-8")
    (own / "2026-12-05 10-00.m4a").write_bytes(b"mine")
    return d, own


def test_plan_changes_nothing_and_shows_what_will_be_done(ext, tmp_path):
    d, own = ext
    before = files(tmp_path)
    p = mig.plan([d], own, None)
    assert files(tmp_path) == before
    assert [i.recording.name for i in p.items] == ["встреча.m4a"]  # без результатов в чужой папке – не трогается
    assert [o.name for o in p.orphans] == ["пропала.gigaam-v4-rnnt.txt"]
    text = mig.show(p)
    assert "встреча\\встреча.m4a (копия)" in text and "gigaam-v4-rnnt: 4" in text and "служебные: 2" in text


def test_apply_copies_outside_recording_and_moves_results(ext):
    d, own = ext
    done, errs = mig.apply(mig.plan([d], own, None), log=lambda s: None)
    assert done == 1 and errs == []
    home = d / "встреча"
    assert (d / "встреча.m4a").read_bytes() == b"audio" and (home / "встреча.m4a").read_bytes() == b"audio"
    assert sorted(files(home)) == sorted([
        "gigaam-v4-rnnt/служебные/встреча.auto.json", "gigaam-v4-rnnt/встреча – правки.html",
        "gigaam-v4-rnnt/встреча – спикеры.txt", "gigaam-v4-rnnt/встреча – текст.txt",
        "whisper-medium/служебные/встреча.auto.json", "whisper-medium/встреча – правки.html",
        "whisper-medium/встреча – спикеры.txt", "whisper-medium/встреча – текст.txt",
        "встреча.m4a", "служебные/встреча.live.json", "служебные/встреча.progress.txt"])
    assert sorted(p.name for p in d.iterdir() if p.is_file()) == [
        "без результатов.m4a", "встреча.m4a", "пропала.gigaam-v4-rnnt.txt"]
    res = results.Result.of(home / "встреча.m4a", "gigaam-v4-rnnt")
    html = res.path(results.PAGE).read_text(encoding="utf-8")
    assert mig.AUDIO_UP in html and rename.page_data(html)[0]["media"] == "встреча.m4a"  # пересобрана
    assert mig.show(mig.plan([d], own, None)) == mig.show(mig.Plan([], [d / "пропала.gigaam-v4-rnnt.txt"]))  # второй раз – нечего


def test_dictaphone_recordings_move_and_queue_follows(ext, tmp_path):
    d, own = ext
    q = tmp_path / "queue.json"
    q.write_text(json.dumps({"version": 1, "items": [
        {"path": str(own / "2026-12-05 10-00.m4a")}, {"path": str(d / "без результатов.m4a")}, {"path": 5}]}),
        encoding="utf-8")
    p = mig.plan([own], own, q)
    assert sorted(i.recording.name for i in p.items) == ["2026-12-05 10-00.m4a", "без результатов.m4a", "встреча.m4a"]
    done, errs = mig.apply(p, log=lambda s: None)
    assert done == 3 and errs == []
    mine = own / "2026-12-05 10-00" / "2026-12-05 10-00.m4a"
    assert mine.read_bytes() == b"mine" and not (own / "2026-12-05 10-00.m4a").exists()  # свои – перенесены
    assert (d / "без результатов.m4a").exists() and (d / "без результатов" / "без результатов.m4a").exists()
    items = json.loads(q.read_text(encoding="utf-8"))["items"]
    assert items[0]["path"] == str(mine.resolve()) and items[2] == {"path": 5}
    assert items[1]["path"] == str((d / "без результатов" / "без результатов.m4a").resolve())


def test_taken_place_and_twins_are_skipped_untouched(ext, tmp_path):
    d, own = ext
    (d / "встреча").mkdir()
    (d / "встреча" / "встреча.wav").write_bytes(b"other")
    (d / "двойня.m4a").write_bytes(b"1")
    (d / "двойня.wav").write_bytes(b"2")
    old_results(d, "двойня")
    before = files(tmp_path)
    p = mig.plan([d], own, None)
    assert {i.recording.name: bool(i.problem) for i in p.items} == {
        "встреча.m4a": True, "двойня.m4a": True, "двойня.wav": True}
    assert "ПРОПУСК" in mig.show(p) and "уже есть «встреча.wav»" in mig.show(p)
    assert mig.apply(p, log=lambda s: None) == (0, [])
    assert files(tmp_path) == before


def test_existing_target_file_is_not_overwritten(ext, tmp_path):
    d, own = ext
    target = results.Result(d / "встреча", "встреча", "gigaam-v4-rnnt").path(results.TEXT)
    results.prepared(target).write_text("новое", encoding="utf-8")
    p = mig.plan([d], own, None)
    assert "уже есть" in p.items[0].problem
    mig.apply(p, log=lambda s: None)
    assert target.read_text(encoding="utf-8") == "новое" and (d / "встреча.gigaam-v4-rnnt.txt").exists()


def test_broken_page_is_reported_and_the_rest_goes_on(ext, tmp_path):
    d, own = ext
    (d / "встреча.gigaam-v4-rnnt.review.html").write_text("<script>\nconst EMBEDDED = {испорчено;\n</script>",
                                                          encoding="utf-8")
    q = tmp_path / "queue.json"
    q.write_text(json.dumps({"version": 1, "items": [{"path": str(d / "встреча.m4a")}]}), encoding="utf-8")
    done, errs = mig.apply(mig.plan([d], own, q), log=lambda s: None)
    assert done == 1 and len(errs) == 1 and "не пересобрана" in errs[0]
    page = d / "встреча" / "gigaam-v4-rnnt" / "встреча – правки.html"
    assert "испорчено" in page.read_text(encoding="utf-8")  # как была, на новом месте
    assert json.loads(q.read_text(encoding="utf-8"))["items"][0]["path"] == str((d / "встреча" / "встреча.m4a").resolve())


def test_failure_midway_puts_the_recording_back(ext, tmp_path, monkeypatch):
    d, own = ext
    before = files(tmp_path)
    real = Path.rename
    n = []

    def flaky(self, target):
        n.append(1)
        if len(n) == 5:
            raise OSError(13, "занят")
        return real(self, target)
    monkeypatch.setattr(Path, "rename", flaky)
    done, errs = mig.apply(mig.plan([d], own, None), log=lambda s: None)
    assert done == 0 and len(errs) == 1 and "занят" in errs[0]
    assert files(tmp_path) == before and not (d / "встреча").exists()
