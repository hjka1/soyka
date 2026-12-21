"""Общее для всех тестов: папка данных программы (settings.json, queue.json, голоса) – временная.
Без этого тест, который сохраняет настройки, переписал бы настоящий settings.json в папке кода."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import places  # noqa: E402


@pytest.fixture(autouse=True)
def _own_home(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(places, "HOME", tmp_path_factory.mktemp("home"))
