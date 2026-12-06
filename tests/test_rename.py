"""Renaming a recording with its results (rename.py): all or nothing, names inside the files follow."""
import json
import os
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


TAGS = ("gigaam-v4-rnnt", "whisper-medium")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """Записи в своих папках: tmp/встреча/встреча.m4a с результатами двух моделей, рядом tmp/встреча.v2/."""
    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    rec = tmp_path / "встреча" / "встреча.m4a"
    rec.parent.mkdir()
    rec.write_bytes(b"audio")
    for tag in TAGS:
        res = results.Result.of(rec, tag)
        data = {"title": res.base, "media": "встреча.m4a", "stem": res.base, "turns": []}
        put(res.path(results.TEXT), "[00:00:00] Раз.\n")
        put(res.path(results.SPEAKERS), f"# {res.base}\n\n[00:00:00] Анна: Раз.\n")
        put(res.path(results.AUTO), json.dumps(data, ensure_ascii=False))
        put(res.path(results.PAGE), page(data))
    put(results.Result.of(rec, "gigaam-v4-ctc").path(results.PARTIAL),
        json.dumps({"media": "встреча.m4a", "size": 5, "next": 1}))
    put(results.recording_file(rec, results.PROGRESS), "Готово")
    put(results.recording_file(rec, results.LIVE_TEXT), "[00:00:00] Раз.")
    put(results.recording_file(rec, results.LIVE_DATA), "{}")
    other = tmp_path / "встреча.v2" / "встреча.v2.m4a"
    put(other, "other")
    put(results.Result.of(other, "gigaam-v4-rnnt").path(results.TEXT), "чужое")
    return tmp_path


def put(path: Path, text: str) -> None:
    results.prepared(path).write_text(text, encoding="utf-8")


def files(root: Path) -> dict[str, bytes]:
    """Все файлы под root: относительный путь -> содержимое."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def rec(folder: Path) -> Path:
    return folder / "встреча" / "встреча.m4a"


def test_renames_recording_its_folder_all_models_results_and_names_inside(folder):
    new = rename.rename(rec(folder), "Планёрка 05.12")
    home = folder / "Планёрка 05.12"
    assert new == home / "Планёрка 05.12.m4a"  # the dot in the name is not taken for an extension
    assert not (folder / "встреча").exists()
    assert [f for f in files(home) if "встреча" in f] == []  # nothing of the old name stayed behind
    assert sorted(f for f in files(folder) if f.startswith("встреча.v2/")) == [
        "встреча.v2/gigaam-v4-rnnt/встреча.v2 – текст.txt", "встреча.v2/встреча.v2.m4a"]
    for kind in results.RECORDING_FILES:
        assert results.recording_file(new, kind).exists()
    res = {t: results.Result.of(new, t) for t in (*TAGS, "gigaam-v4-ctc")}
    auto = json.loads(res["whisper-medium"].path(results.AUTO).read_text(encoding="utf-8"))
    assert auto == {"title": "Планёрка 05.12.whisper-medium", "media": "Планёрка 05.12.m4a",
                    "stem": "Планёрка 05.12.whisper-medium", "turns": []}
    html = res["gigaam-v4-rnnt"].path(results.PAGE).read_text(encoding="utf-8")
    assert rename.page_data(html)[0]["media"] == "Планёрка 05.12.m4a" and "const KEY = 1;" in html
    head = res["gigaam-v4-rnnt"].path(results.SPEAKERS).read_text(encoding="utf-8").splitlines()[0]
    assert head == "# Планёрка 05.12.gigaam-v4-rnnt"
    partial = json.loads(res["gigaam-v4-ctc"].path(results.PARTIAL).read_text(encoding="utf-8"))
    assert partial["media"] == "Планёрка 05.12.m4a" and partial["next"] == 1


def test_taken_folder_name_changes_nothing(folder):
    put(folder / "Планёрка" / "заметки.txt", "занято")
    before = files(folder)
    with pytest.raises(rename.RenameError, match="уже есть папка"):
        rename.rename(rec(folder), "Планёрка.m4a")
    assert files(folder) == before


def test_recording_outside_its_folder_renames_only_itself_and_results(tmp_path, monkeypatch):
    """Прежняя запись, ещё не в своей папке (rename.py из командной строки): папка вокруг не трогается."""
    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    r = tmp_path / "встреча.m4a"
    r.write_bytes(b"audio")
    put(results.Result.of(r, "gigaam-v4-rnnt").path(results.TEXT), "текст")
    new = rename.rename(r, "Планёрка")
    assert new == tmp_path / "Планёрка.m4a" and sorted(files(tmp_path)) == [
        "gigaam-v4-rnnt/Планёрка – текст.txt", "Планёрка.m4a"]


@pytest.mark.parametrize("bad", ["", "  ", "a:b", "a/b", "итог.", "CON", "lpt1.m4a", "CONOUT$"])
def test_bad_names_are_refused(folder, bad):
    with pytest.raises(rename.RenameError):
        rename.rename(rec(folder), bad)


def test_failure_midway_puts_everything_back(folder, monkeypatch):
    before = files(folder)
    real = Path.rename
    calls = []

    def flaky(self, target):
        calls.append(self.name)
        if len(calls) == 4:
            raise OSError(13, "занят", None, 32)
        return real(self, target)
    monkeypatch.setattr(Path, "rename", flaky)
    with pytest.raises(rename.RenameError) as e:
        rename.rename(rec(folder), "Планёрка")
    if sys.platform == "win32":
        assert e.value.busy and "открыт в другой программе" in str(e.value)
    assert files(folder) == before


def test_contents_failure_puts_names_and_contents_back(folder, monkeypatch):
    before = files(folder)
    real = rename.os.replace
    n = []

    def flaky(a, b):
        n.append(b)
        if len(n) == 3:
            raise PermissionError(13, "нет прав")
        return real(a, b)
    monkeypatch.setattr(rename.os, "replace", flaky)
    with pytest.raises(rename.RenameError, match="Нет прав"):
        rename.rename(rec(folder), "Планёрка")
    assert files(folder) == before


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to rename an open file")
def test_open_recording_is_reported_busy(folder):
    before = files(folder)
    with open(rec(folder), "rb"):
        with pytest.raises(rename.RenameError) as e:
            rename.rename(rec(folder), "Планёрка")
    assert e.value.busy and files(folder) == before
    assert rename.rename(rec(folder), "Планёрка").name == "Планёрка.m4a"  # closed: works


def test_case_only_and_same_name(folder):
    assert rename.rename(rec(folder), "встреча").name == "встреча.m4a"
    new = rename.rename(rec(folder), "Встреча")
    assert new == folder / "Встреча" / "Встреча.m4a" and "Встреча" in os.listdir(folder)
    assert (new.parent / "gigaam-v4-rnnt" / "Встреча – текст.txt").exists()


def test_contour_labels_follow_the_recording(folder):
    (folder / "calib").mkdir()
    (folder / "calib" / "contours.json").write_text(json.dumps({"встреча": [1], "другая": [2]}), encoding="utf-8")
    rename.rename(rec(folder), "Планёрка")
    db = json.loads((folder / "calib" / "contours.json").read_text(encoding="utf-8"))
    assert db == {"Планёрка": [1], "другая": [2]}


def test_missing_recording(folder):
    with pytest.raises(rename.RenameError, match="не найден"):
        rename.rename(folder / "нет.m4a", "x")


def test_partial_still_resumes_after_rename(tmp_path, monkeypatch):
    import pipeline

    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    rec = tmp_path / "встреча" / "встреча.m4a"
    rec.parent.mkdir()
    rec.write_bytes(b"audio")
    runner = pipeline.Runner(pipeline.Options(threads=4), runs=None, models_dir=tmp_path)
    state = {"version": pipeline.PARTIAL_VERSION, **pipeline._fingerprint(rec), "tag": runner.tag, "lang": "ru",
             "words": False, "spans": [[0, 5]], "next": 1, "pos": 5.0, "segments": []}
    put(results.Result.of(rec, runner.tag).path(results.PARTIAL), json.dumps(state))
    new = rename.rename(rec, "Планёрка")
    got, why = runner.resumable(pipeline.Job(new))
    assert got and not why


def test_name_of_another_recording_is_refused(folder):
    (folder / "встреча" / "Планёрка.wav").write_bytes(b"x")
    with pytest.raises(rename.RenameError, match="Планёрка.wav"):
        rename.rename(rec(folder), "Планёрка")


def test_same_name_other_extension_in_the_folder_is_refused(folder):
    (folder / "встреча" / "встреча.wav").write_bytes(b"x")
    before = files(folder)
    with pytest.raises(rename.RenameError, match="встреча.wav"):  # чьи результаты – не понять
        rename.rename(rec(folder), "Планёрка")
    assert files(folder) == before


def test_same_name_other_extension_outside_its_folder_keeps_results_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    for n in ("встреча.m4a", "встреча.wav"):
        (tmp_path / n).write_bytes(b"x")
    put(results.Result.of(tmp_path / "встреча.m4a", "gigaam-v4-rnnt").path(results.TEXT), "текст")
    rename.rename(tmp_path / "встреча.m4a", "Планёрка")
    assert sorted(files(tmp_path)) == ["gigaam-v4-rnnt/встреча – текст.txt", "Планёрка.m4a", "встреча.wav"]


def test_result_not_in_utf8_is_renamed_as_is(folder):
    sp = results.Result.of(rec(folder), "gigaam-v4-rnnt").path(results.SPEAKERS)
    sp.write_bytes("# встреча.gigaam-v4-rnnt\nРаз".encode("cp1251"))
    new = rename.rename(rec(folder), "Планёрка")
    got = results.Result.of(new, "gigaam-v4-rnnt").path(results.SPEAKERS).read_bytes()
    assert got.startswith("# встреча".encode("cp1251"))


def test_unreadable_result_after_moves_puts_everything_back(folder, monkeypatch):
    before = files(folder)
    real = Path.read_bytes

    def locked(self):
        if self.name.startswith("Планёрка") and self.name.endswith(results.NAMES[results.PAGE]):
            raise PermissionError(13, "занят")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", locked)
    with pytest.raises(rename.RenameError):
        rename.rename(rec(folder), "Планёрка")
    monkeypatch.setattr(Path, "read_bytes", real)
    assert files(folder) == before


def test_too_long_path_is_refused_before_anything(folder):
    with pytest.raises(rename.RenameError, match="длинное"):
        rename.rename(rec(folder), "я" * 199)


def test_old_contour_keys_by_result_name_follow_too(folder):
    (folder / "calib").mkdir()
    db = {"встреча.gigaam-v4-ctc": [1], "встреча": [2], "встреча.v2": [3]}
    (folder / "calib" / "contours.json").write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    rename.rename(rec(folder), "Планёрка")
    got = json.loads((folder / "calib" / "contours.json").read_text(encoding="utf-8"))
    assert sorted(got) == ["Планёрка", "встреча.v2"] and sorted(got["Планёрка"]) == [1, 2]
