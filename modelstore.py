"""Модели для окна: какие есть и на чём идут на этой машине, скачивание и удаление из настроек,
чего не хватает очереди для запуска.

Окно (app.Api) только передаёт сюда кнопки. Скачивание и «Начать» друг друга исключают: модель не
скачивается во время распознавания, а очередь не начинает, пока модель докачивается (общий замок).
Карточки моделей, скачивание и удаление файлов – catalog.py; устройства – asr/devices.py.
"""
from __future__ import annotations

import dataclasses
import os
import threading
from pathlib import Path
from typing import Callable

import asr
import catalog
import places
import status
from errors import SoykaError
from jobqueue import Worker


def _device(d, titles: dict[str, str]) -> dict:
    """Устройство для списка в окне: недоступное окно не показывает; setup – что скачать, чтобы заработало
    (видеокарта Intel без OpenVINO, NVIDIA без cuBLAS: выбрать можно, окно отправит в настройки)."""
    return {"key": d.key, "title": titles.get(d.key, d.title), "ok": d.ok, "note": d.note if d.ok else "",
            "setup": d.setup}


class ModelStore:
    """emit – событие в окно: download (ход и очередь скачивания), models (одна скачалась или нет), devices
    (устройства проверятся заново)."""

    def __init__(self, worker: Worker, emit: Callable[[dict], None]):
        self.worker, self.emit = worker, emit
        self.jobs: list[str] = []  # что скачивается: первая – сейчас, остальные ждут
        self.auto = False  # очередь запустится сама, когда всё скачается
        self._thread: threading.Thread | None = None
        self._now = ""  # что качает поток (отменённая – ещё здесь, пока не прервётся)
        self._pct = 0
        self._files: dict[str, int] = {}  # скачано байт каждого файла модели
        self._had = self._size = 0  # было на диске до начала и сколько весит вся, байт
        self._lock = threading.RLock()  # «Скачать» и «Начать»: проверка и запуск – вместе
        self._info: dict | None = None
        self._why: dict[str, str] = {}  # видеокарта есть, модель с ней умеет, а не работает: почему (для настроек)
        self._info_lock = threading.Lock()

    # ---------------------------------------------------------------- что есть
    def info(self) -> dict:
        """Модели, их языки и устройства этой машины (проверка видеокарт – несколько секунд, один раз)."""
        with self._info_lock:
            if self._info is None:
                from asr import devices

                seen, models, why = {}, [], {}
                titles = {"cpu": "Процессор", **devices.gpu_titles()}
                for m in catalog.window_models():
                    cls = asr.backend_class(m.asr)
                    dk = (cls.devices, cls.cuda_runtime)
                    if dk not in seen:
                        seen[dk] = devices.detect(cls.devices, cls.cuda_runtime)
                        why.update({d.key: d.why for d in seen[dk] if d.key in cls.devices and not (d.ok or d.setup)})
                    models.append({"key": m.key, "asr": m.asr, "model": m.size, "title": m.title,
                                   "languages": ["auto"] if cls.language_free else list(cls.languages) if cls.languages else None,
                                   "devices": [_device(d, titles) for d in seen[dk]]})
                self._why = why
                self._info = {"models": models, "cpu_threads": devices.cpu_threads(),
                              "cpu_hybrid": devices.cpu_hybrid(), "cpu_total": os.cpu_count() or 0}
            return self._info

    def usable(self, key: str) -> list[str] | None:
        """Устройства модели, которые можно выбрать на этой машине; None – ещё не проверены."""
        info = self._info
        m = next((m for m in info["models"] if m["key"] == key), None) if info else None
        return [d["key"] for d in m["devices"] if d["ok"] or d["setup"]] if m else None

    def _forget_devices(self) -> None:
        """OpenVINO или cuBLAS скачаны или удалены: видеокарта стала доступна или нет – проверить заново."""
        with self._info_lock:
            self._info = None

    def rows(self) -> dict:
        """Модели для настроек: скачана ли, размер; OpenVINO – только при видеокарте Intel, cuBLAS – при NVIDIA."""
        try:
            d = places.models()
        except SoykaError as e:
            return {"error": str(e), "rows": []}
        from asr import devices

        intel = any("intel" in a.lower() for a in devices._windows_adapters())  # без неё OpenVINO не нужен
        nvidia = bool(devices._nvidia()) or any("nvidia" in a.lower() for a in devices._windows_adapters())
        rows = catalog.rows(d, intel=intel, nvidia=nvidia)
        # недоступных видеокарт в списке устройств нет – причина видна у её библиотеки
        why = {"openvino": self._why.get("intel", ""), "cublas": self._why.get("cuda", "")} if self._info else {}
        return {"rows": [{**r, "problem": why.get(r["key"], "")} for r in rows], "downloading": self.downloading, **self.downloads()}

    def missing(self, with_speakers: bool | None = None) -> list[dict]:
        """Что надо скачать для очереди: модели разметки – если спикеры нужны хоть одной ждущей записи."""
        try:
            if with_speakers is None:
                with_speakers = self.worker.needs_speakers()
            opts = dataclasses.replace(self.worker.queue.opts, speakers=with_speakers)
            return catalog.missing(opts, places.models())
        except (SoykaError, OSError):  # испорченные настройки, недоступный диск: скажет сам запуск
            return []

    # ---------------------------------------------------------------- «Начать»
    def start(self) -> str:
        """Запустить очередь, если всё скачано и ничего не скачивается; иначе – что мешает."""
        with self._lock:
            if self.downloading or self._thread:  # и отменённое, пока его поток не прервался
                return "Дождитесь, пока скачается модель"
            need = self.missing()
            if need:
                return f"Скачайте {', '.join(x['title'] for x in need)}: Настройки → Модели"
            if not self.worker.start():
                return "Очередь уже идёт"
            return ""

    def start_or_fetch(self) -> str:
        """«Начать» и «Скачать и начать»: чего не хватает – скачивается, потом очередь запускается сама."""
        with self._lock:
            need = [x["key"] for x in self.missing()]
            if need or self._thread:
                self.auto = True
        if not self.auto:
            return self.start()
        for key in need:
            msg = self.download(key)
            if msg:
                self.auto = False
                return msg
        self._changed()
        return ""

    def cancel_auto(self) -> None:
        """«Стоп», пока очередь ждёт скачивания: не запускаться и не качать то, что нужно было для запуска."""
        need = [x["key"] for x in self.missing()]
        self.auto = False
        for key in need:
            self.cancel(key)
        self._changed()

    # ---------------------------------------------------------------- скачать и удалить
    @property
    def downloading(self) -> str:
        """Какая модель скачивается сейчас; пусто – никакая."""
        return next(iter(self.jobs), "")

    def downloads(self) -> dict:
        """Для окна: {"jobs" – ключи по порядку, первая качается, "pct" – сколько её скачано, "auto" – потом запуск}."""
        return {"jobs": list(self.jobs), "pct": self._pct, "auto": self.auto}

    def download(self, key: str) -> str:
        """Скачать в фоне, по одной; ход – событиями download, конец каждой – событием models."""
        try:
            d = places.models()
        except SoykaError as e:
            return str(e)
        with self._lock:
            if self.worker.busy:
                return "Модели скачиваются, когда очередь стоит"
            if key in self.jobs:
                return ""
            self.jobs.append(key)
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, args=(d,), daemon=True)
                self._thread.start()
        self._changed()
        return ""

    def cancel(self, key: str) -> None:
        """Отменить скачивание. Та, что качается, прервётся на ближайшем куске: поток дождётся этого сам."""
        with self._lock:
            if key not in self.jobs:
                return
            self.jobs.remove(key)
            if key in {x["key"] for x in self.missing()}:
                self.auto = False
        self._changed()

    def progress(self, event: dict) -> None:
        """Сообщение status.py о ходе скачивания: доля всей модели, по байтам её файлов."""
        if not self._size or "done" not in event:
            return
        self._files[event["name"]] = event["done"]
        pct = min(99, round((self._had + sum(self._files.values())) / self._size * 100))
        if pct != self._pct and self.jobs[:1] == [self._now]:
            self._pct = pct
            self._changed()

    def _changed(self) -> None:
        self.emit({"type": "download", **self.downloads()})

    def _work(self, d: Path) -> None:
        while True:
            with self._lock:
                if not self.jobs:
                    self._thread = None
                    break
                key = self._now = self.jobs[0]
                self._files, self._pct = {}, 0
                self._had, self._size = catalog.progress_base(key, d)
            self._changed()
            text, done, cut = "", False, False
            status.cancel_when(lambda: self.jobs[:1] != [key])
            try:
                catalog.fetch(key, d)
                done = True
            except status.Cancelled:
                cut = True
            except (Exception, SystemExit) as e:  # noqa: BLE001 – обрыв связи, место; sys.exit чужой библиотеки
                text = f"Не скачалось: {e}"
            finally:
                status.cancel_when(None)
                if catalog.runtime(key):
                    self._forget_devices()  # до конца скачивания: «Начать» и выбор модели – уже по новым
            with self._lock:
                kept = key in self.jobs and not cut  # отменили и тут же поставили снова – качается заново
                if kept:
                    self.jobs.remove(key)
                self._size = 0
                if text and kept:
                    self.auto = False
            self.emit({"type": "models", "text": text if kept else "", "key": key if done else ""})
            if catalog.runtime(key):
                self.emit({"type": "devices"})
        if self.auto:
            self.auto = False
            msg = self.start()
            if msg:  # пока качалось, выбрали другую модель
                self.emit({"type": "queue", "message": msg})
        self._changed()

    def delete(self, key: str) -> dict:
        with self._lock:  # «Начать» и «Скачать» не войдут посреди удаления
            if self._thread:  # и отменённое, пока поток не прервался: он пишет в эту папку
                return {"error": "Идёт скачивание модели"}
            if not self.worker.reset():  # загруженная модель держит свои файлы
                return {"error": "Модели удаляются, когда очередь стоит"}
            import gc

            gc.collect()  # отпустить файлы только что выгруженной модели
            try:
                later = catalog.delete(key, places.models())
            except (OSError, ValueError, KeyError, RuntimeError, SoykaError) as e:
                return {"error": f"Не удалилась: {e}"}
            if catalog.runtime(key) and not later:
                self._forget_devices()
        if catalog.runtime(key) and not later:
            self.emit({"type": "devices"})
        return {**self.rows(), "message": later or ""}

    def set_folder(self, path: str) -> bool:
        """Новая папка моделей – если очередь стоит и ничего не скачивается (модель загрузится заново)."""
        with self._lock:
            if self._thread or not self.worker.reset():
                return False
            places.save_settings(models_dir=path)
            return True
