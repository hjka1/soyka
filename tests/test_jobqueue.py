"""The window's queue (jobqueue.py): items, persistence, the worker thread, deferred rename, estimates.
Fake model from test_pipeline, no audio, no ffmpeg."""
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from errors import SaysoError  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))

import estimate  # noqa: E402
import jobqueue  # noqa: E402
import pipeline  # noqa: E402
from test_pipeline import SEGS, Fake  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.audio, "to_wav", lambda src, dst, track=None: None)
    monkeypatch.setattr(estimate.places, "runs", lambda: tmp_path / "runs.jsonl")
    recs = tmp_path / "rec"
    recs.mkdir()
    for n in ("a.m4a", "b.mp4", "c.wav"):
        (recs / n).write_bytes(n.encode())
    (recs / "notes.txt").write_text("не запись", encoding="utf-8")
    q = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 60.0)
    q.set_options(speakers=False, threads=4)
    hooks = {}

    def make_runner(opts):
        r = pipeline.Runner(opts, runs=tmp_path / "runs.jsonl", models_dir=tmp_path)
        r.model = Fake(SEGS, lambda i: hooks.get("chunk", lambda i: None)(i))
        r.roles_ready = True  # модели разметки голосов не качать
        return r
    events = []
    w = jobqueue.Worker(q, events.append, make_runner)
    return q, w, events, hooks, recs


def states(w):
    return [(it["name"], it["state"]) for it in w.snapshot()["items"]]


def test_add_expands_folders_skips_other_files_and_duplicates(env, tmp_path):
    q, w, events, hooks, recs = env
    assert [Path(i.path).name for i in q.add([recs])] == ["a.m4a", "b.mp4", "c.wav"]
    assert q.add([recs / "a.m4a", recs / "notes.txt"]) == []
    r = q.add_report([recs / "a.m4a", recs / "notes.txt", recs])
    assert r["added"] == [] and r["unsupported"] == ["notes.txt"]  # не запись внутри папки – не в счёт
    assert r["duplicates"] == ["a.m4a", "a.m4a", "b.mp4", "c.wav"]
    q.move(q.items[2].id, 0)
    assert q.set_clusters(q.items[0].id, 2) == "" and q.add_person(q.items[0].id, "Анна") == ""
    again = jobqueue.Queue(tmp_path / "queue.json")  # the window was closed and opened again
    assert [Path(i.path).name for i in again.items] == ["c.wav", "a.m4a", "b.mp4"]
    assert again.items[0].clusters == 2 and again.items[0].people == ["Анна"] and again.items[0].duration == 60.0
    assert again.opts.speakers is False and again.opts.threads == 4


def test_people_never_exceed_participants(env):
    q, w, events, hooks, recs = env
    it = q.add([recs / "a.m4a"])[0]
    assert q.set_clusters(it.id, 1) == ""
    assert q.add_person(it.id, "Анна") == ""
    assert "увеличьте" in q.add_person(it.id, "Борис")
    assert "уже" in q.add_person(it.id, "Анна")
    assert q.set_clusters(it.id, -1) == "" and q.add_person(it.id, "Борис") == ""  # auto: any number
    assert "уберите" in q.set_clusters(it.id, 1)
    q.forget_person("Анна")
    assert it.people == ["Борис"]


def test_worker_runs_items_in_order_and_skips_done(env):
    q, w, events, hooks, recs = env
    q.add([recs])
    w.start()
    w.wait(10)
    assert states(w) == [("a.m4a", "done"), ("b.mp4", "done"), ("c.wav", "done")]
    assert [e["id"] for e in events if e["type"] == "done"] == [i.id for i in q.items]
    assert events[-1]["type"] == "idle"
    rows = w.snapshot()["items"]
    assert [r["page"] for r in rows] == [False] * 3  # без спикеров – страницы правок нет
    (recs / f"a.{rows[0]['result'].split('.', 1)[1]}.review.html").write_text("x", encoding="utf-8")
    assert w.snapshot()["items"][0]["page"] is True
    events.clear()
    w.start()
    w.wait(10)
    assert [e["type"] for e in events] == ["idle"]  # nothing left to do


def test_stop_now_keeps_place_and_next_start_continues(env):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a", recs / "b.mp4"])
    reached = threading.Event()

    def hold(i):
        if i == 2:
            reached.set()
            w.stop_now()
    hooks["chunk"] = hold
    w.start()
    w.wait(10)
    assert reached.is_set()
    snap = w.snapshot()["items"]
    assert snap[0]["state"] == "paused" and snap[0]["pos"] == 10 and snap[1]["state"] == "queued"
    hooks.clear()
    w.start()
    w.wait(10)
    assert states(w) == [("a.m4a", "done"), ("b.mp4", "done")]


def test_stop_after_current_finishes_it_and_stops(env):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a", recs / "b.mp4"])
    hooks["chunk"] = lambda i: w.set_stop_after(True)
    w.start()
    w.wait(10)
    assert states(w) == [("a.m4a", "done"), ("b.mp4", "queued")]


def test_pause_holds_until_resume(env):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a"])
    at = threading.Event()

    def hook(i):
        if i == 1:
            w.pause()
            at.set()
    hooks["chunk"] = hook
    w.start()
    assert at.wait(5)
    w.wait(1.0)
    assert w.busy and w.paused and w.snapshot()["paused"]
    w.resume()
    w.wait(10)
    assert states(w) == [("a.m4a", "done")]
    assert any(e["type"] == "paused" for e in events) and any(e["type"] == "resumed" for e in events)


def test_rename_while_running_waits_for_the_end(env):
    q, w, events, hooks, recs = env
    it = q.add([recs / "a.m4a"])[0]

    def hook(i):
        if i == 0:
            assert w.rename(it.id, "Планёрка") == {"pending": "Планёрка"}
    hooks["chunk"] = hook
    w.start()
    w.wait(10)
    assert Path(it.path).name == "Планёрка.m4a" and (recs / "Планёрка.gigaam-v4-rnnt.txt").exists()
    assert not (recs / "a.gigaam-v4-rnnt.txt").exists() and states(w) == [("Планёрка.m4a", "done")]
    assert w.rename(it.id, "Итог") == {"path": str(recs / "Итог.m4a")}  # idle: right away


def test_failed_item_is_marked_and_queue_goes_on(env):
    q, w, events, hooks, recs = env
    a, b = q.add([recs / "a.m4a", recs / "b.mp4"])

    def boom(i):
        if hooks.get("fail") and w.running == a.id:
            raise RuntimeError("ffmpeg не смог прочитать файл")
    hooks["chunk"], hooks["fail"] = boom, True
    w.start()
    w.wait(10)
    assert states(w) == [("a.m4a", "error"), ("b.mp4", "done")]
    assert "ffmpeg" in w.snapshot()["items"][0]["error"]
    hooks["fail"] = False
    w.start()
    w.wait(10)
    assert states(w)[0] == ("a.m4a", "error")  # not retried by itself
    w.retry(a.id)
    w.start()
    w.wait(10)
    assert states(w)[0] == ("a.m4a", "done")


def test_model_that_does_not_load_stops_the_queue(env, tmp_path):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a"])
    w.make_runner = lambda opts: (_ for _ in ()).throw(SaysoError("GigaAM не знает язык «xx»"))
    w.start()
    w.wait(10)
    assert [e["type"] for e in events] == ["fatal", "idle"] and "язык" in events[0]["text"]


def test_missing_file_and_restart(env):
    q, w, events, hooks, recs = env
    a, b = q.add([recs / "a.m4a", recs / "b.mp4"])
    w.start()
    w.wait(10)
    (recs / "b.mp4").unlink()
    assert states(w) == [("a.m4a", "done"), ("b.mp4", "missing")]
    w.restart(a.id)
    assert states(w)[0] == ("a.m4a", "queued")
    w.start()
    w.wait(10)
    assert states(w)[0] == ("a.m4a", "done") and not q.items[0].restart


def test_estimates_from_runs_scaled_or_prior():
    rnnt = {"asr": "gigaam-v4-rnnt", "device": "cpu", "audio_sec": 100, "text_sec": 20, "roles_sec": 19, "clusters": -1}
    assert estimate.estimate(100, "gigaam-v4-rnnt", "cpu", False, runs=[]).basis == "prior"
    e = estimate.estimate(100, "gigaam-v4-rnnt", "cpu", False, runs=[rnnt])
    assert e.basis == "runs" and e.sec == pytest.approx(100 * (estimate.AUDIO + 0.2))
    w = estimate.estimate(100, "whisper-medium", "cpu", False, runs=[rnnt])
    assert w.basis == "scaled" and w.sec == pytest.approx(100 * (estimate.AUDIO + 0.2 * 9.3))
    assert estimate.estimate(100, "gigaam-v4-rnnt", "intel", False, runs=[rnnt]).basis == "prior"  # other device
    half = estimate.estimate(100, "gigaam-v4-rnnt", "cpu", False, done=0.5, runs=[rnnt])
    assert half.sec == pytest.approx(100 * (estimate.AUDIO + 0.1))
    roles = estimate.estimate(100, "gigaam-v4-rnnt", "cpu", True, runs=[rnnt])
    assert roles.sec == pytest.approx(100 * (estimate.AUDIO + 0.2 + 0.19))
    one = estimate.estimate(100, "gigaam-v4-rnnt", "cpu", True, clusters=1, runs=[rnnt])
    assert one.basis == "prior"  # one-person runs are counted apart, and there are none


def test_snapshot_has_eta_and_run_log_feeds_it(env, tmp_path):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a", recs / "b.mp4"])
    snap = w.snapshot()
    assert all(i["eta_basis"] == "prior" for i in snap["items"]) and snap["eta_total"] > 0
    (tmp_path / "runs.jsonl").write_text(json.dumps({"asr": "gigaam-v4-rnnt", "device": "cpu", "audio_sec": 60,
                                                     "text_sec": 6}) + "\n", encoding="utf-8")
    assert w.snapshot()["items"][0]["eta_basis"] == "runs"


def test_model_loads_before_the_first_item_and_failure_stops(env, tmp_path):
    q, w, events, hooks, recs = env
    q.add([recs / "a.m4a"])

    def make(opts):
        r = pipeline.Runner(opts, runs=None, models_dir=tmp_path)
        r.load = lambda: (_ for _ in ()).throw(SaysoError("Видеокарта Intel недоступна"))
        return r
    w.make_runner = make
    w.start()
    w.wait(10)
    assert [e["type"] for e in events] == ["loading", "fatal", "idle"] and "Intel" in events[1]["text"]
    assert states(w) == [("a.m4a", "queued")]


def test_restart_survives_a_stop_over_a_full_result(env):
    q, w, events, hooks, recs = env
    a = q.add([recs / "a.m4a"])[0]
    w.start()
    w.wait(10)
    w.restart(a.id)
    hooks["chunk"] = lambda i: i == 1 and w.stop_now()
    w.start()
    w.wait(10)
    assert a.restart and states(w) == [("a.m4a", "queued")]  # the old result stays, still to be redone


def test_error_wins_over_a_saved_place(env, monkeypatch):
    import speakers

    q, w, events, hooks, recs = env
    q.set_options(speakers=True)
    q.add([recs / "a.m4a"])
    monkeypatch.setattr(speakers, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("роли упали")))
    w.start()
    w.wait(10)
    snap = w.snapshot()["items"][0]
    assert snap["state"] == "error" and "роли" in snap["error"] and "eta" not in snap


def test_pause_pressed_between_items_holds_the_next(env):
    q, w, events, hooks, recs = env
    a, b = q.add([recs / "a.m4a", recs / "b.mp4"])
    started = threading.Event()

    def hook(i):
        if w.running == a.id and i == 3:
            w.pause()  # during the last chunk: the next recording must start paused
        if w.running == b.id:
            started.set()
    hooks["chunk"] = hook
    w.start()
    w.wait(1.5)
    assert w.paused and not started.is_set() and states(w)[0] == ("a.m4a", "done")
    w.resume()
    w.wait(10)
    assert states(w) == [("a.m4a", "done"), ("b.mp4", "done")]


def test_damaged_queue_file_and_settings_do_not_break_the_window(env, tmp_path, monkeypatch):
    q, w, events, hooks, recs = env
    (tmp_path / "queue.json").write_text(json.dumps({"version": 1, "options": "x", "items": [
        {"path": str(recs / "a.m4a"), "people": None, "clusters": "2", "restart": 1, "speakers": "да"}, {"path": 5},
        {"path": str(recs / "b.mp4"), "speakers": False}]}),
        encoding="utf-8")
    again = jobqueue.Queue(tmp_path / "queue.json")
    assert len(again.items) == 2 and again.items[0].people == [] and again.items[0].clusters == -1
    assert again.items[0].restart is False and again.opts.speakers is True
    assert again.items[0].speakers is None and again.items[1].speakers is False  # своя настройка записи
    assert again.items[1].job().speakers is False
    w2 = jobqueue.Worker(again)
    monkeypatch.setattr(jobqueue, "Runner", lambda *a, **k: (_ for _ in ()).throw(SaysoError("settings.json не читается")))
    snap = w2.snapshot()
    assert "settings.json" in snap["settings_error"] and snap["items"][0]["state"] == "unknown"


def test_recognized_lists_models_with_finished_text(tmp_path):
    import pipeline

    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(b"x")
    (tmp_path / "встреча.gigaam-v4-rnnt.txt").write_text("текст\n", encoding="utf-8")
    (tmp_path / "встреча.whisper-medium.txt").write_text(f"текст\n{pipeline.STOP_MARK} 00:10\n", encoding="utf-8")
    (tmp_path / "встреча.whisper-small.speakers.txt").write_text("роли\n", encoding="utf-8")  # роли без текста – не в счёт
    (tmp_path / "встреча 2.gigaam-v4-ctc.txt").write_text("другая запись\n", encoding="utf-8")
    assert jobqueue.recognized(rec) == ["gigaam-v4-rnnt"]
    assert jobqueue.recognized(tmp_path / "нет.m4a") == []


def test_found_speakers_from_the_head_of_speakers_txt(tmp_path):
    p = tmp_path / "a.gigaam-v4-rnnt.speakers.txt"
    assert jobqueue.found_speakers(p) == []
    p.write_text("# a\n\n- Анна: 00:00:05 речи, голос 180 Гц\n- Спикер 2: 00:00:02 речи\n\n[00:00:01] Анна: - да\n",
                 encoding="utf-8")
    assert jobqueue.found_speakers(p) == ["Анна", "Спикер 2"]
    p.write_text("# a\n\n- Борис: 00:00:05 речи\n\n[00:00:01] Борис: да\n", encoding="utf-8")
    assert jobqueue.found_speakers(p) == ["Борис"]  # файл поменялся (правки) – перечитан
