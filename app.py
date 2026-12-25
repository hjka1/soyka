r"""Окно Soyka (pywebview): очередь записей, общие настройки, люди, настройки программы.

    soyka.bat                                  (или venv\Scripts\pythonw.exe app.py)

Окно – страница ui/app.html и этот мост к ней. Вся работа – в jobqueue.py (очередь и поток
распознавания), dictaphone.py (диктофон и текст на ходу), modelstore.py (модели: какие есть, скачать,
удалить), rename.py, places.py, people.py, transcript.py: здесь только вызовы из страницы и события в неё.

- Страница зовёт методы Api (window.pywebview.api.*); каждый вызов идёт в своём потоке pywebview.
- События очереди (начало, этап, доля, конец, ошибка) уходят в страницу через soyka.event(...).
- Файлы, перетащенные из Проводника, приходят сюда событием drop со своими полными путями.
- Вывод моделей в консоль (загрузка, скачивание с процентами) показывается строкой внизу окна.
- Закрытие окна во время распознавания: «Стоп» с сохранением места, запись потом продолжится.
- Диктофон (dictaphone.py, запись – recorder.py): микрофон и звук компьютера в один файл в папке записей;
  по «Стоп» запись сохраняется и встаёт в очередь первой. Закрытие окна во время записи её сохраняет.
- Плеер: звук записи отдаёт player.py (локальный сервер с перемоткой); mkv/mov/avi перекодируются.
- Текст на ходу (dictaphone.py, live.py): переключатель в диктофоне; модель загружается при включении,
  на время записи очередь держится на паузе (Worker.hold); фразы уходят в окно событиями live, черновик – <запись>.live.txt,
  фразы со временем слов – <запись>.live.json (их берёт очередь).
- «Правки» – вкладка окна (ui/review.js) над действующей расшифровкой (transcript.py); «Применить» пишет
  .review.json к результату и сразу применяет его (apply_review.apply): «– спикеры.txt», голоса.
"""
from __future__ import annotations

import contextlib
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
import people
import places
import player
import rename
import results
import status
import totals
import transcript
from dictaphone import HOLD, Dictaphone
from errors import SoykaError
from modelstore import ModelStore
from jobqueue import OPTION_KEYS, Queue, Worker
from results import AUTO, DRAFT, REVIEW, SPEAKERS, TEXT

RESULT_LINE = re.compile(r"\[(\d+):(\d\d):(\d\d)\] (.*)")  # строка готового текста: [00:01:23] Имя: текст

APPLY = "soyka-apply"  # потоки «Применить»: закрытие окна не должно оборвать запись голосов на середине (_exit)
CLOSE_WAIT = 20  # секунд ждать при закрытии, пока остановленная запись сохранит место
VOICES_BUSY = "Имя меняется, когда очередь стоит и правки применены"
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
        self._models = ModelStore(self._worker, self._emit)
        self._dict = Dictaphone(self._queue, self._worker, self._emit, self._me, self.start)
        self._removed: dict[str, tuple] = {}  # убранные из списка: id -> (запись, её место), чтобы вернуть
        self._reviews: dict[str, Review] = {}  # открытые вкладки «Правки»: Review.key -> правки
        self._player = player.Player(self._path_of)
        if not self._queue.file.exists():  # новая очередь начинает с модели по умолчанию
            self._use_default_model()

    # ---------------------------------------------------------------- связь со страницей
    def _emit(self, event: dict) -> None:
        w = self._window
        if w is None:
            return
        try:
            w.evaluate_js(f"window.soyka && soyka.event({json.dumps(event, ensure_ascii=False)})")
        except Exception:  # noqa: BLE001 – окно закрывается или страница ещё не готова
            pass

    def _on_status(self, e: dict) -> None:
        self._models.progress(e)
        self._emit({"type": "status", **e})

    def _bind(self, window: webview.Window) -> None:
        self._window = window
        window.events.before_show += lambda: self.frame(_background(places.look()["theme"]) == DARK)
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
        else:  # вложение из письма, картинка из браузера: файла на диске у них нет
            self._emit({"type": "queue", "message": "Файл необходимо добавить из папки"})

    def _on_closing(self) -> None:
        window, self._window = self._window, None  # событие в закрывающееся окно из его же потока повесило бы его
        self._dict.close()
        if self._worker.busy:
            if window:
                window.hide()  # место сохраняется до CLOSE_WAIT секунд: не висеть всё это время «Не отвечает»
            self._worker.resume()
            self._worker.release()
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
        """Модели, их языки и устройства этой машины (modelstore.py)."""
        return self._models.info()

    def snapshot(self) -> dict:
        """Очередь для окна, ключ её модели и чего не хватает для запуска (окно скажет, что скачать)."""
        try:
            key = catalog.key_of(self._queue.opts)
        except SoykaError:  # неизвестная модель в настройках: окно покажет первую, ошибку скажет очередь
            key = ""
        snap = self._worker.snapshot()
        return {**snap, "model_key": key, "missing": self._models.missing(snap["needs_speakers"]),
                "downloads": self._models.downloads()}

    def people(self) -> list[dict]:
        """Сохранённые люди; «Я» – первым, даже пока его голоса нет."""
        return people.rows(self._me())

    # ---------------------------------------------------------------- «Я»
    def _me(self) -> str:
        try:
            return places.me() or ""
        except SoykaError:
            return ""

    def me(self) -> dict:
        """Имя пользователя; asked=False – ещё не спрашивали (окно спросит «Как вас зовут?»)."""
        try:
            s = places.settings()
        except SoykaError:  # испорченные настройки скажет окно; с вопросом не приставать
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
        err = people.name_error(name)
        if err:
            return {"error": err}
        mine = old and people.has(old)
        theirs = people.has(name) and name.lower() != old.lower()
        if theirs and not mine and not sure:
            return {"confirm": f"Голос «{name}» уже сохранён. Это ваш голос?"}
        if old and old != name:
            with self._voices_free() as free:
                if not free:
                    return {"error": VOICES_BUSY}
                try:
                    people.rename(old, name)
                except FileExistsError:
                    return {"error": f"Голос «{name}» уже сохранён: удалите его в «Людях» или выберите другое имя"}
                except OSError as e:
                    return {"error": f"Не переименовалось: {e}"}
            self._queue.rename_person(old, name)
        places.save_settings(me=name)
        self._emit({"type": "people"})
        return {"people": self.people()}

    @contextlib.contextmanager
    def _voices_free(self):
        """Голоса не заняты: их читает распознавание и пишут правки. -> свободны ли (тогда заняты нами)."""
        files = self._worker.files
        if not files.acquire(blocking=False):
            yield False
            return
        try:
            yield True
        finally:
            files.release()

    def _transcripts_with(self, name: str) -> list[results.Result]:
        """Готовые расшифровки, где говорит name: в папке записей (со вложенными) и у записей очереди."""
        with self._queue.lock:
            dirs = sorted({Path(i.path).parent for i in self._queue.items})  # папки записей
        try:
            home = places.recordings()
        except SoykaError:
            home = None
        return transcript.with_person(name, dirs, home)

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
        err = people.name_error(new)
        if err:
            return {"error": err}
        if new == old:
            return {"people": self.people()}
        mine = people.has(old)
        taken = new.lower() != old.lower() and (
            people.has(new) or any(p["name"].lower() == new.lower() for p in self.people()))
        if taken:
            if not (is_me and not mine):
                return {"error": f"«{new}» уже есть в «Людях»: выберите другое имя"}
            if not sure:
                return {"confirm": f"Голос «{new}» уже сохранён. Это ваш голос?"}
        bases = self._transcripts_with(old) if files else []
        found = {str(b.path(AUTO)).casefold() for b in bases}
        for r in list(self._reviews.values()):
            try:
                open_ = r.result()
            except (OSError, ValueError):  # записи открытых правок уже нет в очереди
                continue
            if str(open_.path(AUTO)).casefold() in found:
                return {"error": f"Закройте правки «{open_.stem}»: в них старое имя"}
        failed = 0
        with self._voices_free() as free:
            if not free:
                return {"error": VOICES_BUSY}
            try:
                if not taken:
                    people.rename(old, new)
            except FileExistsError:
                return {"error": f"«{new}» уже есть в «Людях»: выберите другое имя"}
            except OSError as e:
                return {"error": f"Не переименовалось: {e}"}
            for b in bases:
                try:
                    transcript.rename_person(b, old, new)
                except (OSError, ValueError, KeyError):
                    failed += 1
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
                    "default_model": self._default_key(), **places.look()}
        except SoykaError as e:
            return {"error": str(e)}

    def set_look(self, changes: dict) -> dict:
        """Тема, язык, «Меньше движения», «Стекло» – в настройки: при следующем запуске окно сразу такое."""
        bad = [k for k, v in changes.items() if k not in places.LOOK or v not in places.LOOK[k]
               or type(v) is not type(places.LOOK[k][0])]
        if bad:
            return {"error": f"Неизвестная настройка вида: {bad[0]}"}
        places.save_settings(**changes)
        return places.look()

    def frame(self, dark: bool) -> None:
        """Верхняя полоса окна – цвета темы программы (Windows 11; в Windows 10 – просто тёмная или светлая)."""
        if sys.platform != "win32":
            return
        import ctypes

        def bgr(c: str) -> int:
            return int(c[5:7] + c[3:5] + c[1:3], 16)

        try:
            hwnd = ctypes.c_void_p(self._window.native.Handle.ToInt64())
        except AttributeError:  # окна ещё или уже нет
            return
        back = bgr(DARK if dark else LIGHT)
        # 20 – тёмные кнопки, 35 – полоса, 34 – рамка, 36 – название; чего Windows не умеет, от того она откажется
        for what, v in ((20, int(dark)), (35, back), (34, back), (36, bgr("#c7d2e8" if dark else "#1c2a46"))):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, what, ctypes.byref(ctypes.c_int(v)), 4)

    # ---------------------------------------------------------------- модель по умолчанию
    def _default_key(self) -> str:
        """Ключ модели окна: из настроек, а если там пусто или не из списка – встроенная модель."""
        keys = [m.key for m in catalog.window_models()]
        try:
            key = places.default_model()
        except SoykaError:
            key = ""
        return key if key in keys else results.tag(asr.DEFAULT)

    def _use_default_model(self) -> bool:
        """Модель по умолчанию – в общие настройки очереди, если очередь стоит и не ждёт продолжения
        записи на паузе (её продолжают той же моделью)."""
        if self._worker.busy or any(r["state"] in ("paused", "unknown") for r in self._worker.snapshot()["items"]):
            return False
        key = self._default_key()
        self._queue.set_options(**catalog.fit_options(key, self._queue.opts, self._models.usable(key)))
        return True

    def choose_model(self, key: str) -> str:
        """Модель для очереди из списка справа: устройство и язык подбираются под неё (catalog.fit_options)."""
        if self._worker.busy:
            return "Настройки меняются, когда очередь стоит"
        if key not in [m.key for m in catalog.window_models()]:
            return "Нет такой модели"
        self._queue.set_options(**catalog.fit_options(key, self._queue.opts, self._models.usable(key)))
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
                                          "Не удалось скопировать файлы в папку записей: " + ", ".join(r["failed"])]))
        self._emit({"type": "queue", "message": msg})
        return {"added": len(added), "message": msg}

    def pick_files(self) -> dict:
        got = self._window.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True,
            file_types=(places.word("Записи", "Recordings") + " (*.m4a;*.mp3;*.wav;*.ogg;*.flac;*.aac;*.mp4;*.mkv;*.mov;*.avi;*.webm)", places.word("Все файлы", "All files") + " (*.*)"))
        return self.add_paths(list(got or []))

    def remove(self, id: str) -> None:
        if id != self._worker.running:
            gone = self._queue.remove(id)
            if gone:
                self._removed[id] = gone

    def restore(self, id: str) -> str:
        """«Вернуть»: убранная запись – на прежнее место."""
        gone = self._removed.pop(id, None)
        return "" if gone and self._queue.restore(*gone) else "Запись уже в очереди"

    def move(self, id: str, index: int) -> None:
        self._queue.move(id, int(index))

    def set_clusters(self, id: str, n: int) -> str:
        return self._worker.change_people(id, lambda: self._queue.set_clusters(id, int(n)))

    def add_person(self, id: str, name: str) -> str:
        return self._worker.change_people(id, lambda: self._queue.add_person(id, name))

    def remove_person(self, id: str, name: str) -> str:
        return self._worker.change_people(id, lambda: self._queue.remove_person(id, name))

    def set_options(self, changes: dict) -> str:
        if self._worker.busy:
            return "Настройки меняются, когда очередь стоит"
        changes = {k: v for k, v in changes.items() if k in OPTION_KEYS}
        self._queue.set_options(**changes)
        return ""

    def rename(self, id: str, name: str) -> dict:
        if any(r.id == id for r in self._reviews.values()):  # в правках – прежние имена файлов
            return {"error": "Закройте правки этой записи, потом переименуйте", "busy": False}
        try:
            return self._worker.rename(id, name)
        except rename.RenameError as e:
            return {"error": str(e), "busy": e.busy}

    def cancel_rename(self, id: str) -> None:
        """«Не переименовывать»: забыть отложенное имя и ошибку переименования."""
        self._worker.cancel_rename(id)

    def restart(self, id: str) -> None:
        self._worker.restart(id)

    def retry(self, id: str) -> None:
        self._worker.retry(id)

    # ---------------------------------------------------------------- кнопки
    def start(self, fetch: bool = False) -> str:
        """fetch – кнопка в «Записях»: чего не хватает, сначала скачать, потом начать; без него – сказать, что мешает."""
        msg = self._models.start_or_fetch() if fetch else self._models.start()
        if not msg and self._worker.held:
            self._emit({"type": "queue", "message": HOLD})
        return msg

    def pause(self) -> None:
        self._worker.pause()

    def resume(self) -> str:
        """«Продолжить». Пока идёт текст на ходу, очередь ждёт: продолжится сама, когда он закончится."""
        self._worker.resume()
        return f"{HOLD}: продолжится сама" if self._worker.held and self._worker.busy else ""

    def stop_now(self) -> None:
        if self._models.auto:
            self._models.cancel_auto()
        else:
            self._worker.stop_now()

    def stop_after(self, on: bool) -> None:
        self._worker.set_stop_after(bool(on))

    # ---------------------------------------------------------------- плеер
    def play_source(self, id: str, convert: bool = False) -> dict:
        """Адрес звука записи для плеера окна (player.py); convert – перекодировать в любом случае."""
        return self._player.source(id, bool(convert))

    # ---------------------------------------------------------------- открыть
    def _result(self, id: str, kind: str, tag: str = "") -> Path | None:
        """Файл вида kind готового результата записи (tag – этой модели, иначе выбранной сейчас);
        None – не готова, её нет или такого файла нет."""
        res = self._worker.result_of(id, tag)
        p = res.path(kind) if res else None
        return p if p and p.exists() else None

    # ---------------------------------------------------------------- вкладка «Правки»
    def review_open(self, id: str, tag: str) -> dict:
        """Правки расшифровки записи моделью tag во вкладке: {"id" – ключ вкладки (Review.key), "title",
        "data" – действующая расшифровка (transcript.current), "draft" – несохранённые правки прошлого раза
        или None}. Вкладок может быть несколько, и у одной записи – по вкладке на модель."""
        if not self._result(id, AUTO, tag):
            return {"error": "Править нечего: запись распознана без спикеров"}
        review = Review(self, id, tag)
        try:
            data, draft = review.load()
            res = review.result()
        except (OSError, ValueError) as e:
            return {"error": f"Правки не открылись: {e}"}
        self._reviews[review.key] = review
        return {"id": review.key, "title": res.stem, "data": data, "draft": draft}

    def review_close(self, key: str | None = None) -> None:
        """Закрыть вкладку правок; без ключа – все (окно перезагрузилось)."""
        if key is None:
            self._reviews.clear()
        else:
            self._reviews.pop(key, None)

    def review_draft(self, key: str, body: str | None) -> str:
        r = self._reviews.get(key)
        return r.draft(body) if r else ""

    def review_save(self, key: str, body: str) -> dict:
        r = self._reviews.get(key)
        return r.save_review(body) if r else {"ok": False, "text": "Правки закрыты"}

    def review_namesakes(self, key: str, answers: dict) -> dict:
        """Ответ «Кто это?» – и когда правки этой записи уже закрыты (вопрос пришёл после закрытия)."""
        return (self._reviews.get(key) or Review(self, *key.split(":", 1))).namesakes(answers)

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

    def delete_result(self, id: str, tag: str) -> str:
        """Удалить расшифровку записи моделью tag; сама запись и расшифровки других моделей остаются."""
        if f"{id}:{tag}" in self._reviews:
            return "Закройте правки этой расшифровки"
        with self._voices_free() as free:  # не во время распознавания и применения правок: они пишут эти файлы
            if not free:
                return "Расшифровки удаляются, когда очередь стоит и правки применены"
            try:
                results.delete(results.Result.of(Path(self._item(id).path), tag))
            except (KeyError, OSError) as e:
                return f"Не удалилась: {e}"
        return ""

    def totals(self) -> dict:
        """Секунды распознанных записей по дням (счётчик в углу окна)."""
        return totals.by_day()

    def open_folder(self, id: str, tag: str = "") -> str:
        """Показать запись в Проводнике; tag – расшифровку этой модели."""
        p = Path(self._item(id).path)
        if tag:
            p = self._result(id, SPEAKERS, tag) or self._result(id, TEXT, tag) or p
        if not p.exists():
            return _open(p.parent) if p.parent.exists() else "Папки записи нет"
        subprocess.Popen(["explorer", "/select,", str(p)], creationflags=places.NO_WINDOW)
        return ""

    def open_dir(self, which: str) -> str:
        try:
            d = places.models() if which == "models" else places.recordings()
            d.mkdir(parents=True, exist_ok=True)
        except (SoykaError, OSError) as e:
            return str(e)
        return _open(d)

    # ---------------------------------------------------------------- настройки программы
    def choose_dir(self, which: str) -> dict:
        """Окно выбора папки моделей (models) или записей (recordings); -> новые настройки."""
        busy = {"error": "Папка моделей меняется, когда очередь стоит и ничего не скачивается"}
        if which == "models" and (self._worker.busy or self._models.downloading):
            return busy
        try:
            cur = places.models() if which == "models" else places.recordings()
        except SoykaError:  # испорченный settings.json: выбор папки его и починит
            cur = Path.home()
        got = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(cur if cur.exists() else Path.home()))
        if not got:
            return self.settings()
        if which == "models":
            if not self._models.set_folder(str(got[0])):  # очередь или скачивание успели начаться, пока было открыто окно
                return busy
        else:
            places.save_settings(recordings_dir=str(got[0]))
        return self.settings()

    # ---------------------------------------------------------------- диктофон (dictaphone.py)
    def rec_info(self) -> dict:
        return self._dict.info()

    def rec_state(self) -> dict:
        return self._dict.state()

    def rec_source(self, src: str, on: bool) -> dict:
        return self._dict.source(src, on)

    def rec_start(self) -> dict:
        return self._dict.start()

    def rec_stop(self, speakers: bool) -> dict:
        return self._dict.stop(speakers)

    def live_set(self, on: bool) -> dict:
        return self._dict.live_set(on)

    def live_people(self) -> dict:
        return self._dict.panel()

    def live_add(self, name: str) -> dict:
        return self._dict.add(name)

    def live_rename(self, vid: int, name: str) -> dict:
        return self._dict.rename(vid, name)

    def live_merge(self, src: int, dst: int) -> dict:
        return self._dict.merge(src, dst)

    def live_remove(self, vid: int) -> dict:
        return self._dict.remove(vid)

    def reveal(self, path: str) -> str:
        """Показать файл в Проводнике (сохранённую запись диктофона)."""
        p = Path(path)
        if not p.exists():
            return "Файла уже нет"
        subprocess.Popen(["explorer", "/select,", str(p)], creationflags=places.NO_WINDOW)
        return ""

    # ---------------------------------------------------------------- модели (modelstore.py)
    def models(self) -> dict:
        return self._models.rows()

    def download_model(self, key: str) -> str:
        return self._models.download(key)

    def cancel_download(self, key: str) -> None:
        self._models.cancel(key)

    def delete_model(self, key: str) -> dict:
        return self._models.delete(key)

    def delete_voice(self, name: str) -> list[dict]:
        """Удалить голос. «Я» при этом остаётся – пропадают только образцы его голоса."""
        if people.delete(name) and name != self._me():
            self._queue.forget_person(name)
        return self.people()


class Review:
    """Вкладка «Правки» одной расшифровки записи очереди: черновик, «Применить» пишет .review.json у
    результата и применяет правки. Расшифровка – той модели, с которой вкладку открыли (tag): модель
    очереди могут сменить, пока правят. Результат ищется по записи каждый раз: её могли переименовать."""

    def __init__(self, app: Api, id: str, tag: str):
        self._app, self.id, self.tag = app, id, tag
        self.key = f"{id}:{tag}"  # ключ вкладки в окне
        self.sig = ""  # отпечаток слов открытой расшифровки: черновик и сохранение – только к ней

    def result(self) -> results.Result:
        auto = self._app._result(self.id, AUTO, self.tag)
        if auto is None:
            raise OSError("записи или её расшифровки со спикерами больше нет в очереди")
        parsed = results.parse(auto)
        if parsed is None:
            raise ValueError(f"расшифровка лежит не у своего результата: {auto}")
        return parsed[0]

    def load(self) -> tuple[dict, dict | None]:
        """-> (действующая расшифровка, черновик или None). Черновик другой расшифровки
        (запись распознали заново – слова другие) не подхватывается."""
        res = self.result()
        data, draft = transcript.current(res), None
        if data is None:
            raise ValueError("расшифровка испорчена")
        self.sig = transcript.signature(data)
        try:
            d = json.loads(res.path(DRAFT).read_text(encoding="utf-8"))
            if d.get("base") == self.sig:
                draft = d
        except (OSError, ValueError, AttributeError):
            pass
        return data, draft

    @staticmethod
    def _current_sig(res: results.Result) -> str:
        data = transcript.current(res)
        return transcript.signature(data) if data else ""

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
            if self.sig and self._current_sig(res) != self.sig:
                return {"ok": False, "text": "Запись распознана заново: закройте правки и откройте снова"}
            target = res.path(REVIEW)
            results.prepared(target).write_text(transcript.edits_body(body, res), encoding="utf-8")
            self.sig = self._current_sig(res)  # действуют уже эти правки: черновик дальше – к ним
        except (OSError, ValueError) as e:
            return {"ok": False, "text": f"Не сохранилось: {_busy(e) or e}"}
        res.path(DRAFT).unlink(missing_ok=True)  # правки в файле; новые после этого – новый черновик
        threading.Thread(target=self._apply, args=(target,), name=APPLY).start()
        return {"ok": True, "text": "Применяются правки…"}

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
            err = people.name_error(new)
            if err:
                return {"ok": False, "text": err}
        try:
            for old, new in answers.items():
                if (new or "").strip():
                    transcript.rename_speaker(js, old, new.strip())
        except (OSError, ValueError, KeyError) as e:
            return {"ok": False, "text": f"Не сохранилось: {e}"}
        threading.Thread(target=self._apply, args=(js, frozenset(same)), name=APPLY).start()
        return {"ok": True, "text": "Применяются правки…"}

    def _apply(self, js: Path, same: frozenset = frozenset()) -> None:
        def log(line: str) -> None:
            print(line)
            self._status(line)

        files = self._app._worker.files
        if not files.acquire(blocking=False):
            self._status("Сохранено. Правки применятся, когда закончится или остановится запись в работе")
            files.acquire()
        try:  # под files – по одной и не во время распознавания: голоса и калибровка общие
            from asr.devices import cpu_threads, full_speed, pin

            threads = self._app._queue.opts.threads or cpu_threads()
            pin(threads)
            full_speed()
            unlike = apply_review.apply(js, threads, log=log, same=same, ask=True)
        except (Exception, SystemExit) as e:  # noqa: BLE001 – вкладка должна узнать о любой ошибке
            self._restore_draft(js)
            self._status(f"Правки сохранены, но не применились: {_busy(e) or e}", done=False, failed=True)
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
            d["base"] = self._current_sig(res)
            results.prepared(res.path(DRAFT)).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError, AttributeError):
            pass

    def _js(self, fn: str, arg) -> None:
        self._app._emit({"type": "review", "id": self.key, fn: arg})

    def _status(self, text: str, done: bool | None = None, failed: bool = False) -> None:
        if done is not None:  # действуют сохранённые правки: дальше черновик – к ним
            try:
                self.sig = self._current_sig(self.result())
            except (OSError, ValueError):
                pass
        # failed – не применились: окно вернёт правкам черновик (его убрали при сохранении)
        self._app._emit({"type": "review", "id": self.key, "text": text, "done": done, "failed": failed})


def _busy(e: BaseException) -> str:
    """Файл занят другой программой (Word держит открытый «– спикеры.txt»): понятный текст; иначе "".
    open() в Windows говорит о занятом файле лишь «нет доступа» (errno 13, без winerror): тогда занят,
    если это обычный файл и не «только чтение»."""
    f = getattr(e, "filename", None)
    held = getattr(e, "winerror", None) in (32, 33) or (
        isinstance(e, PermissionError) and f and Path(f).is_file() and os.access(f, os.W_OK))
    if not held:
        return ""
    name = f"«{Path(f).name}» " if f else ""
    return f"файл {name}открыт в другой программе. Закройте его и нажмите «Применить» ещё раз"


def _open(p: Path) -> str:
    try:
        os.startfile(p)  # noqa: S606 – файл или папка пользователя, программой по умолчанию
        return ""
    except OSError as e:
        return f"Не открылось: {e}"


DARK, LIGHT = "#060b18", "#dfe8f6"  # --background в ui/soyka-ui.css


def _background(theme: str) -> str:
    """Цвет окна, пока страница не показалась: как у её темы (ui/app.html), чтобы не мигало; auto – как в Windows."""
    if theme != "auto":
        return DARK if theme == "dark" else LIGHT
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            dark = winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        dark = False
    return DARK if dark else LIGHT


def main() -> int:
    api = Api()
    for name in ("stdout", "stderr"):  # у pythonw их нет, а библиотеки пишут туда без проверки
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 – до конца программы
    status.listen(api._on_status)  # скачивание и загрузка моделей – в окно
    ui = places.resource("ui")
    ver = max(int(f.stat().st_mtime) for f in [*ui.glob("*.css"), *ui.glob("*.js"), ui / "app.html"])  # иначе WebView2 – прежние из кэша
    look = places.look()  # вид – в адресе: страница ставит его до первого показа, мост к Python ещё не готов
    query = f"v={ver}&theme={look['theme']}&lang={look['lang']}&calm={int(look['calm'])}&glass={int(look['glass'])}"
    window = webview.create_window("Soyka", url=f"{ui / 'app.html'}?{query}", js_api=api,
                                   width=1320, height=820, min_size=(1040, 620), background_color=_background(look["theme"]))
    api._bind(window)
    try:
        icon = places.resource("rust/window/icons/icon.ico")  # в soyka.exe он вшит в саму программу (soyka.spec)
        webview.start(private_mode=False, icon=str(icon) if icon.exists() else None)
    finally:
        api._player.close()  # перекодированный звук – из временной папки
    return 0


def _exit(code: int) -> None:
    """Завершиться сразу, дождавшись только применения правок. Обычный выход выгружает библиотеки, и если
    поток распознавания застрял внутри одной из них (видеокарта), процесс не закрылся бы никогда."""
    for t in threading.enumerate():
        if t.name == APPLY:
            t.join()
    for f in (sys.stdout, sys.stderr):
        if f:
            f.flush()
    if sys.platform == "win32":
        import ctypes

        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k.TerminateProcess(k.GetCurrentProcess(), code)
    os._exit(code)


if __name__ == "__main__":
    _exit(main())
