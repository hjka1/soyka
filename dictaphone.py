"""Диктофон окна: запись (recorder.py), текст на ходу (live.py), панель участников (live_voices.py)
и передача готовой записи в очередь.

Окну (app.Api) отсюда нужны только кнопки и ответы для страницы; очереди – одно: пока идёт текст
на ходу, она держится на паузе (Worker.hold/release, отдельно от «Паузы» пользователя), иначе её
распознавание отнимало бы процессор, и текст на ходу отставал бы и выключался.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

import catalog
import live
import live_voices
import people
import places
import recorder
from errors import SoykaError
from jobqueue import Queue, Worker

HOLD = "Очередь на паузе, пока идёт текст на ходу"


class Dictaphone:
    """emit – событие в окно; me – имя «Я»; start_queue – «Начать» окна (скажет, если модель не скачана)."""

    def __init__(self, queue: Queue, worker: Worker, emit: Callable[[dict], None], me: Callable[[], str],
                 start_queue: Callable[[], str]):
        self.queue, self.worker, self.emit, self.me, self.start_queue = queue, worker, emit, me, start_queue
        self.rec = recorder.Recorder()
        self.path: Path | None = None
        self.live_on = False  # переключатель «Текст на ходу»
        self.model = None  # загруженная модель: фраза -> текст
        self.model_key = live.MODELS[0]  # какая это модель
        self.vad: Path | None = None
        self.loader: threading.Thread | None = None
        self.err = ""
        self.session: live.Live | None = None  # сеанс текущей записи
        self.prev: live.Draft | None = None  # прошлые сеансы этой записи
        self.embed = None  # отпечаток голоса фразы (модели разметки скачаны) – подписи по голосу
        self.voices: live_voices.Voices | None = None  # участники записи (панель диктофона)
        self.lock = threading.Lock()
        self.closing = threading.Lock()  # закрытие сеанса – по одному (live_stop)

    # ---------------------------------------------------------------- запись
    def info(self) -> dict:
        return {**self.rec.state(), "available": recorder.available(), "live": self.live_on}

    def state(self) -> dict:
        return self.rec.state()

    def source(self, src: str, on: bool) -> dict:
        self.rec.set_source(src, bool(on))
        return self.rec.state()

    def start(self) -> dict:
        live_err = ""
        if self.live_on:  # модель – до записи, чтобы первые слова не потерялись
            live_err = self.ready()
            if live_err:  # встреча важнее текста на ходу: пишем без него
                self.live_on = False
        try:
            self.path = self.rec.start(places.recordings())
        except (Exception, SystemExit) as e:  # noqa: BLE001 – кнопка не должна зависнуть
            return {"error": str(e) or type(e).__name__}
        self.prev = None
        if self.live_on:
            self.live_begin()
        self.voices_event()
        return {**self.rec.state(), "live": self.live_on, "live_error": live_err}

    def stop(self, speakers: bool) -> dict:
        """Сохранить запись и сразу распознать: первой в очереди, со своей настройкой «Спикеры».
        Текст на ходу к этому времени записан в .live.json: очередь возьмёт его, а не распознает заново."""
        try:
            path = self.rec.stop()
        except Exception as e:  # noqa: BLE001
            return {"error": str(e) or type(e).__name__}
        finally:
            self.live_stop()
            v, self.voices = self.voices, None  # следующая запись – со своими участниками
        live.stamp(path)  # .live.json – к этому файлу записи
        added = self.queue.add_report([str(path)], first=True, speakers=bool(speakers))["added"]
        # имена с хода уходят разметке подсказками (.live.json); «Люди» для сравнения голосов не сужаются
        if added and v is not None and v.touched:
            with self.queue.lock:
                if v.count() > 1:  # участников поправили руками: их число
                    added[0].clusters = v.count()
                added[0].expected = v.people()  # кого не окажется в расшифровке – окно покажет «не найден»
            self.queue.save()
        msg = self.start_queue() if added and not self.worker.busy else ""  # модель не скачана – скажет
        self.emit({"type": "queue", "message": ""})
        return {"path": str(path), "id": added[0].id if added else "", "message": msg}

    def close(self) -> None:
        """Окно закрывается: записанное не теряется, черновой текст дописывается."""
        if self.rec.recording:
            try:
                self.rec.stop()  # сводится в файл, дорожки остаются при ошибке
            except Exception:  # noqa: BLE001 – что бы ни было, распознавание дальше надо остановить
                pass
        self.live_stop()

    # ---------------------------------------------------------------- текст на ходу
    def live_set(self, on: bool) -> dict:
        """Переключатель «Текст на ходу». Включили посреди записи – текст пойдёт с этого места."""
        if not on:
            self.live_on = False
            self.live_stop()
            return {"on": False}
        try:
            d = places.models()
        except SoykaError as e:
            return {"on": False, "error": str(e)}
        if not live.downloaded(d):  # та, что выбрана для очереди, если годится: не качать две
            need = self.queue.opts.asr if self.queue.opts.asr in live.MODELS else live.MODELS[0]
            return {"on": False, "need": f"row-{need}", "error": f"Модель {catalog.get(need).title} необходимо скачать"}
        self.live_on = True
        self.load(d)
        if self.rec.recording:
            err = self.ready()
            if err:
                self.live_on = False
                return {"on": False, "error": err}
            self.live_begin()
        return {"on": True}

    def load(self, d: Path) -> None:
        """Загрузить модель в фоне (несколько секунд), один раз."""
        with self.lock:
            if self.model or (self.loader and self.loader.is_alive()):
                return
            self.err = ""

            def run():
                try:
                    from asr import chunks, devices

                    if not self.worker.busy:
                        devices.pin(devices.cpu_threads())
                    self.vad = chunks.vad_model(d)
                    self.model_key, self.model = live.model_recognizer(d, devices.cpu_threads())
                    if catalog.downloaded("roles", d):  # без моделей разметки – подписи по источнику
                        try:
                            self.embed = live_voices.embedder(d, 2)
                        except Exception:  # noqa: BLE001 – текст на ходу важнее подписей
                            self.embed = None
                    self.emit({"type": "live_loaded"})  # строка «Загрузка модели…» в окне гаснет
                except (Exception, SystemExit) as e:  # noqa: BLE001 – скажет «Запись» или окно
                    self.err = f"Модель для текста на ходу не загрузилась: {e}"
                    self.emit({"type": "live", "kind": "error", "text": self.err})

            self.loader = threading.Thread(target=run, daemon=True)
            self.loader.start()

    def ready(self) -> str:
        """Дождаться модели; не загрузилась раньше – ещё одна попытка."""
        loader = self.loader
        if not self.model and (loader is None or not loader.is_alive()):
            try:
                self.load(places.models())
            except SoykaError as e:
                return str(e)
            loader = self.loader
        if loader:
            loader.join(120)
        return "" if self.model else self.err or "Модель для текста на ходу не успела загрузиться"

    def live_begin(self) -> None:
        """Новый сеанс – когда прежний закрылся: иначе его фразы не войдут в черновик этой записи
        (выключили и сразу включили «Текст на ходу»)."""
        with self.closing:
            self.live_start()

    def live_start(self) -> None:
        with self.lock:
            if self.session or not self.rec.recording or not self.model:
                return
            me = self.me() or places.word("Я", "Me")
            both = not self.rec.state()["missing"]  # открылись оба источника: подписывать, кто говорит

            def emit(e: dict) -> None:
                self.emit(e)
                if e.get("kind") == "error":  # сеанс сломался или не успевает: отцепить, очередь продолжить
                    self.live_on = False
                    threading.Thread(target=self.live_stop, daemon=True).start()

            self.session = live.Live(self.model, self.vad, {"mic": me, "sys": places.word("Собеседники", "Others")}, emit,
                                     self.path, labels=both, prior=self.prev,
                                     voices=self.voices_get() if self.embed else None, embed=self.embed,
                                     model=self.model_key)
            self.rec.set_tap(self.session.feed)
            self.worker.hold()
            if self.worker.busy:
                self.emit({"type": "queue", "message": HOLD})

    def live_stop(self) -> None:
        """По одному: сеанс, который закрывает другой поток (текст на ходу сломался или отстал), «Стоп»
        дождётся – .live.json должен быть записан до очереди."""
        with self.closing:
            with self.lock:
                session, self.session = self.session, None
                self.rec.set_tap(None)
            if session:
                self.prev = session.close()
            if self.live_on and self.rec.recording:  # включили снова, пока закрывался сломавшийся: новый сеанс
                self.live_start()
            elif self.worker.held:
                self.worker.release()
                if self.worker.busy:
                    self.emit({"type": "queue", "message": ""})

    # ---------------------------------------------------------------- участники записи
    def voices_get(self) -> live_voices.Voices:
        if self.voices is None:
            try:
                profiles = people.load()
            except (OSError, ValueError, SoykaError):
                profiles = {}
            self.voices = live_voices.Voices(profiles, self.me(), self.queue.opts.voice_sim)
        return self.voices

    def voices_event(self) -> None:
        if self.voices is not None:
            self.emit({"type": "live", "kind": "voices", "rows": self.voices.rows(),
                       "labels": {str(k): v for k, v in self.voices.labels().items()}})

    def panel(self) -> dict:
        """Участники для панели: [{"id", "label", "named", "me", "phrases", "known", "fixed"}] и подписи номеров."""
        v = self.voices_get()
        return {"rows": v.rows(), "labels": {str(k): x for k, x in v.labels().items()},
                "voices": bool(self.embed) or not self.model}

    def add(self, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            return self.panel()
        err = people.name_error(name)
        if err:
            return {**self.panel(), "error": err}
        self.voices_get().add(name)
        self.voices_event()
        return self.panel()

    def rename(self, vid: int, name: str) -> dict:
        name = (name or "").strip()
        err = people.name_error(name) if name else ""
        if err:
            return {**self.panel(), "error": err}
        self.voices_get().rename(int(vid), name)
        self.voices_event()
        return self.panel()

    def merge(self, src: int, dst: int) -> dict:
        self.voices_get().merge(int(src), int(dst))
        self.voices_event()
        return self.panel()

    def remove(self, vid: int) -> dict:
        self.voices_get().remove(int(vid))
        self.voices_event()
        return self.panel()
