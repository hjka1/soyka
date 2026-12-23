"""Текст на ходу: звук диктофона -> фразы, пока идёт запись. Модель – обычная (не потоковая) GigaAM.

Каждый источник (микрофон, звук компьютера) режется на фразы своим детектором речи (Silero VAD):
- пока человек говорит, начатая фраза распознаётся заново примерно раз в секунду – «черновик»,
  он виден серым и может меняться;
- на паузе (или через MAX_PHRASE секунд) фраза распознаётся последний раз и закрепляется.
Подписи – по источнику: микрофон – пользователь («Я» или его имя), звук компьютера – «Собеседники»;
с моделью голосов (live_voices.py) – по голосу: в созвоне собеседники в звуке компьютера, в комнате –
все в микрофоне («Анна», «Спикер 2»), панель участников в окне правит имена на ходу.
Без наушников микрофон слышит динамики: фраза микрофона, повторяющая сказанное в звуке компьютера
в то же время, – эхо, она выбрасывается. Поэтому фразы микрофона закрепляются с небольшой задержкой:
ждут, пока звук компьютера закончит свою.

Всё тяжёлое – в одном своём потоке: диктофон только кладёт куски звука в очередь (feed). Закреплённые
фразы сразу дописываются в черновой текст (<запись>.live.txt), при закрытии он пересобирается по времени.
Рядом при закрытии пишется <запись>.live.json: фразы со временем каждого слова и куски записи, которые
текст на ходу прослушал целиком (covered), – очередь берёт его вместо повторного распознавания.
"""
from __future__ import annotations

import difflib
import json
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

import results

SR_IN = 48000  # диктофон
SR = 16000  # модель и детектор речи
MAX_PHRASE = 12.0  # с: дольше фраза режется (черновик длинной фразы распознаётся дольше секунды)
MIN_SILENCE = 0.5  # с: пауза, после которой фраза закрепляется
PAD = 0.2  # с: поля вокруг фразы для распознавания
PARTIAL_EVERY = 1.0  # с: как часто переспрашивать начатую фразу (не чаще, чем 1,5 её распознавания)
MIN_PARTIAL = 0.6  # с: черновик – когда речи набралось хоть столько
KEEP = 40.0  # с: сколько звука держать на источник (фраза + поля)
ECHO_SHARE = 0.6  # доля слов фразы микрофона, найденных в звуке компьютера того же времени: эхо
ECHO_WAIT = 3.0  # с: дольше фраза микрофона не ждёт фразу звука компьютера
MAX_BACKLOG = 600  # кусков по 100 мс в очереди (~30 с звука двух источников): больше – не успевает
LAGGING = "Текст на ходу не успевает за записью и выключен, запись продолжается"
VERSION = 1
# Модель текста на ходу – GigaAM v4 RNN-T: быстрая, а Whisper на процессоре не успевает. Она есть на двух движках,
# берётся первый скачанный. Всегда на процессоре: на коротких фразах он быстрее встроенной видеокарты (Iris Xe:
# фраза 1 с – 0,06 и 0,45 с, 6 с – 0,30 и 0,4–0,75 с; прежний движок – 0,25 и 0,33 с, замер 2026-12-22).
# Готовой записи подходит текст любого из двух: модель одна, расходятся около 1% слов.
MODELS = ("gigaam-v4-rnnt-cpp", "gigaam-v4-rnnt")


def hms(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def draft_path(recording: Path) -> Path:
    """Черновой текст: <папка записи>/служебные/встреча.live.txt (см. results.py)."""
    return results.recording_file(recording, results.LIVE_TEXT)


def data_path(recording: Path) -> Path:
    """Текст на ходу со временем слов: <папка записи>/служебные/встреча.live.json."""
    return results.recording_file(recording, results.LIVE_DATA)


class Resampler:
    """48 кГц -> 16 кГц кусками: фильтр (окно Хэмминга, срез 7,2 кГц) и каждый третий отсчёт,
    хвост фильтра и фаза переходят от куска к куску – стыков нет."""

    def __init__(self, taps: int = 97):
        n = np.arange(taps) - (taps - 1) / 2
        cut = 7200 / SR_IN
        h = 2 * cut * np.sinc(2 * cut * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.tail = np.zeros(taps - 1, dtype=np.float32)
        self.phase = 0

    def __call__(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self.tail, np.asarray(x, dtype=np.float32)])
        y = np.convolve(buf, self.h, "valid")
        self.tail = buf[len(buf) - len(self.tail):]
        out = y[self.phase::3]
        self.phase = (self.phase - len(y)) % 3
        return out.astype(np.float32)


Words = list[tuple[float, float, str]]  # (начало, конец, слово) в с от начала записи; слово с пробелом впереди


@dataclass
class Phrase:
    src: str
    start: float  # с от начала записи
    end: float
    text: str
    who: str
    words: Words = field(default_factory=list)
    voice: int | None = None  # участник по голосу (live_voices); None – по источнику
    emb: np.ndarray | None = field(default=None, repr=False, compare=False)  # отпечаток голоса, не хранится


@dataclass
class Draft:
    """Итог сеансов текста на ходу одной записи (их несколько, если переключатель выключали и включали)."""
    phrases: list[Phrase] = field(default_factory=list)
    covered: list[tuple[str, float, float]] = field(default_factory=list)  # (источник, с, по) – прослушано целиком
    voices: dict = field(default_factory=dict)  # номер участника -> {"name", "user", "me"} (Voices.table)
    model: str = MODELS[0]

    def to_json(self) -> dict:
        return {"version": VERSION, "model": self.model,
                "covered": [[src, round(a, 3), round(b, 3)] for src, a, b in sorted(self.covered, key=lambda c: c[1])],
                "voices": self.voices,
                "phrases": [{"src": p.src, "start": round(p.start, 3), "end": round(p.end, 3), "text": p.text,
                             "voice": p.voice,
                             "words": [{"s": round(a, 3), "e": round(b, 3), "w": w} for a, b, w in p.words]}
                            for p in sorted(self.phrases, key=lambda p: p.start)]}

    def hints(self) -> list[tuple[float, float, str, bool]]:
        """Фразы участников с настоящими именами: (с, по, имя, имя дал пользователь) – подсказки
        разметке голосов после «Стоп»."""
        out = []
        for p in self.phrases:
            if p.voice == 0:  # пользователь созвона: всё с микрофона, его знает и разметка (split)
                continue
            v = self.voices.get(str(p.voice)) if p.voice is not None else None
            if v and v.get("name"):
                out.append((p.start, p.end, v["name"], bool(v.get("user"))))
        return out


def fingerprint(recording: Path) -> dict | None:
    try:
        st = recording.stat()
    except OSError:
        return None
    return {"size": st.st_size, "mtime": round(st.st_mtime, 3)}


def stamp(recording: Path) -> None:
    """Записать в .live.json, к какому файлу записи он относится (после сохранения записи): потом
    текст не возьмётся для другого файла с тем же именем или изменённой записи."""
    p = data_path(recording)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        d["media"] = fingerprint(recording)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except (OSError, ValueError):
        pass


def load(recording: Path) -> Draft | None:
    """<запись>.live.json -> Draft; нет файла, другая версия или модель, другой файл записи, испорчен – None."""
    try:
        d = json.loads(data_path(recording).read_text(encoding="utf-8"))
        if d.get("version") != VERSION or d.get("model") not in MODELS:
            return None
        if d.get("media") is None or d["media"] != fingerprint(recording):
            return None
        voices = d.get("voices") or {}
        return Draft([Phrase(p["src"], p["start"], p["end"], p["text"], "",
                             [(w["s"], w["e"], w["w"]) for w in p["words"]], p.get("voice")) for p in d["phrases"]],
                     [(c[0], float(c[1]), float(c[2])) for c in d["covered"]],
                     voices if isinstance(voices, dict) else {}, d["model"])
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def is_echo(mic: Phrase, others: list[Phrase]) -> bool:
    """Фраза микрофона повторяет звук компьютера того же времени (динамики без наушников)."""
    near = [p for p in others if p.start < mic.end + 1.0 and p.end > mic.start - 1.0]
    a, b = _words(mic.text), [w for p in near for w in _words(p.text)]
    if not a or not b:
        return False
    found = sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return found / len(a) >= ECHO_SHARE


class _Source:
    """Звук одного источника в 16 кГц: детектор речи, начатая фраза, хвост звука для распознавания."""

    def __init__(self, name: str, vad_model: Path, t0: float):
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(vad_model)
        cfg.silero_vad.min_silence_duration = MIN_SILENCE
        cfg.silero_vad.min_speech_duration = 0.15
        cfg.silero_vad.max_speech_duration = MAX_PHRASE
        cfg.sample_rate = SR
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=MAX_PHRASE * 3)
        self.win = cfg.silero_vad.window_size
        self.name, self.t0 = name, t0  # t0 – где в записи первый отсчёт этого источника
        self.resample = Resampler()
        self.pending = np.zeros(0, dtype=np.float32)  # меньше окна детектора
        self.audio = np.zeros(0, dtype=np.float32)
        self.base = 0  # номер отсчёта audio[0] от начала источника
        self.fed = 0  # сколько отсчётов отдано детектору
        self.speech_from: int | None = None  # где примерно началась начатая фраза
        self.closed_to = 0  # конец последней закреплённой фразы
        self.kept_to = 0  # до куда фразы распознаны и сохранены (или ждут проверки на эхо)
        self.next_partial = 0.0
        self.partial = ""

    def t(self, sample: int) -> float:
        return self.t0 + sample / SR

    def clip(self, lo: int, hi: int) -> np.ndarray:
        lo, hi = max(lo, self.base), min(hi, self.base + len(self.audio))
        return self.audio[lo - self.base:hi - self.base] if hi > lo else np.zeros(0, dtype=np.float32)

    def push(self, x16: np.ndarray) -> list[tuple[int, int]]:
        """Звук -> закончившиеся фразы [(начало, конец)] в отсчётах источника."""
        self.audio = np.concatenate([self.audio, x16])
        extra = len(self.audio) - int(KEEP * SR)
        if extra > 0:
            self.audio, self.base = self.audio[extra:], self.base + extra
        self.pending = np.concatenate([self.pending, x16])
        done = []
        while len(self.pending) >= self.win:
            self.vad.accept_waveform(self.pending[:self.win])
            self.pending, self.fed = self.pending[self.win:], self.fed + self.win
            done += self._drain()
            if self.vad.is_speech_detected():
                if self.speech_from is None:  # детектор замечает речь с опозданием: начало – раньше
                    self.speech_from = max(self.closed_to, self.fed - int(0.6 * SR))
            else:
                self.speech_from = None
        return done

    def flush(self) -> list[tuple[int, int]]:
        self.vad.flush()
        return self._drain()

    def _drain(self) -> list[tuple[int, int]]:
        out = []
        while not self.vad.empty():
            seg = self.vad.front
            out.append((seg.start, seg.start + len(seg.samples)))
            self.vad.pop()
        if out:
            self.closed_to = out[-1][1]
            self.speech_from = None if not self.vad.is_speech_detected() else self.closed_to
        return out


class Live:
    """Сеанс текста на ходу. feed() – из потока диктофона, события – emit(dict) из своего потока:
    {"type": "live", "kind": "partial", "src", "who", "start", "text"} – черновик (пустой text – убрать);
    {"type": "live", "kind": "final", "src", "who", "start", "end", "text"} – закреплённая фраза."""

    def __init__(self, recognize: Callable[[np.ndarray, bool], tuple[str, Words]], vad_model: Path,
                 who: dict[str, str], emit: Callable[[dict], None], out: Path | None = None, labels: bool = True,
                 prior: Draft | None = None, voices=None, embed: Callable[[np.ndarray], np.ndarray | None] | None = None,
                 model: str = MODELS[0]):
        """recognize(звук 16 кГц, нужно ли время слов) -> (текст, слова со временем от начала звука);
        out – запись: рядом пишутся <запись>.live.txt и .live.json;
        prior – прошлые сеансы той же записи (текст на ходу выключали и включили снова);
        voices (live_voices.Voices) и embed (звук фразы -> отпечаток) – подписи по голосу. labels – пишутся
        оба источника (созвон): по голосу размечается только звук компьютера, микрофон – пользователь."""
        self.recognize, self.vad_model, self.who, self.emit = recognize, vad_model, who, emit
        self.out = out
        self.model = model  # чем распознаёт recognize: пишется в .live.json
        self.voices = voices if embed is not None else None
        self.embed = embed
        if self.voices is not None and labels:
            self.voices.call_mode()
        self.voice_src = set() if self.voices is None else {"sys"} if labels else {"mic", "sys"}
        self.labels = labels or self.voices is not None
        self.last_voice: dict[str, int] = {}  # короткая фраза – тому, кто говорил перед ней
        self._shown: list = []  # последние участники, отправленные окну
        self.q: queue.Queue = queue.Queue()
        self.sources: dict[str, _Source] = {}
        self.finals: list[Phrase] = list(prior.phrases) if prior else []
        self.covered: list[tuple[str, float, float]] = list(prior.covered) if prior else []
        self.held: list[tuple[Phrase, float]] = []  # фразы микрофона ждут проверки на эхо: (фраза, когда)
        self.error = ""
        self.done = False  # поток закончил: дальше звук не принимается
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # ---------------------------------------------------------------- из потока диктофона
    def feed(self, src: str, block: np.ndarray, pos: int) -> None:
        """Кусок звука 48 кГц; pos – номер его первого отсчёта от начала записи. Сломался или не
        успевает – звук не копится (ошибка уходит в окно событием error один раз)."""
        if self.error or self.done:
            return
        if self.q.qsize() > MAX_BACKLOG:
            self.error = LAGGING
            self.q.put(None)
            self.emit({"type": "live", "kind": "error", "text": self.error})
            return
        self.q.put((src, block, pos))

    def close(self) -> Draft:
        """Дораспознать начатое (очередь не длиннее MAX_BACKLOG), записать черновой текст по порядку;
        -> все фразы и прослушанные куски. Ждёт поток до конца: модель после этого свободна."""
        if not self.done:
            self.q.put(None)
        self.thread.join()
        draft = Draft(list(self.finals), list(self.covered), self.voices.table() if self.voices is not None else {},
                      self.model)
        self._write_all(draft)
        return draft

    # ---------------------------------------------------------------- свой поток
    def _run(self) -> None:
        from asr.devices import full_speed

        full_speed()
        try:
            while True:
                try:
                    item = self.q.get(timeout=0.1)
                except queue.Empty:
                    item = ()
                if item is None:
                    break
                if item:
                    self._take(*item)
                    if self.q.qsize() > 3:  # отстаём: сначала звук и закреплённые фразы, черновики потом
                        continue
                self._partials()
                self._release(force=False)
            for s in self.sources.values():
                for lo, hi in s.flush():
                    self._final(s, lo, hi)
                if s.partial:
                    s.partial = ""
                    self._event("partial", s, s.t(s.fed), "")
            self._release(force=True)
            self.covered += [(s.name, s.t0, s.t(s.fed)) for s in self.sources.values() if s.fed]
        except Exception as e:  # noqa: BLE001 – окно должно узнать, запись при этом не страдает
            self.error = f"Текст на ходу остановился: {e or type(e).__name__}"
            self.emit({"type": "live", "kind": "error", "text": self.error})
            for s in self.sources.values():  # надёжно – только до последней закреплённой фразы
                end = min([s.t(s.kept_to)] + [p.start for p, _ in self.held if p.src == s.name])
                if end > s.t0:
                    self.covered.append((s.name, s.t0, end))
        finally:
            self.done = True

    def _take(self, src: str, block: np.ndarray, pos: int) -> None:
        s = self.sources.get(src)
        if s is None:
            s = self.sources[src] = _Source(src, self.vad_model, pos / SR_IN)
        for lo, hi in s.push(s.resample(block)):
            self._final(s, lo, hi)

    def _text(self, s: _Source, lo: int, hi: int, words: bool = False) -> tuple[str, Words]:
        lo = max(lo - int(PAD * SR), s.base)
        x = s.clip(lo, hi + int(PAD * SR))
        if not len(x):
            return "", []
        text, ws = self.recognize(x, words)
        at = s.t(lo)
        return text.strip(), [(at + a, at + b, w) for a, b, w in ws]

    def _partials(self) -> None:
        now = time.monotonic()
        for s in self.sources.values():
            if s.speech_from is None or now < s.next_partial or s.fed - s.speech_from < MIN_PARTIAL * SR:
                continue
            t = time.monotonic()
            text, _ = self._text(s, s.speech_from, s.fed)
            spent = time.monotonic() - t
            s.next_partial = time.monotonic() + max(PARTIAL_EVERY, 1.5 * spent)
            if text and s.name == "mic" and self._echo(Phrase("mic", s.t(s.speech_from), s.t(s.fed), text, "")):
                text = ""  # черновик-эхо звука компьютера не показывать
            if text != s.partial:
                s.partial = text
                self._event("partial", s, s.t(s.speech_from), text)

    def _final(self, s: _Source, lo: int, hi: int) -> None:
        text, words = self._text(s, lo, hi, words=True)
        s.partial = ""
        s.next_partial = 0.0
        self._event("partial", s, s.t(lo), "")
        if not text:
            s.kept_to = hi
            return
        p = Phrase(s.name, s.t(lo), s.t(hi), text, self.who.get(s.name, ""), words)
        if s.name in self.voice_src:
            p.emb = self.embed(s.clip(lo, hi))
        if s.name == "mic" and "sys" in self.sources:
            self.held.append((p, time.monotonic()))  # проверить на эхо, когда звук компьютера договорит
        else:
            self._keep(p)
        s.kept_to = hi

    def _echo(self, p: Phrase) -> bool:
        sys_ = self.sources.get("sys")
        if sys_ is None:
            return False
        heard = [f for f in self.finals if f.src == "sys"]
        if sys_.partial and sys_.speech_from is not None:
            heard.append(Phrase("sys", sys_.t(sys_.speech_from), sys_.t(sys_.fed), sys_.partial, ""))
        return is_echo(p, heard)

    def _release(self, force: bool) -> None:
        sys_ = self.sources.get("sys")
        keep = []
        for p, since in self.held:
            ready = force or sys_ is None or time.monotonic() - since > ECHO_WAIT or (
                sys_.speech_from is None and sys_.t(sys_.fed) > p.end + MIN_SILENCE)
            if not ready:
                keep.append((p, since))
            elif not self._echo(p):
                self._keep(p)
        self.held = keep

    def _keep(self, p: Phrase) -> None:
        if self.voices is not None:
            self._voice(p)
        self.finals.append(p)
        self.emit({"type": "live", "kind": "final", "src": p.src, "who": p.who if self.labels else "",
                   "voice": p.voice, "start": round(p.start, 2), "end": round(p.end, 2), "text": p.text})
        if self.out:
            try:
                with results.prepared(draft_path(self.out)).open("a", encoding="utf-8") as f:
                    f.write(self._line(p) + "\n")
            except OSError:
                pass  # не записалось сейчас – запишется целиком при закрытии

    def _voice(self, p: Phrase) -> None:
        from live_voices import ME

        if p.src in self.voice_src:
            vid = self.voices.assign(p.emb)
            if vid is None:
                vid = self.last_voice.get(p.src)
            p.voice = vid
            if vid is not None:
                self.last_voice[p.src] = vid
        elif p.src == "mic":  # созвон: микрофон – пользователь
            p.voice = ME
        p.emb = None
        if p.voice is not None:
            p.who = self.voices.label(p.voice)
        elif p.src in self.voice_src and p.src == "mic":
            p.who = ""  # комната: чей голос – ещё не понять
        rows = self.voices.rows()
        if rows != self._shown:
            self._shown = rows
            self.emit_voices()

    def emit_voices(self) -> None:
        """Участники и подписи всех номеров – окну (после фразы и после правки участников)."""
        if self.voices is not None:
            self.emit({"type": "live", "kind": "voices", "rows": self.voices.rows(),
                       "labels": {str(k): v for k, v in self.voices.labels().items()}})

    def _event(self, kind: str, s: _Source, start: float, text: str) -> None:
        who = "" if s.name in self.voice_src else self.who.get(s.name, "") if self.labels else ""
        self.emit({"type": "live", "kind": kind, "src": s.name, "who": who, "start": round(start, 2), "text": text})

    def _line(self, p: Phrase) -> str:
        who = self.voices.label(p.voice) if self.voices is not None and p.voice is not None else p.who
        return f"[{hms(p.start)}] {who}: {p.text}" if self.labels and who else f"[{hms(p.start)}] {p.text}"

    def _write_all(self, draft: Draft) -> None:
        if not self.out:
            return
        try:
            if draft.phrases:
                results.prepared(draft_path(self.out)).write_text(
                    "".join(self._line(p) + "\n" for p in sorted(draft.phrases, key=lambda p: p.start)),
                    encoding="utf-8")
            if draft.covered:
                tmp = results.prepared(data_path(self.out)).with_suffix(".tmp")
                tmp.write_text(json.dumps(draft.to_json(), ensure_ascii=False), encoding="utf-8")
                tmp.replace(data_path(self.out))
        except OSError:
            pass


def downloaded(models_dir: Path) -> list[str]:
    """Скачанные модели, которые годятся для текста на ходу, лучшая – первой."""
    import asr

    return [k for k in MODELS if asr.backend_class(k).downloaded(models_dir)]


def model_recognizer(models_dir: Path, threads: int) -> tuple[str, Callable[[np.ndarray, bool], tuple[str, Words]]]:
    """Модель для текста на ходу: (её ключ, фраза 16 кГц -> текст). Не загрузилась одна (Windows не дала
    загрузить библиотеку) – берётся другая скачанная."""
    import asr
    from errors import SaysoError

    keys = downloaded(models_dir) or [MODELS[0]]
    for key in keys:
        try:
            m = asr.create(key, "cpu", models_dir, threads=threads)
            break
        except SaysoError:
            if key == keys[-1]:
                raise
    m.start("ru")

    def recognize(x: np.ndarray, words: bool = False) -> tuple[str, Words]:
        segs = m.recognize(x, "ru", words)
        return " ".join(s.text for s in segs), [(w.start, w.end, w.text) for s in segs for w in s.words]

    return key, recognize
