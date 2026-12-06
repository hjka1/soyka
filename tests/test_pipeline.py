"""One recording's run (pipeline.Runner) and result naming (results.py): fake model, no audio, no ffmpeg."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pipeline  # noqa: E402
import rename_whisper_results as rename  # noqa: E402
import results  # noqa: E402
from asr.base import Chunk, Segment, Transcript, Word  # noqa: E402


def res(folder: Path, kind: str, tag: str = "gigaam-v4-rnnt", stem: str = "встреча") -> Path:
    """Файл результата записи stem из папки folder (results.py)."""
    return results.Result(folder, stem, tag).path(kind)


# ---------------------------------------------------------------- names
def test_every_model_has_a_tag_whisper_with_size():
    assert results.tag("gigaam-v4-rnnt") == "gigaam-v4-rnnt"
    assert results.tag("whisper") == "whisper-medium"
    assert results.tag("whisper", "large-v3") == "whisper-large-v3"
    assert results.tag("whisper", "C:/models/My Whisper.v2") == "whisper-my-whisper-v2"  # a folder as --model
    assert results.is_tag(results.tag("whisper", ".")) and results.is_tag(results.tag("whisper", "!!"))
    r = results.Result.of(Path("C:/rec/встреча.v2/встреча.v2.m4a"), "whisper-small")
    assert r.path(results.SPEAKERS) == Path("C:/rec/встреча.v2/whisper-small/встреча.v2 – спикеры.txt")
    assert r.path(results.REVIEW) == Path("C:/rec/встреча.v2/whisper-small/служебные/встреча.v2.review.json")
    assert results.recording_file(Path("C:/rec/в/в.m4a"), results.PROGRESS) == Path("C:/rec/в/служебные/в.progress.txt")
    assert r.base == "встреча.v2.whisper-small"


def test_parse_and_find_keep_recordings_apart(tmp_path):
    got = results.parse(Path("C:/r/встреча.v2/gigaam-v4-ctc/встреча.v2 – спикеры.txt"))
    assert got == (results.Result(Path("C:/r/встреча.v2"), "встреча.v2", "gigaam-v4-ctc"), results.SPEAKERS)
    got = results.parse(Path("C:/r/в/whisper-small/служебные/в.review.json"))
    assert got == (results.Result(Path("C:/r/в"), "в", "whisper-small"), results.REVIEW)
    assert results.parse(Path("C:/r/в/заметки/в – текст.txt")) is None  # not a model folder
    assert results.parse(Path("C:/r/в/gigaam-v4-rnnt/в.txt")) is None
    assert results.parse(Path("C:/r/в/служебные/в.progress.txt")) is None
    assert results.parse_flat(Path("C:/r/встреча.v2.gigaam-v4-ctc.speakers.txt")) == (
        results.Result(Path("C:/r/встреча.v2"), "встреча.v2", "gigaam-v4-ctc"), results.SPEAKERS)
    assert results.parse_flat(Path("C:/r/встреча.txt")) is None  # no model tag
    for t in ["whisper-medium", "gigaam-v4-rnnt"]:
        results.prepared(res(tmp_path, results.AUTO, t)).write_text("{}", encoding="utf-8")
    results.prepared(res(tmp_path, results.TEXT, "gigaam-v4-ctc")).write_text("", encoding="utf-8")
    (tmp_path / "заметки").mkdir()
    got = sorted(r.tag for r in results.find(tmp_path, "встреча", results.AUTO))
    assert got == ["gigaam-v4-rnnt", "whisper-medium"]
    assert results.find(tmp_path / "нет", "встреча", results.AUTO) == []


def test_place_copies_outside_files_into_their_own_folder(tmp_path):
    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(b"audio")
    home = results.place(rec)
    assert home == tmp_path / "встреча" / "встреча.m4a" and home.read_bytes() == b"audio" and rec.exists()
    assert results.placed(home) and results.place(home) == home and results.place(rec) == home  # copied once
    other = tmp_path / "встреча.mp4"  # same name, another file: its own folder
    other.write_bytes(b"video")
    assert results.place(other) == tmp_path / "встреча (2)" / "встреча (2).mp4"
    rec.write_bytes(b"new audio")  # the original changed: not the same copy any more
    assert results.home_of(rec) == tmp_path / "встреча (3)" / "встреча (3).m4a"


def test_copy_renamed_in_the_window_is_still_the_same_recording(tmp_path, monkeypatch):
    import rename

    monkeypatch.setattr(rename.places, "calibration", lambda: tmp_path / "calib")
    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(b"audio")
    new = rename.rename(results.place(rec), "Планёрка")
    assert new == tmp_path / "Планёрка" / "Планёрка.m4a"
    assert results.home_of(rec) == new and results.place(rec) == new  # no second copy, no second run
    assert not (tmp_path / "встреча").exists()


def test_recording_stem_from_media_name_or_file_name():
    assert results.recording_stem(Path("x.gigaam-v4-rnnt.review.json"), {"media": "2026.12.05.m4a"}) == "2026.12.05"
    assert results.recording_stem(Path("2026.12.05.whisper-small.review.json")) == "2026.12.05"
    assert results.recording_stem(Path("старое.имя.review.json")) == "старое.имя"


# ---------------------------------------------------------------- run
class Fake:
    name, model, device, label = "gigaam-v4-rnnt", None, "cpu", "gigaam-v4-rnnt"

    def __init__(self, segs, hook=None):
        self.segs, self.hook, self.calls = segs, hook, []

    def transcribe(self, wav, lang, words, spans=None, first=0, ready=None):
        """One chunk per segment; hook(i) runs while chunk i is being recognised."""
        self.calls.append((spans, first))
        spans = spans or [(s.start, s.end) for s in self.segs]
        self.recognized = []

        def gen():
            for i in range(first, len(spans)):
                got = ready(spans, i) if ready else None
                if got is not None:
                    yield Chunk(i, *spans[i], got)
                    continue
                if self.hook:
                    self.hook(i)
                self.recognized.append(i)
                yield Chunk(i, *spans[i], [self.segs[i]])
        return Transcript(60.0, spans, gen())


class Rec:
    """Progress stand-in: remembers the calls."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name, *a)) or 0


SEGS = [Segment(0, 5, "Раз.", [Word(0, 5, " Раз.")]), Segment(5, 6, "", []),
        Segment(6, 10, "Два.", [Word(6, 10, " Два.")]), Segment(10, 20, "Три.", [Word(10, 20, " Три.")])]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.audio, "to_wav", lambda src, dst, track=None: None)
    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(b"")
    progs = []

    def make(hook=None, **opts):
        def progress(recording, stages):
            progs.append(Rec())
            return progs[-1]
        runner = pipeline.Runner(pipeline.Options(threads=4, **opts), progress=progress, runs=tmp_path / "runs.jsonl")
        runner.model = Fake(SEGS, hook)
        runner.roles_ready = True
        return runner
    return make, pipeline.Job(rec), progs, tmp_path


def test_run_writes_named_results_and_skips_when_done(setup):
    make, job, progs, tmp = setup
    runner = make()
    out = runner.run(job)
    txt = res(tmp, results.TEXT)
    assert out.result.path(results.TEXT) == txt and not out.stopped and not out.skipped
    assert txt.read_text(encoding="utf-8").splitlines() == ["[00:00:00] Раз.", "[00:00:06] Два.", "[00:00:10] Три."]
    srt = res(tmp, results.SRT).read_text(encoding="utf-8")
    assert [b.split("\n")[0] for b in srt.split("\n\n") if b] == ["1", "2", "3"]  # no gap for the empty segment
    assert ("finish",) in progs[0].calls
    row = json.loads((tmp / "runs.jsonl").read_text(encoding="utf-8"))
    assert row["audio_sec"] == 60.0 and row["asr"] == "gigaam-v4-rnnt" and row["threads"] == 4
    assert runner.done(job) and runner.run(job).skipped


def test_stop_now_keeps_text_so_far_and_run_is_not_done(setup):
    make, job, progs, tmp = setup
    stop = pipeline.Stop()
    runner = make(hook=lambda i: i == 2 and stop.now())  # pressed while the 3rd chunk is recognised
    out = runner.run(job, stop)
    lines = res(tmp, results.TEXT).read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["[00:00:00] Раз.", "[00:00:06] Два."] and lines[-1].startswith(pipeline.STOP_MARK)
    assert "00:00:10" in out.stopped and not runner.done(job)
    assert progs[0].calls[-1][0] == "stopped"
    assert not (tmp / "runs.jsonl").exists()  # an interrupted run says nothing about speed


def test_stopped_run_continues_where_it_stopped(setup):
    make, job, progs, tmp = setup
    stop = pipeline.Stop()
    make(hook=lambda i: i == 2 and stop.now(), speakers=False).run(job, stop)
    partial = res(tmp, results.PARTIAL)
    assert json.loads(partial.read_text(encoding="utf-8"))["next"] == 3
    runner = make()
    out = runner.run(job)  # same model, same recording: from chunk 4 on
    assert runner.model.calls[-1] == ([[0, 5], [5, 6], [6, 10], [10, 20]], 3) and out.resumed_from == 10
    assert runner_text(tmp).splitlines() == ["[00:00:00] Раз.", "[00:00:06] Два.", "[00:00:10] Три."]
    assert not partial.exists() and runner.done(job)
    assert not (tmp / "runs.jsonl").exists()  # a resumed run says nothing about speed either


def test_resume_refused_when_recording_changed_or_restart(setup):
    make, job, progs, tmp = setup
    stop = pipeline.Stop()
    make(hook=lambda i: i == 1 and stop.now()).run(job, stop)
    runner = make()
    assert runner.resumable(job)[0] is not None
    assert runner.resumable(pipeline.Job(job.recording, restart=True)) == (None, "")
    assert "без времени слов" in make(speakers=True).resumable(job)[1]
    job.recording.write_bytes(b"other")
    assert "изменился" in runner.resumable(job)[1]
    runner.run(job)
    assert runner.model.calls[-1] == (None, 0)  # from the start


def test_pause_holds_until_resumed_from_another_thread():
    import threading
    stop = pipeline.Stop()
    stop.pause()
    assert stop.paused
    threading.Timer(0.05, stop.resume).start()
    assert stop.wait() is False and not stop.paused
    stop.pause()
    threading.Timer(0.05, stop.now).start()
    assert stop.wait() is True  # stop also releases a pause


def test_one_person_skips_voice_segmentation():
    assert pipeline.stages(True, 1) == [pipeline.STAGE_AUDIO, pipeline.STAGE_TEXT, "Интонация"]
    assert "Разметка голосов" in pipeline.stages(True, 2)


def test_ctrl_c_saves_text_and_stops_the_queue(setup):
    make, job, progs, tmp = setup

    def hook(i):
        if i == 2:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        make(hook=hook).run(job)
    lines = res(tmp, results.TEXT).read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[00:00:00] Раз." and lines[-1].startswith(pipeline.STOP_MARK)
    assert progs[0].calls[-1][0] == "stopped"


def stop_in_roles(monkeypatch, stop):
    import speakers

    def roles(*a, progress=None, **k):
        stop.now()
        progress.update(1, 10, "фрагменты")  # sherpa-onnx callback: raises, diarization stops
        raise AssertionError("not reached")
    monkeypatch.setattr(speakers, "run", roles)


def test_stop_during_roles_keeps_text(setup, monkeypatch):
    make, job, progs, tmp = setup
    stop = pipeline.Stop()
    stop_in_roles(monkeypatch, stop)
    runner = make(speakers=True)
    out = runner.run(job, stop)
    assert "текст готов" in out.stopped and runner_text(tmp).endswith("Три.")
    assert not res(tmp, results.SPEAKERS).exists() and not runner.done(job)


def test_stopped_rerun_leaves_previous_full_result(setup, monkeypatch):
    make, job, progs, tmp = setup
    full = {".txt": "[00:00:00] Прежний полный текст.\n", ".speakers.txt": "прежние роли\n"}
    for kind, text in full.items():
        results.prepared(res(tmp, kind)).write_text(text, encoding="utf-8")
    stop = pipeline.Stop()
    out = make(hook=lambda i: i == 2 and stop.now(), speakers=True, force=True).run(job, stop)  # stopped in text
    assert "не тронут" in out.stopped
    stop = pipeline.Stop()
    stop_in_roles(monkeypatch, stop)
    out = make(speakers=True, force=True).run(job, stop)  # text done, stopped in roles: new text is not half a set
    assert "не тронут" in out.stopped
    for kind, text in full.items():
        assert res(tmp, kind).read_text(encoding="utf-8") == text


def test_no_speech_counts_as_done(setup):
    make, job, progs, tmp = setup
    runner = make(speakers=True)
    runner.model = Fake([])
    runner.run(job)
    assert runner.done(job)


def runner_text(tmp):
    return res(tmp, results.TEXT).read_text(encoding="utf-8").strip()


def test_text_time_excludes_audio_extraction(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    seen = {}
    clock = iter([100.0, 107.0, 107.0, 107.0, 107.0, 107.0])
    monkeypatch.setattr(pipeline.time, "time", lambda: next(clock, 107.0))

    def roles(wav, words, names, title, *a, params=None, **k):
        seen.update(params)
        return {"txt": "", "md": "", "html": "", "data": {}, "n": 1, "named": {}}
    monkeypatch.setattr(speakers, "run", roles)
    out = make(speakers=True).run(job)
    assert out.text_sec == 7.0 and seen["text_sec"] == 7  # one number in .auto.json and runs.jsonl


# ---------------------------------------------------------------- old Whisper names
def test_rename_old_whisper_results(tmp_path, capsys, monkeypatch):
    (tmp_path / "встреча.m4a").write_bytes(b"")
    (tmp_path / "встреча.txt").write_text("[00:00:00] Раз.\n", encoding="utf-8")
    (tmp_path / "встреча.progress.txt").write_text("Готово\n", encoding="utf-8")
    (tmp_path / "встреча.auto.json").write_text(json.dumps({"params": {"asr": "whisper", "model": "small"}}),
                                               encoding="utf-8")
    data = {"title": "встреча", "media": "встреча.m4a", "turns": [{"note": "</script>"}]}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    (tmp_path / "встреча.review.html").write_text(f"<script>\n{rename.EMBED}{blob};\n</script>\n", encoding="utf-8")
    (tmp_path / "заметки.txt").write_text("не результат", encoding="utf-8")  # no recording named so

    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path)])
    rename.main()
    assert (tmp_path / "встреча.txt").exists() and "--apply" in capsys.readouterr().out  # dry run changes nothing
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path), "--apply"])
    rename.main()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["встреча.m4a", "встреча.progress.txt", "встреча.whisper-small.auto.json",
                     "встреча.whisper-small.review.html", "встреча.whisper-small.txt", "заметки.txt"]
    auto = json.loads((tmp_path / "встреча.whisper-small.auto.json").read_text(encoding="utf-8"))
    assert auto["stem"] == "встреча.whisper-small"
    page = (tmp_path / "встреча.whisper-small.review.html").read_text(encoding="utf-8")
    assert '"stem": "встреча.whisper-small"' in page and "<\\/script>" in page


def test_after_stop_in_roles_only_roles_are_done_next_time(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    stop = pipeline.Stop()
    stop_in_roles(monkeypatch, stop)
    make(speakers=True).run(job, stop)
    partial = res(tmp, results.PARTIAL)
    assert json.loads(partial.read_text(encoding="utf-8"))["next"] == 4  # the whole text, with word times
    got = {}

    def roles(wav, words, *a, **k):
        got["words"] = [w["word"] for w in words]
        return {"txt": "роли\n", "md": "", "html": "", "data": {}, "n": 1, "named": {}}
    monkeypatch.setattr(speakers, "run", roles)
    runner = make(speakers=True)
    runner.run(job)
    assert runner.model.calls[-1][1] == 4  # no chunk recognised again
    assert got["words"] == [" Раз.", " Два.", " Три."] and runner.done(job) and not partial.exists()


def test_pause_after_stop_does_not_hang():
    stop = pipeline.Stop()
    stop.now()
    stop.pause()
    assert stop.wait() is True and not stop.paused


def test_damaged_partial_starts_over(setup):
    make, job, progs, tmp = setup
    st = {"version": pipeline.PARTIAL_VERSION, **pipeline._fingerprint(job.recording), "lang": "ru"}
    results.prepared(res(tmp, results.PARTIAL)).write_text(json.dumps(st), encoding="utf-8")
    runner = make()
    assert "повреждён" in runner.resumable(job)[1]
    runner.run(job)
    assert runner.model.calls[-1] == (None, 0) and runner.done(job)


def test_people_and_no_prosody_reach_roles(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    got = {}

    def roles(wav, words, *a, **k):
        got.update(k)
        return {"txt": "роли\n", "md": "интонация\n", "html": "", "data": {}, "n": 1, "named": {}}
    monkeypatch.setattr(speakers, "run", roles)
    job.people, job.clusters = ["Анна"], 1
    runner = make(speakers=True, prosody=False)
    runner.run(job)
    assert got["people"] == ["Анна"] and got["with_prosody"] is False
    assert res(tmp, results.SPEAKERS).exists()
    assert not res(tmp, results.PROSODY).exists()
    assert json.loads((tmp / "runs.jsonl").read_text(encoding="utf-8"))["prosody"] is False
    assert pipeline.stages(True, 1, False) == [pipeline.STAGE_AUDIO, pipeline.STAGE_TEXT]


def test_intonation_switched_on_later_means_not_done_and_off_drops_old_table(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    monkeypatch.setattr(speakers, "run", lambda *a, **k: {"txt": "роли\n", "md": "интонация\n", "html": "", "data": {},
                                                          "n": 1, "named": {}})
    prosody = res(tmp, results.PROSODY)
    make(speakers=True).run(job)
    assert prosody.exists()
    make(speakers=True, prosody=False, force=True).run(job)
    assert not prosody.exists()  # the old table belongs to other roles
    assert make(speakers=True, prosody=False).done(job) and not make(speakers=True).done(job)



def test_apply_review_keeps_a_run_without_intonation_without_it(tmp_path, monkeypatch):
    import apply_review
    import speakers

    monkeypatch.setattr(speakers.places, "resource", lambda name: ROOT / name)
    turns = [{"spk": 0, "start": 0.0, "end": 1.0, "words": [{"word": " Раз", "start": 0.0, "end": 1.0}]}]
    for tr in turns:
        speakers._plain(tr)
    data = speakers.export(turns, {}, ["Анна"], "t", "встреча.m4a", {"prosody": False})
    apply_review.rebuild(data, results.Result(tmp_path, "встреча", "gigaam-v4-rnnt"))
    assert res(tmp_path, results.SPEAKERS).exists()
    assert not res(tmp_path, results.PROSODY).exists()


def test_two_source_recording_gives_tracks_to_roles_and_feeds_users_voice(setup, monkeypatch):
    import numpy as np
    import speakers

    make, job, progs, tmp = setup
    monkeypatch.setattr(pipeline.audio, "tracks", lambda p: {"mix": 0, "mic": 1, "sys": 2})
    pulled = []
    monkeypatch.setattr(pipeline.audio, "to_wav", lambda src, dst, track=None: pulled.append((dst.name, track)))
    monkeypatch.setattr(pipeline.places, "me", lambda: "Миша")
    got, saved = {}, []

    def roles(wav, words, *a, **k):
        got.update(k)
        return {"txt": "роли\n", "md": "", "html": "", "data": {}, "n": 2, "named": {}, "me_emb": np.ones(4)}
    monkeypatch.setattr(speakers, "run", roles)
    monkeypatch.setattr(speakers, "save_profile", lambda name, emb: saved.append(name))
    make(speakers=True).run(job)
    assert pulled == [("audio.wav", 0), ("mic.wav", 1), ("sys.wav", 2)]
    assert [p.name for p in got["split"][:2]] == ["mic.wav", "sys.wav"] and got["split"][2] == "Миша"
    assert saved == ["Миша"]
    monkeypatch.setattr(pipeline.places, "me", lambda: "")  # не назвался: подпись «Я», голос не копится
    make(speakers=True, force=True).run(job)
    assert got["split"][2] == "Я" and saved == ["Миша"]


def test_plain_recording_has_no_split(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    monkeypatch.setattr(pipeline.audio, "tracks", lambda p: {})
    got = {}
    monkeypatch.setattr(speakers, "run", lambda wav, words, *a, **k: got.update(k) or {
        "txt": "", "md": "", "html": "", "data": {}, "n": 1, "named": {}})
    make(speakers=True).run(job)
    assert got["split"] is None


# ---------------------------------------------------------------- текст на ходу вместо распознавания
def live_draft(tmp, covered, phrases):
    import live

    d = live.Draft([live.Phrase(src, a, b, text, "", [(a, b, " " + text)]) for src, a, b, text in phrases], covered)
    results.prepared(live.data_path(tmp / "встреча.m4a")).write_text(json.dumps(d.to_json(), ensure_ascii=False), encoding="utf-8")
    live.stamp(tmp / "встреча.m4a")


def test_live_text_replaces_recognition_where_heard_and_keeps_sources(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    # прослушано 0–9 с обоими источниками: кусок 10–20 распознаётся, 6–10 – нет (конец 10 в пределах LIVE_EDGE)
    live_draft(tmp, [("mic", 0.0, 9.6), ("sys", 0.0, 9.6)],
               [("sys", 0.2, 4.0, "Привет."), ("mic", 6.5, 9.0, "Да."), ("sys", 5.2, 5.6, "Ага.")])
    words = {}
    monkeypatch.setattr(speakers, "run", lambda wav, w, *a, **k: words.update(w=w) or {
        "txt": "", "md": "", "html": "", "data": {}, "n": 2, "named": {}})
    runner = make(speakers=True)
    out = runner.run(job)
    assert runner.model.recognized == [3] and out.from_live == 3
    assert runner_text(tmp).splitlines() == ["[00:00:00] Привет.", "[00:00:05] Ага.", "[00:00:06] Да.",
                                             "[00:00:10] Три."]
    assert [(w["word"], w.get("src")) for w in words["w"]] == [
        (" Привет.", "sys"), (" Ага.", "sys"), (" Да.", "mic"), (" Три.", None)]
    assert not (tmp / "runs.jsonl").exists()  # быстрый текст не портит оценку скорости


def test_live_text_is_ignored_for_another_model_or_restart(setup):
    make, job, progs, tmp = setup
    live_draft(tmp, [("mic", 0.0, 60.0)], [("mic", 0.2, 4.0, "Привет.")])
    runner = make(asr="whisper")
    runner.tag = "whisper-medium"
    runner.run(job)
    assert runner.model.recognized == [0, 1, 2, 3]
    job.restart = True
    runner = make(force=True)
    runner.run(job)
    assert runner.model.recognized == [0, 1, 2, 3]
    job.restart = False
    runner = make(force=True)
    runner.run(job)
    assert runner.model.recognized == [0, 1, 2, 3]  # --force – тоже заново
    runner = make()
    assert runner.live_share(job, 60.0) == 1.0 and runner.live_share(job, 120.0) == 0.5


def test_own_speakers_setting_of_a_recording_wins(setup, monkeypatch):
    import speakers

    make, job, progs, tmp = setup
    called = []
    monkeypatch.setattr(speakers, "run", lambda *a, **k: called.append(1) or {
        "txt": "роли\n", "md": "", "html": "", "data": {}, "n": 1, "named": {}})
    runner = make(speakers=False)
    runner.roles_ready = True  # модели разметки не качать
    job.speakers = True
    runner.run(job)
    assert called and res(tmp, results.SPEAKERS).exists() and runner.done(job)
    job.speakers = False
    assert make(speakers=True).done(job)  # своя настройка без спикеров: текста достаточно


def test_mic_words_trusts_known_source():
    import numpy as np
    import speakers

    words = [{"start": 0.0, "end": 0.5, "word": " да", "src": "sys"}, {"start": 0.5, "end": 1.0, "word": " нет", "src": "mic"}]
    loud = np.ones(16000, dtype=np.float32)
    assert speakers.mic_words(words, loud, np.zeros(16000, dtype=np.float32), 16000) == [False, True]


def test_whole_recording_heard_live_skips_the_search_for_speech(setup, monkeypatch):
    make, job, progs, tmp = setup
    live_draft(tmp, [("mic", 0.0, 59.8)], [("mic", 0.2, 4.0, "Привет."), ("mic", 30.0, 31.0, "Пока.")])
    monkeypatch.setattr(pipeline, "_wav_seconds", lambda wav: 60.0)
    runner = make()
    runner.run(job)
    assert runner.model.calls == [([(0.0, 60.0)], 0)] and runner.model.recognized == []
    assert runner_text(tmp).splitlines() == ["[00:00:00] Привет.", "[00:00:30] Пока."]


def test_names_from_live_reach_roles_and_named_voices_are_learned(setup, monkeypatch):
    import live
    import numpy as np
    import speakers

    make, job, progs, tmp = setup
    d = live.Draft([live.Phrase("mic", 0.2, 4.0, "Привет.", "", [(0.2, 4.0, " Привет.")], voice=1),
                    live.Phrase("mic", 6.0, 9.0, "Да.", "", [(6.0, 9.0, " Да.")], voice=2)],
                   [("mic", 0.0, 60.0)], {"1": {"name": "Анна", "user": True, "me": False},
                                          "2": {"name": "", "user": False, "me": False}})
    results.prepared(live.data_path(job.recording)).write_text(json.dumps(d.to_json(), ensure_ascii=False), encoding="utf-8")
    live.stamp(job.recording)
    got, learned = {}, []
    monkeypatch.setattr(speakers, "run", lambda wav, w, *a, **k: got.update(k) or {
        "txt": "", "md": "", "html": "", "data": {}, "n": 2, "named": {}, "learn": {"Анна": np.ones(3)}})
    monkeypatch.setattr(speakers, "learn_voice", lambda name, e: learned.append(name) or "ок")
    make(speakers=True).run(job)
    assert got["hints"] == [(0.2, 4.0, "Анна", True)] and learned == ["Анна"]
    job.restart = True  # «Заново»: без подсказок с хода
    make(speakers=True, force=True).run(job)
    assert got["hints"] == []
