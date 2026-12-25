"""Диктофон: микрофон и звук компьютера в один файл, источники включаются и выключаются во время записи.

Как в OBS: оба источника открыты всю запись, кнопка только приглушает свой, поэтому файл не рвётся.
Каждый источник пишется своей дорожкой рядом с будущим файлом (<имя>.mic.part.wav, <имя>.sys.part.wav),
по «Стоп» ffmpeg сводит их в <имя>.m4a и дорожки удаляются. Если звучали оба источника, в .m4a
остаются и они сами, отдельными дорожками после общей (audio.mix): так распознавание знает, что
сказано в микрофон. Если программа упала посреди записи,
дорожки остаются и записанное не пропадает.

- Текст на ходу (live.py) получает копию каждого записанного куска: Recorder.set_tap(функция).
- Микрофон – sounddevice (PortAudio): работает с любым форматом микрофона.
- Звук компьютера – soundcard, WASAPI loopback: то, что играет в динамиках по умолчанию (только Windows).
  Когда ничего не играет, Windows данных не шлёт (soundcard сам подставляет тишину, но на случай
  настоящего пропуска дорожка звука компьютера дополняется тишиной по часам записи). Микрофон так
  не выравнивается: его часы чуть расходятся с системными, и вставки тишины резали бы речь.
"""
from __future__ import annotations

import datetime as dt
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

import audio
import places

SR = 48000
BLOCK = SR // 10  # 100 мс
SOURCES = ("mic", "sys")
HEARD = 0.01  # пик (−40 дБ): источник действительно звучал, а не только был включён
LAG = 1.0  # с: звук компьютера, отставший от часов записи больше этого, дополняется тишиной
EXT = ".m4a"


class RecorderError(Exception):
    pass


class Track:
    """Одна дорожка: куски звука в wav, тишина вместо выключенного источника и вместо пропусков."""

    def __init__(self, path: Path, t0: float, fill_gaps: bool = False, name: str = ""):
        import soundfile as sf

        self.path, self.t0, self.fill_gaps, self.name = path, t0, fill_gaps, name
        self.tap: Callable[[str, np.ndarray, int], None] | None = None  # копия куска: (источник, звук, где)
        self.file = sf.SoundFile(str(path), "w", samplerate=SR, channels=1, subtype="PCM_16")
        self.on = True
        self.peak = 0.0  # самый громкий звук, пока источник включён: звучал ли он вообще
        self.written = 0
        self.level = 0.0  # пик последнего куска, 0..1 (для индикатора)
        self.lock = threading.Lock()

    def put(self, mono: np.ndarray, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.file.closed:
                return
            behind = int((now - self.t0) * SR) - len(mono) - self.written
            # первый кусок – туда, где он прозвучал (устройства открываются не сразу и по-разному);
            # дальше тишиной дополняется только звук компьютера и только за настоящий пропуск
            if behind > 0 and (self.written == 0 or (self.fill_gaps and behind > LAG * SR)):
                self._write(np.zeros(behind, dtype=np.float32))
            chunk = mono if self.on else np.zeros_like(mono)
            if self.on and len(chunk):
                self.peak = max(self.peak, float(np.abs(chunk).max()))
            self.level = float(np.abs(chunk).max()) if len(chunk) else 0.0
            self._write(chunk)

    def _write(self, a: np.ndarray) -> None:
        a = np.clip(a, -1, 1)
        self.file.write(a)
        tap = self.tap
        if tap is not None:
            try:
                tap(self.name, a, self.written)
            except Exception:  # noqa: BLE001 – текст на ходу не должен ломать запись
                pass
        self.written += len(a)

    def pad_to(self, frames: int) -> None:
        with self.lock:
            if not self.file.closed and frames > self.written:
                self._write(np.zeros(frames - self.written, dtype=np.float32))

    def close(self) -> None:
        with self.lock:
            if not self.file.closed:
                self.file.close()


def _mono(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, dtype=np.float32)
    return a.mean(axis=1) if a.ndim == 2 else a


def _urgent() -> None:
    """Текущему потоку – приоритет выше обычного: распознавание занимает быстрые ядра целиком
    (asr.devices.pin), и звук не должен ждать его и теряться."""
    if sys.platform == "win32":
        import ctypes

        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority(ctypes.c_void_p(k.GetCurrentThread()), 2)  # THREAD_PRIORITY_HIGHEST


class _Mic:
    """Микрофон по умолчанию: sounddevice зовёт callback из своего потока."""

    def __init__(self, track: Track):
        import sounddevice as sd

        self.track, self.raised = track, False
        self.stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK,
                                     callback=self._got)
        self.stream.start()

    def _got(self, data, frames, t, status) -> None:
        if not self.raised:  # поток PortAudio известен только отсюда
            self.raised = True
            _urgent()
        self.track.put(_mono(data))

    def close(self) -> None:
        self.stream.stop()
        self.stream.close()


class _System:
    """Звук компьютера: loopback динамиков по умолчанию, читается своим потоком."""

    def __init__(self, track: Track):
        import soundcard as sc

        self.track, self.stop = track, threading.Event()
        speaker = sc.default_speaker()
        self.device = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        self.error = ""
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(5)
        if self.error:
            raise RecorderError(self.error)

    def _run(self) -> None:
        _urgent()
        try:
            with self.device.recorder(samplerate=SR, channels=2, blocksize=BLOCK) as r:
                self.ready.set()
                while not self.stop.is_set():
                    data = r.record(numframes=None)
                    if len(data):
                        self.track.put(_mono(data))
                    else:
                        time.sleep(0.01)
        except Exception as e:  # noqa: BLE001 – устройство пропало, формат не тот
            self.error = str(e) or type(e).__name__
            self.track.level = 0.0
            self.ready.set()

    def close(self) -> None:
        self.stop.set()
        self.thread.join(3)


def available() -> dict[str, str]:
    """Что можно записать на этой машине: {"mic": "" или почему нет, "sys": ...}."""
    out = {}
    try:
        import sounddevice as sd

        sd.query_devices(kind="input")
        out["mic"] = ""
    except Exception as e:  # noqa: BLE001 – нет микрофона или нет PortAudio
        out["mic"] = f"микрофон недоступен: {e}"
    if sys.platform != "win32":
        out["sys"] = "звук компьютера пишется только в Windows"
    else:
        try:
            import soundcard as sc

            sc.default_speaker()
            out["sys"] = ""
        except Exception as e:  # noqa: BLE001
            out["sys"] = f"звук компьютера недоступен: {e}"
    return out


def new_name(folder: Path, now: dt.datetime | None = None) -> Path:
    """Запись в своей папке (results.py): «Диктофон 2026-12-05 14-30\Диктофон 2026-12-05 14-30.m4a»,
    а если такая папка уже есть – « (2)», « (3)»."""
    now = now or dt.datetime.now()
    base = f"{places.word('Диктофон', 'Recording')} {now:%Y-%m-%d %H-%M}"
    stem, n = base, 2
    while (folder / stem).exists():
        stem, n = f"{base} ({n})", n + 1
    return folder / stem / (stem + EXT)


class Recorder:
    """Одна запись за раз. start() -> путь будущего файла, stop() -> готовый файл."""

    def __init__(self):
        self.lock = threading.Lock()
        self.on = {s: True for s in SOURCES}  # кнопки: помнятся и между записями
        self.path: Path | None = None
        self.t0 = 0.0
        self.tracks: dict[str, Track] = {}
        self.inputs: dict[str, object] = {}
        self.missing: dict[str, str] = {}  # источник -> почему не открылся
        self.tap: Callable[[str, np.ndarray, int], None] | None = None

    def set_tap(self, tap: Callable[[str, np.ndarray, int], None] | None) -> None:
        """Куда отдавать копию записанного звука (текст на ходу); None – никуда. Можно и посреди записи."""
        with self.lock:
            self.tap = tap
            for t in self.tracks.values():
                t.tap = tap

    @property
    def recording(self) -> bool:
        return self.path is not None

    def start(self, folder: Path) -> Path:
        with self.lock:
            if self.path:
                raise RecorderError("Запись уже идёт")
            if not any(self.on.values()):
                raise RecorderError("Включите хотя бы один источник")
            path = new_name(folder)
            path.parent.mkdir(parents=True, exist_ok=True)
            t0 = time.monotonic()
            tracks, inputs, missing = {}, {}, {}
            for s in SOURCES:
                t = None
                try:
                    t = Track(path.with_name(f"{path.stem}.{s}.part.wav"), t0, fill_gaps=s == "sys", name=s)
                    t.on = self.on[s]
                    t.tap = self.tap
                    inputs[s] = _Mic(t) if s == "mic" else _System(t)
                    tracks[s] = t
                except Exception as e:  # noqa: BLE001 – нет устройства или файла: пишем остальное
                    if t is not None:
                        t.close()
                        t.path.unlink(missing_ok=True)
                    missing[s] = str(e) or type(e).__name__
            if not tracks:
                raise RecorderError("Не открылся ни один источник: " + "; ".join(missing.values()))
            self.path, self.t0, self.tracks, self.inputs, self.missing = path, t0, tracks, inputs, missing
            return path

    def set_source(self, src: str, on: bool) -> None:
        if src not in SOURCES:
            raise ValueError(src)
        with self.lock:
            self.on[src] = bool(on)
            if src in self.tracks:
                self.tracks[src].on = bool(on)

    def state(self) -> dict:
        with self.lock:
            rec = self.path is not None
            for s, i in self.inputs.items():  # звук компьютера отвалился посреди записи (сменили динамики)
                if getattr(i, "error", "") and s not in self.missing:
                    self.missing[s] = i.error
            return {"recording": rec, "sec": time.monotonic() - self.t0 if rec else 0.0, "on": dict(self.on),
                    "levels": {s: (t.level if t.on else 0.0) for s, t in self.tracks.items()} if rec else {},
                    "missing": dict(self.missing), "path": str(self.path) if rec else ""}

    def stop(self) -> Path:
        """Закрыть источники, выровнять дорожки по длине записи и свести в один файл."""
        with self.lock:
            if not self.path:
                raise RecorderError("Запись не идёт")
            path, tracks, inputs = self.path, self.tracks, self.inputs
            frames = int((time.monotonic() - self.t0) * SR)
            self.path, self.tracks, self.inputs, self.missing = None, {}, {}, {}
        for i in inputs.values():
            try:
                i.close()
            except Exception:  # noqa: BLE001 – устройство уже пропало: записанное всё равно сводим
                pass
        for t in tracks.values():
            t.pad_to(frames)
            t.close()
        parts = [t.path for t in tracks.values()]
        # отдельные дорожки – только если звучали оба: запись в переговорке с молчащими динамиками
        # обычная, иначе всех в комнате подписало бы пользователем
        both = len(tracks) == len(SOURCES) and all(t.peak > HEARD for t in tracks.values())
        try:
            audio.mix(parts, path, names=list(tracks) if both else None)
        except audio.AudioError as e:  # дорожки остаются рядом – записанное не пропало
            raise RecorderError(f"{e}. Записанное – в {', '.join(p.name for p in parts)} в {path.parent}") from None
        for p in parts:
            p.unlink(missing_ok=True)
        return path
