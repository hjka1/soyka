"""Очередь окна: записи со своими участниками, распознавание по одной в фоне, сохранение очереди.

Окно – тонкий слой над этим модулем: оно показывает Queue.snapshot() и события Worker, а кнопки
зовут методы Queue и Worker. Всё, что можно проверить без окна, – здесь.

- Queue – список записей и общие настройки (модель, устройство, язык, спикеры);
  у записи – число участников и люди из сохранённых голосов. Хранится в queue.json (places.py)
  после каждого изменения: окно можно закрыть в любой момент.
- Worker – поток, который распознаёт записи очереди по порядку одним Runner (модель грузится один
  раз). «Пауза» держит на месте, «Стоп» останавливает сразу (место сохраняется, запись потом
  продолжится), «Остановить после текущей» – после конца текущей записи.
- Состояние записи не хранится, а каждый раз выясняется по файлам рядом с ней: готово (есть
  результат), на паузе (есть место остановки), в очереди. Так окно не расходится с тем, что
  сделала командная строка.
- Переименование записи, которая сейчас распознаётся, откладывается до конца или остановки:
  результаты пишутся под старым именем.
"""
from __future__ import annotations

import dataclasses
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import audio
import estimate
import places
import rename
import results
from errors import SoykaError
from pipeline import MEDIA_EXT, Job, Options, Runner, Stop, text_complete

QUEUE_VERSION = 1
OPTION_KEYS = ("asr", "device", "model", "lang", "speakers", "threads", "threshold", "voice_sim")
UPDATE_EVERY = 0.25  # не чаще – события прогресса окну
NUM = (int, float)
# типы полей в queue.json: файл правят руками и старые версии – чужое значение берётся по умолчанию
ITEM_TYPES = {"path": str, "id": str, "clusters": int, "people": list, "expected": list, "duration": (*NUM, type(None)),
              "restart": bool, "pending_name": str, "error": str, "rename_error": str, "speakers": (bool, type(None)), "wave": str}
OPTION_TYPES = {"asr": str, "device": str, "model": (str, type(None)), "lang": str, "speakers": bool,
                "threads": int, "threshold": NUM, "voice_sim": NUM}


def _typed(raw: dict, types: dict) -> dict:
    out = {k: v for k, v in raw.items()
           if k in types and isinstance(v, types[k])
           and not (isinstance(v, bool) and bool not in (types[k] if isinstance(types[k], tuple) else (types[k],)))}
    for k in ("people", "expected"):
        if k in out:
            out[k] = [p for p in out[k] if isinstance(p, str)]
    return out


@dataclass
class Item:
    path: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    clusters: int = -1  # число участников; -1 – определить само, 1 – без разметки голосов
    people: list[str] = field(default_factory=list)  # кто на записи, из сохранённых голосов
    expected: list[str] = field(default_factory=list)  # участники из панели диктофона: только для «не найден»
    duration: float | None = None  # секунд записи (audio.duration при добавлении)
    restart: bool = False  # «Заново»: не продолжать с места остановки
    pending_name: str = ""  # новое имя, когда распознавание этой записи закончится
    error: str = ""  # почему не получилось в прошлый раз
    rename_error: str = ""
    speakers: bool | None = None  # своя настройка «Спикеры» (запись диктофона); None – общая очереди
    wave: str = ""  # рисунок громкости (audio.shape), пока запись не готова

    def job(self) -> Job:
        return Job(Path(self.path), self.clusters, [], list(self.people), self.restart, self.speakers)

    def uses_speakers(self, opts: Options) -> bool:
        """Считать ли спикеров: своя настройка записи или общая очереди (как Runner.speakers)."""
        return opts.speakers if self.speakers is None else self.speakers


WAITING = ("queued", "paused", "error")  # запись ещё ждёт распознавания: участников можно менять


def people_block(item: Item, state: str, opts: Options) -> str:
    """Почему участников записи сейчас менять нельзя ("" – можно)."""
    if state == "running":
        return "Запись уже распознаётся"
    if state == "done":
        return "Запись готова – участников меняют в «Правках»"
    if state not in WAITING:
        return "Участников меняют, пока запись ждёт в очереди"
    if not item.uses_speakers(opts):
        return "Включите «Спикеры» у записи"
    return ""


def needs_speakers(states: list[tuple[Item, str]], opts: Options) -> bool:
    """Нужны ли модели разметки голосов: спикеры нужны хоть одной ждущей записи (нет таких – по общей настройке)."""
    waiting = [i for i, s in states if s in WAITING]
    return any(i.uses_speakers(opts) for i in waiting) if waiting else opts.speakers


def lost(item: Item, found: list[str]) -> list[str]:
    """Отмечены на записи (и в панели диктофона), но в готовой расшифровке их нет: голос не узнан или не говорили."""
    if not found:
        return []
    have, out = {p.lower() for p in found}, []
    for p in [*item.people, *item.expected]:
        if p.lower() not in have and p.lower() not in {x.lower() for x in out}:
            out.append(p)
    return out


def media_files(paths: list[str | Path]) -> list[Path]:
    """Файлы записей из перетащенного: файлы как есть, папки – вглубь, не медиа – мимо."""
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in MEDIA_EXT
                          and not f.name.lower().endswith(".part.wav"))  # дорожки идущей или упавшей записи диктофона
        elif p.suffix.lower() in MEDIA_EXT and p.is_file():
            out.append(p)
    return out


class Queue:
    def __init__(self, file: Path | None = None, probe: Callable[[Path], float | None] = audio.duration):
        self.file = file or places.queue()
        self.probe = probe
        self.lock = threading.RLock()
        self.items: list[Item] = []
        self.opts = Options(speakers=True)
        self.load()

    # ---------------------------------------------------------------- хранение
    def load(self) -> None:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # нет очереди или испорчена: начать с пустой
        if not isinstance(data, dict) or data.get("version") != QUEUE_VERSION:
            return
        items = data.get("items")
        for raw in items if isinstance(items, list) else []:
            if isinstance(raw, dict) and isinstance(raw.get("path"), str):
                self.items.append(Item(**_typed(raw, ITEM_TYPES)))
        opts = data.get("options")
        self.opts = Options(**{"speakers": True, **_typed(opts if isinstance(opts, dict) else {}, OPTION_TYPES)})

    def save(self) -> None:
        """Под замком целиком: окно и поток распознавания сохраняют одновременно, побеждать должно последнее."""
        with self.lock:
            data = {"version": QUEUE_VERSION, "options": {k: getattr(self.opts, k) for k in OPTION_KEYS},
                    "items": [dataclasses.asdict(i) for i in self.items]}
            tmp = self.file.with_name(self.file.name + ".tmp")
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(self.file)
            except OSError:
                pass  # не сохранилась – очередь живёт в памяти до следующей попытки

    # ---------------------------------------------------------------- записи
    def get(self, id: str) -> Item:
        with self.lock:
            for i in self.items:
                if i.id == id:
                    return i
        raise KeyError(id)

    def add(self, paths: list[str | Path]) -> list[Item]:
        """Добавить в конец; то, что уже в очереди, второй раз не добавляется."""
        return self.add_report(paths)["added"]

    def add_report(self, paths: list[str | Path], first: bool = False, speakers: bool | None = None) -> dict:
        """{"added": [Item], "duplicates": [имя], "unsupported": [имя], "missing": [имя], "failed": [имя (почему)]}:
        что добавлено, что уже было в очереди, что не запись, чего нет на диске, что не скопировалось в свою папку. Не записи внутри перетащенной папки не в счёт – папки с документами обычны.
        first – в начало очереди (запись диктофона: сразу после той, что в работе); speakers – своя настройка «Спикеры»."""
        out: dict = {"added": [], "duplicates": [], "unsupported": [], "missing": [], "failed": []}
        files = []
        for p in map(Path, paths):
            if p.is_dir():
                files += media_files([p])
            elif p.suffix.lower() not in MEDIA_EXT:
                out["unsupported"].append(p.name)
            elif p.is_file():
                files.append(p)
            else:
                out["missing"].append(p.name)
        seen: set[str] = set()
        for p in files:
            # запись – в своей папке (results.place): файл из другого места копируется туда, сам остаётся
            try:
                home = results.home_of(p)
            except OSError as e:
                out["failed"].append(f"{p.name} ({e})")
                continue
            key = str(home).casefold()
            with self.lock:
                if key in seen or any(_same(home, Path(i.path)) or _same(p, Path(i.path)) for i in self.items):
                    out["duplicates"].append(p.name)
                    continue
            seen.add(key)
            try:
                home = results.place(p)
            except OSError as e:
                out["failed"].append(f"{p.name} ({e.strerror or e})")
                continue
            item = Item(str(home.resolve()), duration=self.probe(home), speakers=speakers)
            with self.lock:
                self.items.insert(len(out["added"]), item) if first else self.items.append(item)
            out["added"].append(item)
        self.save()
        return out

    def remove(self, id: str) -> tuple[Item, int] | None:
        """-> (запись, её место) – чтобы вернуть (restore); None – её уже нет."""
        with self.lock:
            at = next((k for k, i in enumerate(self.items) if i.id == id), None)
            gone = None if at is None else (self.items.pop(at), at)
        self.save()
        return gone

    def restore(self, item: Item, index: int) -> bool:
        """Вернуть убранную запись на её место; False – эту запись уже добавили снова."""
        with self.lock:
            if any(i.id == item.id or _same(Path(i.path), Path(item.path)) for i in self.items):
                return False
            self.items.insert(max(0, min(index, len(self.items))), item)
        self.save()
        return True

    def move(self, id: str, index: int) -> None:
        """Поставить запись на место index (перетаскивание в списке)."""
        with self.lock:
            item = self.get(id)
            self.items.remove(item)
            self.items.insert(max(0, min(index, len(self.items))), item)
        self.save()

    def set_clusters(self, id: str, n: int) -> str:
        """Число участников; -> ошибка или пустая строка."""
        with self.lock:
            item = self.get(id)
            if n != -1 and n < 1:
                return "Участников не меньше одного"
            if n != -1 and n < len(item.people):
                return f"На записи уже {len(item.people)} человек – уберите лишних"
            item.clusters = n
        self.save()
        return ""

    def add_person(self, id: str, name: str) -> str:
        with self.lock:
            item = self.get(id)
            if name in item.people:
                return f"{name} уже в этой записи"
            if item.clusters != -1 and len(item.people) >= item.clusters:
                return f"Участников {item.clusters} – сначала увеличьте число"
            item.people.append(name)
        self.save()
        return ""

    def remove_person(self, id: str, name: str) -> None:
        with self.lock:
            item = self.get(id)
            item.people = [p for p in item.people if p != name]
        self.save()

    def rename_person(self, old: str, new: str) -> None:
        """Человека переименовали («Я» сменил имя): в записях очереди – новое имя."""
        with self.lock:
            for i in self.items:
                i.people = [new if p == old else p for p in i.people]
        self.save()

    def forget_person(self, name: str) -> None:
        """Голос удалён в настройках: убрать человека из записей очереди."""
        with self.lock:
            for i in self.items:
                i.people = [p for p in i.people if p != name]
        self.save()

    def set_options(self, **changes) -> None:
        with self.lock:
            bad = set(changes) - set(OPTION_KEYS)
            if bad:
                raise ValueError(f"нет такой настройки: {', '.join(sorted(bad))}")
            self.opts = dataclasses.replace(self.opts, **changes)
        self.save()


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))
    except OSError:
        return False


class _Null:
    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


class _Events:
    """Прогресс прогона для окна: тот же .progress.txt рядом с записью, что у командной строки,
    и события окну (не чаще UPDATE_EVERY для доли)."""

    def __init__(self, item_id: str, recording: Path, stages: list[str], emit: Callable[[dict], None], queue: Queue):
        from progress import Progress

        self.id, self.emit, self.stages, self.queue = item_id, emit, stages, queue
        self.file = Progress(recording, stages, out=_Null(), tty=False)
        self._t = float("-inf")
        self.emit({"type": "stages", "id": item_id, "stages": stages})

    def stage(self, name: str) -> None:
        self.file.stage(name)
        self._t = float("-inf")
        self.emit({"type": "stage", "id": self.id, "stage": name, "index": self.file.idx})

    def update(self, done: float, total: float, what: str = "") -> int:
        self.file.update(done, total, what)
        now = time.monotonic()
        if now - self._t >= UPDATE_EVERY or done >= total or not done:  # 0 – поиск речи и его конец, редко
            self._t = now
            self.emit({"type": "progress", "id": self.id, "frac": done / total if total else 0.0, "what": what})
        return 0

    def note(self, msg: str) -> None:
        self.file.note(msg)
        self.emit({"type": "note", "id": self.id, "text": msg.strip()})

    def wave(self, shape: str) -> None:
        self.queue.get(self.id).wave = shape
        self.queue.save()
        self.emit({"type": "wave", "id": self.id, "wave": shape})

    def finish(self) -> None:
        self.file.finish()

    def stopped(self, msg: str) -> None:
        self.file.stopped(msg)

    def fail(self, err: BaseException) -> None:
        self.file.fail(err)


def recognized(recording: Path) -> list[str]:
    """Метки моделей, у которых для записи есть законченный текст (для карточки: «распознано: …»)."""
    if not recording.exists():
        return []
    try:
        return [r.tag for r in results.find(recording.parent, recording.stem, results.TEXT)
                if text_complete(r.path(results.TEXT))]
    except (OSError, ValueError):
        return []


def versions(recording: Path, tags: list[str]) -> list[dict]:
    """Готовые расшифровки записи, новые первыми: {"tag", "when" – когда распознана или поправлена (секунды),
    "review" – можно ли править: распознана со спикерами}."""
    out = []
    for t in tags:
        res, when = results.Result.of(recording, t), 0.0
        for kind in (results.TEXT, results.SPEAKERS):
            try:
                when = max(when, res.path(kind).stat().st_mtime)
            except OSError:
                pass
        out.append({"tag": t, "when": when, "review": res.path(results.AUTO).exists()})
    return sorted(out, key=lambda v: -v["when"])


def reviewable(recording: Path, tags: list[str]) -> list[str]:
    """Какие из расшифровок (метки моделей, recognized) можно открыть в «Правках»: распознанные со спикерами."""
    return [t for t in tags if results.Result.of(recording, t).path(results.AUTO).exists()]


_FOUND: dict[str, tuple[tuple, list[str]]] = {}  # found_speakers: файл -> (размер и время, имена)


def found_speakers(path: Path) -> list[str]:
    """Кто говорит в готовой расшифровке, по шапке .speakers.txt («- Имя: 00:01:23 речи»): для карточки.
    Файл перечитывается, только когда изменился (правки, новый прогон)."""
    try:
        st = path.stat()
    except OSError:
        return []
    sig = (st.st_mtime_ns, st.st_size)
    got = _FOUND.get(str(path))
    if got and got[0] == sig:
        return got[1]
    names: list[str] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            if line.startswith("- "):
                names.append(line[2:].split(": ", 1)[0])
            elif names or line.startswith("["):
                break
    except (OSError, ValueError):
        return []
    _FOUND[str(path)] = (sig, names)
    return names


class Worker:
    """Распознаёт записи очереди по порядку в своём потоке. emit(событие) зовётся из этого потока."""

    def __init__(self, queue: Queue, emit: Callable[[dict], None] = lambda e: None,
                 make_runner: Callable[[Options], Runner] | None = None):
        self.queue, self.emit = queue, emit
        self.make_runner = make_runner or (lambda opts: Runner(opts))
        self.running: str | None = None  # id записи в работе
        self.stop_after = False
        self._stopping = False  # нажали «Стоп»: ждём, пока запись в работе остановится
        self._paused = False  # «Пауза» пользователя: держится и на следующую запись
        self._held = False  # очередь держит диктофон (текст на ходу): своя пауза, «Продолжить» её не снимает
        self._lock = threading.Lock()  # running и отложенное имя: окно и поток меняют их одновременно
        # голоса (voices/) и калибровка: распознавание записи их читает, применение правок (окно правок)
        # пишет – не одновременно; правки ждут конца записи в работе
        self.files = threading.Lock()
        self._stop: Stop | None = None
        self._thread: threading.Thread | None = None
        self._runner: Runner | None = None
        self._runner_opts: Options | None = None  # настройки, с которыми он создан (Runner дописывает threads)
        self._probe: tuple[Options, Runner] | None = None

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def paused(self) -> bool:
        return (self._paused or self._held) and self.busy

    @property
    def stopping(self) -> bool:
        return self._stopping and self.busy

    @property
    def held(self) -> bool:
        return self._held

    # ---------------------------------------------------------------- кнопки
    def start(self) -> bool:
        if self.busy:
            return False
        self.stop_after = self._stopping = self._paused = False
        self._thread = threading.Thread(target=self._loop, name="soyka-queue", daemon=True)
        self._thread.start()
        return True

    def pause(self) -> None:
        if not self.busy:
            return
        self._set(paused=True)

    def resume(self) -> None:
        """«Продолжить»: снимает «Паузу» пользователя; пока очередь держат (hold), она ждёт."""
        self._set(paused=False)

    def hold(self) -> None:
        """Подержать очередь на паузе (текст на ходу), не трогая «Паузу» пользователя; и ещё до «Начать»."""
        self._set(held=True)

    def release(self) -> None:
        self._set(held=False)

    def _set(self, paused: bool | None = None, held: bool | None = None) -> None:
        with self._lock:  # окно, текст на ходу и поток очереди – одновременно; _stop поток меняет под ним же
            was = self.paused
            if paused is not None:
                self._paused = paused
            if held is not None:
                self._held = held
            if self._stop:
                self._stop.pause() if self._paused or self._held else self._stop.resume()
            now, running = self.paused, self.running
        if self.busy and now != was:
            self.emit({"type": "paused" if now else "resumed", "id": running})

    def stop_now(self) -> None:
        """«Стоп»: текущая запись останавливается и сохраняет место, очередь дальше не идёт."""
        with self._lock:  # поток не возьмёт следующую запись между флагом и остановкой
            self._stopping = True
            if self._stop:
                self._stop.now()

    def set_stop_after(self, on: bool) -> None:
        self.stop_after = on

    def reset(self) -> bool:
        """Сменилась папка моделей: модель загрузится заново при следующем «Начать». False – очередь идёт."""
        if self.busy:
            return False
        self._runner = self._runner_opts = self._probe = None
        return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # ---------------------------------------------------------------- переименование
    def rename(self, id: str, new_name: str) -> dict:
        """-> {"path": новый путь} или {"pending": новое имя}; ошибка – rename.RenameError."""
        item = self.queue.get(id)
        with self._lock:  # поток не возьмёт эту запись в работу и не закончит её посреди переименования
            if id == self.running:  # результаты пишутся под старым именем: после конца распознавания
                stem = new_name.strip()
                ext = Path(item.path).suffix
                if ext and stem.lower().endswith(ext.lower()):
                    stem = stem[: -len(ext)]
                bad = rename.check_name(stem)
                if bad:
                    raise rename.RenameError(bad)
                item.pending_name, item.rename_error = new_name, ""
                result = {"pending": new_name}
            else:
                new = rename.rename(Path(item.path), new_name)
                item.path, item.pending_name, item.rename_error = str(new), "", ""
                result = {"path": str(new)}
        self.queue.save()
        return result

    def cancel_rename(self, id: str) -> None:
        item = self.queue.get(id)
        with self._lock:  # не посреди _apply_pending
            item.pending_name = item.rename_error = ""
        self.queue.save()

    def _apply_pending(self, item: Item) -> None:
        with self._lock:
            if not item.pending_name:
                return
            name, item.pending_name = item.pending_name, ""
            try:
                new = rename.rename(Path(item.path), name)
                item.path, item.rename_error = str(new), ""
                event = {"type": "renamed", "id": item.id, "path": item.path}
            except rename.RenameError as e:
                item.rename_error = str(e)
                item.pending_name = name if e.busy else ""  # занят – можно повторить тем же именем
                event = {"type": "rename_error", "id": item.id, "text": str(e), "busy": e.busy}
        self.emit(event)
        self.queue.save()

    # ---------------------------------------------------------------- состояние записей
    def probe(self) -> Runner:
        """Runner для вопросов «готово?» и «где остановлено?» при текущих настройках (модель не грузит)."""
        opts = dataclasses.replace(self.queue.opts)
        if self._runner and self._runner_opts == opts:
            return self._runner
        if self._probe is None or self._probe[0] != opts:
            self._probe = (opts, Runner(dataclasses.replace(opts), runs=None))
        return self._probe[1]

    def status(self, item: Item, runner: Runner | None = None) -> dict:
        """{"state": queued/running/paused/done/error/missing, ...} – по файлам рядом с записью."""
        path = Path(item.path)
        if item.id == self.running:
            return {"state": "running", "paused": self.paused}
        if not path.exists():
            return {"state": "missing", "error": "Файл записи не найден"}
        runner = runner or self.probe()
        job = item.job()
        if not item.restart and runner.done(job):
            res = runner.result(job)
            return {"state": "done", "result": res.tag,
                    "found": found_speakers(res.path(results.SPEAKERS))}
        if item.error:  # раньше места остановки: такую запись очередь сама не берёт
            return {"state": "error", "error": item.error}
        state, why = runner.resumable(job)
        if state:
            total = state["spans"][-1][1] if state.get("spans") else item.duration or 0
            return {"state": "paused", "pos": state["pos"], "total": total}
        if not item.restart:  # распознана другой моделью: тоже готова, выбор модели её не отменяет («Распознать заново»)
            speakers = item.uses_speakers(runner.opts)  # текст без спикеров, когда они нужны, – ещё не готово
            other = [v for v in versions(path, recognized(path)) if v["review"] or not speakers]
            if other:
                tag = next((v["tag"] for v in other if v["tag"] == runner.tag), other[0]["tag"])
                return {"state": "done", "result": tag,
                        "found": found_speakers(results.Result.of(path, tag).path(results.SPEAKERS))}
        return {"state": "queued", "note": why}

    def item_state(self, id: str) -> tuple[Item, dict]:
        """Запись и её состояние (status) – по одной, без опроса всей очереди. KeyError – записи нет."""
        item = self.queue.get(id)
        return item, self.status(item)

    def people_block(self, id: str) -> str:
        """Почему участников записи сейчас менять нельзя ("" – можно)."""
        try:
            item, st = self.item_state(id)
        except KeyError:
            return "Записи больше нет в очереди"
        except SoykaError as e:  # испорчен settings.json
            return str(e)
        return people_block(item, st["state"], self.queue.opts)

    def change_people(self, id: str, change: Callable[[], str | None]) -> str:
        """Поменять участников записи, если можно, иначе – почему нельзя. Под замком: поток не возьмёт
        запись в работу между проверкой и правкой (участники попадут в распознавание)."""
        with self._lock:
            return self.people_block(id) or change() or ""

    def needs_speakers(self) -> bool:
        """Нужны ли модели разметки голосов очереди (jobqueue.needs_speakers по состоянию записей)."""
        runner = self.probe()
        with self.queue.lock:
            items = list(self.queue.items)
        return needs_speakers([(i, self.status(i, runner)["state"]) for i in items], self.queue.opts)

    def result_of(self, id: str, tag: str = "") -> results.Result | None:
        """Готовый результат записи при нынешних настройках; None – не готова, её нет или настройки испорчены.
        tag – результат этой модели, какая бы ни была выбрана сейчас (есть ли файлы – смотрит вызвавший);
        None и пока эта модель распознаёт запись: результат вот-вот заменится."""
        try:
            if tag:
                item, o = self.queue.get(id), self.queue.opts  # пока очередь идёт, настройки не меняются
                busy = id == self.running and tag == results.tag(o.asr, o.model)
                return None if busy else results.Result.of(Path(item.path), tag)
            item, st = self.item_state(id)
            return results.Result.of(Path(item.path), st["result"]) if st["state"] == "done" else None
        except (KeyError, SoykaError):
            return None

    def snapshot(self) -> dict:
        """Всё для отрисовки окна: настройки, записи с состоянием и оценкой времени."""
        try:
            runner = self.probe()
        except SoykaError as e:  # испорчен settings.json: окно покажет причину, а не закроется
            return {"options": {k: getattr(self.queue.opts, k) for k in OPTION_KEYS}, "settings_error": str(e),
                    "items": [{**dataclasses.asdict(i), "name": Path(i.path).name, "state": "unknown",
                               "uses_speakers": i.uses_speakers(self.queue.opts), "people_block": str(e), "lost": []}
                              for i in list(self.queue.items)], "needs_speakers": self.queue.opts.speakers,
                    "eta_total": 0, "running": self.running, "busy": self.busy, "paused": self.paused,
                    "user_paused": self._paused and self.busy, "stop_after": self.stop_after, "stopping": self.stopping}
        runs = estimate.load_runs()
        o = self.queue.opts
        with self.queue.lock:
            items = list(self.queue.items)
        out, states, total = [], [], 0.0
        for it in items:
            st = self.status(it, runner)
            states.append((it, st["state"]))
            tags = recognized(Path(it.path))
            row = {**dataclasses.asdict(it), "name": Path(it.path).name, **st,
                   "recognized": tags, "reviews": reviewable(Path(it.path), tags), "versions": versions(Path(it.path), tags),
                   "uses_speakers": it.uses_speakers(o), "people_block": people_block(it, st["state"], o),
                   "lost": lost(it, st.get("found") or []) if st["state"] == "done" else []}
            if st["state"] in ("queued", "paused") and it.duration:
                done = st["pos"] / st["total"] if st["state"] == "paused" and st["total"] else 0.0
                job = it.job()
                done = max(done, runner.live_share(job, it.duration))  # текст на ходу уже прослушал эту часть
                e = estimate.estimate(it.duration, runner.tag, o.device, runner.speakers(job), it.clusters, done, runs)
                row["eta"], row["eta_basis"] = round(e.sec), e.basis
                total += e.sec
            elif st["state"] == "running" and it.duration:  # вся запись; сколько уже сделано, знает окно (события)
                row["eta"] = round(estimate.estimate(it.duration, runner.tag, o.device, runner.speakers(it.job()),
                                                     it.clusters, 0.0, runs).sec)
            out.append(row)
        return {"options": {k: getattr(o, k) for k in OPTION_KEYS}, "items": out, "eta_total": round(total),
                "needs_speakers": needs_speakers(states, o),
                "running": self.running, "busy": self.busy, "paused": self.paused,
                "user_paused": self._paused and self.busy, "stop_after": self.stop_after, "stopping": self.stopping}

    # ---------------------------------------------------------------- поток
    def _next(self, runner: Runner) -> Item | None:
        with self.queue.lock:
            items = list(self.queue.items)
        for it in items:
            if it.error:
                continue  # не получилось в прошлый раз: сама не повторяется, только по кнопке
            if self.status(it, runner)["state"] in ("queued", "paused"):
                return it
        return None

    def _loop(self) -> None:
        opts = dataclasses.replace(self.queue.opts)
        try:
            if self._runner is None or self._runner_opts != opts:  # модель – одна на очередь
                self._runner, self._runner_opts = self.make_runner(dataclasses.replace(opts)), opts
        except (Exception, SystemExit) as e:  # и sys.exit чужой библиотеки: окно должно узнать
            self.emit({"type": "fatal", "text": str(e)})
            self.emit({"type": "idle"})
            return
        runner = self._runner
        runner.progress = lambda rec, stages: _Events(self.running or "", rec, stages, self.emit, self.queue)
        if runner.model is None and self._next(runner) is not None:  # модель и модели ролей, со скачиванием
            self.emit({"type": "loading"})
            try:
                runner.load(self.needs_speakers())  # модели разметки – как требует Начать (ModelStore.missing)
            except (Exception, SystemExit) as e:
                self.emit({"type": "fatal", "text": str(e) or type(e).__name__})
                self.emit({"type": "idle"})
                return
            self.emit({"type": "loaded"})
        while not (self.stop_after or self._stopping):
            item = self._next(runner)
            if item is None:
                break
            with self._lock:
                if self._stopping:
                    break
                self._stop = Stop()
                if self._paused or self._held:
                    self._stop.pause()
                self.running = item.id
            self.emit({"type": "start", "id": item.id})
            event = {"type": "error", "id": item.id}
            try:
                path = Path(item.path)
                if path.exists() and not results.placed(path):  # очередь прежней версии: запись – в свою папку
                    item.path = str(results.place(path).resolve())
                    self.queue.save()
                with self.files:
                    out = runner.run(item.job(), self._stop)
                item.error = ""
                if not out.stopped:  # «Заново» и «Стоп»: прежний полный результат цел, заново – и в следующий раз
                    item.restart, item.wave = False, ""
                event = {"type": "stopped" if out.stopped else "skipped" if out.skipped else "done", "id": item.id,
                         "text": out.stopped, "people": out.people}
            except (Exception, SystemExit) as e:
                if runner.model is None:  # модель не загрузилась: дальше не пойдёт ни одна запись
                    self.emit({"type": "fatal", "text": str(e)})
                    with self._lock:
                        self.running, self._stop = None, None
                    break
                item.error = str(e) or type(e).__name__
                event["text"] = item.error
            finally:
                stopped = self._stop.requested if self._stop else False
                with self._lock:
                    self.running, self._stop = None, None
            self.emit(event)
            self._apply_pending(item)
            self.queue.save()
            if stopped:
                break
        self.emit({"type": "idle"})

    def retry(self, id: str) -> None:
        """Снова поставить в работу запись, у которой была ошибка."""
        item = self.queue.get(id)
        item.error = ""
        if self.status(item)["state"] == "done":  # есть расшифровка другой моделью: повторяют не ради неё
            item.restart = True
        self.queue.save()

    def restart(self, id: str) -> None:
        """«Заново»: не продолжать с места остановки, не считать готовое готовым."""
        item = self.queue.get(id)
        item.restart, item.error = True, ""
        self.queue.save()
