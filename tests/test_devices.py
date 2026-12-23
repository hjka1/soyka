"""Device choice without hardware: CPU thread count from core layout, model files per device, padding."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from asr import devices, gigaam  # noqa: E402
from errors import SaysoError  # noqa: E402


def test_cpu_threads_hybrid_takes_fast_core_threads():
    # i5-13500H: 4 P-cores with 2 threads (class 1) + 8 E-cores with 1 thread (class 0)
    assert devices.cpu_threads([(1, 2)] * 4 + [(0, 1)] * 8) == 8


def test_cpu_hybrid_only_with_two_core_classes():
    assert devices.cpu_hybrid([(1, 2)] * 4 + [(0, 1)] * 8)
    assert not devices.cpu_hybrid([(0, 2)] * 8) and not devices.cpu_hybrid([])


def test_cpu_threads_plain_cpu_one_per_physical_core():
    assert devices.cpu_threads([(0, 2)] * 8) == 8  # Ryzen 7 5800H: 8 cores, 16 threads
    assert devices.cpu_threads([(0, 1)] * 4) == 4


def test_cpu_threads_unknown_layout_falls_back(monkeypatch):
    monkeypatch.setattr(devices, "_physical_cores", lambda: 6)
    assert devices.cpu_threads([]) == 6
    monkeypatch.setattr(devices, "_physical_cores", lambda: 0)  # nothing known: old fixed 8, but not above the CPU
    monkeypatch.setattr(devices.os, "cpu_count", lambda: 12)
    assert devices.cpu_threads([]) == 8
    monkeypatch.setattr(devices.os, "cpu_count", lambda: 4)
    assert devices.cpu_threads([]) == 4


def backend(cls, device):
    b = cls.__new__(cls)  # no download, no model load
    b.device = device
    return b


def test_encoder_file_per_device():
    assert backend(gigaam.RNNTBackend, "cpu").encoder_files() == ["rnnt/v4_rnnt_encoder.int8.onnx"]
    assert backend(gigaam.RNNTBackend, "intel").encoder_files() == ["rnnt/fp16/SHA256SUMS",
                                                                     "rnnt/fp16/v4_rnnt_encoder.onnx"]
    ml = backend(gigaam.MultilingualBackend, "intel").encoder_files()
    assert ml == ["fp16/SHA256SUMS", "fp16/multilingual_v2_rnnt_encoder.weights.bin",
                  "fp16/multilingual_v2_rnnt_encoder.onnx"]
    assert backend(gigaam.CTCBackend, "cpu").model_file() == "model.int8.onnx"
    assert backend(gigaam.CTCBackend, "intel").model_file() == "model.fp16.onnx"


def test_padding_keeps_one_input_length_per_bucket():
    assert gigaam.padded_length(1211, 2600) == 2600
    assert gigaam.padded_length(2600, 2600) == 2600
    assert gigaam.padded_length(2601, 2600) == 5200


def test_unavailable_device_is_reported_before_loading(monkeypatch):
    import asr

    monkeypatch.setattr(devices, "intel_gpu", lambda: devices.Device("intel", "Видеокарта Intel", False, "нет"))
    with pytest.raises(SaysoError, match="недоступна: нет"):
        asr.create("gigaam-v4-rnnt", device="intel")
    with pytest.raises(SaysoError, match="не работает на «intel»"):
        asr.create("whisper", device="intel")


def test_run_log_has_numbers_only(tmp_path):
    from types import SimpleNamespace

    import pipeline

    log = tmp_path / "runs.jsonl"
    r = pipeline.Runner(pipeline.Options(threads=8), runs=log)
    r.model = SimpleNamespace(name="gigaam-v4-rnnt", model=None, device="intel")
    res = pipeline.results.Result.of(tmp_path / "x.m4a", "gigaam-v4-rnnt")
    job = pipeline.Job(tmp_path / "x.m4a", clusters=1)
    r._log(pipeline.Outcome(res, audio_sec=420.04, text_sec=84.26), job)
    r._log(pipeline.Outcome(res, audio_sec=60, text_sec=12, roles_sec=30), job)
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["audio_sec"] == 420.0 and rows[0]["text_sec"] == 84.3 and rows[0]["roles_sec"] is None
    assert rows[1]["roles_sec"] == 30 and rows[1]["clusters"] == 1 and "prosody" not in rows[1]
    assert set(rows[0]) == {"date", "asr", "model", "device", "threads",
                                                           "audio_sec", "text_sec", "roles_sec"}


def test_fallback_model_fits_language_and_device(capsys):
    import transcribe

    assert transcribe.pick_asr(None, None, "de", "intel") == "gigaam-ml-v2"
    assert transcribe.pick_asr(None, None, "de", "cpu") == "gigaam-ml-v2"
    assert transcribe.pick_asr(None, None, "ja", "cpu") == "whisper"  # Multilingual has no Japanese
    assert transcribe.pick_asr(None, None, "ru", "cuda") == "whisper"
    assert "Multilingual" in capsys.readouterr().out


def test_nvidia_without_nvidia_smi_asks_the_library(monkeypatch):
    import sys
    import types

    from asr import cudalibs

    monkeypatch.setattr(devices, "_nvidia", lambda: [])
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setattr(cudalibs, "installed", lambda d: True)
    assert devices.nvidia_gpu("ctranslate2").ok
    monkeypatch.setattr(cudalibs, "installed", lambda d: False)  # карта есть, её библиотеки нет: скачать
    d = devices.nvidia_gpu("ctranslate2")
    assert not d.ok and d.setup == "cublas" and "cuBLAS" in d.why
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 0))
    d = devices.nvidia_gpu("ctranslate2")
    assert not d.ok and "нет" in d.why


def test_old_driver_blocks_rtx50(monkeypatch):
    monkeypatch.setattr(devices, "_nvidia", lambda: [("NVIDIA GeForce RTX 5050 Laptop GPU", 566, 12.0)])
    d = devices.nvidia_gpu("ctranslate2")
    assert not d.ok and "570" in d.why


P = [(1, [(0, 0b11 << 2 * i)]) for i in range(4)]  # i5-13500H: 4 быстрых ядра по 2 потока
E = [(0, [(0, 1 << i)]) for i in range(8, 16)]


def test_recognition_is_pinned_to_fast_cores_only_when_it_fits_them():
    assert devices.fast_mask(P + E, 8) == devices.fast_mask(P + E, 4) == 0xFF
    assert devices.fast_mask(P + E, 12) == 0  # просят больше: нужны все ядра
    assert devices.fast_mask(P, 4) == 0 and devices.fast_mask([], 8) == 0  # ядра одинаковые (Ryzen) или неизвестны
    assert devices.fast_mask(P + [(0, [(1, 1)])], 8) == 0  # несколько групп процессоров


@pytest.mark.skipif(sys.platform != "win32", reason="привязка к ядрам – только Windows")
def test_pin_sets_and_releases_this_process(monkeypatch):
    import ctypes

    k, me = ctypes.WinDLL("kernel32"), ctypes.c_void_p(-1)

    def mask():
        now, every = ctypes.c_size_t(0), ctypes.c_size_t(0)
        k.GetProcessAffinityMask(me, ctypes.byref(now), ctypes.byref(every))
        return now.value, every.value
    was, every = mask()
    if every < 0b1111:
        pytest.skip("мало ядер")
    monkeypatch.setattr(devices, "_pinned", 0)
    monkeypatch.setattr(devices, "_windows_masks", lambda: [(1, [(0, 0b11)]), (0, [(0, every & ~0b11)])])
    try:
        k.SetProcessAffinityMask(me, ctypes.c_size_t(every))
        devices.pin(2)
        assert mask()[0] == 0b11
        devices.pin(4)  # потоков больше, чем у быстрых ядер
        assert mask()[0] == every
        k.SetProcessAffinityMask(me, ctypes.c_size_t(0b100))  # ограничил пользователь
        devices.pin(2)
        assert mask()[0] == 0b100
    finally:
        k.SetProcessAffinityMask(me, ctypes.c_size_t(was))


@pytest.mark.skipif(sys.platform != "win32", reason="притормаживание потоков – только Windows")
def test_full_speed_lifts_throttling_from_the_given_threads_only():
    import ctypes
    import threading

    k = ctypes.WinDLL("kernel32")
    k.GetCurrentThread.restype = ctypes.c_void_p
    seen, steps, ready, before = {}, threading.Event(), threading.Barrier(3), devices.thread_ids()

    def lifted() -> bool:
        s = (ctypes.c_ulong * 3)(1, 0, 0)
        assert k.GetThreadInformation(ctypes.c_void_p(k.GetCurrentThread()), 3, ctypes.byref(s), 12)
        return bool(s[1] & 1) and not s[2] & 1

    def thread(name, own):
        if own:
            devices.full_speed()
        tids[name] = threading.get_native_id()
        ready.wait(10)
        steps.wait(10)
        seen[name] = lifted()
    tids: dict = {}
    both = [threading.Thread(target=thread, args=a) for a in (("own", True), ("other", False))]
    for t in both:
        t.start()
    ready.wait(10)
    assert set(tids.values()) <= devices.thread_ids() - before
    steps.set()
    for t in both:
        t.join()
    assert seen == {"own": True, "other": False}
    devices.full_speed([tids["own"], threading.get_native_id()])  # первого потока уже нет – не мешает
    assert lifted()


def test_cards_come_from_dxgi_and_powershell_is_the_fallback(monkeypatch):
    monkeypatch.setattr(devices.sys, "platform", "win32")
    ran = []
    monkeypatch.setattr(devices.subprocess, "run", lambda *a, **kw: ran.append(a) or type("R", (), {"stdout": "Card A\nCard B\n"}))
    cards = devices._windows_adapters.__wrapped__
    monkeypatch.setattr(devices, "_dxgi_adapters", lambda: ["Intel(R) UHD Graphics", "NVIDIA GeForce RTX 5050 Laptop GPU"])
    assert len(cards()) == 2 and not ran
    monkeypatch.setattr(devices, "_dxgi_adapters", lambda: [])
    assert cards() == ["Card A", "Card B"] and ran
    assert devices.gpu_titles(["Intel(R) UHD Graphics", "NVIDIA GeForce RTX 5050 Laptop GPU"], True)["intel"].endswith("Intel")


@pytest.mark.skipif(sys.platform != "win32", reason="DXGI – только Windows")
def test_dxgi_lists_real_cards_without_the_software_one():
    assert not [n for n in devices._dxgi_adapters() if "Basic Render" in n]
