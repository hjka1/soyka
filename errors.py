"""Ошибка с текстом для человека: что не так и что сделать.

Библиотечный код бросает SaysoError, а не SystemExit: окно показывает текст и работает дальше,
командная строка печатает его и выходит с кодом 1 (cli). Так ошибка настроек или скачивания
не завершает программу из глубины кода и ловится обычным except Exception.
"""
from __future__ import annotations

import sys
from typing import Callable


class SaysoError(Exception):
    """Ожидаемая ошибка: испорченные настройки, нет модели, не скачалось, не тот язык."""


def cli(main: Callable[[], int]) -> int:
    """Точка входа командной строки: SaysoError – текстом в stderr и код 1, как раньше SystemExit."""
    try:
        return main()
    except SaysoError as e:
        print(e, file=sys.stderr)
        return 1
