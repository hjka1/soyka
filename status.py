"""Ход подготовки моделей: что скачивается и сколько уже скачано, загрузка модели, замечания об
устройстве. Всё это печатается в консоль (командная строка видит то же, что раньше), а окно
ставит приёмник (listen) и получает те же сообщения событиями: {"text"}, у скачивания ещё
{"done", "total"} в байтах. Скачивание и загрузка идут одним путём и из кнопки «Скачать»
в настройках, и из «Старта», поэтому окно показывает их одинаково.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

EVERY = 1.0  # секунд между строками процентов одного файла (последняя – всегда)

_listener: Callable[[dict], None] | None = None
_thread = threading.local()  # .cancelled – не отменили ли скачивание, которое идёт в этом потоке (modelstore.py)
_lock = threading.Lock()
_shown: dict[str, float] = {}  # файл -> когда показаны его проценты
_open = False  # в консоли строка процентов не закрыта переводом строки


def listen(fn: Callable[[dict], None] | None) -> None:
    """Приёмник сообщений (окно); None – только консоль."""
    global _listener
    _listener = fn


class Cancelled(Exception):
    """Скачивание отменили в окне. Скачанное лежит в .part и продолжится в следующий раз."""


def cancel_when(fn: Callable[[], bool] | None) -> None:
    """fn вернула True – скачивание прервётся на ближайшем куске исключением Cancelled; None – не спрашивать.
    Только для этого потока: загрузка модели в соседнем с отменённым скачиванием не связана."""
    _thread.cancelled = fn


def cancelling() -> Callable[[], bool] | None:
    """Что поставил cancel_when: для загрузчика, который сообщает о ходе из своих потоков."""
    return getattr(_thread, "cancelled", None)


def check() -> None:
    """Бросает Cancelled, если скачивание отменили."""
    fn = cancelling()
    if fn and fn():
        raise Cancelled


def _send(event: dict) -> None:
    fn = _listener
    if fn:
        fn(event)


def say(text: str) -> None:
    global _open
    check()
    with _lock:
        if _open:
            print(flush=True)
            _open = False
        print(text, flush=True)
    _send({"text": text.strip()})


def clear() -> None:
    """Сделано: строка в окне гаснет (в консоли ничего не печатается)."""
    _send({"text": ""})


def bar(name: str, done: int, total: int) -> None:
    """Скачано done из total байт файла name. Чаще раза в секунду не показывается, конец – всегда."""
    global _open
    check()
    if total < 1 << 20:  # мелочь – без процентов
        return
    now = time.monotonic()
    with _lock:
        if done < total and now - _shown.get(name, float("-inf")) < EVERY:
            return
        _shown[name] = now
        text = f"{name}: {done * 100 // total}% ({done >> 20} из {total >> 20} МБ)"
        print(f"\r  {text}", end="", flush=True)
        _open = True
        if done >= total:
            print(flush=True)
            _open = False
            _shown.pop(name, None)
    _send({"text": text, "name": name, "done": done, "total": total})
