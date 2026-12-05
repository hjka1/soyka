r"""Окно Sayso (pywebview): очередь записей, общие настройки, люди, настройки программы.

    sayso.bat                                  (или venv\Scripts\pythonw.exe app.py)

Окно – страница ui/app.html и этот мост к ней. Вся работа – в jobqueue.py (очередь и поток
распознавания), rename.py, places.py, speakers.py: здесь только вызовы из страницы и события в неё.

- Страница зовёт методы Api (window.pywebview.api.*); каждый вызов идёт в своём потоке pywebview.
- События очереди (начало, этап, доля, конец, ошибка) уходят в страницу через sayso.event(...).
- Файлы, перетащенные из Проводника, приходят сюда событием drop со своими полными путями.
- Вывод моделей в консоль (загрузка, скачивание с процентами) показывается строкой внизу окна.
- Закрытие окна во время распознавания: «Стоп» с сохранением места, запись потом продолжится.
- Диктофон (recorder.py): микрофон и звук компьютера в один файл в папке записей; по «Стоп» запись
  сохраняется и, если отмечено, встаёт в очередь. Закрытие окна во время записи её сохраняет.
- «Правки» открывают страницу правок (.review.html) отдельным окном; «Сохранить» в нём пишет
  .review.json рядом с записью и сразу применяет его (apply_review.apply): пересборка файлов, голоса.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import webview
from webview.dom import DOMEventHandler

import apply_review
import asr
import catalog
import places
import recorder
import rename
import results
import speakers
from jobqueue import OPTION_KEYS, Queue, Worker
from results import PAGE, REVIEW, SPEAKERS, TEXT

CLOSE_WAIT = 20  # секунд ждать при закрытии, пока остановленная запись сохранит место
OPENVINO_MB = 250  # сколько качает pip install -r requirements-intel.txt
PIP_WAIT = 300  # секунд ждать при закрытии окна, пока ставится OpenVINO
SHOW_NAMES = 3  # сколько имён файлов перечислять в сообщении, дальше «и ещё N»


def _names(names: list[str]) -> str:
    more = len(names) - SHOW_NAMES
    return ", ".join(names[:SHOW_NAMES]) + (f" и ещё {more}" if more > 0 else "")


def added_message(added: list[str], duplicates: list[str], unsupported: list[str], missing: list[str] = ()) -> str:
    """Что сказать после добавления. Всё добавилось – ничего; иначе – что добавлено и что нет."""
    if not added and not duplicates and not unsupported and not missing:
        return "Записей не найдено"
    parts = []
    if duplicates and not added:
        parts.append("Файл уже добавлен в очередь" if len(duplicates) == 1 else "Файлы уже добавлены в очередь")
    elif duplicates:
        parts.append(f"Добавлены: {_names(added)}. Уже в очереди: {_names(duplicates)}")
    if unsupported:
        if added and not duplicates:
            parts.append(f"Добавлены: {_names(added)}")
        many = len(unsupported) + len(added) + len(duplicates) > 1
        parts.append(f"Неподдерживаемый формат: {_names(unsupported)}" if many else "Неподдерживаемый формат")
    if missing:
        if added and not duplicates and not unsupported:
            parts.append(f"Добавлены: {_names(added)}")
        parts.append(f"Не найден: {_names(missing)}" if len(missing) == 1 else f"Не найдены: {_names(missing)}")
    return ". ".join(parts)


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
        self._rec = recorder.Recorder()
        self._pip: subprocess.Popen | None = None  # установка OpenVINO из настроек
        self._downloading: str = ""  # какая модель сейчас скачивается из настроек
        self._dl_lock = threading.Lock()  # «Скачать» и «Начать»: проверка и запуск – вместе
        self._reviews: dict[str, webview.Window] = {}  # открытые окна правок: путь .review.html -> окно
        if not self._queue.file.exists():  # новая очередь начинает с модели по умолчанию
            self._use_default_model()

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
            self.add_paths(paths)

    def _on_closing(self) -> None:
        self._window = None  # событие в закрывающееся окно из его же потока повесило бы его
        if self._rec.recording:
            try:
                self._rec.stop()  # записанное не теряется: сводится в файл, дорожки остаются при ошибке
            except Exception:  # noqa: BLE001 – что бы ни было, распознавание дальше надо остановить
                pass
        if self._pip is not None and self._pip.poll() is None:
            try:
                self._pip.wait(PIP_WAIT)  # оборванный посередине pip ломает окружение: дождаться
            except subprocess.TimeoutExpired:
                pass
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
                titles = {"cpu": "Процессор", **devices.gpu_titles()}
                for m in catalog.MODELS:
                    cls = asr.backend_class(m.asr)
                    dk = (cls.devices, cls.cuda_runtime)
                    if dk not in seen:
                        seen[dk] = devices.detect(cls.devices, cls.cuda_runtime)
                    models.append({"key": m.key, "asr": m.asr, "model": m.size, "title": m.title, "note": m.note,
                                   "languages": list(cls.languages) if cls.languages else None,
                                   "devices": [_device(d, titles) for d in seen[dk]]})
                self._info = {"models": models, "cpu_threads": devices.cpu_threads(), "cpu_total": os.cpu_count() or 0}
            return self._info

    def snapshot(self) -> dict:
        return self._worker.snapshot()

    def people(self) -> list[dict]:
        return [{"name": n, "n": k} for n, k in speakers.list_profiles()]

    def settings(self) -> dict:
        try:
            return {"models_dir": str(places.models()), "recordings_dir": str(places.recordings()),
                    "default_model": self._default_key()}
        except SystemExit as e:
            return {"error": str(e)}

    # ---------------------------------------------------------------- модель по умолчанию
    def _default_key(self) -> str:
        """Ключ из catalog.MODELS: из настроек, а если там пусто или не из списка – встроенная модель."""
        keys = [m.key for m in catalog.MODELS]
        try:
            key = places.default_model()
        except SystemExit:
            key = ""
        return key if key in keys else results.tag(asr.DEFAULT)

    def _use_default_model(self) -> bool:
        """Модель по умолчанию – в общие настройки очереди, если очередь стоит и не ждёт продолжения
        записи на паузе (её продолжают той же моделью)."""
        if self._worker.busy or any(r["state"] in ("paused", "unknown") for r in self._worker.snapshot()["items"]):
            return False
        key = self._default_key()
        m = catalog.get(key)
        cls, o = asr.backend_class(m.asr), self._queue.opts
        self._queue.set_options(
            asr=m.asr, model=m.size, device=o.device if o.device in cls.devices else "cpu",
            lang=o.lang if cls.languages is None or o.lang in cls.languages else "ru")
        return True

    def set_default_model(self, key: str) -> dict:
        """Сохранить и сразу поставить очереди, если она стоит и никто не ждёт продолжения на паузе."""
        if key not in [m.key for m in catalog.MODELS]:
            return {"error": "Нет такой модели"}
        places.save_settings(default_model=key)
        later = not self._use_default_model()
        return {**self.settings(), "message": "Для очереди модель выбирается справа: сейчас её менять нельзя" if later else ""}

    # ---------------------------------------------------------------- очередь
    def add_paths(self, paths: list[str]) -> dict:
        r = self._queue.add_report(paths)
        added = [Path(i.path).name for i in r["added"]]
        msg = "" if added and not r["duplicates"] and not r["unsupported"] and not r["missing"] else \
            added_message(added, r["duplicates"], r["unsupported"], r["missing"])
        self._emit({"type": "queue", "message": msg})
        return {"added": len(added), "message": msg}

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
    def start(self) -> str:
        with self._dl_lock:
            if self._downloading:
                return "Дождитесь, пока скачается модель"
            if self._queue.opts.device == "intel" and not openvino_installed():
                return "Для видеокарты Intel установите OpenVINO: Настройки → Модели"
            return "" if self._worker.start() else "Очередь уже идёт"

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
        """Страница правок – окном программы; сохранение в нём сразу применяет правки."""
        p = self._result(id, PAGE)
        if not p:
            return "Страницы правок нет: запись распознана без спикеров"
        key = str(p)
        w = self._reviews.get(key)
        if w is not None:
            try:
                w.restore()
                return ""
            except Exception:  # noqa: BLE001 – окно уже закрыто
                self._reviews.pop(key, None)
        try:
            _with_hook(p)
        except (OSError, ValueError) as e:
            return f"Страница правок не открылась: {e}"
        review = Review(self, p)
        w = webview.create_window(f"Правки: {p.name[: -len(PAGE)]}", url=p.as_uri(), js_api=review,
                                  width=1200, height=820, background_color="#ffffff")
        review._window = w
        self._reviews[key] = w
        w.events.closed += lambda: self._reviews.pop(key, None)
        return ""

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
        busy = {"error": "Папка моделей меняется, когда очередь стоит и ничего не скачивается"}
        if which == "models" and (self._worker.busy or self._downloading):
            return busy
        try:
            cur = places.models() if which == "models" else places.recordings()
        except SystemExit:  # испорченный settings.json: выбор папки его и починит
            cur = Path.home()
        got = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(cur if cur.exists() else Path.home()))
        if not got:
            return self.settings()
        if which == "models" and (self._downloading or not self._worker.reset()):  # очередь успели запустить, пока было открыто окно
            return busy
        places.save_settings(**{"models_dir" if which == "models" else "recordings_dir": str(got[0])})
        return self.settings()

    # ---------------------------------------------------------------- диктофон
    def rec_info(self) -> dict:
        return {**self._rec.state(), "available": recorder.available()}

    def rec_state(self) -> dict:
        return self._rec.state()

    def rec_source(self, src: str, on: bool) -> dict:
        self._rec.set_source(src, bool(on))
        return self._rec.state()

    def rec_start(self) -> dict:
        try:
            self._rec.start(places.recordings())
        except (Exception, SystemExit) as e:  # noqa: BLE001 – кнопка не должна зависнуть
            return {"error": str(e) or type(e).__name__}
        return self._rec.state()

    def rec_stop(self, to_queue: bool) -> dict:
        """Сохранить запись; to_queue – сразу поставить в очередь."""
        try:
            path = self._rec.stop()
        except Exception as e:  # noqa: BLE001
            return {"error": str(e) or type(e).__name__}
        if to_queue:
            self.add_paths([str(path)])
        return {"path": str(path), "queued": bool(to_queue)}

    def reveal(self, path: str) -> str:
        """Показать файл в Проводнике (сохранённую запись диктофона)."""
        p = Path(path)
        if not p.exists():
            return "Файла уже нет"
        subprocess.Popen(["explorer", "/select,", str(p)], creationflags=places.NO_WINDOW)
        return ""

    # ---------------------------------------------------------------- модели
    def models(self) -> dict:
        try:
            d = places.models()
        except SystemExit as e:
            return {"error": str(e), "rows": []}
        rows = catalog.rows(d)
        from asr import devices

        if any("intel" in a.lower() for a in devices._windows_adapters()):  # без видеокарты Intel OpenVINO не нужен
            at = max(i for i, r in enumerate(rows) if r["group"] == "asr" and not r.get("cache")) + 1
            rows.insert(at, {"key": "openvino", "title": "OpenVINO", "group": "asr", "tool": True,
                             "downloaded": openvino_installed(), "present": False, "mb": OPENVINO_MB})
        return {"rows": rows, "downloading": self._downloading}

    def install_openvino(self) -> str:
        """pip install -r requirements-intel.txt в фоне; ход – строками консоли, конец – событием models."""
        if getattr(sys, "frozen", False):
            return "В собранной программе OpenVINO ставится вместе с ней"
        with self._dl_lock:
            if self._downloading:
                return "Уже что-то скачивается"
            if self._worker.busy:
                return "OpenVINO ставится, когда очередь стоит"
            self._downloading = "openvino"
        threading.Thread(target=self._install_openvino, daemon=True).start()
        return ""

    def _install_openvino(self) -> None:
        text = ""
        try:
            req = Path(__file__).resolve().parent / "requirements-intel.txt"
            exe = Path(sys.executable)
            if exe.name.lower() == "pythonw.exe":  # pip из окна: тот же Python, но консольный
                exe = exe.with_name("python.exe")
            pip = [str(exe), "-m", "pip"]
            busy = _pip_would_touch_loaded(pip, req)
            if busy:
                text = (f"OpenVINO меняет {', '.join(busy)}, а они заняты программой: закройте окно и выполните "
                        f"venv\\Scripts\\pip install -r requirements-intel.txt")
                return
            self._pip = subprocess.Popen([*pip, "install", "--progress-bar", "off", "-r", str(req)],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                         errors="replace", creationflags=places.NO_WINDOW)
            tail = []
            for line in self._pip.stdout:
                if line.strip():
                    print(line.rstrip())  # строка состояния и строка OpenVINO в настройках
                    tail = (tail + [line.strip()])[-3:]
            if self._pip.wait():
                text = "OpenVINO не установился: " + " ".join(tail)
        except Exception as e:  # noqa: BLE001 – страница должна узнать о любой ошибке
            text = f"OpenVINO не установился: {e}"
        finally:
            import importlib

            importlib.invalidate_caches()
            with self._info_lock:
                self._info = None  # устройства проверятся заново
            self._downloading = ""
            self._emit({"type": "models", "text": text or "OpenVINO установлен"})
            self._emit({"type": "devices"})

    def download_model(self, key: str) -> str:
        """Скачать в фоне; ход скачивания – строками консоли (событие console), конец – событием models."""
        try:
            d = places.models()
        except SystemExit as e:
            return str(e)
        with self._dl_lock:
            if self._downloading:
                return "Уже скачивается другая модель"
            if self._worker.busy:
                return "Модели скачиваются, когда очередь стоит"
            self._downloading = key
        threading.Thread(target=self._download, args=(key, d), daemon=True).start()
        return ""

    def _download(self, key: str, d: Path) -> None:
        text = ""
        try:
            catalog.fetch(key, d)
        except (Exception, SystemExit) as e:  # noqa: BLE001 – обрыв связи, место на диске
            text = f"Не скачалось: {e}"
        finally:
            self._downloading = ""
        self._emit({"type": "models", "text": text})

    def delete_model(self, key: str) -> dict:
        if self._downloading:
            return {"error": "Идёт скачивание модели"}
        if not self._worker.reset():  # загруженная модель держит свои файлы
            return {"error": "Модели удаляются, когда очередь стоит"}
        import gc

        gc.collect()  # отпустить файлы только что выгруженной модели
        try:
            catalog.delete(key, places.models())
        except (OSError, ValueError, KeyError, SystemExit) as e:
            return {"error": f"Не удалилась: {e}"}
        return self.models()

    def delete_voice(self, name: str) -> list[dict]:
        if speakers.delete_profile(name):
            self._queue.forget_person(name)
        return self.people()


class Review:
    """Мост окна правок: «Сохранить» пишет .review.json (или .speakers.txt) рядом с записью и применяет правки."""

    def __init__(self, app: Api, page: Path):
        self._app, self._page, self._window = app, page, None
        self._base = page.with_name(page.name[: -len(PAGE)])  # путь без вида файла: встреча.gigaam-v4-rnnt

    def save_review(self, kind: str, body: str) -> dict:
        """kind: "review" – правки (.review.json, затем применить), "speakers" – текст (.speakers.txt)."""
        target = self._base.with_name(self._base.name + (REVIEW if kind == "review" else SPEAKERS))
        try:
            target.write_text(body, encoding="utf-8")
        except OSError as e:
            return {"ok": False, "text": f"Не сохранилось: {e}"}
        if kind != "review":
            return {"ok": True, "text": f"Сохранено в {target.name}"}
        # не daemon: закрытие окна не должно оборвать запись голосов и калибровки на середине
        threading.Thread(target=self._apply, args=(target,)).start()
        return {"ok": True, "text": "Сохранено, применяю правки…"}

    def _apply(self, js: Path) -> None:
        def log(line: str) -> None:
            print(line)
            self._status(line)

        files = self._app._worker.files
        if not files.acquire(blocking=False):
            self._status("Сохранено. Правки применятся, когда закончится или остановится запись в работе")
            files.acquire()
        try:  # под files – по одной и не во время распознавания: голоса и калибровка общие
            threads = self._app._queue.opts.threads or 0
            if not threads:
                from asr.devices import cpu_threads
                threads = cpu_threads()
            apply_review.apply(js, threads, log=log)
        except (Exception, SystemExit) as e:  # noqa: BLE001 – страница должна узнать о любой ошибке
            self._status(f"Правки сохранены, но не применились: {e}", done=False)
            return
        finally:
            files.release()
        self._status(f"Сохранено и применено {time.strftime('%H:%M')}", done=True)
        self._app._emit({"type": "people"})
        self._app._emit({"type": "applied"})

    def _status(self, text: str, done: bool | None = None) -> None:
        w = self._window
        if w is None:
            return
        try:
            w.evaluate_js(f"window.appliedStatus && appliedStatus({json.dumps(text, ensure_ascii=False)}, "
                          f"{json.dumps(done)})")
        except Exception:  # noqa: BLE001 – окно правок закрыли
            pass


HOOK = "appliedStatus"  # есть в странице из нынешнего review_template.html


def _with_hook(page: Path) -> None:
    """Страница правок старой версии не умеет сохранять в окне: пересобрать её из её же данных."""
    html = page.read_text(encoding="utf-8")
    if HOOK in html:
        return
    found = rename.page_data(html)
    if found is None:
        raise ValueError("в странице нет данных расшифровки")
    page.write_text(speakers.review_html(found[0]), encoding="utf-8")


def _device(d, titles: dict[str, str]) -> dict:
    """Устройство для списка в окне: недоступное – просто серым, без объяснений; setup – что поставить,
    чтобы заработало (видеокарта Intel без OpenVINO: выбрать можно, окно отправит в настройки)."""
    return {"key": d.key, "title": titles.get(d.key, d.title), "ok": d.ok, "note": d.note if d.ok else "",
            "setup": "" if getattr(sys, "frozen", False) else d.setup}  # в сборке поставить нечем – просто серым


def openvino_installed() -> bool:
    """Именно импортируется (как в asr.devices.intel_gpu), а не просто лежит в site-packages."""
    try:
        import openvino  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 – не установлен или не грузятся его библиотеки
        return False


def _pip_would_touch_loaded(pip: list[str], req: Path) -> list[str]:
    """Какие уже загруженные программой пакеты pip стал бы ставить или менять: их файлы заняты, такая
    установка из окна сломала бы окружение. Пусто – можно ставить."""
    r = subprocess.run([*pip, "install", "--dry-run", "--quiet", "--report", "-", "-r", str(req)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=places.NO_WINDOW)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-300:] or "pip не смог проверить установку")
    names = [i["metadata"]["name"] for i in json.loads(r.stdout or "{}").get("install", [])]
    loaded = {m.split(".")[0].lower().replace("_", "-") for m in list(sys.modules)}
    return [n for n in names if n.lower().replace("_", "-") in loaded and not n.lower().startswith("openvino")]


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
