"""Прогресс по этапам: строка в терминале и файл <папка записи>/служебные/<запись>.progress.txt.

Файл переписывается на месте (не чаще раза в несколько секунд), его можно держать открытым
в редакторе: там этап, доля, сколько прошло и примерная оценка, сколько осталось. После
успешного прогона в нём остаётся «Готово» с временем этапов, после ошибки — текст ошибки.
Если вывод не в терминал (лог, фоновый запуск), вместо перерисовки строки печатается
обычная строка раз в минуту, чтобы лог читался.
"""
from __future__ import annotations

import sys
import time

import results
from pathlib import Path


def hms(sec: float) -> str:
    sec = max(0, int(round(sec)))
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}"


def eta(elapsed: float, frac: float) -> float | None:
    """Сколько осталось при равномерной скорости; None, пока данных мало."""
    if frac < 0.01 or elapsed < 5:
        return None
    return elapsed * (1 - frac) / frac


class Progress:
    def __init__(self, media: Path | None, stages: list[str], file_every: float = 3.0,
                 tty: bool | None = None, log_every: float = 60.0, out=None, clock=time.time):
        self.path = results.recording_file(media, results.PROGRESS) if media else None
        self.name = media.name if media else ""
        self.stages = stages
        self.file_every, self.log_every = file_every, log_every
        self.out = out or sys.stdout
        self.tty = self.out.isatty() if tty is None else tty
        self.clock = clock
        self.t0 = clock()
        self.idx = -1
        self.stage_t0 = self.t0
        self.done_stages: list[tuple[str, float]] = []
        self._file_t = self._log_t = float("-inf")
        self._line = ""     # последняя строка доли этапа, идёт и в файл
        self._open = False  # в терминале висит перерисовываемая строка без перевода

    # ---------------------------------------------------------------- этапы
    def stage(self, name: str) -> None:
        self._close_stage()
        self.idx = self.stages.index(name) if name in self.stages else self.idx + 1
        self.stage_t0 = self.clock()
        self._line = ""
        self._log_t = float("-inf")
        print(f"  [{self.idx + 1}/{len(self.stages)}] {name}", file=self.out, flush=True)
        self._write(force=True)

    def note(self, msg: str) -> None:
        """Обычное сообщение между строками прогресса."""
        self._break()
        print(msg, file=self.out, flush=True)

    def update(self, done: float, total: float, what: str = "") -> int:
        """what: подпись доли, например «00:12:30 / 01:50:10». Возвращает 0 (для callback sherpa-onnx)."""
        now = self.clock()
        frac = min(1.0, done / total) if total else 0.0
        left = eta(now - self.stage_t0, frac)
        parts = [what or f"{int(done)} / {int(total)}", f"{frac:.0%}", f"прошло {hms(now - self.stage_t0)}"]
        if left is not None:
            parts.append(f"осталось ~{hms(left)}")
        # только ASCII-разделители: консоль Windows без chcp 65001 не печатает «·» и «≈»
        self._line = " | ".join(parts)
        if self.tty:
            print(f"\r      {self._line}   ", end="", file=self.out, flush=True)
            self._open = True
        elif now - self._log_t >= self.log_every:
            self._log_t = now
            print(f"      {self._line}", file=self.out, flush=True)
        self._write()
        return 0

    def finish(self) -> None:
        self._close_stage()
        self._line = ""
        self.idx = len(self.stages)
        self._write(force=True, final="Готово")

    def stopped(self, msg: str) -> None:
        """Остановлено кнопкой «Стоп»: msg – что успели и что нет."""
        self._close_stage()
        self._line = ""
        self.idx = len(self.stages)
        self._write(force=True, final=f"Остановлено: {msg}")

    def fail(self, err: BaseException) -> None:
        self._break()
        where = f" на этапе «{self.stages[self.idx]}»" if 0 <= self.idx < len(self.stages) else ""
        from errors import SaysoError

        what = ("остановлено вручную" if isinstance(err, KeyboardInterrupt)
                else str(err) if isinstance(err, SaysoError)  # текст для человека, без имени класса
                else f"{type(err).__name__}: {err}")
        self._write(force=True, final=f"Ошибка{where}: {what}")

    # ---------------------------------------------------------------- внутреннее
    def _break(self) -> None:
        if self._open:
            print(file=self.out, flush=True)
            self._open = False

    def _close_stage(self) -> None:
        self._break()
        if 0 <= self.idx < len(self.stages):
            self.done_stages.append((self.stages[self.idx], self.clock() - self.stage_t0))

    def text(self, final: str = "") -> str:
        now = self.clock()
        lines = [self.name, ""]
        for name, sec in self.done_stages:
            lines.append(f"[x] {name} — {hms(sec)}")
        if final:
            lines.append("")
            lines.append(final)
        elif 0 <= self.idx < len(self.stages):
            lines.append(f"[>] {self.stages[self.idx]} (этап {self.idx + 1} из {len(self.stages)})")
            if self._line:
                lines.append(f"    {self._line}")
            for name in self.stages[self.idx + 1:]:
                lines.append(f"[ ] {name}")
        lines += ["", f"Всего прошло {hms(now - self.t0)}, обновлено {time.strftime('%H:%M:%S', time.localtime(now))}"]
        return "\n".join(lines) + "\n"

    def _write(self, force: bool = False, final: str = "") -> None:
        if not self.path:
            return
        now = self.clock()
        if not force and now - self._file_t < self.file_every:
            return
        self._file_t = now
        try:
            results.prepared(self.path).write_text(self.text(final), encoding="utf-8")
        except OSError:
            pass  # файл открыт где-то на запись: прогресс не важнее расшифровки
