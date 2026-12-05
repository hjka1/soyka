"""The window bridge (app.py) without a window: console lines to events, settings refused while busy."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

pytest.importorskip("webview")
import app  # noqa: E402
import jobqueue  # noqa: E402


def test_console_lines_become_events_including_download_percent():
    got = []
    c = app._Console(got.append)
    c.write("Загрузка модели GigaAM v4 RNN-T...\n")
    c.write("\r  model.onnx: 10% (25 из 250 МБ)")
    c.write("\r  model.onnx: 20% (50 из 250 МБ)")
    c.write("\n")
    assert [e["text"] for e in got] == ["Загрузка модели GigaAM v4 RNN-T...", "model.onnx: 10% (25 из 250 МБ)",
                                        "model.onnx: 20% (50 из 250 МБ)"]


@pytest.fixture
def api(tmp_path, monkeypatch):
    a = app.Api.__new__(app.Api)
    a._window, a._info = None, None
    a._info_lock = app.threading.Lock()
    a._queue = jobqueue.Queue(tmp_path / "queue.json", probe=lambda p: 10.0)
    a._worker = jobqueue.Worker(a._queue)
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
    assert a.add_paths([str(tmp)]) == {"added": 1, "skipped": 0}
    it = a._queue.items[0]
    assert a.rename(it.id, "a:b") == {"error": 'В имени файла нельзя \ / : * ? " < > |', "busy": False}
    assert a.rename(it.id, "Планёрка") == {"path": str(tmp / "Планёрка.m4a")}
    it.pending_name, it.rename_error = "X", "занят"
    a.cancel_rename(it.id)
    assert it.pending_name == it.rename_error == ""
    a.remove(it.id)
    assert a._queue.items == []
