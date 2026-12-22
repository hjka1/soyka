"""GigaAM through transcribe.cpp: words from tokens, choice of the card, errors in plain words. No model, no hardware."""
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import asr  # noqa: E402
import catalog  # noqa: E402
from asr import devices, tcpp  # noqa: E402
from errors import SaysoError  # noqa: E402

KEY = "gigaam-v4-rnnt-cpp"


def card(name="NVIDIA GeForce RTX 5050", kind="vulkan", device_type="gpu", memory=8):
    return SimpleNamespace(description=name, kind=kind, device_type=device_type, memory_total=memory)


IRIS = card("Intel(R) Iris(R) Xe Graphics", device_type="igpu", memory=16)
CPU = card("Intel Core", kind="cpu", device_type="cpu", memory=32)


def test_words_open_on_a_space_and_end_on_a_letter():
    got = tcpp.token_words([("▁При", 0.0, 0.04), ("вет", 0.2, 0.24), (",", 0.9, 0.94), (" ", 1.0, 1.04), ("5", 1.04, 1.08),
                            (" мир", 1.2, 1.24), (".", 1.6, 1.64), (" ", 1.7, 1.74)])
    assert [(w.text, w.start, w.end) for w in got] == [(" Привет,", 0.0, 0.24), (" 5", 1.0, 1.08), (" мир.", 1.2, 1.24)]
    assert tcpp.token_words([]) == []


def test_discrete_card_wins_even_with_less_memory():
    rtx = card()
    assert tcpp.vulkan_card([IRIS, rtx, CPU]) is rtx
    assert tcpp.vulkan_card([CPU, IRIS]) is IRIS
    assert tcpp.vulkan_card([CPU, card("llvmpipe", device_type="cpu")]) is None  # software Vulkan
    assert tcpp.vulkan_card([card(kind="cuda")]) is None


@pytest.fixture
def fresh():
    devices.vulkan_gpu.cache_clear()
    yield
    devices.vulkan_gpu.cache_clear()


def library(monkeypatch, *cards):
    monkeypatch.setattr(tcpp, "library", lambda: SimpleNamespace(backends=lambda: list(cards)))


def test_card_is_named_in_the_window(monkeypatch, fresh):
    library(monkeypatch, CPU, IRIS, card())
    d = devices.vulkan_gpu()
    assert d.ok and d.title == "Дискретная видеокарта NVIDIA" and "RTX 5050" in d.why


def test_no_card_or_no_library_is_said_before_loading(monkeypatch, fresh):
    library(monkeypatch, CPU)
    with pytest.raises(SaysoError, match="видеокарты с Vulkan нет"):
        asr.create(KEY, device="vulkan")
    devices.vulkan_gpu.cache_clear()

    def broken():
        raise SaysoError("transcribe.cpp не загрузился: dll")
    monkeypatch.setattr(tcpp, "library", broken)
    d = devices.vulkan_gpu()
    assert not d.ok and "не загрузился" in d.why
    with pytest.raises(SaysoError, match="не работает на «cuda»"):
        asr.create(KEY, device="cuda")


def test_installed_library_loads_and_lists_the_processor():
    tc = pytest.importorskip("transcribe_cpp")
    assert any(d.kind == "cpu" for d in tcpp.library().backends())
    assert issubclass(tc.TranscribeError, Exception)


def backend(run, device="vulkan"):
    b = tcpp.GGMLBackend.__new__(tcpp.GGMLBackend)
    b.device, b.error, b.session = device, RuntimeError, SimpleNamespace(run=run)
    return b


def test_recognize_gives_phrases_in_seconds():
    toks = [SimpleNamespace(text=t, t0_ms=a, t1_ms=a + 40) for t, a in ((" Да", 400), (".", 480), (" Нет", 2000))]
    segs = backend(lambda pcm, timestamps: SimpleNamespace(tokens=toks)).recognize(np.zeros(48000, np.float32), "ru", True)
    assert [(s.text, s.start) for s in segs] == [("Да.", 0.4), ("Нет", 2.0)]


def test_card_failure_advises_the_processor_and_a_tiny_piece_is_skipped():
    def run(pcm, timestamps):
        raise RuntimeError("device lost")
    with pytest.raises(SaysoError, match="device lost.*«Процессор»"):
        backend(run).recognize(np.zeros(16000, np.float32), "ru", True)
    with pytest.raises(SaysoError) as e:
        backend(run, "cpu").recognize(np.zeros(16000, np.float32), "ru", True)
    assert "Процессор" not in str(e.value)
    assert backend(run).recognize(np.zeros(100, np.float32), "ru", True) == []


def test_one_file_for_all_devices(tmp_path):
    opts = SimpleNamespace(asr=KEY, model=None, device="vulkan", lang="auto", speakers=False)
    assert [(x["key"], x["field"]) for x in catalog.missing(opts, tmp_path)] == [(KEY, "model")]
    f = tcpp.GGMLBackend.folder(tmp_path) / tcpp.FILE
    f.parent.mkdir()
    f.write_bytes(b"x")
    assert catalog.missing(opts, tmp_path) == []
    assert not catalog.downloaded("gigaam-v4-rnnt", tmp_path)  # the old engine has its own files
    catalog.delete(KEY, tmp_path)
    assert not f.parent.exists()


def test_vulkan_without_a_model_picks_the_new_engine(capsys):
    import transcribe

    assert transcribe.pick_asr(None, None, "ru", "vulkan") == KEY
    assert transcribe.pick_asr(None, None, "ru", "cpu") == asr.DEFAULT
    assert "GigaAM v4 (Vulkan)" in capsys.readouterr().out
