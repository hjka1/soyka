"""Прогон одной записи: звук -> текст -> роли и интонация -> файлы рядом с записью -> журнал.

Командная строка (transcribe.py) и окно – два адаптера этого модуля. Они собирают Options
(общее на очередь: модель, устройство, язык, роли) и Job (своё у каждой записи: участники)
и вызывают Runner.run. Модель загружается один раз на очередь.

Остановка – Stop.now(): текст, распознанный до этого места, сохраняется с пометкой, где
остановлено (такая запись не считается готовой и при следующем прогоне делается заново);
если текст уже готов, прерываются роли. Полный результат прошлого прогона (--force) обрывком
не затирается. «Остановить после текущей» – дело очереди, не прогона.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import asr
import results
from results import AUTO, PAGE, PROSODY, SPEAKERS, SRT, TEXT, Result

MEDIA_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4a", ".mp3", ".wav", ".ogg", ".flac", ".aac"}
MODELS_DIR = Path(__file__).resolve().parent / "models"
RUNS = Path(__file__).resolve().parent / "calibration" / "runs.jsonl"
STAGE_AUDIO = "Подготовка аудио"
STAGE_TEXT = "Текст"
STOP_MARK = "[остановлено на "  # начало последней строки .txt, если распознавание прервали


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
    force: bool = False  # делать заново, даже если результат уже есть


@dataclass
class Job:
    """Одна запись очереди и то, что у неё своё."""
    recording: Path
    clusters: int = -1  # число участников, -1 – определить само
    names: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    result: Result
    skipped: bool = False  # уже было готово
    stopped: str = ""  # где остановили кнопкой «Стоп»; пусто – дошло до конца
    people: int | None = None
    named: dict = field(default_factory=dict)  # номер говорящего -> имя, узнанное по голосу
    audio_sec: float = 0.0
    text_sec: float = 0.0
    roles_sec: float | None = None


class Stop:
    """Кнопка «Стоп сейчас». now() можно звать из другого потока (окно)."""

    def __init__(self):
        self._event = threading.Event()

    def now(self) -> None:
        self._event.set()

    @property
    def requested(self) -> bool:
        return self._event.is_set()


class Stopped(Exception):
    """Остановлено кнопкой во время ролей."""


class _Watch:
    """Прогресс для ролей, который проверяет «Стоп». Исключение из обратного вызова sherpa-onnx
    прерывает разметку голосов (ненулевой ответ она не замечает – проверено)."""

    def __init__(self, prog, stop: Stop):
        self.prog, self.stop = prog, stop

    def _check(self) -> None:
        if self.stop.requested:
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


def extract_audio(src: Path, dst: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)],
        check=True,
    )


def stages(with_speakers: bool, clusters: int = -1) -> list[str]:
    if not with_speakers:
        return [STAGE_AUDIO, STAGE_TEXT]
    import speakers
    roles = [s for s in speakers.STAGES if clusters < 0 or s != speakers.STAGE_MERGE]
    return [STAGE_AUDIO, STAGE_TEXT, *roles]


def text_complete(path: Path) -> bool:
    """Есть .txt и распознавание не было прервано (последняя строка без пометки об остановке)."""
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8").rstrip("\n").splitlines()
    return not (lines and lines[-1].startswith(STOP_MARK))


def _progress(recording: Path, stage_names: list[str]):
    from progress import Progress

    return Progress(recording, stage_names)


class Runner:
    """progress(запись, этапы) -> объект с методами stage/update/note/finish/stopped/fail
    (progress.Progress для терминала, своё у окна)."""

    def __init__(self, opts: Options, progress: Callable | None = None, models_dir: Path = MODELS_DIR,
                 runs: Path | None = RUNS):
        self.opts = opts
        self.tag = results.tag(opts.asr, opts.model)
        if not opts.threads:
            from asr.devices import cpu_threads

            opts.threads = cpu_threads()
        self.progress = progress or _progress
        self.models_dir = models_dir
        self.runs = runs
        self.model: asr.Backend | None = None

    def result(self, job: Job) -> Result:
        return Result.of(job.recording, self.tag)

    def done(self, job: Job) -> bool:
        res = self.result(job)
        return text_complete(res.path(TEXT)) and (not self.opts.speakers or res.path(SPEAKERS).exists())

    def load(self) -> asr.Backend:
        """Загрузить модель (один раз на очередь). Ошибки устройства и языка – до скачивания."""
        if self.model is None:
            o = self.opts
            self.model = asr.create(o.asr, device=o.device, models_dir=self.models_dir, model=o.model,
                                    lang=o.lang, threads=o.threads)
        return self.model

    def run(self, job: Job, stop: Stop | None = None) -> Outcome:
        res = self.result(job)
        if not self.opts.force and self.done(job):
            return Outcome(res, skipped=True)
        model = self.load()
        stop = stop or Stop()
        prog = self.progress(job.recording, stages(self.opts.speakers, job.clusters))
        try:
            out, interrupted = self._run(model, job, res, prog, stop)
        except BaseException as e:
            prog.fail(e)
            raise
        if out.stopped:
            prog.stopped(out.stopped)
        else:
            prog.finish()
        if interrupted:  # Ctrl+C в терминале: текст сохранён, очередь дальше не идёт
            raise interrupted
        return out

    def _run(self, model: asr.Backend, job: Job, res: Result, prog, stop: Stop):
        """-> (итог, KeyboardInterrupt, если текст прервали из терминала).

        Полный результат этой модели (повторный прогон, --force) заменяется только полным:
        при остановке остаётся прежний, обрывок не пишется поверх."""
        o = self.opts
        out = Outcome(res)
        had = text_complete(res.path(TEXT))
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "audio.wav"
            prog.stage(STAGE_AUDIO)
            extract_audio(job.recording, wav)
            prog.stage(STAGE_TEXT)
            t_text = time.time()  # без извлечения звука: время самого распознавания
            text, words, interrupted = self._text(model, wav, prog, stop, out)
            out.text_sec = time.time() - t_text
            if out.stopped:
                if had:
                    out.stopped += ", прежний полный результат не тронут"
                else:
                    self._write(res, text)
                    out.stopped += ", текст до этого места сохранён"
                return out, interrupted
            hold = had and o.speakers  # новый текст ляжет поверх прежнего вместе с ролями
            if not hold:
                self._write(res, text)
            prog.note(f"  Текст ({model.label}, {model.device}) за {out.text_sec:.0f} с -> {res.path(TEXT)}")
            if o.speakers:
                try:
                    roles = self._roles(model, job, res, wav, words, _Watch(prog, stop), out)
                except Stopped:
                    out.stopped = ("на ролях: прежний полный результат не тронут, новый отброшен" if hold
                                   else "на ролях: текст сохранён, роли и интонация не посчитаны")
                    return out, None
                self._write(res, {**text, **roles} if hold else roles)
        self._log(out)
        return out, None

    @staticmethod
    def _write(res: Result, files: dict[str, str]) -> None:
        for kind, content in files.items():
            res.path(kind).write_text(content, encoding="utf-8")

    def _text(self, model, wav: Path, prog, stop: Stop, out: Outcome):
        """-> ({вид файла: содержимое}, слова, KeyboardInterrupt или None). Файлы не пишет."""
        segments, duration = model.transcribe(wav, self.opts.lang, words=self.opts.speakers)
        out.audio_sec = duration
        txt, srt, words, pos, broke, interrupted = [], [], [], 0.0, False, None
        try:
            for seg in segments:
                if stop.requested:
                    broke = True
                    break
                if not seg.text:
                    continue
                txt.append(f"[{ts(seg.start)}] {seg.text}")
                srt.append(f"{len(srt) + 1}\n{ts(seg.start, True)} --> {ts(seg.end, True)}\n{seg.text}\n")
                words += [{"start": w.start, "end": w.end, "word": w.text} for w in seg.words]
                pos = seg.end
                prog.update(seg.end, duration, f"{ts(seg.end)} / {ts(duration)}")
        except KeyboardInterrupt as e:
            interrupted = e
        if broke or interrupted:
            out.stopped = f"на {ts(pos)} из {ts(duration)}"
            mark = f"{STOP_MARK}{ts(pos)}: дальше запись не распознана]"
            txt.append(mark)
            srt.append(f"{len(srt) + 1}\n{ts(pos, True)} --> {ts(pos + 2, True)}\n{mark}\n")
        return {TEXT: "\n".join(txt) + "\n", SRT: "\n".join(srt)}, words, interrupted

    def _roles(self, model, job: Job, res: Result, wav: Path, words: list, prog, out: Outcome) -> dict[str, str]:
        """-> {вид файла: содержимое} ролей и интонации. Файлы не пишет."""
        if not words:  # речи нет: пометка, чтобы запись считалась готовой и не распознавалась каждый раз
            return {SPEAKERS: f"# {res.base}\n\nРечи не найдено.\n"}
        import speakers

        o = self.opts
        t1 = time.time()
        r = speakers.run(wav, words, job.names, res.base, o.threads, job.clusters, o.threshold,
                         media=job.recording.name, voice_sim=o.voice_sim,
                         params={"asr": model.name, "model": model.model, "device": model.device,
                                 "names_given": bool(job.names), "text_sec": round(out.text_sec)},
                         progress=prog, stem=res.base)
        out.roles_sec, out.people, out.named = time.time() - t1, r["n"], r["named"]
        by_voice = f", по голосу узнаны: {', '.join(r['named'].values())}" if r["named"] else ""
        prog.note(f"  Роли за {out.roles_sec:.0f} с, людей {r['n']}{by_voice} -> {res.path(SPEAKERS)}")
        prog.note(f"  Правки оператора: открой {res.path(PAGE).name}, сохрани .review.json, "
                  f"перетащи его на apply_review.bat")
        # .auto.json – нетронутый автоматический результат: с ним bench_quality.py сравнивает правки оператора
        return {SPEAKERS: r["txt"], PROSODY: r["md"], PAGE: r["html"], AUTO: json.dumps(r["data"], ensure_ascii=False)}

    def _log(self, out: Outcome) -> None:
        """Строка в журнал прогонов этой машины: по нему окно оценивает время следующего прогона.
        Только числа, без имён записей; прерванные прогоны не пишутся."""
        if self.runs is None or out.stopped or not out.audio_sec:
            return
        m = self.model
        rec = {"date": datetime.now().isoformat(timespec="seconds"), "asr": m.name, "model": m.model,
               "device": m.device, "threads": self.opts.threads, "audio_sec": round(out.audio_sec, 1),
               "text_sec": round(out.text_sec, 1),
               "roles_sec": None if out.roles_sec is None else round(out.roles_sec, 1)}
        try:
            self.runs.parent.mkdir(exist_ok=True)
            with open(self.runs, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass  # журнал – подсказка для оценки времени, без него расшифровка не должна падать
