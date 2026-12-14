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
- Плеер: звук записи отдаёт player.py (локальный сервер с перемоткой); mkv/mov/avi перекодируются.
- Текст на ходу (live.py): переключатель в диктофоне; модель загружается при включении, на время
  записи очередь встаёт на паузу; фразы уходят в окно событиями live, черновик – <запись>.live.txt,
  фразы со временем слов – <запись>.live.json (их берёт очередь).
- «Правки» открывают страницу правок (.review.html) отдельным окном; «Сохранить» в нём пишет
  .review.json рядом с записью и сразу применяет его (apply_review.apply): пересборка файлов, голоса.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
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
import live
import live_voices
import places
import player
import recorder
import rename
import results
import speakers
import status
from errors import SaysoError
from jobqueue import OPTION_KEYS, Queue, Worker
from results import AUTO, DRAFT, PAGE, REVIEW, SPEAKERS, TEXT

def person_name_error(name: str) -> str:
    """Ошибка в имени человека из «Людей» или "". Имя – файл голоса voices/<имя>.npy: точка в конце ему не мешает
    («Анна К.»), а запрещённые знаки и имена устройств Windows – мешают."""
    if not name.strip():
        return "Имя не может быть пустым"
    if rename.BAD_CHARS.search(name):
        return 'В имени нельзя \\ / : * ? " < > |'
    if rename.RESERVED.fullmatch(name):
        return f"«{name}» – имя устройства Windows, так назвать нельзя"
    if len(name) > 200:
        return "Слишком длинное имя"
    return ""


RESULT_LINE = re.compile(r"\[(\d+):(\d\d):(\d\d)\] (.*)")  # строка готового текста: [00:01:23] Имя: текст

CLOSE_WAIT = 20  # секунд ждать при закрытии, пока остановленная запись сохранит место
HOLD = "Очередь на паузе, пока идёт текст на ходу"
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


class Api:
    """Всё, что страница может попросить. Поля с подчёркиванием pywebview странице не отдаёт."""

    def __init__(self):
        self._window: webview.Window | None = None
        self._queue = Queue()
        self._worker = Worker(self._queue, self._emit)
        self._info: dict | None = None
        self._info_lock = threading.Lock()
        self._rec = recorder.Recorder()
        self._rec_path: Path | None = None
        self._live_on = False  # переключатель «Текст на ходу»
        self._live_model = None  # загруженная модель: фраза -> текст
        self._live_vad: Path | None = None
        self._live_loader: threading.Thread | None = None
        self._live_err = ""
        self._live: live.Live | None = None  # сеанс текущей записи
        self._live_prev: live.Draft | None = None  # прошлые сеансы этой записи
        self._live_embed = None  # отпечаток голоса фразы (модели разметки скачаны) – подписи по голосу
        self._voices: live_voices.Voices | None = None  # участники записи (панель диктофона)
        self._live_lock = threading.Lock()
        self._live_close = threading.Lock()  # закрытие сеанса – по одному (_live_stop)
        self._live_paused_queue = False  # очередь поставил на паузу текст на ходу – он её и продолжит
        self._downloading: str = ""  # какая модель сейчас скачивается из настроек
        self._dl_lock = threading.Lock()  # «Скачать» и «Начать»: проверка и запуск – вместе
        self._reviews: dict[str, Review] = {}  # открытые вкладки «Правки»: id записи -> правки
        self._player = player.Player(self._path_of)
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
        self._live_stop()  # черновой текст дописывается
        if self._worker.busy:
            self._worker.resume()
            self._worker.stop_now()
            self._worker.wait(CLOSE_WAIT)

    def _item(self, id: str):
        return self._queue.get(id)

    def _path_of(self, id: str) -> Path | None:
        try:
            return Path(self._queue.get(id).path)
        except KeyError:
            return None

    # ---------------------------------------------------------------- что есть
    def info(self) -> dict:
        """Модели, их языки и устройства этой машины (проверка видеокарт – несколько секунд, один раз)."""
        with self._info_lock:
            if self._info is None:
                from asr import devices

                seen, models = {}, []
                titles = {"cpu": "Процессор", **devices.gpu_titles()}
                for m in catalog.window_models():
                    cls = asr.backend_class(m.asr)
                    dk = (cls.devices, cls.cuda_runtime)
                    if dk not in seen:
                        seen[dk] = devices.detect(cls.devices, cls.cuda_runtime)
                    models.append({"key": m.key, "asr": m.asr, "model": m.size, "title": m.title,
                                   "languages": ["auto"] if cls.language_free else list(cls.languages) if cls.languages else None,
                                   "devices": [_device(d, titles) for d in seen[dk]]})
                self._info = {"models": models, "cpu_threads": devices.cpu_threads(),
                              "cpu_hybrid": devices.cpu_hybrid(), "cpu_total": os.cpu_count() or 0}
            return self._info

    def snapshot(self) -> dict:
        """Очередь для окна, ключ её модели и чего не хватает для запуска (окно скажет, что скачать)."""
        try:
            key = catalog.key_of(self._queue.opts)
        except SaysoError:  # неизвестная модель в настройках: окно покажет первую, ошибку скажет очередь
            key = ""
        return {**self._worker.snapshot(), "model_key": key, "missing": self._missing()}

    def _missing(self) -> list[dict]:
        """Что надо скачать для очереди: модели разметки – и если «Спикеры» включены у своей записи (диктофон)."""
        with self._queue.lock:
            own = any(i.speakers for i in self._queue.items)
        opts = dataclasses.replace(self._queue.opts, speakers=self._queue.opts.speakers or own)
        try:
            return catalog.missing(opts, places.models())
        except (SaysoError, OSError):  # испорченные настройки, недоступный диск: скажет сам запуск
            return []

    def people(self) -> list[dict]:
        """Сохранённые люди; «Я» – первым, даже пока его голоса нет."""
        me, rows = self._me(), speakers.list_profiles()
        out = [{"name": n, "n": k, "me": False} for n, k in rows if n.lower() != me.lower()]
        if me:
            out.insert(0, {"name": me, "n": next((k for n, k in rows if n.lower() == me.lower()), 0), "me": True})
        return out

    # ---------------------------------------------------------------- «Я»
    def _me(self) -> str:
        try:
            return places.me() or ""
        except SaysoError:
            return ""

    def me(self) -> dict:
        """Имя пользователя; asked=False – ещё не спрашивали (окно спросит «Как вас зовут?»)."""
        try:
            s = places.settings()
        except SaysoError:  # испорченные настройки скажет окно; с вопросом не приставать
            return {"name": "", "asked": True}
        return {"name": s.get("me") or "", "asked": "me" in s}

    def set_me(self, name: str, sure: bool = False) -> dict:
        """Имя «Я». Пустое – «Пропустить» при первом запуске. Смена имени переименовывает и голос,
        и человека в записях очереди. Под этим именем уже есть голос, а своего нет – сначала спросить
        (confirm): это может быть сам пользователь из прошлых правок, а может – другой человек."""
        name = name.strip()
        old = self._me()
        if not name:
            if old:
                return {"error": "Имя не может быть пустым"}
            places.save_settings(me="")
            return {"people": self.people()}
        err = person_name_error(name)
        if err:
            return {"error": err}
        mine = old and (places.voices() / f"{old}.npy").exists()
        theirs = (places.voices() / f"{name}.npy").exists() and name.lower() != old.lower()
        if theirs and not mine and not sure:
            return {"confirm": f"Голос «{name}» уже сохранён. Это ваш голос?"}
        if old and old != name:
            files = self._worker.files  # голоса читает распознавание и пишут правки
            if not files.acquire(blocking=False):
                return {"error": "Имя меняется, когда очередь стоит и правки применены"}
            try:
                speakers.rename_profile(old, name)
            except FileExistsError:
                return {"error": f"Голос «{name}» уже сохранён: удалите его в «Людях» или выберите другое имя"}
            except OSError as e:
                return {"error": f"Не переименовалось: {e}"}
            finally:
                files.release()
            self._queue.rename_person(old, name)
        places.save_settings(me=name)
        self._emit({"type": "people"})
        return {"people": self.people()}

    def _transcripts_with(self, name: str) -> list[results.Result]:
        """Готовые расшифровки, где говорит name: в папке записей (со вложенными) и у записей очереди."""
        try:
            home = places.recordings()
        except SaysoError:
            home = None
        with self._queue.lock:
            dirs = {Path(i.path).parent for i in self._queue.items}  # папки записей
        found: dict[str, results.Result] = {}
        for kind in (REVIEW, AUTO):
            pattern = f"*{kind}"
            files: list[Path] = []
            for d in dirs:
                try:
                    files += d.glob(f"*/{results.SERVICE_DIR}/{pattern}")
                except OSError:
                    pass
            if home:
                try:
                    files += home.rglob(pattern)
                except OSError:
                    pass
            for p in files:
                parsed = results.parse(p)
                if not parsed:
                    continue
                res = parsed[0]
                rid = f"{str(res.folder).casefold()}|{res.stem.casefold()}|{res.tag}"
                if rid in found:
                    continue
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if any(s.get("name", "").strip() == name for s in data.get("speakers", [])):
                        found[rid] = res
                except (OSError, ValueError, AttributeError):
                    continue
        return sorted(found.values(), key=lambda r: (str(r.folder), r.stem, r.tag))

    def person_usage(self, name: str) -> dict:
        """Для окна «Переименовать»: в скольких готовых расшифровках есть этот человек."""
        return {"files": len(self._transcripts_with(name))}

    def rename_person(self, old: str, new: str, files: bool = False, sure: bool = False) -> dict:
        """Переименовать человека из «Людей»: голос, записи очереди, у «Я» – имя в настройках; files – и в готовых
        расшифровках (правки и автоматический результат, файлы пересобираются). Под новым именем уже другой
        человек – отказ: двух людей не смешивать. «Я» без своего голоса может взять сохранённый (sure)."""
        new = new.strip()
        me = self._me()
        is_me = bool(me) and old.lower() == me.lower()
        if not new:
            return {"error": "Имя не может быть пустым"}
        err = person_name_error(new)
        if err:
            return {"error": err}
        if new == old:
            return {"people": self.people()}
        d = places.voices()
        mine = (d / f"{old}.npy").exists()
        taken = new.lower() != old.lower() and (
            (d / f"{new}.npy").exists() or any(p["name"].lower() == new.lower() for p in self.people()))
        if taken:
            if not (is_me and not mine):
                return {"error": f"«{new}» уже есть в «Людях»: выберите другое имя"}
            if not sure:
                return {"confirm": f"Голос «{new}» уже сохранён. Это ваш голос?"}
        bases = self._transcripts_with(old) if files else []
        pages = {str(b.path(PAGE)).casefold(): b for b in bases}
        for r in list(self._reviews.values()):
            try:
                open_ = r.result()
            except (OSError, ValueError):  # записи открытых правок уже нет в очереди
                continue
            if str(open_.path(PAGE)).casefold() in pages:
                return {"error": f"Закройте правки «{open_.stem}»: в них старое имя"}
        lock = self._worker.files  # голоса читает распознавание и пишут правки
        if not lock.acquire(blocking=False):
            return {"error": "Имя меняется, когда очередь стоит и правки применены"}
        failed = 0
        try:
            if not taken:
                speakers.rename_profile(old, new)
            for b in bases:
                try:
                    src = None
                    for kind in (AUTO, REVIEW):  # правки строятся поверх автоматического результата
                        js = b.path(kind)
                        if js.exists():
                            apply_review.rename_speaker(js, old, new)
                            src = js
                    if src:
                        apply_review.rebuild(json.loads(src.read_text(encoding="utf-8")), b, log=lambda *a: None)
                    if b.path(DRAFT).exists():  # несохранённые правки – тоже с новым именем
                        apply_review.rename_speaker(b.path(DRAFT), old, new)
                except (OSError, ValueError, KeyError):
                    failed += 1
        except FileExistsError:
            return {"error": f"«{new}» уже есть в «Людях»: выберите другое имя"}
        except OSError as e:
            return {"error": f"Не переименовалось: {e}"}
        finally:
            lock.release()
        self._queue.rename_person(old, new)
        if is_me:
            places.save_settings(me=new)
        self._emit({"type": "people"})
        self._emit({"type": "applied"})  # готовый текст в диктофоне – с новым именем
        out = {"people": self.people(), "changed": len(bases) - failed}
        if failed:
            out["error"] = f"Не удалось поменять имя в {failed} из {len(bases)} расшифровок: файлы открыты или испорчены"
        return out

    def settings(self) -> dict:
        try:
            return {"models_dir": str(places.models()), "recordings_dir": str(places.recordings()),
                    "default_model": self._default_key()}
        except SaysoError as e:
            return {"error": str(e)}

    # ---------------------------------------------------------------- модель по умолчанию
    def _default_key(self) -> str:
        """Ключ модели окна: из настроек, а если там пусто или не из списка – встроенная модель."""
        keys = [m.key for m in catalog.window_models()]
        try:
            key = places.default_model()
        except SaysoError:
            key = ""
        return key if key in keys else results.tag(asr.DEFAULT)

    def _use_default_model(self) -> bool:
        """Модель по умолчанию – в общие настройки очереди, если очередь стоит и не ждёт продолжения
        записи на паузе (её продолжают той же моделью)."""
        if self._worker.busy or any(r["state"] in ("paused", "unknown") for r in self._worker.snapshot()["items"]):
            return False
        key = self._default_key()
        self._queue.set_options(**catalog.fit_options(key, self._queue.opts, self._usable(key)))
        return True

    def _usable(self, key: str) -> list[str] | None:
        """Устройства модели, которые можно выбрать на этой машине; None – ещё не проверены."""
        info = self._info
        m = next((m for m in info["models"] if m["key"] == key), None) if info else None
        return [d["key"] for d in m["devices"] if d["ok"] or d["setup"]] if m else None

    def choose_model(self, key: str) -> str:
        """Модель для очереди из списка справа: устройство и язык подбираются под неё (catalog.fit_options)."""
        if self._worker.busy:
            return "Настройки меняются, когда очередь стоит"
        if key not in [m.key for m in catalog.window_models()]:
            return "Нет такой модели"
        self._queue.set_options(**catalog.fit_options(key, self._queue.opts, self._usable(key)))
        return ""

    def set_default_model(self, key: str) -> dict:
        """Сохранить и сразу поставить очереди, если она стоит и никто не ждёт продолжения на паузе."""
        if key not in [m.key for m in catalog.window_models()]:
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
        if r["failed"]:  # не скопировалась в свою папку (места нет, нет прав)
            other = added or r["duplicates"] or r["unsupported"] or r["missing"]  # иначе msg – «Записей не найдено»
            msg = ". ".join(filter(None, [msg if other else "",
                                          "Не скопировались в свою папку: " + ", ".join(r["failed"])]))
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
        if id in self._reviews:  # в правках – прежние имена файлов
            return {"error": "Закройте правки этой записи, потом переименуйте", "busy": False}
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
            need = self._missing()
            if need:
                return f"Скачайте {', '.join(x['title'] for x in need)}: Настройки → Модели"
            if not self._worker.start():
                return "Очередь уже идёт"
            self._hold_queue()
            return ""

    def pause(self) -> None:
        self._worker.pause()

    def resume(self) -> str:
        """«Продолжить». Пока идёт текст на ходу, очередь ждёт: продолжится сама, когда он закончится."""
        if self._live is not None and self._worker.busy:
            self._live_paused_queue = True
            return f"{HOLD}: продолжится сама"
        self._worker.resume()
        return ""

    def stop_now(self) -> None:
        self._worker.stop_now()

    def stop_after(self, on: bool) -> None:
        self._worker.set_stop_after(bool(on))

    # ---------------------------------------------------------------- плеер
    def play_source(self, id: str, convert: bool = False) -> dict:
        """Адрес звука записи для плеера окна (player.py); convert – перекодировать в любом случае."""
        return self._player.source(id, bool(convert))

    # ---------------------------------------------------------------- открыть
    def _result(self, id: str, kind: str) -> Path | None:
        row = next((r for r in self.snapshot()["items"] if r["id"] == id), None)
        if not row or not row.get("result"):  # result – метка модели готового результата
            return None
        p = results.Result.of(Path(row["path"]), row["result"]).path(kind)
        return p if p.exists() else None

    # ---------------------------------------------------------------- вкладка «Правки»
    def review_open(self, id: str) -> dict:
        """Правки записи во вкладке: {"id", "title", "data" – расшифровка как на странице правок,
        "draft" – несохранённые правки прошлого раза или None}. Вкладок может быть несколько."""
        if not self._result(id, PAGE):
            return {"error": "Страницы правок нет: запись распознана без спикеров"}
        review = Review(self, id)
        try:
            data, draft = review.load()
            res = review.result()
        except (OSError, ValueError) as e:
            return {"error": f"Правки не открылись: {e}"}
        self._reviews[id] = review
        return {"id": id, "title": f"{res.stem} · {res.tag}", "data": data, "draft": draft}

    def review_close(self, id: str | None = None) -> None:
        """Закрыть вкладку правок; без id – все (окно перезагрузилось)."""
        if id is None:
            self._reviews.clear()
        else:
            self._reviews.pop(id, None)

    def review_draft(self, id: str, body: str | None) -> str:
        r = self._review_of(id)
        return r.draft(body) if r else ""

    def review_save(self, id: str, body: str) -> dict:
        r = self._review_of(id)
        return r.save_review(body) if r else {"ok": False, "text": "Правки закрыты"}

    def review_namesakes(self, id: str, answers: dict) -> dict:
        """Ответ «Кто это?» – и когда правки этой записи уже закрыты (вопрос пришёл после закрытия)."""
        return (self._review_of(id) or Review(self, id)).namesakes(answers)

    def _review_of(self, id: str) -> Review | None:
        return self._reviews.get(id)

    def result_lines(self, id: str) -> dict:
        """Готовый текст записи для диктофона: [{start, who, text}] из .speakers.txt (или .txt без спикеров).
        После распознавания и после правок диктофон показывает его вместо текста на ходу."""
        spk = self._result(id, SPEAKERS)
        p = spk or self._result(id, TEXT)
        if not p:
            return {"lines": []}
        try:
            rows = p.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError) as e:
            return {"lines": [], "error": f"Текст не прочитался: {e}"}
        out = []
        for line in rows:
            m = RESULT_LINE.match(line)
            if not m:
                continue
            h, mi, s, rest = m.groups()
            who, sep, text = rest.partition(": ") if spk else ("", "", rest)
            if not sep:
                who, text = "", rest
            out.append({"start": int(h) * 3600 + int(mi) * 60 + int(s), "who": who, "text": text})
        return {"lines": out}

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
        except (SaysoError, OSError) as e:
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
        except SaysoError:  # испорченный settings.json: выбор папки его и починит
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
        return {**self._rec.state(), "available": recorder.available(), "live": self._live_on}

    def rec_state(self) -> dict:
        return self._rec.state()

    def rec_source(self, src: str, on: bool) -> dict:
        self._rec.set_source(src, bool(on))
        return self._rec.state()

    def rec_start(self) -> dict:
        live_err = ""
        if self._live_on:  # модель – до записи, чтобы первые слова не потерялись
            live_err = self._live_ready()
            if live_err:  # встреча важнее текста на ходу: пишем без него
                self._live_on = False
        try:
            self._rec_path = self._rec.start(places.recordings())
        except (Exception, SystemExit) as e:  # noqa: BLE001 – кнопка не должна зависнуть
            return {"error": str(e) or type(e).__name__}
        self._live_prev = None
        if self._live_on:
            self._live_start()
        self._live_voices_event()
        return {**self._rec.state(), "live": self._live_on, "live_error": live_err}

    def rec_stop(self, speakers: bool) -> dict:
        """Сохранить запись и сразу распознать: первой в очереди, со своей настройкой «Спикеры».
        Текст на ходу к этому времени записан в .live.json: очередь возьмёт его, а не распознает заново."""
        try:
            path = self._rec.stop()
        except Exception as e:  # noqa: BLE001
            return {"error": str(e) or type(e).__name__}
        finally:
            self._live_stop()
            v, self._voices = self._voices, None  # следующая запись – со своими участниками
        live.stamp(path)  # .live.json – к этому файлу записи
        added = self._queue.add_report([str(path)], first=True, speakers=bool(speakers))["added"]
        # имена с хода уходят разметке подсказками (.live.json); «Люди» для сравнения голосов не сужаются
        if added and v is not None and v.touched:
            with self._queue.lock:
                if v.count() > 1:  # участников поправили руками: их число
                    added[0].clusters = v.count()
                added[0].expected = v.people()  # кого не окажется в расшифровке – окно покажет «не найден»
            self._queue.save()
        msg = self.start() if added and not self._worker.busy else ""  # модель не скачана – скажет
        self._emit({"type": "queue", "message": ""})
        return {"path": str(path), "id": added[0].id if added else "", "message": msg}

    # ---------------------------------------------------------------- текст на ходу
    def live_set(self, on: bool) -> dict:
        """Переключатель «Текст на ходу». Включили посреди записи – текст пойдёт с этого места."""
        if not on:
            self._live_on = False
            self._live_stop()
            return {"on": False}
        try:
            d = places.models()
        except SaysoError as e:
            return {"on": False, "error": str(e)}
        if not catalog.downloaded(live.MODEL, d):
            return {"on": False, "need": f"row-{live.MODEL}", "error": "Модель GigaAM v4 RNN-T необходимо скачать"}
        self._live_on = True
        self._live_load(d)
        if self._rec.recording:
            err = self._live_ready()
            if err:
                self._live_on = False
                return {"on": False, "error": err}
            self._live_start()
        return {"on": True}

    def _live_load(self, d: Path) -> None:
        """Загрузить модель в фоне (несколько секунд), один раз."""
        with self._live_lock:
            if self._live_model or (self._live_loader and self._live_loader.is_alive()):
                return
            self._live_err = ""

            def load():
                try:
                    from asr import chunks, devices

                    self._live_vad = chunks.vad_model(d)
                    self._live_model = live.model_recognizer(d, devices.cpu_threads())
                    if catalog.downloaded("roles", d):  # без моделей разметки – подписи по источнику
                        try:
                            self._live_embed = live_voices.embedder(d, 2)
                        except Exception:  # noqa: BLE001 – текст на ходу важнее подписей
                            self._live_embed = None
                    self._emit({"type": "live_loaded"})  # строка «Загрузка модели…» в окне гаснет
                except (Exception, SystemExit) as e:  # noqa: BLE001 – скажет «Запись» или окно
                    self._live_err = f"Модель для текста на ходу не загрузилась: {e}"
                    self._emit({"type": "live", "kind": "error", "text": self._live_err})

            self._live_loader = threading.Thread(target=load, daemon=True)
            self._live_loader.start()

    def _live_ready(self) -> str:
        """Дождаться модели; не загрузилась раньше – ещё одна попытка."""
        loader = self._live_loader
        if not self._live_model and (loader is None or not loader.is_alive()):
            try:
                self._live_load(places.models())
            except SaysoError as e:
                return str(e)
            loader = self._live_loader
        if loader:
            loader.join(120)
        return "" if self._live_model else self._live_err or "Модель для текста на ходу не успела загрузиться"

    def _live_start(self) -> None:
        with self._live_lock:
            if self._live or not self._rec.recording or not self._live_model:
                return
            me = self._me() or "Я"
            both = not self._rec.state()["missing"]  # открылись оба источника: подписывать, кто говорит

            def emit(e: dict) -> None:
                self._emit(e)
                if e.get("kind") == "error":  # сеанс сломался или не успевает: отцепить, очередь продолжить
                    self._live_on = False
                    threading.Thread(target=self._live_stop, daemon=True).start()

            self._live = live.Live(self._live_model, self._live_vad, {"mic": me, "sys": "Собеседники"}, emit,
                                   self._rec_path, labels=both, prior=self._live_prev,
                                   voices=self._voices_get() if self._live_embed else None, embed=self._live_embed)
            self._rec.set_tap(self._live.feed)
            self._hold_queue()

    def _hold_queue(self) -> None:
        """Идёт текст на ходу – очередь на паузу (её распознавание отнимало бы процессор, и текст на ходу
        отставал бы и выключался); он её и продолжит. И при включении текста, и при «Начать» во время него."""
        if self._live is not None and self._worker.busy and not self._worker.paused:
            self._worker.pause()
            self._live_paused_queue = True
            self._emit({"type": "queue", "message": HOLD})

    def _live_stop(self) -> None:
        """По одному: сеанс, который закрывает другой поток (текст на ходу сломался или отстал), «Стоп»
        дождётся – .live.json должен быть записан до очереди."""
        with self._live_close:
            with self._live_lock:
                session, self._live = self._live, None
                self._rec.set_tap(None)
            if session:
                self._live_prev = session.close()
            if self._live_paused_queue and not (self._live_on and self._rec.recording):
                self._live_paused_queue = False
                self._worker.resume()
                self._emit({"type": "queue", "message": ""})

    # ---------------------------------------------------------------- участники записи
    def _voices_get(self) -> live_voices.Voices:
        if self._voices is None:
            try:
                profiles = speakers.load_profiles()
            except (OSError, ValueError, SaysoError):
                profiles = {}
            self._voices = live_voices.Voices(profiles, self._me(), self._queue.opts.voice_sim)
        return self._voices

    def _live_voices_event(self) -> None:
        if self._voices is not None:
            self._emit({"type": "live", "kind": "voices", "rows": self._voices.rows(),
                        "labels": {str(k): v for k, v in self._voices.labels().items()}})

    def live_people(self) -> dict:
        """Участники для панели: [{"id", "label", "named", "me", "phrases", "known", "fixed"}] и подписи номеров."""
        v = self._voices_get()
        return {"rows": v.rows(), "labels": {str(k): x for k, x in v.labels().items()},
                "voices": bool(self._live_embed) or not self._live_model}

    def live_add(self, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            return self.live_people()
        if rename.BAD_CHARS.search(name):
            return {**self.live_people(), "error": r'В имени нельзя \ / : * ? " < > |'}
        self._voices_get().add(name)
        self._live_voices_event()
        return self.live_people()

    def live_rename(self, vid: int, name: str) -> dict:
        name = (name or "").strip()
        if rename.BAD_CHARS.search(name):
            return {**self.live_people(), "error": r'В имени нельзя \ / : * ? " < > |'}
        self._voices_get().rename(int(vid), name)
        self._live_voices_event()
        return self.live_people()

    def live_merge(self, src: int, dst: int) -> dict:
        self._voices_get().merge(int(src), int(dst))
        self._live_voices_event()
        return self.live_people()

    def live_remove(self, vid: int) -> dict:
        self._voices_get().remove(int(vid))
        self._live_voices_event()
        return self.live_people()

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
        except SaysoError as e:
            return {"error": str(e), "rows": []}
        from asr import devices

        intel = any("intel" in a.lower() for a in devices._windows_adapters())  # без неё OpenVINO не нужен
        return {"rows": catalog.rows(d, intel=intel), "downloading": self._downloading}

    def download_model(self, key: str) -> str:
        """Скачать в фоне; ход скачивания – событиями status (status.py), конец – событием models."""
        try:
            d = places.models()
        except SaysoError as e:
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
        except (Exception, SystemExit) as e:  # noqa: BLE001 – обрыв связи, место; sys.exit чужой библиотеки
            text = f"Не скачалось: {e}"
        finally:
            if key == catalog.OPENVINO:
                with self._info_lock:
                    self._info = None  # устройства проверятся заново: видеокарта Intel стала доступна
            self._downloading = ""
        self._emit({"type": "models", "text": text})
        if key == catalog.OPENVINO:
            self._emit({"type": "devices"})

    def delete_model(self, key: str) -> dict:
        if self._downloading:
            return {"error": "Идёт скачивание модели"}
        if not self._worker.reset():  # загруженная модель держит свои файлы
            return {"error": "Модели удаляются, когда очередь стоит"}
        import gc

        gc.collect()  # отпустить файлы только что выгруженной модели
        try:
            later = catalog.delete(key, places.models())
        except (OSError, ValueError, KeyError, RuntimeError, SaysoError) as e:
            return {"error": f"Не удалилась: {e}"}
        if key == catalog.OPENVINO and not later:
            with self._info_lock:
                self._info = None
            self._emit({"type": "devices"})
        return {**self.models(), "message": later or ""}

    def delete_voice(self, name: str) -> list[dict]:
        """Удалить голос. «Я» при этом остаётся – пропадают только образцы его голоса."""
        if speakers.delete_profile(name) and name != self._me():
            self._queue.forget_person(name)
        return self.people()


class Review:
    """Вкладка «Правки» одной записи очереди: черновик, «Применить» пишет .review.json у результата и
    применяет правки. Результат ищется по записи каждый раз: запись могли переименовать."""

    def __init__(self, app: Api, id: str):
        self._app, self.id = app, id
        self.sig = ""  # отпечаток слов открытой расшифровки: черновик и сохранение – только к ней

    def result(self) -> results.Result:
        page = self._app._result(self.id, PAGE)
        if page is None:
            raise OSError("записи или её правок больше нет в очереди")
        parsed = results.parse(page)
        if parsed is None:
            raise ValueError(f"страница правок лежит не у своего результата: {page}")
        return parsed[0]

    def load(self) -> tuple[dict, dict | None]:
        """-> (расшифровка со страницы правок, черновик или None). Черновик другой расшифровки
        (запись распознали заново – слова другие) не подхватывается."""
        res = self.result()
        found = rename.page_data(res.path(PAGE).read_text(encoding="utf-8"))
        if found is None:
            raise ValueError("в странице нет данных расшифровки")
        data, draft = found[0], None
        self.sig = _words_sig(data)
        try:
            d = json.loads(res.path(DRAFT).read_text(encoding="utf-8"))
            if d.get("base") == self.sig:
                draft = d
        except (OSError, ValueError, AttributeError):
            pass
        return data, draft

    @staticmethod
    def _page_sig(res: results.Result) -> str:
        found = rename.page_data(res.path(PAGE).read_text(encoding="utf-8"))
        return _words_sig(found[0]) if found else ""

    def draft(self, body: str | None) -> str:
        """Черновик правок: body – данные вкладки (JSON), None – убрать. -> ошибка или ""."""
        try:
            res = self.result()
            p = res.path(DRAFT)
            if body is None:
                p.unlink(missing_ok=True)
                return ""
            d = json.loads(body)
            d["base"] = self.sig  # к той расшифровке, что открыта (её могли заменить, пока правили)
            results.prepared(p).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            return ""
        except (OSError, ValueError) as e:
            return f"Черновик правок не сохранился: {e}"

    def save_review(self, body: str) -> dict:
        """«Применить»: правки – в .review.json, затем пересобрать файлы и пополнить голоса (_apply)."""
        try:
            res = self.result()
            if self.sig and self._page_sig(res) != self.sig:
                return {"ok": False, "text": "Запись распознана заново: закройте правки и откройте снова"}
            target = res.path(REVIEW)
            results.prepared(target).write_text(body, encoding="utf-8")
        except (OSError, ValueError) as e:
            return {"ok": False, "text": f"Не сохранилось: {e}"}
        res.path(DRAFT).unlink(missing_ok=True)  # правки в файле; новые после этого – новый черновик
        # не daemon: закрытие окна не должно оборвать запись голосов и калибровки на середине
        threading.Thread(target=self._apply, args=(target,)).start()
        return {"ok": True, "text": "Применяю правки…"}

    def namesakes(self, answers: dict) -> dict:
        """Ответ окна «кто это» на непохожие голоса: {имя: ""} – тот же человек (образец записать),
        {имя: "новое имя"} – другой человек, в правках он получает новое имя. Потом правки применяются снова."""
        try:
            js = self.result().path(REVIEW)
        except (OSError, ValueError) as e:
            return {"ok": False, "text": f"Не сохранилось: {e}"}
        same = set()
        for old, new in answers.items():
            new = (new or "").strip()
            if not new:
                same.add(old)
                continue
            if new == old:
                return {"ok": False, "text": f"Укажите имя, отличное от «{old}»"}
            if rename.BAD_CHARS.search(new):  # имя станет файлом голоса voices/<имя>.npy
                return {"ok": False, "text": r'В имени нельзя \ / : * ? " < > |'}
        try:
            for old, new in answers.items():
                if (new or "").strip():
                    apply_review.rename_speaker(js, old, new.strip())
        except (OSError, ValueError, KeyError) as e:
            return {"ok": False, "text": f"Не сохранилось: {e}"}
        threading.Thread(target=self._apply, args=(js, frozenset(same))).start()
        return {"ok": True, "text": "Применяю правки…"}

    def _apply(self, js: Path, same: frozenset = frozenset()) -> None:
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
            unlike = apply_review.apply(js, threads, log=log, same=same, ask=True)
        except (Exception, SystemExit) as e:  # noqa: BLE001 – страница должна узнать о любой ошибке
            self._restore_draft(js)
            self._status(f"Правки сохранены, но не применились: {e}", done=False, failed=True)
            return
        finally:
            files.release()
        if unlike:  # голоса не записаны, пока оператор не скажет, кто это
            self._status("Сохранено. Голоса не записаны: уточните, кто это", done=False)
            self._js("askNamesakes", unlike)
            self._app._emit({"type": "applied"})  # файлы расшифровки уже пересобраны
            return
        self._status(f"Сохранено и применено {time.strftime('%H:%M')}", done=True)
        self._app._emit({"type": "people"})
        self._app._emit({"type": "applied"})

    def _restore_draft(self, js: Path) -> None:
        """Не применились: черновик (его убрали при сохранении) – из .review.json, чтобы правки открылись
        снова и после закрытия вкладки. Черновик уже есть (вкладка открыта и правят) – не трогать."""
        try:
            res = self.result()
            if res.path(DRAFT).exists():
                return
            d = json.loads(js.read_text(encoding="utf-8"))
            d["base"] = self._page_sig(res)
            results.prepared(res.path(DRAFT)).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError, AttributeError):
            pass

    def _js(self, fn: str, arg) -> None:
        self._app._emit({"type": "review", "id": self.id, fn: arg})

    def _status(self, text: str, done: bool | None = None, failed: bool = False) -> None:
        if done is not None:  # страница правок пересобрана из сохранённого: дальше правки – к ней
            try:
                self.sig = self._page_sig(self.result())
            except (OSError, ValueError):
                pass
        # failed – не применились: окно вернёт правкам черновик (его убрали при сохранении)
        self._app._emit({"type": "review", "id": self.id, "text": text, "done": done, "failed": failed})


def _words_sig(data: dict) -> str:
    """Отпечаток слов расшифровки (время каждого слова): черновик правок – только к той же расшифровке."""
    import hashlib

    times = [(w.get("s"), w.get("e")) for tr in data.get("turns", []) for w in tr.get("words", [])]
    return hashlib.sha1(json.dumps(times).encode()).hexdigest()[:16]


def _device(d, titles: dict[str, str]) -> dict:
    """Устройство для списка в окне: недоступное – просто серым, без объяснений; setup – что скачать,
    чтобы заработало (видеокарта Intel без OpenVINO: выбрать можно, окно отправит в настройки)."""
    return {"key": d.key, "title": titles.get(d.key, d.title), "ok": d.ok, "note": d.note if d.ok else "",
            "setup": d.setup}


def _open(p: Path) -> str:
    try:
        os.startfile(p)  # noqa: S606 – файл или папка пользователя, программой по умолчанию
        return ""
    except OSError as e:
        return f"Не открылось: {e}"


def main() -> int:
    api = Api()
    for name in ("stdout", "stderr"):  # у pythonw их нет, а библиотеки пишут туда без проверки
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 – до конца программы
    status.listen(lambda e: api._emit({"type": "status", **e}))  # скачивание и загрузка моделей – в окно
    ui = places.resource("ui")
    ver = max(int(f.stat().st_mtime) for f in [*ui.glob("app.*"), *ui.glob("review.*")])  # иначе WebView2 – прежние из кэша
    window = webview.create_window("Sayso", url=f"{ui / 'app.html'}?v={ver}", js_api=api,
                                   width=1320, height=820, min_size=(1040, 620), background_color="#14161a")
    api._bind(window)
    try:
        webview.start(private_mode=False)
    finally:
        api._player.close()  # перекодированный звук – из временной папки
    return 0


if __name__ == "__main__":
    sys.exit(main())
