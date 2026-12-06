"""Renaming a recording with its results (rename.py): all or nothing, names inside the files follow."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import rename  # noqa: E402
import results  # noqa: E402

PAGE = "<html>\n<script>\nconst EMBEDDED = {};\nconst KEY = 1;\n</script>\n"


def page(data: dict) -> str:
    return PAGE.replace("{}", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"), 1)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    (tmp_path / "встреча.m4a").write_bytes(b"audio")
    (tmp_path / "встреча.v2.m4a").write_bytes(b"other")
    for tag in ("gigaam-v4-rnnt", "whisper-medium"):
        base = f"встреча.{tag}"
        data = {"title": base, "media": "встреча.m4a", "stem": base, "turns": []}
        (tmp_path / f"{base}.txt").write_text("[00:00:00] Раз.\n", encoding="utf-8")
        (tmp_path / f"{base}.speakers.txt").write_text(f"# {base}\n\n[00:00:00] Анна: Раз.\n", encoding="utf-8")
        (tmp_path / f"{base}.auto.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (tmp_path / f"{base}.review.html").write_text(page(data), encoding="utf-8")
    (tmp_path / "встреча.gigaam-v4-ctc.partial.json").write_text(
        json.dumps({"media": "встреча.m4a", "size": 5, "next": 1}), encoding="utf-8")
    (tmp_path / "встреча.progress.txt").write_text("Готово", encoding="utf-8")
    (tmp_path / "встреча.live.txt").write_text("[00:00:00] Раз.", encoding="utf-8")
    (tmp_path / "встреча.live.json").write_text("{}", encoding="utf-8")
    (tmp_path / "встреча.v2.gigaam-v4-rnnt.txt").write_text("чужое", encoding="utf-8")
    return tmp_path


def names(folder):
    return sorted(p.name for p in folder.iterdir() if p.is_file())


def test_renames_recording_all_models_results_and_names_inside(folder):
    new = rename.rename(folder / "встреча.m4a", "Планёрка 05.12")
    assert new == folder / "Планёрка 05.12.m4a"  # the dot in the name is not taken for an extension
    left = [n for n in names(folder) if n.startswith("встреча.") and not n.startswith("встреча.v2.")]
    assert left == []  # nothing of the old name stayed behind
    assert (folder / "встреча.v2.gigaam-v4-rnnt.txt").exists() and (folder / "встреча.v2.m4a").exists()
    assert (folder / "Планёрка 05.12.progress.txt").exists()
    assert (folder / "Планёрка 05.12.live.txt").exists() and (folder / "Планёрка 05.12.live.json").exists()
    auto = json.loads((folder / "Планёрка 05.12.whisper-medium.auto.json").read_text(encoding="utf-8"))
    assert auto == {"title": "Планёрка 05.12.whisper-medium", "media": "Планёрка 05.12.m4a",
                    "stem": "Планёрка 05.12.whisper-medium", "turns": []}
    html = (folder / "Планёрка 05.12.gigaam-v4-rnnt.review.html").read_text(encoding="utf-8")
    assert rename.page_data(html)[0]["media"] == "Планёрка 05.12.m4a" and "const KEY = 1;" in html
    head = (folder / "Планёрка 05.12.gigaam-v4-rnnt.speakers.txt").read_text(encoding="utf-8").splitlines()[0]
    assert head == "# Планёрка 05.12.gigaam-v4-rnnt"
    partial = json.loads((folder / "Планёрка 05.12.gigaam-v4-ctc.partial.json").read_text(encoding="utf-8"))
    assert partial["media"] == "Планёрка 05.12.m4a" and partial["next"] == 1


def test_taken_name_changes_nothing(folder):
    (folder / "Планёрка.whisper-medium.txt").write_text("занято", encoding="utf-8")
    before = names(folder)
    with pytest.raises(rename.RenameError, match="уже есть"):
        rename.rename(folder / "встреча.m4a", "Планёрка.m4a")
    assert names(folder) == before


@pytest.mark.parametrize("bad", ["", "  ", "a:b", "a/b", "итог.", "CON", "lpt1.m4a", "CONOUT$"])
def test_bad_names_are_refused(folder, bad):
    with pytest.raises(rename.RenameError):
        rename.rename(folder / "встреча.m4a", bad)


def test_failure_midway_puts_everything_back(folder, monkeypatch):
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    real = Path.rename
    calls = []

    def flaky(self, target):
        calls.append(self.name)
        if len(calls) == 4:
            raise OSError(13, "занят", None, 32)
        return real(self, target)
    monkeypatch.setattr(Path, "rename", flaky)
    with pytest.raises(rename.RenameError) as e:
        rename.rename(folder / "встреча.m4a", "Планёрка")
    if sys.platform == "win32":
        assert e.value.busy and "открыт в другой программе" in str(e.value)
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before


def test_contents_failure_puts_names_and_contents_back(folder, monkeypatch):
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    real = rename.os.replace
    n = []

    def flaky(a, b):
        n.append(b)
        if len(n) == 3:
            raise PermissionError(13, "нет прав")
        return real(a, b)
    monkeypatch.setattr(rename.os, "replace", flaky)
    with pytest.raises(rename.RenameError, match="Нет прав"):
        rename.rename(folder / "встреча.m4a", "Планёрка")
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to rename an open file")
def test_open_recording_is_reported_busy(folder):
    before = names(folder)
    with open(folder / "встреча.m4a", "rb"):
        with pytest.raises(rename.RenameError) as e:
            rename.rename(folder / "встреча.m4a", "Планёрка")
    assert e.value.busy and names(folder) == before
    assert rename.rename(folder / "встреча.m4a", "Планёрка").name == "Планёрка.m4a"  # closed: works


def test_case_only_and_same_name(folder):
    assert rename.rename(folder / "встреча.m4a", "встреча").name == "встреча.m4a"
    new = rename.rename(folder / "встреча.m4a", "Встреча")
    assert new.name == "Встреча.m4a" and (folder / "Встреча.gigaam-v4-rnnt.txt").exists()


def test_contour_labels_follow_the_recording(folder):
    (folder / "calib").mkdir()
    (folder / "calib" / "contours.json").write_text(json.dumps({"встреча": [1], "другая": [2]}), encoding="utf-8")
    rename.rename(folder / "встреча.m4a", "Планёрка")
    db = json.loads((folder / "calib" / "contours.json").read_text(encoding="utf-8"))
    assert db == {"Планёрка": [1], "другая": [2]}


def test_missing_recording(folder):
    with pytest.raises(rename.RenameError, match="не найден"):
        rename.rename(folder / "нет.m4a", "x")


def test_partial_still_resumes_after_rename(tmp_path, monkeypatch):
    import pipeline

    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(b"audio")
    runner = pipeline.Runner(pipeline.Options(threads=4), runs=None, models_dir=tmp_path)
    state = {"version": pipeline.PARTIAL_VERSION, **pipeline._fingerprint(rec), "tag": runner.tag, "lang": "ru",
             "words": False, "spans": [[0, 5]], "next": 1, "pos": 5.0, "segments": []}
    results.Result.of(rec, runner.tag).path(results.PARTIAL).write_text(json.dumps(state), encoding="utf-8")
    new = rename.rename(rec, "Планёрка")
    got, why = runner.resumable(pipeline.Job(new))
    assert got and not why


def test_name_of_another_recording_is_refused(folder):
    (folder / "Планёрка.wav").write_bytes(b"x")
    with pytest.raises(rename.RenameError, match="Планёрка.wav"):
        rename.rename(folder / "встреча.m4a", "Планёрка")


def test_same_name_other_extension_keeps_results_in_place(folder):
    (folder / "встреча.wav").write_bytes(b"x")
    rename.rename(folder / "встреча.m4a", "Планёрка")
    assert (folder / "Планёрка.m4a").exists() and (folder / "встреча.gigaam-v4-rnnt.txt").exists()
    assert not (folder / "Планёрка.gigaam-v4-rnnt.txt").exists()


def test_result_not_in_utf8_is_renamed_as_is(folder):
    (folder / "встреча.gigaam-v4-rnnt.speakers.txt").write_bytes("# встреча.gigaam-v4-rnnt\nРаз".encode("cp1251"))
    rename.rename(folder / "встреча.m4a", "Планёрка")
    assert (folder / "Планёрка.gigaam-v4-rnnt.speakers.txt").read_bytes().startswith("# встреча".encode("cp1251"))


def test_unreadable_result_after_moves_puts_everything_back(folder, monkeypatch):
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    real = Path.read_bytes

    def locked(self):
        if self.name.startswith("Планёрка") and self.name.endswith(".review.html"):
            raise PermissionError(13, "занят")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", locked)
    with pytest.raises(rename.RenameError):
        rename.rename(folder / "встреча.m4a", "Планёрка")
    monkeypatch.setattr(Path, "read_bytes", real)
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before


def test_too_long_path_is_refused_before_anything(folder):
    with pytest.raises(rename.RenameError, match="длинное"):
        rename.rename(folder / "встреча.m4a", "я" * 199)


def test_old_contour_keys_by_result_name_follow_too(folder):
    (folder / "calib").mkdir()
    db = {"встреча.gigaam-v4-ctc": [1], "встреча": [2], "встреча.v2": [3]}
    (folder / "calib" / "contours.json").write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    rename.rename(folder / "встреча.m4a", "Планёрка")
    got = json.loads((folder / "calib" / "contours.json").read_text(encoding="utf-8"))
    assert sorted(got) == ["Планёрка", "встреча.v2"] and sorted(got["Планёрка"]) == [1, 2]
