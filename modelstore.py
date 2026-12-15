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
from errors import SaysoError
from jobqueue import Worker


def _device(d, titles: dict[str, str]) -> dict:
    """Устройство для списка в окне: недоступное окно не показывает; setup – что скачать, чтобы заработало
    (видеокарта Intel без OpenVINO, NVIDIA без cuBLAS: выбрать можно, окно отправит в настройки)."""
    return {"key": d.key, "title": titles.get(d.key, d.title), "ok": d.ok, "note": d.note if d.ok else "",
            "setup": d.setup}


class ModelStore:
    """emit – событие в окно: models (скачивание закончилось), devices (устройства проверятся заново)."""

    def __init__(self, worker: Worker, emit: Callable[[dict], None]):
        self.worker, self.emit = worker, emit
        self.downloading = ""  # какая модель сейчас скачивается
        self._lock = threading.Lock()  # «Скачать» и «Начать»: проверка и запуск – вместе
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
        except SaysoError as e:
            return {"error": str(e), "rows": []}
        from asr import devices

        intel = any("intel" in a.lower() for a in devices._windows_adapters())  # без неё OpenVINO не нужен
        nvidia = bool(devices._nvidia()) or any("nvidia" in a.lower() for a in devices._windows_adapters())
        rows = catalog.rows(d, intel=intel, nvidia=nvidia)
        # недоступных видеокарт в списке устройств нет – причина видна у её библиотеки
        why = {"openvino": self._why.get("intel", ""), "cublas": self._why.get("cuda", "")} if self._info else {}
        return {"rows": [{**r, "problem": why.get(r["key"], "")} for r in rows], "downloading": self.downloading}

    def missing(self, with_speakers: bool | None = None) -> list[dict]:
        """Что надо скачать для очереди: модели разметки – если спикеры нужны хоть одной ждущей записи."""
        try:
            if with_speakers is None:
                with_speakers = self.worker.needs_speakers()
            opts = dataclasses.replace(self.worker.queue.opts, speakers=with_speakers)
            return catalog.missing(opts, places.models())
        except (SaysoError, OSError):  # испорченные настройки, недоступный диск: скажет сам запуск
            return []

    # ---------------------------------------------------------------- «Начать»
    def start(self) -> str:
        """Запустить очередь, если всё скачано и ничего не скачивается; иначе – что мешает."""
        with self._lock:
            if self.downloading:
                return "Дождитесь, пока скачается модель"
            need = self.missing()
            if need:
                return f"Скачайте {', '.join(x['title'] for x in need)}: Настройки → Модели"
            if not self.worker.start():
                return "Очередь уже идёт"
            return ""

    # ---------------------------------------------------------------- скачать и удалить
    def download(self, key: str) -> str:
        """Скачать в фоне; ход скачивания – событиями status (status.py), конец – событием models."""
        try:
            d = places.models()
        except SaysoError as e:
            return str(e)
        with self._lock:
            if self.downloading:
                return "Уже скачивается другая модель"
            if self.worker.busy:
                return "Модели скачиваются, когда очередь стоит"
            self.downloading = key
        threading.Thread(target=self._download, args=(key, d), daemon=True).start()
        return ""

    def _download(self, key: str, d: Path) -> None:
        text = ""
        try:
            catalog.fetch(key, d)
        except (Exception, SystemExit) as e:  # noqa: BLE001 – обрыв связи, место; sys.exit чужой библиотеки
            text = f"Не скачалось: {e}"
        finally:
            if catalog.runtime(key):
                self._forget_devices()  # до конца скачивания: «Начать» и выбор модели – уже по новым
            self.downloading = ""
        self.emit({"type": "models", "text": text})
        if catalog.runtime(key):
            self.emit({"type": "devices"})

    def delete(self, key: str) -> dict:
        with self._lock:  # «Начать» и «Скачать» не войдут посреди удаления
            if self.downloading:
                return {"error": "Идёт скачивание модели"}
            if not self.worker.reset():  # загруженная модель держит свои файлы
                return {"error": "Модели удаляются, когда очередь стоит"}
            import gc

            gc.collect()  # отпустить файлы только что выгруженной модели
            try:
                later = catalog.delete(key, places.models())
            except (OSError, ValueError, KeyError, RuntimeError, SaysoError) as e:
                return {"error": f"Не удалилась: {e}"}
            if catalog.runtime(key) and not later:
                self._forget_devices()
        if catalog.runtime(key) and not later:
            self.emit({"type": "devices"})
        return {**self.rows(), "message": later or ""}

    def set_folder(self, path: str) -> bool:
        """Новая папка моделей – если очередь стоит и ничего не скачивается (модель загрузится заново)."""
        with self._lock:
            if self.downloading or not self.worker.reset():
                return False
            places.save_settings(models_dir=path)
            return True
