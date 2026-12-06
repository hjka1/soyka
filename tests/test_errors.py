"""errors.cli: SaysoError – текстом в stderr и код 1, остальное – как есть."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import errors  # noqa: E402
from errors import SaysoError  # noqa: E402


def test_cli_prints_error_and_returns_1(capsys):
    def main():
        raise SaysoError("нет модели")

    assert errors.cli(main) == 1
    assert capsys.readouterr().err.strip() == "нет модели"


def test_cli_passes_return_value_and_other_errors():
    assert errors.cli(lambda: 0) == 0
    with pytest.raises(ValueError):
        errors.cli(lambda: (_ for _ in ()).throw(ValueError("ошибка в коде")))


def test_progress_shows_sayso_error_without_class_name(tmp_path):
    from progress import Progress

    class Out:
        def write(self, s):
            return len(s)

        def flush(self):
            pass

    p = Progress(tmp_path / "a.m4a", ["Текст"], out=Out(), tty=False)
    p.stage("Текст")
    p.fail(SaysoError("Не удалось скачать"))
    text = (tmp_path / "служебные" / "a.progress.txt").read_text(encoding="utf-8")
    assert "Не удалось скачать" in text and "SaysoError" not in text
