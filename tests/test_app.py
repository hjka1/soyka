"""The window bridge (app.py) without a window: console lines to events, settings refused while busy."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

pytest.importorskip("webview")
import app  # noqa: E402
import dictaphone  # noqa: E402
import modelstore  # noqa: E402
import jobqueue  # noqa: E402
import results  # noqa: E402

TAG = "gigaam-v4-rnnt"


def res(folder: Path, stem: str = "a") -> results.Result:
    """Результат модели TAG для записи folder/<stem>/<stem>.m4a."""
    return results.Result(folder / stem, stem, TAG)


def put(p: Path, data: dict) -> None:
    results.prepared(p).write_text(app.json.dumps(data, ensure_ascii=False), encoding="utf-8")


def review(host, b: results.Result, id: str = "x") -> "app.Review":
    """Вкладка правок записи с результатом b (расшифровка со спикерами создаётся, если её нет)."""
    if not b.path(results.AUTO).exists():
        put(b.path(results.AUTO), {"title": b.base, "media": b.stem + ".m4a", "speakers": [], "turns": []})
    host._result = lambda i, kind, tag: b.path(kind) if (i, tag) == (id, b.tag) and b.path(kind).exists() else None
    return app.Review(host, id, b.tag)


def recorder_of(a, me: str = "Миша") -> "app.Dictaphone":
    """Диктофон окна a: события – в a._emit (задать до вызова), «Начать» – a.start."""
    a._dict = app.Dictaphone(a._queue, a._worker, a._emit, lambda: me, a.start)
    return a._dict


@pytest.fixture
def api(tmp_path, monkeypatch):
    a = app.Api.__new__(app.Api)
    a._window = None
    a._reviews = {}
    a._removed = {}
    a._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    a._worker = jobqueue.Worker(a._queue)
    a._models = app.ModelStore(a._worker, lambda e: a._emit(e))
    (tmp_path / "a.m4a").write_bytes(b"x")
    return a, tmp_path


def test_options_change_only_while_idle_and_unknown_keys_dropped(api, monkeypatch):
    a, tmp = api
    assert a.set_options({"lang": "en", "force": True, "evil": 1}) == ""
    assert a._queue.opts.lang == "en" and a._queue.opts.force is False
    monkeypatch.setattr(jobqueue.Worker, "busy", property(lambda self: True))
    assert "стоит" in a.set_options({"lang": "ru"}) and a._queue.opts.lang == "en"


def test_add_remove_rename_cancel(api):
    a, tmp = api
    assert a.add_paths([str(tmp)]) == {"added": 1, "message": ""}
    it = a._queue.items[0]
    assert a.rename(it.id, "a:b") == {"error": r'В имени файла нельзя \ / : * ? " < > |', "busy": False}
    assert it.path == str((tmp / "a" / "a.m4a").resolve()) and (tmp / "a.m4a").exists()  # копия в своей папке
    assert a.rename(it.id, "Планёрка") == {"path": str((tmp / "Планёрка" / "Планёрка.m4a").resolve())}
    it.pending_name, it.rename_error = "X", "занят"
    a.cancel_rename(it.id)
    assert it.pending_name == it.rename_error == ""
    a.remove(it.id)
    assert a._queue.items == []


def test_add_messages_one_many_mixed_unsupported(api):
    a, tmp = api
    (tmp / "b.m4a").write_bytes(b"y")  # другая запись: у a.m4a – b"x"
    (tmp / "doc.txt").write_text("x")
    a.add_paths([str(tmp / "a.m4a")])
    assert a.add_paths([str(tmp / "a.m4a")])["message"] == "Файл уже добавлен в очередь"
    r = a.add_paths([str(tmp / "a.m4a"), str(tmp / "b.m4a")])
    assert r == {"added": 1, "message": "Добавлены: b.m4a. Уже в очереди: a.m4a"}
    assert a.add_paths([str(tmp / "a.m4a"), str(tmp / "b.m4a")])["message"] == "Файлы уже добавлены в очередь"
    assert a.add_paths([str(tmp / "doc.txt")])["message"] == "Неподдерживаемый формат"
    assert a.add_paths([str(tmp / "gone.m4a")])["message"] == "Не найден: gone.m4a"
    assert a.add_paths([str(tmp)])["message"] == "Файлы уже добавлены в очередь"  # .txt внутри папки не в счёт


def test_added_message_lists_and_limits_names():
    m = app.added_message
    assert m(["a", "b"], [], ["x.pdf"]) == "Добавлены: a, b. Неподдерживаемый формат: x.pdf"
    assert m([], [], ["x.pdf", "y.doc"]) == "Неподдерживаемый формат: x.pdf, y.doc"
    assert m(list("abcde"), ["z"], []) == "Добавлены: a, b, c и ещё 2. Уже в очереди: z"
    assert m([], [], []) == "Записей не найдено"
    assert m(["a"], [], [], ["b.m4a"]) == "Добавлены: a. Не найден: b.m4a"


def test_default_model_goes_to_settings_and_idle_queue(api, monkeypatch):
    a, tmp = api
    saved = {}
    monkeypatch.setattr(app.places, "default_model", lambda: saved.get("default_model", ""))
    monkeypatch.setattr(app.places, "save_settings", lambda **kw: saved.update(kw))
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    monkeypatch.setattr(app.places, "recordings", lambda: tmp)
    assert a.settings()["default_model"] == app.results.tag(app.asr.DEFAULT)
    a._queue.set_options(asr="gigaam-ml-v2", device="intel", lang="kk")
    assert a.set_default_model("whisper-medium")["default_model"] == "whisper-medium"
    o = a._queue.opts
    assert (o.asr, o.model, o.device, o.lang) == ("whisper", "medium", "cpu", "kk")  # Whisper не умеет Intel
    assert "error" in a.set_default_model("nope")
    monkeypatch.setattr(jobqueue.Worker, "busy", property(lambda self: True))
    assert a.set_default_model("gigaam-v4-ctc")["message"]  # сказать, что очереди не досталось
    assert saved["default_model"] == "gigaam-v4-ctc" and a._queue.opts.asr == "whisper"  # очередь идёт – не трогать


def test_devices_named_by_kind_and_reason_is_not_shown():
    from asr.devices import Device
    titles = {"cpu": "Процессор", "intel": "Встроенная видеокарта Intel", "cuda": "Дискретная видеокарта"}
    d = modelstore._device(Device("cuda", "Видеокарта NVIDIA (CUDA)", False, "видеокарты NVIDIA нет"), titles)
    assert d == {"key": "cuda", "title": "Дискретная видеокарта", "ok": False, "note": "", "setup": ""}
    ok = modelstore._device(Device("intel", "x", True, "Intel(R) Iris(R) Xe Graphics (iGPU)", "экспериментально"), titles)
    assert ok["title"] == "Встроенная видеокарта Intel" and ok["note"] == "экспериментально"


def test_gpu_titles_by_vendor():
    from asr.devices import gpu_titles
    assert gpu_titles(["Intel(R) Iris(R) Xe Graphics"], False) == {
        "intel": "Встроенная видеокарта Intel", "cuda": "Дискретная видеокарта"}
    assert gpu_titles(["AMD Radeon(TM) Graphics", "AMD Radeon RX 7600"], False) == {
        "intel": "Встроенная видеокарта AMD", "cuda": "Дискретная видеокарта AMD"}
    assert gpu_titles(["Intel(R) UHD Graphics", "NVIDIA GeForce RTX 5050 Laptop GPU"], False)["cuda"] ==         "Дискретная видеокарта NVIDIA"
    assert gpu_titles([], True) == {"intel": "Встроенная видеокарта", "cuda": "Дискретная видеокарта NVIDIA"}


def test_review_save_writes_next_to_recording_and_applies(tmp_path, monkeypatch):
    applied = []
    monkeypatch.setattr(app.apply_review, "apply", lambda js, threads, log, **k: applied.append(js) or [])
    host = app.Api.__new__(app.Api)
    host._window = None
    host._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    host._worker = jobqueue.Worker(host._queue)
    host._queue.set_options(threads=4)
    b = res(tmp_path, "встреча")
    r = review(host, b)
    r._apply = lambda js: applied.append(js)  # без потока
    assert r.save_review("{}")["ok"]
    assert applied == [tmp_path / "встреча" / TAG / results.SERVICE_DIR / "встреча.review.json"]
    host._result = lambda i, kind, tag: None  # запись убрали из очереди
    assert not r.save_review("{}")["ok"]


def test_review_apply_waits_for_the_recording_in_work(tmp_path, monkeypatch):
    host = app.Api.__new__(app.Api)
    host._window = None
    host._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    host._queue.set_options(threads=2)
    host._worker = jobqueue.Worker(host._queue)
    order, statuses = [], []
    monkeypatch.setattr(app.apply_review, "apply", lambda js, threads, log, **k: order.append("apply") or [])
    r = review(host, res(tmp_path))
    r._status = lambda text, done=None: statuses.append(text)
    host._worker.files.acquire()  # идёт распознавание
    t = app.threading.Thread(target=r._apply, args=(tmp_path / "a.json",))
    t.start()
    t.join(0.3)
    assert order == [] and "запись в работе" in statuses[0]
    order.append("run done")
    host._worker.files.release()
    t.join(5)
    assert order == ["run done", "apply"] and statuses[-1].startswith("Сохранено и применено")


def test_review_tab_draft_only_for_the_same_transcript(tmp_path):
    host = app.Api.__new__(app.Api)
    b = res(tmp_path)
    words = [{"spk": 0, "words": [{"w": " да", "s": 0.0, "e": 0.5}]}]
    data = {"title": b.base, "media": "a.m4a", "speakers": [{"name": "Анна"}], "turns": words}
    put(b.path(results.AUTO), data)
    r = review(host, b)
    assert r.load() == (data, None)
    edited = {**data, "speakers": [{"name": "Аня"}], "edits": 1, "when": "сегодня"}
    assert r.draft(app.json.dumps(edited)) == ""
    got, draft = r.load()
    assert got == data and draft["speakers"] == [{"name": "Аня"}] and draft["edits"] == 1
    # запись распознали заново: другие слова – прежний черновик к ней не относится
    other = {**data, "turns": [{"spk": 0, "words": [{"w": " нет", "s": 0.1, "e": 0.7}]}]}
    put(b.path(results.AUTO), other)
    assert r.load() == (other, None)
    assert r.draft(None) == "" and not b.path(results.DRAFT).exists()


def test_review_save_drops_draft_and_refuses_a_replaced_transcript(tmp_path):
    host = app.Api.__new__(app.Api)
    b = res(tmp_path)
    data = {"title": b.base, "media": "a.m4a", "speakers": [], "turns": [{"spk": 0, "words": [{"w": " да", "s": 0, "e": 1}]}]}
    put(b.path(results.AUTO), data)
    r = review(host, b)
    r.load()
    r._apply = lambda js: None
    r.draft(app.json.dumps(data))
    assert r.save_review("{}")["ok"] and not b.path(results.DRAFT).exists()  # правки в файле
    other = {**data, "turns": [{"spk": 0, "words": [{"w": " нет", "s": 2, "e": 3}]}]}
    put(b.path(results.AUTO), other)  # распознали заново
    got = r.save_review("{}")
    assert not got["ok"] and "заново" in got["text"]
    r.draft(app.json.dumps(data))
    assert r.load()[1] is None  # черновик прежней расшифровки к новой не подхватывается


def test_review_stays_with_its_model_after_another_is_chosen(api):
    a, tmp = api
    a.add_paths([str(tmp / "a.m4a")])
    it = a._queue.items[0]
    data = {"title": "a", "media": "a.m4a", "speakers": [], "turns": [{"spk": 0, "words": [{"w": " да", "s": 0, "e": 1}]}]}
    b, other = res(tmp), results.Result(tmp / "a", "a", "whisper-medium")
    assert "без спикеров" in a.review_open(it.id, TAG)["error"]
    put(b.path(results.AUTO), data)
    put(other.path(results.AUTO), {**data, "turns": [{"spk": 0, "words": [{"w": " нет", "s": 0, "e": 1}]}]})
    key = a.review_open(it.id, TAG)["id"]
    a._queue.set_options(asr="whisper", model="medium")  # модель сменили, пока правят
    assert a.review_draft(key, app.json.dumps(data)) == ""
    assert b.path(results.DRAFT).exists() and not other.path(results.DRAFT).exists()
    second = a.review_open(it.id, "whisper-medium")  # вторая расшифровка той же записи – своей вкладкой
    assert second["id"] != key and second["draft"] is None and len(a._reviews) == 2
    a._reviews[key]._apply = lambda js: None
    assert a.review_save(key, app.json.dumps(data))["ok"]
    assert b.path(results.REVIEW).exists() and not other.path(results.REVIEW).exists()
    assert "Закройте правки" in a.rename(it.id, "новое")["error"]


def test_recording_with_open_review_is_not_renamed(api):
    a, tmp = api
    a._reviews = {"x": app.Review(a, "x", TAG)}
    assert "Закройте правки" in a.rename("x", "новое")["error"]
    a.review_close("x")
    assert a._reviews == {}


def test_default_model_only_for_a_new_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(app.places, "default_model", lambda: "whisper-medium")
    monkeypatch.setattr(app, "Queue", lambda: jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0))
    assert app.Api()._queue.opts.asr == "whisper"  # новая очередь – с моделью по умолчанию
    q = jobqueue.Queue(tmp_path / "queue.json")
    q.set_options(asr="gigaam-v4-ctc", model=None)
    assert app.Api()._queue.opts.asr == "gigaam-v4-ctc"  # выбранное в прошлый раз не сбрасывается


def test_gpu_titles_arc_and_apu():
    from asr.devices import gpu_titles
    assert gpu_titles(["Intel(R) Arc(TM) A770 Graphics"], False) == {
        "intel": "Встроенная видеокарта", "cuda": "Дискретная видеокарта Intel"}
    assert gpu_titles(["Intel(R) Arc(TM) Graphics"], False)["intel"] == "Встроенная видеокарта Intel"
    assert gpu_titles(["AMD Radeon RX Vega 11 Graphics"], False) == {
        "intel": "Встроенная видеокарта AMD", "cuda": "Дискретная видеокарта"}


def test_intel_without_openvino_can_be_chosen_but_start_sends_to_settings(api, monkeypatch):
    a, tmp = api
    from asr import devices

    monkeypatch.setitem(sys.modules, "openvino", None)  # import openvino -> ImportError
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["Intel(R) Iris(R) Xe Graphics"])
    d = devices.intel_gpu()
    assert not d.ok and d.setup == "openvino"
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["AMD Radeon RX 7600"])
    assert devices.intel_gpu().setup == ""  # видеокарты Intel нет – ставить нечего
    a._queue.set_options(device="intel", speakers=False)
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    from asr import ovruntime

    monkeypatch.setattr(ovruntime, "installed", lambda d: False)
    assert "OpenVINO" in a.start() and not a._worker.busy
    assert [x["field"] for x in a.snapshot()["missing"]] == ["device"]  # GigaAM на видеокарте докачает сборку сама


def test_missing_downloads_block_start_and_are_listed_for_the_window(api, monkeypatch):
    a, tmp = api
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    a._queue.set_options(speakers=True, device="cpu", asr="gigaam-v4-rnnt", model=None)
    snap = a.snapshot()
    assert snap["model_key"] == "gigaam-v4-rnnt"
    assert [(x["key"], x["field"]) for x in snap["missing"]] == [("gigaam-v4-rnnt", "model"), ("roles", "speakers")]
    assert a.start() == "Скачайте модель GigaAM v4 RNN-T, модели разметки голоса: Настройки → Модели"
    assert not a._worker.busy
    monkeypatch.setattr(app.catalog, "downloaded", lambda key, d: key != "roles")
    assert "разметки голоса" in a.start()
    a._queue.set_options(speakers=False)
    monkeypatch.setattr(a._worker, "start", lambda: True)
    assert a.snapshot()["missing"] == [] and a.start() == ""
    monkeypatch.setattr(app.catalog, "downloaded", lambda key, d: False)
    a._queue.set_options(asr="whisper", model="tiny")  # не из окна: скачать там негде, скачает запуск
    assert a.snapshot()["missing"] == []
    a._queue.opts.asr = "gigaam-v3"  # старое имя в queue.json: окно всё равно рисуется
    assert a.snapshot()["model_key"] == ""


def test_choose_model_fits_device_and_language(api):
    a, tmp = api
    a._queue.set_options(asr="gigaam-v4-rnnt", model=None, device="intel", lang="ru")  # язык v4 – «Автоматически»
    assert a.choose_model("whisper-small") == ""
    o = a._queue.opts
    assert (o.asr, o.model, o.device, o.lang) == ("whisper", "small", "cpu", "auto")  # Whisper не на Intel
    a._queue.set_options(lang="ja")
    a.choose_model("gigaam-ml-v2")
    assert a._queue.opts.lang == "auto"  # японского нет – первый язык модели
    a.choose_model("gigaam-v4-ctc")
    assert (a._queue.opts.asr, a._queue.opts.lang) == ("gigaam-v4-ctc", "auto")
    assert a.choose_model("whisper-tiny") == "Нет такой модели"  # только командной строкой


def test_whisper_on_nvidia_needs_cublas_from_settings(api, monkeypatch):
    a, tmp = api
    from asr import cudalibs, devices

    monkeypatch.setattr(app.places, "models", lambda: tmp)
    monkeypatch.setattr(cudalibs, "in_system", lambda: False)
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["NVIDIA GeForce RTX 4070"])
    monkeypatch.setattr(devices, "_nvidia", lambda: [])
    a._queue.set_options(asr="whisper", model="small", device="cuda", speakers=False)
    assert [(x["key"], x["field"]) for x in a.snapshot()["missing"]] == [("whisper-small", "model"), ("cublas", "device")]
    assert "cuBLAS" in a.start() and not a._worker.busy
    row = next(r for r in a.models()["rows"] if r["key"] == "cublas")
    assert not row["downloaded"] and not row["present"] and row["mb"] == cudalibs.MB
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["Intel(R) Iris(R) Xe Graphics"])
    assert "cublas" not in [r["key"] for r in a.models()["rows"]]



def test_openvino_row_only_with_intel_graphics(api, monkeypatch):
    a, tmp = api
    from asr import devices

    monkeypatch.setattr(app.places, "models", lambda: tmp)
    from asr import ovruntime

    monkeypatch.setattr(ovruntime, "installed", lambda d: False)
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["Intel(R) Arc(TM) A770 Graphics"])  # и дискретная Arc
    rows = a.models()["rows"]
    keys = [r["key"] for r in rows]
    assert keys.index("openvino") == keys.index("whisper-large-v3") + 1 and not rows[keys.index("openvino")]["downloaded"]
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["AMD Radeon(TM) Graphics"])
    assert "openvino" not in [r["key"] for r in a.models()["rows"]]


def test_gigaam_v4_language_is_automatic_only(api):
    a, tmp = api
    from asr import gigaam, whisper

    assert gigaam.RNNTBackend.language_free and not gigaam.MultilingualBackend.language_free
    assert gigaam.RNNTBackend.check_lang("auto") == "auto"  # и «ru» по-прежнему принимается (командная строка)
    w = whisper.WhisperBackend.__new__(whisper.WhisperBackend)
    w.start("auto")
    assert w.language is None  # Whisper сам определит язык, а не получит код «auto»


def test_me_first_run_skip_rename_with_voice_and_queue(api, monkeypatch):
    a, tmp = api
    import numpy as np
    monkeypatch.setattr(app.places, "HOME", tmp)
    monkeypatch.setattr(app.places, "voices", lambda: tmp / "voices")
    assert a.me() == {"name": "", "asked": False}  # первый запуск: окно спросит имя
    assert a.set_me("  ")["people"] == [] and a.me() == {"name": "", "asked": True}  # «Пропустить»
    (tmp / "voices").mkdir()
    np.save(tmp / "voices" / "Анна.npy", np.ones((2, 4), dtype=np.float32))
    assert "нельзя" in a.set_me("Миша/Михаил")["error"]
    assert a.set_me("Анна") == {"confirm": "Голос «Анна» уже сохранён. Это ваш голос?"}  # своего голоса нет
    assert a.me()["name"] == ""
    people = a.set_me("Михаил")["people"]
    assert people == [{"name": "Михаил", "n": 0, "me": True}, {"name": "Анна", "n": 2, "me": False}]
    np.save(tmp / "voices" / "Михаил.npy", np.ones((3, 4), dtype=np.float32))
    a.add_paths([str(tmp / "a.m4a")])
    it = a._queue.items[0]
    a.add_person(it.id, "Михаил")
    assert "уже сохранён" in a.set_me("Анна")["error"]  # не смешивать с чужим голосом
    assert a.set_me("")["error"] == "Имя не может быть пустым"
    assert a.set_me("Миша")["people"][0] == {"name": "Миша", "n": 3, "me": True}
    assert (tmp / "voices" / "Миша.npy").exists() and not (tmp / "voices" / "Михаил.npy").exists()
    assert it.people == ["Миша"]
    assert a.delete_voice("Миша")[0] == {"name": "Миша", "n": 0, "me": True}  # голос удалён, «Я» остался
    assert it.people == ["Миша"]
    a._worker.files.acquire()  # идёт распознавание или применяются правки
    try:
        assert "стоит" in a.set_me("Михаил")["error"] and a.me()["name"] == "Миша"
    finally:
        a._worker.files.release()


def test_dictaphone_recording_goes_first_with_own_speakers_and_starts(api, monkeypatch):
    a, tmp = api
    a._emit = lambda e: None
    d = recorder_of(a)
    a._queue.set_options(speakers=False)
    a.add_paths([str(tmp / "a.m4a")])
    new = tmp / "rec" / "rec.m4a"  # диктофон пишет сразу в свою папку
    new.parent.mkdir()
    new.write_bytes(b"y")

    class Rec:
        def stop(self):
            return new

        def set_tap(self, fn):
            pass
    d.rec = Rec()
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    monkeypatch.setattr(app.catalog, "downloaded", lambda key, d: key != "roles")
    r = a.rec_stop(True)
    first = a._queue.items[0]
    assert first.path == str(new.resolve()) and first.speakers is True and r["id"] == first.id
    assert "разметки голоса" in r["message"]  # «Спикеры» своей записи требуют моделей разметки
    monkeypatch.setattr(app.catalog, "downloaded", lambda key, d: True)
    started = []
    monkeypatch.setattr(a._worker, "start", lambda: started.append(1) or True)
    new2 = tmp / "rec2" / "rec2.m4a"
    new2.parent.mkdir()
    new2.write_bytes(b"z")
    d.rec.stop = lambda: new2
    r = a.rec_stop(False)
    assert r["message"] == "" and started and a._queue.items[0].speakers is False


def test_unlike_voice_under_known_name_is_asked_not_saved(tmp_path, monkeypatch):
    import numpy as np

    sp = app.apply_review.sp
    media = tmp_path / "a.m4a"
    media.write_bytes(b"x")
    data = {"speakers": [{"name": "Анна"}, {"name": "Борис"}, {"name": "Спикер 3"}],
            "turns": [{"spk": k, "words": [{"s": 0.0, "e": 5.0}]} for k in range(3)]}
    d = tmp_path / "voices"
    d.mkdir()
    monkeypatch.setattr(app.places, "voices", lambda: d)
    np.save(d / "Анна.npy", np.array([[1.0, 0.0]]))
    np.save(d / "Борис.npy", np.array([[0.0, 1.0]]))
    voice = {0: np.array([0.0, 1.0]), 1: np.array([0.3, 0.954])}  # «Анна» звучит как Борис
    n = lambda name: len(np.atleast_2d(np.load(d / f"{name}.npy")))  # noqa: E731 – образцов голоса
    monkeypatch.setattr(app.apply_review.audio, "read", lambda p: (np.zeros(10), 16000))
    monkeypatch.setattr(sp, "extractor", lambda threads: None)
    calls = iter([0, 1, 0, 1, 0, 1])
    monkeypatch.setattr(sp, "span_embedding", lambda ext, x, sr, v: voice[next(calls)])
    unlike = app.apply_review.update_voices(data, media, 2, log=lambda s: None, ask=True)
    assert [u["name"] for u in unlike] == ["Анна"] and (n("Анна"), n("Борис")) == (1, 1)  # ничего, пока не ответят
    app.apply_review.update_voices(data, media, 2, log=lambda s: None)
    assert (n("Анна"), n("Борис")) == (1, 2)  # без вопроса: непохожий пропущен
    app.apply_review.update_voices(data, media, 2, log=lambda s: None, same=frozenset({"Анна"}), ask=True)
    assert (n("Анна"), n("Борис")) == (2, 2)  # «тот же человек» – записан; повтор у Бориса – нет


def test_namesakes_answer_renames_other_person_and_reapplies(tmp_path):
    host = app.Api.__new__(app.Api)
    r = review(host, res(tmp_path))
    js = results.prepared(res(tmp_path).path(results.REVIEW))
    js.write_text(app.json.dumps({"speakers": [{"name": "Анна"}, {"name": "Борис "}]}), encoding="utf-8")
    runs = []
    r._apply = lambda js, same=frozenset(): runs.append(same)
    assert not r.namesakes({"Анна": "Анна"})["ok"]  # то же имя
    assert not r.namesakes({"Анна": "Анна/К"})["ok"]  # имя файла голоса
    assert runs == []
    assert r.namesakes({"Анна": "Анна К.", "Борис": ""})["ok"]
    app.threading.Event().wait(0.2)
    names = [s["name"] for s in app.json.loads(js.read_text(encoding="utf-8"))["speakers"]]
    assert names == ["Анна К.", "Борис "] and runs == [frozenset({"Борис"})]


def test_apply_with_unlike_voices_asks_the_page(tmp_path, monkeypatch):
    host = app.Api.__new__(app.Api)
    host._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    host._queue.set_options(threads=2)
    host._worker = jobqueue.Worker(host._queue)
    host._emit = lambda e: None
    monkeypatch.setattr(app.apply_review, "apply", lambda js, threads, log, **k: [{"name": "Анна", "score": 0.3}])
    r = review(host, res(tmp_path))
    statuses, asked = [], []
    r._status = lambda text, done=None: statuses.append((text, done))
    r._js = lambda fn, arg: asked.append((fn, arg))
    r._apply(tmp_path / "a.json")
    assert asked == [("askNamesakes", [{"name": "Анна", "score": 0.3}])] and statuses[-1][1] is False


def test_failed_apply_brings_the_draft_back(tmp_path, monkeypatch):
    host = app.Api.__new__(app.Api)
    host._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    host._queue.set_options(threads=2)
    host._worker = jobqueue.Worker(host._queue)
    events = []
    host._emit = events.append

    def boom(*a, **k):
        raise OSError("запись занята")
    monkeypatch.setattr(app.apply_review, "apply", boom)
    b = res(tmp_path)
    r = review(host, b)
    r._apply = app.Review._apply.__get__(r)
    monkeypatch.setattr(app.threading, "Thread", lambda target, args, name: type("T", (), {"start": lambda self: target(*args)})())
    edited = {"title": b.base, "speakers": [{"name": "Аня"}], "turns": [], "edits": 3}
    assert r.save_review(app.json.dumps(edited, ensure_ascii=False))["ok"]
    draft = app.json.loads(b.path(results.DRAFT).read_text(encoding="utf-8"))
    assert draft["speakers"] == [{"name": "Аня"}] and draft["edits"] == 3 and draft["base"] == r.sig
    assert events[-1]["failed"] is True and "не применились" in events[-1]["text"]
    assert r.load()[1]["edits"] == 3  # открыли снова – правки на месте


@pytest.mark.skipif(sys.platform != "win32", reason="запрет записи в открытый файл – как у Word, только в Windows")
def test_apply_into_a_file_open_elsewhere_says_so(tmp_path, monkeypatch):
    import ctypes
    host = app.Api.__new__(app.Api)
    host._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    host._queue.set_options(threads=2)
    host._worker = jobqueue.Worker(host._queue)
    events = []
    host._emit = events.append
    b = res(tmp_path)
    r = review(host, b)
    monkeypatch.setattr(app.threading, "Thread", lambda target, args, name: type("T", (), {"start": lambda self: target(*args)})())
    txt = results.prepared(b.path(results.SPEAKERS))
    txt.write_text("было", encoding="utf-8")
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    h = k32.CreateFileW(str(txt), 0x80000000, 1, None, 3, 0, None)  # чтение, другим – только чтение
    try:
        edited = {"title": b.base, "speakers": [{"name": "Аня"}],
                  "turns": [{"spk": 0, "words": [{"w": " привет", "s": 0, "e": 1}]}]}
        assert r.save_review(app.json.dumps(edited, ensure_ascii=False))["ok"]
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))
    text = events[-1]["text"]
    assert events[-1]["failed"] is True and f"файл «{txt.name}» открыт в другой программе" in text and "Errno" not in text
    assert txt.read_text(encoding="utf-8") == "было" and b.path(results.REVIEW).exists()  # правки не пропали

def test_queue_started_or_resumed_during_live_text_waits_for_it(api, monkeypatch):
    a, tmp = api
    events = []
    a._emit = events.append
    d = recorder_of(a)
    monkeypatch.setattr(a._models, "missing", lambda with_speakers=None: [])
    busy = {"on": False}
    monkeypatch.setattr(jobqueue.Worker, "busy", property(lambda self: busy["on"]))

    def start():
        busy["on"] = True
        return True
    monkeypatch.setattr(a._worker, "start", start)

    class Session:
        def __init__(self, *args, **kw):
            pass

        def feed(self, *args):
            pass

        def close(self):
            return None

    class Rec:
        recording = True

        def state(self):
            return {"missing": {}}

        def set_tap(self, fn):
            pass
    monkeypatch.setattr(dictaphone.live, "Live", Session)
    d.rec, d.model, d.live_on = Rec(), object(), True
    d.live_start()  # текст на ходу пошёл до «Начать»: очередь держится, ещё не начавшись
    assert a.start() == "" and a._worker.paused and a._worker.held  # «Начать» во время текста на ходу
    assert events[-1] == {"type": "queue", "message": app.HOLD}
    assert app.HOLD in a.resume() and a._worker.paused  # «Продолжить» – ждёт
    d.rec.recording = False  # «Стоп» записи: текст на ходу закончился – очередь пошла
    d.live_stop()
    assert not a._worker.paused and not a._worker.held and events[-1] == {"type": "queue", "message": ""}

    a._worker.pause()  # пауза своя, до текста на ходу: «Продолжить» во время него – пойдёт после него
    d.rec.recording = True
    d.live_start()
    assert events[-1] == {"type": "queue", "message": app.HOLD}
    assert a.resume() and a._worker.paused
    d.live_on = False
    d.live_stop()
    assert not a._worker.paused
    a._worker.pause()  # а своя «Пауза» без «Продолжить» текст на ходу не снимает
    d.live_on = True
    d.live_start()
    d.live_on = False
    d.live_stop()
    assert a._worker.paused and not a._worker.held
    assert a.resume() == "" and not a._worker.paused  # без текста на ходу – как раньше


def test_live_text_switched_off_and_on_at_once_keeps_its_beginning(api, monkeypatch):
    import threading

    a, tmp = api
    a._emit = lambda e: None
    d = recorder_of(a)
    closing, go, priors = threading.Event(), threading.Event(), []

    class Session:
        def __init__(self, *args, prior=None, **kw):
            priors.append(prior)

        def feed(self, *args):
            pass

        def close(self):  # дописывает последние фразы – несколько секунд
            closing.set()
            assert go.wait(10)
            return "начало"

    class Rec:
        recording = True

        def state(self):
            return {"missing": {}}

        def set_tap(self, fn):
            pass
    monkeypatch.setattr(dictaphone.live, "Live", Session)
    monkeypatch.setattr(dictaphone.live, "downloaded", lambda models: ["gigaam-v4-rnnt"])
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    d.rec, d.model = Rec(), object()
    assert d.live_set(True)["on"]
    off = threading.Thread(target=d.live_set, args=(False,))
    off.start()
    assert closing.wait(10)
    on = threading.Thread(target=d.live_set, args=(True,))
    on.start()
    on.join(0.3)
    go.set()
    off.join(10)
    on.join(10)
    assert priors == [None, "начало"] and d.session and a._worker.held


def test_participants_of_the_recording_go_to_its_queue_item(api, monkeypatch):
    import live_voices
    import numpy as np

    a, tmp = api
    a._emit = lambda e: None
    d = recorder_of(a, me="Миша")
    monkeypatch.setattr(dictaphone.people, "load", lambda: {"Анна": np.array([[1.0, 0.0]])})
    r = a.live_add("Анна")
    assert [x["label"] for x in r["rows"]] == ["Анна"] and r["rows"][0]["known"]
    assert "нельзя" in a.live_add("Анна/К")["error"]
    assert "устройства Windows" in a.live_add("CON")["error"]  # стало бы файлом voices/CON.npy
    v = d.voices
    s = v.assign(np.array([0.0, 1.0]))
    v.assign(np.array([1.0, 0.0]))
    r = a.live_rename(s, "Гость")
    assert [x["label"] for x in r["rows"]] == ["Анна", "Гость"]
    new = tmp / "rec.m4a"
    new.write_bytes(b"y")

    class Rec:
        def stop(self):
            return new

        def set_tap(self, fn):
            pass
    d.rec = Rec()
    monkeypatch.setattr(app.places, "models", lambda: tmp)
    monkeypatch.setattr(app.catalog, "downloaded", lambda key, d: True)
    monkeypatch.setattr(a._worker, "start", lambda: True)
    a.rec_stop(True)
    it = a._queue.items[0]
    assert it.people == [] and it.clusters == 2 and d.voices is None  # «Люди» не сужаются: имена – подсказками
    assert it.expected == ["Миша", "Анна", "Гость"]  # Анну добавили руками: кого ждать в расшифровке


def test_result_lines_for_the_recorder_with_and_without_speakers(api, monkeypatch):
    a, tmp = api
    b = res(tmp)
    monkeypatch.setattr(a._worker, "result_of", lambda id, tag="": b if id == "x" else None)
    assert a.result_lines("x") == {"lines": []}
    results.prepared(b.path(results.TEXT)).write_text("[00:00:01] Привет: как дела\n", encoding="utf-8")
    assert a.result_lines("x")["lines"] == [{"start": 1, "who": "", "text": "Привет: как дела"}]  # без спикеров – весь текст
    b.path(results.SPEAKERS).write_text(
        "# a\n\n- Анна: 00:00:05 речи\n- Спикер 2: 00:00:02 речи\n\n[00:00:01] Анна: да: нет\n[01:02:03] Спикер 2: ок\n",
        encoding="utf-8")
    assert a.result_lines("x")["lines"] == [{"start": 1, "who": "Анна", "text": "да: нет"},
                                            {"start": 3723, "who": "Спикер 2", "text": "ок"}]


def test_rename_person_in_people_queue_and_finished_transcripts(api, monkeypatch):
    a, tmp = api
    import numpy as np
    a._reviews = {}
    monkeypatch.setattr(app.places, "HOME", tmp)
    monkeypatch.setattr(app.places, "voices", lambda: tmp / "voices")
    rec = tmp / "rec"
    rec.mkdir()
    monkeypatch.setattr(app.places, "recordings", lambda: rec)
    (tmp / "voices").mkdir()
    np.save(tmp / "voices" / "Анна.npy", np.ones((2, 4), dtype=np.float32))
    np.save(tmp / "voices" / "Борис.npy", np.ones((2, 4), dtype=np.float32))
    data = {"title": "b", "media": "b.m4a", "params": {}, "stem": "b.gigaam-v4-rnnt",
            "speakers": [{"name": "Анна"}, {"name": ""}],
            "turns": [{"spk": 0, "words": [{"w": " да", "s": 0.0, "e": 0.5}]},
                      {"spk": 1, "words": [{"w": " нет", "s": 1.0, "e": 1.5}]}]}
    b, c = res(rec, "b"), res(rec, "c")
    results.prepared(b.path(results.AUTO)).write_text(app.json.dumps(data, ensure_ascii=False), encoding="utf-8")
    results.prepared(c.path(results.AUTO)).write_text(
        app.json.dumps({**data, "speakers": [{"name": "Борис"}]}), encoding="utf-8")
    a.add_paths([str(tmp / "a.m4a")])
    it = a._queue.items[0]
    a.add_person(it.id, "Анна")
    assert a.person_usage("Анна") == {"files": 1}
    assert "уже есть" in a.rename_person("Анна", "борис")["error"]  # двух людей не смешивать
    assert "нельзя" in a.rename_person("Анна", "Анна/К")["error"]
    r = a.rename_person("Анна", "Анна К.")  # только в «Людях»
    assert r["changed"] == 0 and (tmp / "voices" / "Анна К..npy").exists() and it.people == ["Анна К."]
    assert not b.path(results.SPEAKERS).exists()  # файлы не тронуты
    assert a.person_usage("Анна") == {"files": 1}
    np.save(tmp / "voices" / "Анна.npy", np.ones((2, 4), dtype=np.float32))  # снова «Анна», чтобы поменять в файлах
    a._reviews = {"x": review(app.Api.__new__(app.Api), b)}
    assert "Закройте правки" in a.rename_person("Анна", "Аня", files=True)["error"]
    a._reviews = {}
    draft = results.prepared(b.path(results.DRAFT))
    draft.write_text(app.json.dumps(data, ensure_ascii=False), encoding="utf-8")
    b.path(results.PAGE).write_text("<html>", encoding="utf-8")  # страница правок прежних версий
    r = a.rename_person("Анна", "Аня", files=True)
    assert r["changed"] == 1 and "error" not in r
    assert app.json.loads(b.path(results.AUTO).read_text(encoding="utf-8"))["speakers"][0]["name"] == "Аня"
    assert app.json.loads(draft.read_text(encoding="utf-8"))["speakers"][0]["name"] == "Аня"  # и несохранённые правки
    txt = b.path(results.SPEAKERS).read_text(encoding="utf-8")
    assert "[00:00:00] Аня: да" in txt and "Спикер 2: нет" in txt
    assert not b.path(results.PAGE).exists()  # пересобраны спикеры – страница старых версий убрана
    assert a.person_usage("Борис") == {"files": 1} and a.person_usage("Аня") == {"files": 1}
    a._worker.files.acquire()
    try:
        assert "стоит" in a.rename_person("Аня", "Анна")["error"]
    finally:
        a._worker.files.release()


def test_download_blocks_start_and_openvino_rechecks_devices(api, monkeypatch):
    a, tmp = api
    events = []
    a._models = modelstore.ModelStore(a._worker, events.append)
    monkeypatch.setattr(modelstore.places, "models", lambda: tmp)
    go = app.threading.Event()
    monkeypatch.setattr(modelstore.catalog, "fetch", lambda key, d: go.wait(5))
    a._models._info = {"models": []}  # устройства уже проверены
    assert a.download_model(modelstore.catalog.OPENVINO) == ""
    try:
        assert a.start() == "Дождитесь, пока скачается модель" and not a._worker.busy
        assert a.download_model("roles") == ""  # встаёт следом
        assert a._models.downloads()["jobs"] == [modelstore.catalog.OPENVINO, "roles"]
        a.cancel_download("roles")
        assert a._models.downloads()["jobs"] == [modelstore.catalog.OPENVINO]
        assert "скачивание" in a.delete_model("roles")["error"]
    finally:
        go.set()
    for _ in range(100):
        if a._models._thread is None:
            break
        app.time.sleep(0.05)
    ends = [e for e in events if e["type"] != "download"]
    assert [e["type"] for e in ends] == ["models", "devices"] and ends[0]["text"] == ""
    assert a._models.downloading == "" and a._models._info is None  # видеокарта Intel – проверить заново


def test_closing_hides_the_window_while_the_place_is_saved(api, monkeypatch):
    a, tmp = api
    did = []
    a._window = type("W", (), {"hide": lambda self: did.append("hide")})()
    a._dict = type("D", (), {"close": lambda self: did.append("rec")})()
    monkeypatch.setattr(jobqueue.Worker, "busy", property(lambda self: True))
    monkeypatch.setattr(a._worker, "wait", lambda t: did.append(a._worker.stopping))
    a._on_closing()
    assert did == ["rec", "hide", True] and a._window is None


def test_why_a_present_card_does_not_work_is_shown_in_settings(api, monkeypatch):
    a, tmp = api
    from asr import devices

    monkeypatch.setattr(app.places, "models", lambda: tmp)
    monkeypatch.setattr(devices, "_windows_adapters", lambda: ["Intel(R) UHD Graphics"])
    monkeypatch.setattr(devices, "_nvidia", lambda: [])
    intel = devices.Device("intel", "x", False, "обновите драйвер")
    monkeypatch.setattr(devices, "intel_gpu", lambda: intel)
    monkeypatch.setattr(devices, "nvidia_gpu", lambda need: devices.Device("cuda", "x", False, "нет"))
    problems = lambda: {r["key"]: r["problem"] for r in a.models()["rows"] if r["problem"]}  # noqa: E731
    assert problems() == {}  # устройства ещё не проверены
    a.info()
    assert problems() == {"openvino": "обновите драйвер"}
    intel.setup = "openvino"  # просто не скачан – это и так видно
    a._models._forget_devices()
    a.info()
    assert problems() == {}


def settled(store, sec=5.0):
    """Дождаться конца очереди скачивания."""
    end = app.time.monotonic() + sec
    while (store._thread or store.auto) and app.time.monotonic() < end:
        app.time.sleep(0.01)


def test_start_downloads_what_is_missing_and_then_starts(api, monkeypatch):
    a, tmp = api
    have, events, started = set(), [], []
    a._models = modelstore.ModelStore(a._worker, events.append)
    monkeypatch.setattr(modelstore.places, "models", lambda: tmp)
    monkeypatch.setattr(modelstore.catalog, "downloaded", lambda key, d: key in have)
    gate = app.threading.Event()

    def fetch(key, d):
        gate.wait(5)
        a._models.progress({"name": "model.onnx", "done": 10 ** 8, "total": 10 ** 9})
        have.add(key)
    monkeypatch.setattr(modelstore.catalog, "fetch", fetch)
    monkeypatch.setattr(a._worker, "start", lambda: started.append(1) or True)
    a._queue.set_options(speakers=True, device="cpu", asr="gigaam-v4-rnnt", model=None)
    assert a.start(True) == "" and not started
    assert a._models.downloads() == {"jobs": ["gigaam-v4-rnnt", "roles"], "pct": 0, "auto": True}
    gate.set()
    settled(a._models)
    assert started == [1] and have == {"gigaam-v4-rnnt", "roles"} and not a._models.jobs
    assert any(e["type"] == "download" and e["pct"] == 39 for e in events)  # 100 из 255 МБ


def test_cancelled_download_stops_at_the_next_piece_and_nothing_starts(api, monkeypatch):
    import status

    a, tmp = api
    started, at = [], app.threading.Event()
    a._models = modelstore.ModelStore(a._worker, lambda e: None)
    monkeypatch.setattr(modelstore.places, "models", lambda: tmp)
    monkeypatch.setattr(modelstore.catalog, "downloaded", lambda key, d: False)
    monkeypatch.setattr(a._worker, "start", lambda: started.append(1) or True)

    def fetch(key, d):
        for n in range(500):
            status.bar("model.onnx", n << 20, 600 << 20)
            at.set()
            app.time.sleep(0.01)
        raise AssertionError("не отменилось")
    monkeypatch.setattr(modelstore.catalog, "fetch", fetch)
    a._queue.set_options(speakers=False, device="cpu", asr="gigaam-v4-rnnt", model=None)
    assert a.start(True) == "" and at.wait(5)
    a.stop_now()  # «Стоп», пока очередь ждёт скачивания
    settled(a._models)
    assert not started and a._models.downloads() == {"jobs": [], "pct": 0, "auto": False}


def test_removed_recording_comes_back_to_its_place(api):
    a, tmp = api
    for n in ("b.m4a", "c.m4a"):
        (tmp / n).write_bytes(n.encode())
    a.add_paths([str(tmp / n) for n in ("a.m4a", "b.m4a", "c.m4a")])
    ids = [i.id for i in a._queue.items]
    a.remove(ids[1])
    a.remove(ids[0])
    assert a.restore(ids[0]) == "" and a.restore(ids[1]) == ""
    assert [i.id for i in a._queue.items] == ids
    assert a.restore(ids[1]) == "Запись уже в очереди"
    a.remove(ids[2])
    a.add_paths([str(tmp / "c.m4a")])  # добавили снова сами
    assert a.restore(ids[2]) == "Запись уже в очереди" and len(a._queue.items) == 3


def test_delete_one_transcript_keeps_the_recording_and_the_others(api):
    a, tmp = api
    a.add_paths([str(tmp / "a.m4a")])
    it = a._queue.items[0]
    one, two = res(tmp), results.Result(tmp / "a", "a", "whisper-medium")
    for b in (one, two):
        for kind in (results.TEXT, results.AUTO):
            results.prepared(b.path(kind)).write_text("{}\n", encoding="utf-8")
    (two.dir / "мои заметки.txt").write_text("не программы", encoding="utf-8")
    row = a.snapshot()["items"][0]
    assert row["state"] == "done" and {v["tag"] for v in row["versions"]} == {TAG, "whisper-medium"}
    a._reviews[f"{it.id}:{TAG}"] = None
    assert "Закройте" in a.delete_result(it.id, TAG)
    a._reviews.clear()
    assert a.delete_result(it.id, TAG) == "" and not one.dir.exists() and two.path(results.TEXT).exists()
    assert a.delete_result(it.id, "whisper-medium") == ""
    assert [p.name for p in two.dir.iterdir()] == ["мои заметки.txt"]
    assert Path(it.path).exists() and a.snapshot()["items"][0]["state"] == "queued"


def test_text_without_speakers_is_not_ready_when_speakers_are_asked(api):
    a, tmp = api
    a.add_paths([str(tmp / "a.m4a")])
    b = results.Result(tmp / "a", "a", "whisper-medium")  # распознана другой моделью и без спикеров
    results.prepared(b.path(results.TEXT)).write_text("да\n", encoding="utf-8")
    state = lambda: a.snapshot()["items"][0]["state"]  # noqa: E731
    a._queue.set_options(speakers=False)
    assert state() == "done"
    a._queue.set_options(speakers=True)
    assert state() == "queued"


def test_retry_is_not_answered_by_another_models_transcript(api):
    a, tmp = api
    a.add_paths([str(tmp / "a.m4a")])
    it = a._queue.items[0]
    a._queue.set_options(speakers=False)
    b = results.Result(tmp / "a", "a", "whisper-medium")
    results.prepared(b.path(results.TEXT)).write_text("да\n", encoding="utf-8")
    it.error = "память кончилась"
    a.retry(it.id)
    assert not it.error and a.snapshot()["items"][0]["state"] == "queued"


def test_locked_file_keeps_the_whole_transcript(api, monkeypatch):
    a, tmp = api
    a.add_paths([str(tmp / "a.m4a")])
    one = res(tmp)
    kinds = (results.SPEAKERS, results.REVIEW, results.AUTO, results.TEXT, results.SRT)
    for kind in kinds:
        results.prepared(one.path(kind)).write_text("{}\n", encoding="utf-8")
    real = results.os.replace

    def replace(src, dst):
        if str(src).endswith(results.SRT):
            raise PermissionError("файл занят")
        real(src, dst)
    monkeypatch.setattr(results.os, "replace", replace)
    assert "занят" in a.delete_result(a._queue.items[0].id, TAG)
    assert all(one.path(kind).exists() for kind in kinds)


def test_cancelling_one_download_does_not_touch_other_threads():
    import status

    status.cancel_when(lambda: True)
    try:
        with pytest.raises(status.Cancelled):
            status.check()
        seen = []
        t = app.threading.Thread(target=lambda: seen.append((status.cancelling(), status.check())))
        t.start()
        t.join(5)
        assert seen == [(None, None)]
    finally:
        status.cancel_when(None)


def test_start_waits_for_a_cancelled_download_to_let_go(api, monkeypatch):
    a, tmp = api
    started, go, at = [], app.threading.Event(), app.threading.Event()
    a._models = modelstore.ModelStore(a._worker, lambda e: None)
    monkeypatch.setattr(modelstore.places, "models", lambda: tmp)
    monkeypatch.setattr(modelstore.catalog, "missing", lambda opts, d: [])
    monkeypatch.setattr(a._worker, "start", lambda: started.append(1) or True)
    monkeypatch.setattr(modelstore.catalog, "fetch", lambda key, d: (at.set(), go.wait(5)))
    assert a.download_model("roles") == "" and at.wait(5)
    a.cancel_download("roles")  # поток ещё ждёт ответа сервера
    assert a.start() == "Дождитесь, пока скачается модель"
    assert a.start(True) == "" and not started
    go.set()
    settled(a._models)
    assert started == [1]


def test_dropping_what_is_not_a_file_says_so(api):
    a, tmp = api
    said = []
    a._emit = said.append
    a._on_drop({"dataTransfer": {"files": [{"name": "вложение.m4a"}]}})
    assert said and said[0]["type"] == "queue" and "из папки" in said[0]["message"]


def test_look_is_saved_and_a_broken_value_falls_back(api):
    a, tmp = api
    assert a.settings()["theme"] == "auto" and a.settings()["calm"] is False
    assert a.set_look({"theme": "dark", "lang": "en", "calm": True, "glass": False}) == {"theme": "dark", "lang": "en", "calm": True, "glass": False}
    assert "theme" in a.set_look({"theme": "pink"})["error"] and "calm" in a.set_look({"calm": 1})["error"] and "glass" in a.set_look({"glass": 0})["error"]
    app.places.save_settings(theme="pink", calm="да")  # руками в settings.json
    assert app.places.look() == {"theme": "auto", "lang": "en", "calm": False, "glass": False}
    assert app._background("dark") == "#060b18" and app._background("light") == "#dfe8f6"


def test_english_program_names_people_and_recordings_in_english(api):
    import recorder
    import speakers

    a, tmp = api
    assert speakers.nameless(2) == "Спикер 2" and recorder.new_name(tmp).stem.startswith("Диктофон ")
    a.set_look({"lang": "en"})
    assert speakers.nameless(2) == "Speaker 2" and recorder.new_name(tmp).stem.startswith("Recording ")
    assert all(speakers.GENERIC.match(n) for n in ("Спикер 2", "Speaker 2"))  # записи на обоих языках: имени ещё нет


def test_live_text_asks_for_the_model_the_queue_uses(api, monkeypatch):
    a, tmp = api
    d = recorder_of(a)
    monkeypatch.setattr(app.places, "models", lambda: tmp / "models")
    for picked, need in (("gigaam-v4-rnnt", "gigaam-v4-rnnt"), ("gigaam-v4-rnnt-cpp", "gigaam-v4-rnnt-cpp"),
                         ("whisper", "gigaam-v4-rnnt-cpp")):
        a._queue.opts.asr = picked
        r = d.live_set(True)
        assert not r["on"] and r["need"] == f"row-{need}" and "необходимо скачать" in r["error"]
