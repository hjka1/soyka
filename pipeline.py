"""Прогон одной записи: звук -> текст -> роли -> файлы рядом с записью -> журнал.

Командная строка (transcribe.py) и окно – два адаптера этого модуля. Они собирают Options
(общее на очередь: модель, устройство, язык, роли) и Job (своё у каждой записи: участники)
и вызывают Runner.run. Модель загружается один раз на очередь.

Пауза и остановка (Stop, кнопки окна; Ctrl+C в терминале = now()):
- pause()/resume() – пауза на месте: всё посчитанное остаётся в памяти, роли тоже.
- now() – остановить. Распознанный текст пишется в .txt с пометкой, где остановлено, а в
  <запись>.<модель>.partial.json – куски и слова со временем: следующий прогон этой записи той же
  моделью продолжит со следующего куска (куски по паузам до 25 с и не зависят друг от друга).
  Если текст уже был готов, прерываются роли: следующий прогон возьмёт текст из того же файла,
  а разметку голосов начнёт заново (с середины её продолжить нельзя). Полный результат прошлого прогона (--force) обрывком не затирается.
«Остановить после текущей» – дело очереди, не прогона.
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import asr
import audio
import live
import people
import places
import results
import totals
from errors import SoykaError
from asr.base import Segment, Word
from results import AUTO, PARTIAL, SPEAKERS, SRT, TEXT, Result

MEDIA_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4a", ".mp3", ".wav", ".ogg", ".flac", ".aac"}
STAGE_AUDIO = "Подготовка аудио"
STAGE_TEXT = "Распознавание"
NO_SPEECH = "Речи не найдено"  # .speakers.txt записи без речи: готово
STOP_MARK = "[остановлено на "  # начало последней строки .txt, если распознавание прервали
NOT_STARTED = "до начала распознавания"
PARTIAL_VERSION = 1


@dataclass
class Options:
    """Общее для всей очереди."""
    asr: str = asr.DEFAULT
    device: str = "cpu"
    model: str | None = None  # размер Whisper
    lang: str = "ru"
    speakers: bool = False
    threads: int = 0  # 0 – по устройству процессора (asr.devices.cpu_threads)
    threshold: float = 0.9
    voice_sim: float = 0.6
    force: bool = False  # делать заново, даже если результат уже есть или прогон остановлен посередине


@dataclass
class Job:
    """Одна запись очереди и то, что у неё своё."""
    recording: Path
    clusters: int = -1  # число участников, -1 – определить само; 1 – без разметки голосов
    names: list[str] = field(default_factory=list)  # --names: имена по порядку появления
    people: list[str] = field(default_factory=list)  # кто на записи (из сохранённых голосов, окно)
    restart: bool = False  # «Начать заново»: не продолжать с места остановки и не брать текст на ходу
    speakers: bool | None = None  # своя настройка «Спикеры» (запись диктофона); None – общая очереди


@dataclass
class Outcome:
    result: Result
    skipped: bool = False  # уже было готово
    stopped: str = ""  # где остановили; пусто – дошло до конца
    resumed_from: float | None = None  # продолжено с этой секунды записи
    people: int | None = None
    named: dict = field(default_factory=dict)  # номер говорящего -> имя, узнанное по голосу
    audio_sec: float = 0.0
    text_sec: float = 0.0
    from_live: int = 0  # кусков взято из текста на ходу
    roles_sec: float | None = None


class Stop:
    """Кнопки «Пауза», «Продолжить» и «Стоп». Звать можно из другого потока (окно)."""

    def __init__(self):
        self._stop = threading.Event()
        self._go = threading.Event()
        self._go.set()

    def pause(self) -> None:
        if not self._stop.is_set():  # пауза после «Стоп» не должна держать остановку
            self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def now(self) -> None:
        self._stop.set()
        self._go.set()  # с паузы тоже

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    @property
    def requested(self) -> bool:
        return self._stop.is_set()

    def wait(self) -> bool:
        """Подождать, если на паузе. True – надо останавливаться."""
        while not self._go.wait(0.5):
            if self._stop.is_set():
                break
        return self._stop.is_set()


class Stopped(Exception):
    """Остановлено во время ролей или поиска речи."""


class _Watch:
    """Прогресс для ролей, который держит паузу и проверяет «Стоп». Обратный вызов sherpa-onnx
    идёт в том же потоке: пока он ждёт, разметка голосов стоит; исключение из него прерывает
    разметку (ненулевой ответ она не замечает – проверено)."""

    def __init__(self, prog, stop: Stop):
        self.prog, self.stop = prog, stop

    def _check(self) -> None:
        if self.stop.wait():
            raise Stopped

    def stage(self, name: str) -> None:
        self._check()
        self.prog.stage(name)

    def update(self, done: float, total: float, what: str = "") -> int:
        self._check()
        return self.prog.update(done, total, what)

    def note(self, msg: str) -> None:
        self.prog.note(msg)


def ts(seconds: float, srt: bool = False) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}" if srt else f"{h:02}:{m:02}:{s:02}"


def stages(with_speakers: bool, clusters: int = -1) -> list[str]:
    if not with_speakers:
        return [STAGE_AUDIO, STAGE_TEXT]
    import speakers
    return [STAGE_AUDIO, STAGE_TEXT, *speakers.stages(clusters)]


def text_complete(path: Path) -> bool:
    """Есть .txt и распознавание не было прервано (последняя строка без пометки об остановке)."""
    try:
        with open(path, "rb") as f:  # только хвост: файл бывает большим, а окно спрашивает часто
            f.seek(max(0, f.seek(0, 2) - 4096))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return False
    lines = tail.rstrip("\n").splitlines()
    return not (lines and lines[-1].startswith(STOP_MARK))


def _fingerprint(recording: Path) -> dict:
    st = recording.stat()
    return {"media": recording.name, "size": st.st_size, "mtime": round(st.st_mtime, 3)}


class _Text:
    """Текст записи по мере распознавания: строки .txt и .srt, слова для ролей, сделанные куски."""

    def __init__(self):
        self.segments: list[Segment] = []
        self.next = 0  # первый ещё не распознанный кусок
        self.pos = 0.0  # до какой секунды записи распознано
        self.spans: list = []  # границы всех кусков записи

    def take(self, chunk) -> None:
        """Кусок целиком, одним присваиванием: Ctrl+C не оставит половину фраз куска при старом next."""
        new = [s for s in chunk.segments if s.text]
        self.segments, self.next, self.pos = self.segments + new, chunk.index + 1, chunk.end

    def words(self) -> list[dict]:
        return [{"start": w.start, "end": w.end, "word": w.text, **({"src": s.src} if s.src else {})}
                for s in self.segments for w in s.words]

    def files(self, mark: str = "") -> dict[str, str]:
        txt = [f"[{ts(s.start)}] {s.text}" for s in self.segments]
        srt = [f"{i}\n{ts(s.start, True)} --> {ts(s.end, True)}\n{s.text}\n" for i, s in enumerate(self.segments, 1)]
        if mark:
            txt.append(mark)
            srt.append(f"{len(srt) + 1}\n{ts(self.pos, True)} --> {ts(self.pos + 2, True)}\n{mark}\n")
        return {TEXT: "\n".join(txt) + "\n", SRT: "\n".join(srt)}

    def state(self, spans, fingerprint: dict, tag: str, lang: str, words: bool) -> dict:
        return {"version": PARTIAL_VERSION, **fingerprint, "tag": tag, "lang": lang, "words": words,
                "spans": spans, "next": self.next, "pos": self.pos,
                "segments": [[s.start, s.end, s.text, [[w.start, w.end, w.text] for w in s.words], s.src]
                             for s in self.segments]}

    @classmethod
    def restore(cls, state: dict) -> _Text:
        t = cls()
        t.segments = [Segment(a, b, text, [Word(*w) for w in ws], *src) for a, b, text, ws, *src in state["segments"]]
        t.next, t.pos = state["next"], state["pos"]
        return t


LIVE_EDGE = 0.5  # с: кусок считается прослушанным текстом на ходу, даже если тот начал или кончил чуть позже


def _heard(draft: live.Draft, lo: float, hi: float) -> bool:
    """Каждый источник записи прослушан текстом на ходу от lo до hi без перерыва."""
    return all(any(s == src and a - LIVE_EDGE <= lo and hi <= b + LIVE_EDGE for s, a, b in draft.covered)
               for src in {c[0] for c in draft.covered})


def _wav_seconds(wav: Path) -> float:
    import soundfile as sf

    try:
        return float(sf.info(str(wav)).duration)
    except (OSError, RuntimeError):
        return 0.0


def _from_live(draft: live.Draft, out: Outcome):
    """Для transcribe(ready=...): фразы текста на ходу вместо распознавания куска, если каждый
    источник записи прослушал его целиком. Фраза относится к куску, в чью «территорию» (кусок
    и половины пауз вокруг) попадает её середина: фразы в паузах распознавания не теряются."""

    def ready(spans: list[tuple[float, float]], i: int) -> list[Segment] | None:
        lo, hi = spans[i]
        if not _heard(draft, lo, hi):
            return None
        left = (spans[i - 1][1] + lo) / 2 if i else float("-inf")
        right = (hi + spans[i + 1][0]) / 2 if i + 1 < len(spans) else float("inf")
        out.from_live += 1
        return [Segment(p.start, p.end, p.text, [Word(*w) for w in p.words], p.src)
                for p in sorted(draft.phrases, key=lambda p: p.start) if left <= (p.start + p.end) / 2 < right]

    return ready


def _progress(recording: Path, stage_names: list[str]):
    from progress import Progress

    return Progress(recording, stage_names)


def _me(named_only: bool = False) -> str:
    """Имя пользователя для его реплик с микрофона; не назвался – «Я» (named_only: тогда пусто)."""
    try:
        name = places.me() or ""
    except SoykaError:
        name = ""
    return name if name or named_only else places.word("Я", "Me")


class Runner:
    """progress(запись, этапы) -> объект с методами stage/update/note/finish/stopped/fail
    (progress.Progress для терминала, своё у окна)."""

    def __init__(self, opts: Options, progress: Callable | None = None, models_dir: Path | None = None,
                 runs: Path | None | bool = True):
        """models_dir и runs по умолчанию – из places.py; runs=None – журнал не писать."""
        self.opts = opts
        self.tag = results.tag(opts.asr, opts.model)
        if not opts.threads:
            from asr.devices import cpu_threads

            opts.threads = cpu_threads()
        self.progress = progress or _progress
        self.models_dir = models_dir or places.models()  # берётся при создании: смена настроек – новый Runner
        self.runs = places.runs() if runs is True else (runs or None)
        self.model: asr.Backend | None = None
        self.roles_ready = False  # модели разметки голосов скачаны
        self._shares: dict = {}  # live_share: (файл, mtime, размер, длина) -> доля

    def result(self, job: Job) -> Result:
        return Result.of(job.recording, self.tag)

    def speakers(self, job: Job) -> bool:
        return self.opts.speakers if job.speakers is None else job.speakers

    def live_draft(self, job: Job) -> live.Draft | None:
        """Текст на ходу этой записи, если его можно взять вместо распознавания: та же модель,
        не «Заново»."""
        if job.restart or self.opts.force or self.tag not in live.MODELS:
            return None
        d = live.load(job.recording)
        return d if d and d.covered else None

    def live_share(self, job: Job, duration: float | None) -> float:
        """Какая доля записи длиной duration уже прослушана текстом на ходу (для оценки времени).
        .live.json бывает в мегабайты: прочитанное помнится, пока файл не изменится."""
        if job.restart or self.opts.force or self.tag not in live.MODELS or not duration:
            return 0.0
        p = live.data_path(job.recording)
        try:
            st = p.stat()
        except OSError:
            return 0.0
        key = (str(p), st.st_mtime, st.st_size, duration)
        if key not in self._shares:
            d = live.load(job.recording)
            share = 0.0
            if d and d.covered:
                srcs = {c[0] for c in d.covered}
                per = [sum(max(0.0, min(b, duration) - max(a, 0.0)) for s, a, b in d.covered if s == src) for src in srcs]
                share = min(1.0, min(per) / duration)
            self._shares = {k: v for k, v in self._shares.items() if k[0] != str(p)}
            self._shares[key] = share
        return self._shares[key]

    def done(self, job: Job) -> bool:
        """Готово то, что просили: текст и, если нужно, роли."""
        res = self.result(job)
        if not text_complete(res.path(TEXT)):
            return False
        if not self.speakers(job):
            return True
        return res.path(SPEAKERS).exists()

    def resumable(self, job: Job) -> tuple[dict | None, str]:
        """(сохранённое место остановки, почему продолжить нельзя). Для окна: «на паузе, 00:12:30»."""
        p = self.result(job).path(PARTIAL)
        if not p.exists() or job.restart or self.opts.force:
            return None, ""
        try:
            state = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, "файл места остановки не читается"
        if state.get("version") != PARTIAL_VERSION:
            return None, "место остановки записано другой версией soyka"
        if {k: state.get(k) for k in ("media", "size", "mtime")} != _fingerprint(job.recording):
            return None, "файл записи изменился после остановки"
        if state.get("lang") != self.opts.lang and not asr.backend_class(self.opts.asr).language_free:
            return None, f"язык был «{state.get('lang')}», теперь «{self.opts.lang}»"
        if self.speakers(job) and not state.get("words"):
            return None, "текст распознан без времени слов, а оно нужно для ролей"
        try:
            _Text.restore(state)
            if not 0 <= state["next"] <= len(state["spans"]):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return None, "файл места остановки повреждён"
        return state, ""

    def load(self, with_speakers: bool | None = None) -> asr.Backend:
        """Загрузить модель (один раз на очередь). Ошибки устройства и языка – до скачивания.
        Модели ролей скачиваются тут же, до распознавания: без интернета это выяснится сразу,
        а не после текста, и время скачивания не попадёт в замер ролей."""
        from asr.devices import full_speed, pin

        o = self.opts
        full_speed()  # распознаёт этот же поток (run)
        pin(o.threads)  # перед каждой записью: текст на ходу и правки ставят своё
        if self.model is None:
            self.model = asr.create(o.asr, device=o.device, models_dir=self.models_dir, model=o.model,
                                    lang=o.lang, threads=o.threads)
        if (o.speakers if with_speakers is None else with_speakers) and not self.roles_ready:
            import speakers

            speakers.seg_model(self.models_dir)
            speakers.emb_model(self.models_dir)
            self.roles_ready = True
        return self.model

    def run(self, job: Job, stop: Stop | None = None) -> Outcome:
        res = self.result(job)
        if not self.opts.force and not job.restart and self.done(job):
            return Outcome(res, skipped=True)
        model = self.load(self.speakers(job))
        stop = stop or Stop()
        prog = self.progress(job.recording, stages(self.speakers(job), job.clusters))
        try:
            out, interrupted = self._run(model, job, res, prog, stop)
        except BaseException as e:
            prog.fail(e)
            raise
        if out.stopped:
            prog.stopped(out.stopped)
        else:
            prog.finish()
        if interrupted:  # Ctrl+C в терминале: место сохранено, очередь дальше не идёт
            raise interrupted
        return out

    def _run(self, model: asr.Backend, job: Job, res: Result, prog, stop: Stop):
        """-> (итог, KeyboardInterrupt, если текст прервали из терминала)."""
        o = self.opts
        with_speakers = self.speakers(job)
        out = Outcome(res)
        had = text_complete(res.path(TEXT))  # полный результат прошлого прогона: заменяется только полным
        state, why = self.resumable(job)
        if why:
            prog.note(f"  Продолжить с места остановки нельзя ({why}), распознаю сначала")
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "audio.wav"
            prog.stage(STAGE_AUDIO)
            tracks = audio.tracks(job.recording) if with_speakers else {}  # запись диктофона с двух источников
            split = None
            try:
                audio.to_wav(job.recording, wav, tracks.get("mix"), cancel=lambda: stop.requested)
                if tracks:
                    mic, sys_ = Path(tmp) / "mic.wav", Path(tmp) / "sys.wav"
                    audio.to_wav(job.recording, mic, tracks["mic"], cancel=lambda: stop.requested)
                    audio.to_wav(job.recording, sys_, tracks["sys"], cancel=lambda: stop.requested)
                    split = (mic, sys_, _me())
            except audio.Cancelled:  # прежнее место остановки, если было, цело
                out.stopped = NOT_STARTED
                return out, None
            if hasattr(prog, "wave"):  # окну; командной строке рисунок не нужен
                prog.wave(audio.shape(wav))
            prog.stage(STAGE_TEXT)
            t_text = time.time()  # без извлечения звука: время самого распознавания
            text, interrupted = self._text(model, wav, job, res, prog, stop, out, state, had)
            out.text_sec = time.time() - t_text
            if out.stopped:
                return out, interrupted
            hold = had and with_speakers  # новый текст ляжет поверх прежнего вместе с ролями
            if not hold:
                self._write(res, text.files())
            took = f", из текста на ходу кусков {out.from_live} из {len(text.spans)}" if out.from_live else ""
            prog.note(f"  Текст ({model.label}, {model.device}) за {out.text_sec:.0f} с{took} -> {res.path(TEXT)}")
            if with_speakers:
                # до конца ролей место остановки хранит весь текст со временем слов: «Стоп» на ролях
                # не заставит распознавать текст заново. Не при --force поверх готового результата.
                keep = not (had and o.force)
                if keep:
                    st = text.state(text.spans, _fingerprint(job.recording), self.tag, o.lang, True)
                    results.prepared(res.path(PARTIAL)).write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
                try:
                    roles = self._roles(model, job, res, wav, text.words(), _Watch(prog, stop), out, split)
                except Stopped:
                    out.stopped = ("на ролях: текст готов, при следующем запуске посчитаются только роли"
                                   if keep else "на ролях: прежний полный результат не тронут, новый отброшен")
                    return out, None
                self._write(res, {**text.files(), **roles} if hold else roles)
                results.drop_legacy(res)
            res.path(PARTIAL).unlink(missing_ok=True)
        self._log(out, job)
        return out, None

    @staticmethod
    def _write(res: Result, files: dict[str, str]) -> None:
        for kind, content in files.items():
            results.prepared(res.path(kind)).write_text(content, encoding="utf-8")

    def _text(self, model, wav: Path, job: Job, res: Result, prog, stop: Stop, out: Outcome, state: dict | None,
              had: bool) -> tuple[_Text, KeyboardInterrupt | None]:
        o = self.opts
        with_speakers = self.speakers(job)
        text = _Text.restore(state) if state else _Text()
        broke, interrupted, tr = False, None, None
        draft = self.live_draft(job)
        ready = _from_live(draft, out) if draft else None
        spans = state["spans"] if state else None
        if draft and spans is None:  # прослушано целиком: искать речь по всей записи незачем (~1,5 мин на час)
            total = _wav_seconds(wav)
            if total and _heard(draft, 0.0, total):
                spans = [(0.0, total)]

        def tick(frac: float) -> None:
            if stop.wait():
                raise Stopped
            prog.update(0, 1, f"поиск речи {frac:.0%}")

        try:
            tr = model.transcribe(wav, o.lang, words=with_speakers, spans=spans, first=text.next, ready=ready, tick=tick)
            out.audio_sec = tr.duration
            if spans is None:  # поиск речи позади: дальше – по времени записи
                prog.update(0, tr.duration, f"{ts(0)} / {ts(tr.duration)}")
            if state:
                out.resumed_from = text.pos
                if text.next < len(tr.spans):
                    prog.note(f"  Продолжаю с {ts(text.pos)} (кусок {text.next + 1} из {len(tr.spans)})")
                else:
                    prog.note("  Текст уже распознан до конца, остались роли")
            while text.next < len(tr.spans):  # «Стоп» во время последнего куска – уже не остановка
                if stop.wait():
                    broke = True
                    break
                chunk = next(tr.chunks, None)
                if chunk is None:
                    break
                text.take(chunk)
                prog.update(chunk.end, tr.duration, f"{ts(chunk.end)} / {ts(tr.duration)}")
        except Stopped:
            out.stopped = NOT_STARTED
            return text, None
        except KeyboardInterrupt as e:
            interrupted = e
        if interrupted and tr is None:  # ещё до первого куска (чтение звука, поиск речи): сохранять нечего
            out.stopped = NOT_STARTED
            return text, interrupted
        if broke or interrupted:
            where = f"на {ts(text.pos)} из {ts(tr.duration)}"
            if had:
                out.stopped = f"{where}, прежний полный результат не тронут"
            else:
                self._write(res, text.files(f"{STOP_MARK}{ts(text.pos)}: дальше запись пока не распознана]"))
                st = text.state(tr.spans, _fingerprint(job.recording), self.tag, o.lang, with_speakers)
                results.prepared(res.path(PARTIAL)).write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
                out.stopped = f"{where}: распознанное сохранено, следующий запуск продолжит с этого места"
        text.spans = tr.spans
        return text, interrupted

    def _roles(self, model, job: Job, res: Result, wav: Path, words: list, prog, out: Outcome,
               split: tuple[Path, Path, str] | None = None) -> dict[str, str]:
        """-> {вид файла: содержимое} ролей. Файлы результата не пишет; запись с двух
        источников (split) пополняет профиль голоса пользователя, если он назвал себя."""
        if not words:  # речи нет: пометка, чтобы запись считалась готовой и не распознавалась каждый раз
            return {SPEAKERS: f"# {res.base}\n\n{NO_SPEECH}\n"}
        import speakers

        o = self.opts
        t1 = time.time()
        draft = None if job.restart else live.load(job.recording)  # имена участников с текста на ходу
        hints = draft.hints() if draft else []
        r = speakers.run(wav, words, job.names, res.base, o.threads, job.clusters, o.threshold,
                         media=job.recording.name, voice_sim=o.voice_sim,
                         params={"asr": model.name, "model": model.model, "device": model.device,
                                 "names_given": bool(job.names), "text_sec": round(out.text_sec)},
                         progress=prog, stem=res.base, models_dir=self.models_dir, people=job.people,
                         split=split, hints=hints)
        if split and r.get("me_emb") is not None and _me(named_only=True):  # потом узнавать и по голосу
            prog.note(f"  Голос {split[2]} с микрофона: {people.learn(split[2], r['me_emb'])[1]}")
        for name, emb in (r.get("learn") or {}).items():  # назван на ходу: узнавать и в следующих записях
            prog.note(f"  Голос {name} (назван на ходу): {people.learn(name, emb)[1]}")
        out.roles_sec, out.people, out.named = time.time() - t1, r["n"], r["named"]
        by_voice = f", по голосу узнаны: {', '.join(r['named'].values())}" if r["named"] else ""
        prog.note(f"  Роли за {out.roles_sec:.0f} с, людей {r['n']}{by_voice} -> {res.path(SPEAKERS)}")
        prog.note("  Правки: кнопка «Открыть» у записи в окне программы (soyka.bat)")
        # .auto.json – нетронутый автоматический результат: с ним bench_quality.py сравнивает правки оператора
        return {SPEAKERS: r["txt"], AUTO: json.dumps(r["data"], ensure_ascii=False)}

    def _log(self, out: Outcome, job: Job) -> None:
        """Строка в журнал прогонов этой машины: по нему окно оценивает время следующего прогона.
        Только числа, без имён записей. Остановленные и продолженные прогоны не пишутся: их время
        не говорит о скорости."""
        if self.runs is not None and not out.stopped and out.audio_sec:
            totals.add(out.audio_sec, self.runs.with_name(places.recognized().name))
        if self.runs is None or out.stopped or out.resumed_from is not None or out.from_live or not out.audio_sec:
            return
        m = self.model
        rec = {"date": datetime.now().isoformat(timespec="seconds"), "asr": m.name, "model": m.model,
               "device": m.device, "threads": self.opts.threads, "audio_sec": round(out.audio_sec, 1),
               "text_sec": round(out.text_sec, 1),
               "roles_sec": None if out.roles_sec is None else round(out.roles_sec, 1)}
        if out.roles_sec is not None:
            rec["clusters"] = job.clusters  # один участник – роли во много раз быстрее
        try:
            self.runs.parent.mkdir(parents=True, exist_ok=True)
            with open(self.runs, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass  # журнал – подсказка для оценки времени, без него расшифровка не должна падать
