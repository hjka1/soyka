r"""Окно Sayso (pywebview): очередь записей, общие настройки, люди, настройки программы.

    sayso.bat                                  (или venv\Scripts\pythonw.exe app.py)

Окно – страница ui/app.html и этот мост к ней. Вся работа – в jobqueue.py (очередь и поток
распознавания), rename.py, places.py, speakers.py: здесь только вызовы из страницы и события в неё.

- Страница зовёт методы Api (window.pywebview.api.*); каждый вызов идёт в своём потоке pywebview.
- События очереди (начало, этап, доля, конец, ошибка) уходят в страницу через sayso.event(...).
- Файлы, перетащенные из Проводника, приходят сюда событием drop со своими полными путями.
- Вывод моделей в консоль (загрузка, скачивание с процентами) показывается строкой внизу окна.
- Закрытие окна во время распознавания: «Стоп» с сохранением места, запись потом продолжится.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import webview
from webview.dom import DOMEventHandler

import asr
import places
import rename
import speakers
from jobqueue import OPTION_KEYS, Queue, Worker
from results import PAGE, SPEAKERS, TEXT

# модели в окне: (ключ в списке, --asr, размер Whisper, подсказка)
MODELS = [
    ("gigaam-v4-rnnt", "gigaam-v4-rnnt", None, "Быстрая, по точности как Whisper medium"),
    ("gigaam-v4-ctc", "gigaam-v4-ctc", None, "Чуть медленнее RNN-T, точность та же"),
    ("gigaam-ml-v2", "gigaam-ml-v2", None, "Для других языков; вдвое медленнее"),
    ("whisper-medium", "whisper", "medium", "Лучше с латиницей и аббревиатурами, в 9 раз медленнее"),
]
CLOSE_WAIT = 20  # секунд ждать при закрытии, пока остановленная запись сохранит место


class _Console:
    """sys.stdout окна: строки моделей («Загрузка модели…», «file: 42% (…)») – событием в окно,
    и в терминал, если окно запущено из него."""

    def __init__(self, emit, echo=None):
        self.emit, self.echo, self.buf = emit, echo, ""
        self.lock = threading.Lock()  # пишут поток распознавания и потоки вызовов страницы

    def write(self, s: str) -> int:
        if self.echo:
            try:
                self.echo.write(s)
                self.echo.flush()
            except (OSError, ValueError):
                pass
        with self.lock:
            self.buf += s
            *done, self.buf = self.buf.replace("\r", "\n").split("\n")
        for line in done:
            if line.strip():
                self.emit({"type": "console", "text": line.strip()})
        return len(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


class Api:
    """Всё, что страница может попросить. Поля с подчёркиванием pywebview странице не отдаёт."""

    def __init__(self):
        self._window: webview.Window | None = None
        self._queue = Queue()
        self._worker = Worker(self._queue, self._emit)
        self._info: dict | None = None
        self._info_lock = threading.Lock()

    # ---------------------------------------------------------------- связь со страницей
    def _emit(self, event: dict) -> None:
        w = self._window
        if w is None:
            return
        try:
            w.evaluate_js(f"window.sayso && sayso.event({json.dumps(event, ensure_ascii=False)})")
        except Exception:  # noqa: BLE001 – окно закрывается или страница ещё не готова
            pass

    def _bind(self, window: webview.Window) -> None:
        self._window = window
        window.events.loaded += self._on_loaded
        window.events.closing += self._on_closing

    def _on_loaded(self) -> None:
        doc = self._window.dom.document
        doc.events.dragover += DOMEventHandler(lambda e: None, True, True, debounce=500)
        doc.events.drop += DOMEventHandler(self._on_drop, True, True)

    def _on_drop(self, event: dict) -> None:
        files = (event.get("dataTransfer") or {}).get("files") or []
        paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
        if paths:
            self._added(self._queue.add(paths), len(paths))

    def _added(self, added: list, asked: int) -> dict:
        res = {"added": len(added), "skipped": asked - len(added)}
        self._emit({"type": "queue", **res})
        return res

    def _on_closing(self) -> None:
        self._window = None  # событие в закрывающееся окно из его же потока повесило бы его
        if self._worker.busy:
            self._worker.resume()
            self._worker.stop_now()
            self._worker.wait(CLOSE_WAIT)

    def _item(self, id: str):
        return self._queue.get(id)

    # ---------------------------------------------------------------- что есть
    def info(self) -> dict:
        """Модели, их языки и устройства этой машины (проверка видеокарт – несколько секунд, один раз)."""
        with self._info_lock:
            if self._info is None:
                from asr import devices

                seen, models = {}, []
                for key, name, size, note in MODELS:
                    cls = asr.backend_class(name)
                    dk = (cls.devices, cls.cuda_runtime)
                    if dk not in seen:
                        seen[dk] = [{"key": d.key, "title": d.title, "ok": d.ok, "why": d.why, "note": d.note}
                                    for d in devices.detect(cls.devices, cls.cuda_runtime)]
                    title = f"Whisper {size}" if name == "whisper" else cls.title
                    models.append({"key": key, "asr": name, "model": size, "title": title, "note": note,
                                   "languages": list(cls.languages) if cls.languages else None,
                                   "devices": seen[dk]})
                self._info = {"models": models, "default": asr.DEFAULT}
            return self._info

    def snapshot(self) -> dict:
        return self._worker.snapshot()

    def people(self) -> list[dict]:
        return [{"name": n, "n": k} for n, k in speakers.list_profiles()]

    def settings(self) -> dict:
        try:
            return {"models_dir": str(places.models()), "recordings_dir": str(places.recordings())}
        except SystemExit as e:
            return {"error": str(e)}

    # ---------------------------------------------------------------- очередь
    def add_paths(self, paths: list[str]) -> dict:
        return self._added(self._queue.add(paths), len(paths))

    def pick_files(self) -> dict:
        got = self._window.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True,
            file_types=("Записи (*.m4a;*.mp3;*.wav;*.ogg;*.flac;*.aac;*.mp4;*.mkv;*.mov;*.avi;*.webm)", "Все файлы (*.*)"))
        return self.add_paths(list(got or []))

    def remove(self, id: str) -> None:
        if id != self._worker.running:
            self._queue.remove(id)

    def clear_done(self) -> None:
        for row in self.snapshot()["items"]:
            if row["state"] == "done":
                self._queue.remove(row["id"])

    def move(self, id: str, index: int) -> None:
        self._queue.move(id, int(index))

    def set_clusters(self, id: str, n: int) -> str:
        if id == self._worker.running:
            return "Запись уже распознаётся"
        return self._queue.set_clusters(id, int(n))

    def add_person(self, id: str, name: str) -> str:
        if id == self._worker.running:
            return "Запись уже распознаётся"
        return self._queue.add_person(id, name)

    def remove_person(self, id: str, name: str) -> str:
        if id == self._worker.running:
            return "Запись уже распознаётся"
        self._queue.remove_person(id, name)
        return ""

    def set_options(self, changes: dict) -> str:
        if self._worker.busy:
            return "Настройки меняются, когда очередь стоит"
        changes = {k: v for k, v in changes.items() if k in OPTION_KEYS}
        self._queue.set_options(**changes)
        return ""

    def rename(self, id: str, name: str) -> dict:
        try:
            return self._worker.rename(id, name)
        except rename.RenameError as e:
            return {"error": str(e), "busy": e.busy}

    def cancel_rename(self, id: str) -> None:
        """«Оставить как было»: забыть отложенное имя и ошибку переименования."""
        self._worker.cancel_rename(id)

    def restart(self, id: str) -> None:
        self._worker.restart(id)

    def retry(self, id: str) -> None:
        self._worker.retry(id)

    # ---------------------------------------------------------------- кнопки
    def start(self) -> bool:
        return self._worker.start()

    def pause(self) -> None:
        self._worker.pause()

    def resume(self) -> None:
        self._worker.resume()

    def stop_now(self) -> None:
        self._worker.stop_now()

    def stop_after(self, on: bool) -> None:
        self._worker.set_stop_after(bool(on))

    # ---------------------------------------------------------------- открыть
    def _result(self, id: str, kind: str) -> Path | None:
        row = next((r for r in self.snapshot()["items"] if r["id"] == id), None)
        if not row or not row.get("result"):
            return None
        p = Path(row["path"]).parent / (row["result"] + kind)
        return p if p.exists() else None

    def open_page(self, id: str) -> str:
        p = self._result(id, PAGE)
        return _open(p) if p else "Страницы правок нет: запись распознана без спикеров"

    def open_text(self, id: str) -> str:
        p = self._result(id, SPEAKERS) or self._result(id, TEXT)
        return _open(p) if p else "Текста нет"

    def open_folder(self, id: str) -> str:
        p = Path(self._item(id).path)
        if not p.exists():
            return _open(p.parent) if p.parent.exists() else "Папки записи нет"
        subprocess.Popen(["explorer", "/select,", str(p)], creationflags=places.NO_WINDOW)
        return ""

    def open_dir(self, which: str) -> str:
        try:
            d = places.models() if which == "models" else places.recordings()
            d.mkdir(parents=True, exist_ok=True)
        except (SystemExit, OSError) as e:
            return str(e)
        return _open(d)

    # ---------------------------------------------------------------- настройки программы
    def choose_dir(self, which: str) -> dict:
        """Окно выбора папки моделей (models) или записей (recordings); -> новые настройки."""
        busy = {"error": "Папка моделей меняется, когда очередь стоит"}
        if which == "models" and self._worker.busy:
            return busy
        try:
            cur = places.models() if which == "models" else places.recordings()
        except SystemExit:  # испорченный settings.json: выбор папки его и починит
            cur = Path.home()
        got = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(cur if cur.exists() else Path.home()))
        if not got:
            return self.settings()
        if which == "models" and not self._worker.reset():  # очередь успели запустить, пока было открыто окно
            return busy
        places.save_settings(**{"models_dir" if which == "models" else "recordings_dir": str(got[0])})
        return self.settings()

    def delete_voice(self, name: str) -> list[dict]:
        if speakers.delete_profile(name):
            self._queue.forget_person(name)
        return self.people()


def _open(p: Path) -> str:
    try:
        os.startfile(p)  # noqa: S606 – файл или папка пользователя, программой по умолчанию
        return ""
    except OSError as e:
        return f"Не открылось: {e}"


def main() -> int:
    api = Api()
    sys.stdout = _Console(api._emit, sys.stdout)  # у pythonw sys.stdout и sys.stderr – None:
    sys.stderr = _Console(api._emit, sys.stderr)  # прогресс скачивания Whisper (tqdm) пишет в stderr
    window = webview.create_window("Sayso", url=str(places.resource("ui") / "app.html"), js_api=api,
                                   width=1320, height=820, min_size=(1040, 620), background_color="#14161a")
    api._bind(window)
    webview.start(private_mode=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
