"""На чём можно считать: процессор, встроенная видеокарта Intel (OpenVINO), NVIDIA (CUDA).

Программа ничего не выбирает молча: detect() говорит, что есть и почему чего-то нет,
выбор устройства за пользователем (ключ --device, в окне – список).
"""
from __future__ import annotations

import ctypes
import functools
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from errors import SaysoError
from places import NO_WINDOW

CPU, INTEL, CUDA = "cpu", "intel", "cuda"
TITLES = {CPU: "Процессор", INTEL: "Видеокарта Intel (OpenVINO)", CUDA: "Видеокарта NVIDIA (CUDA)"}
# RTX 50 (Blackwell, вычислительная версия 12.0) работает с CUDA 12.8, а ей нужен драйвер 570 или новее
MIN_DRIVER_BLACKWELL = 570


@dataclass
class Device:
    key: str
    title: str
    ok: bool
    why: str = ""  # почему недоступно, или что это за устройство, если доступно
    note: str = ""  # оговорка к доступному устройству (например, о качестве)
    setup: str = ""  # чего не хватает, чтобы заработало: "openvino" – видеокарта Intel есть, OpenVINO не установлен;
    # "cublas" – NVIDIA есть, нет её библиотеки для Whisper


# Iris Xe с драйвером 31.0.101.5333: GigaAM v4 RNN-T на записи встречи дал WER 21,4% против 18,8% на
# процессоре, и это не fp16 (fp32-модель на видеокарте тоже 21,4%, она же через OpenVINO на процессоре 18,7%):
# ошибается компилятор драйвера (kernel.errors.txt от IGC). Пока не проверено на других драйверах – экспериментально.
INTEL_NOTE = "На видеокартах Intel UHD и Iris распознавание может быть немного хуже, чем на процессоре"


# ---------- процессор ----------

def _windows_cores() -> list[tuple[int, int]]:
    """[(класс производительности ядра, потоков на ядре)] по GetLogicalProcessorInformationEx.
    У гибридных Intel (12-е поколение и новее) P-ядра имеют класс выше E-ядер."""
    k32 = ctypes.windll.kernel32
    size = ctypes.c_ulong(0)
    k32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))  # 0 = RelationProcessorCore
    buf = ctypes.create_string_buffer(size.value)
    if not k32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(size)):
        return []
    raw, out, off = buf.raw, [], 0
    while off < size.value:
        rec_size = int.from_bytes(raw[off + 4:off + 8], "little")
        eff = raw[off + 9]
        groups = int.from_bytes(raw[off + 30:off + 32], "little")
        logical = 0
        for g in range(groups):  # GROUP_AFFINITY по 16 байт, маска – первые 8
            mask = int.from_bytes(raw[off + 32 + 16 * g:off + 40 + 16 * g], "little")
            logical += bin(mask).count("1")
        out.append((eff, logical))
        off += rec_size
    return out


def _physical_cores() -> int:
    """Число физических ядер не на Windows: Linux – пары (процессор, ядро) из /proc/cpuinfo,
    macOS – sysctl. 0, если узнать не удалось."""
    try:
        if sys.platform.startswith("linux"):
            pairs, phys = set(), "0"
            for line in open("/proc/cpuinfo", encoding="utf-8", errors="replace"):
                key, _, val = line.partition(":")
                if key.strip() == "physical id":
                    phys = val.strip()
                elif key.strip() == "core id":
                    pairs.add((phys, val.strip()))
            n = len(pairs)
            if hasattr(os, "sched_getaffinity"):  # в контейнере с ограничением ядер
                n = min(n or 10 ** 6, len(os.sched_getaffinity(0)))
            return n if n < 10 ** 6 else 0
        if sys.platform == "darwin":
            r = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True, timeout=5)
            if r.returncode:  # не Apple Silicon: просто физические ядра
                r = subprocess.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True, text=True, timeout=5)
            return int(r.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0


def _cores() -> list[tuple[int, int]]:
    try:
        return _windows_cores() if sys.platform == "win32" else []
    except (OSError, AttributeError):
        return []


def cpu_hybrid(cores: list[tuple[int, int]] | None = None) -> bool:
    """Есть ли энергоэффективные ядра (Intel 12-го поколения и новее; Windows помечает их классом ниже)."""
    cores = _cores() if cores is None else cores
    return len({e for e, _ in cores}) > 1


def cpu_threads(cores: list[tuple[int, int]] | None = None) -> int:
    """Сколько потоков давать распознаванию. Все логические – не быстрее: на i5-13500H энкодер
    GigaAM на 16 потоках считал 13,8 с, на 8 – 7,6 с.
    Гибридный процессор: все потоки самых быстрых ядер (там E-ядра тормозят остальных).
    Обычный: по потоку на физическое ядро. Второй поток ядра GigaAM не помогает (8 P-потоков – 8,3 с,
    4 – 7,9 с), Whisper ускоряет примерно на 20% (замер 2026-12-15 на том же i5, обычного не было)."""
    cores = _cores() if cores is None else cores
    if not cores:
        return _physical_cores() or min(8, os.cpu_count() or 8)
    if cpu_hybrid(cores):
        top = max(e for e, _ in cores)
        return sum(n for e, n in cores if e == top)
    return len(cores)


# ---------- видеокарты ----------

@functools.lru_cache(maxsize=1)  # видеокарты за время работы программы не меняются
def _nvidia() -> list[tuple[str, int, float]]:
    """[(название, основная версия драйвера, вычислительная версия)] по nvidia-smi. Пусто, если NVIDIA нет."""
    if not shutil.which("nvidia-smi"):
        return []
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,compute_cap", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 3:
            try:
                out.append((parts[0], int(parts[1].split(".")[0]), float(parts[2])))
            except ValueError:
                out.append((parts[0], 0, 0.0))
    return out


@functools.lru_cache(maxsize=1)
def _windows_adapters() -> list[str]:
    """Названия видеоадаптеров Windows (для объяснения, почему устройство недоступно)."""
    if sys.platform != "win32":
        return []
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-CimInstance Win32_VideoController).Name"],
                           capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
        return [s.strip() for s in r.stdout.splitlines() if s.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def intel_gpu() -> Device:
    from . import ovruntime
    from .base import default_models

    try:
        ovruntime.activate(default_models())  # скачанный в models/openvino (окно: Настройки → Модели)
    except SaysoError:
        pass  # испорченный settings.json: остаётся OpenVINO из окружения, если он есть
    try:
        import openvino as ov
    except ImportError:
        adapters = _windows_adapters()
        install = "скачайте его в окне (Настройки → Модели) или get_models.bat --device intel (87 МБ)"
        if not adapters:  # не Windows или список не получен: про видеокарту ничего не известно
            why = f"не установлен OpenVINO: {install}"
        elif any("intel" in a.lower() for a in adapters):
            return Device(INTEL, TITLES[INTEL], False, f"нужен OpenVINO: {install}", setup="openvino")
        else:
            why = "видеокарты Intel нет"
        return Device(INTEL, TITLES[INTEL], False, why)
    except Exception as e:  # noqa: BLE001 – скачанный повреждён или не грузятся его библиотеки
        return Device(INTEL, TITLES[INTEL], False, f"OpenVINO не загрузился ({e}): удалите и скачайте его заново",
                      setup="openvino")
    try:
        core = ov.Core()
        for dev in core.available_devices:
            if dev.startswith("GPU"):
                name = core.get_property(dev, "FULL_DEVICE_NAME")
                if "intel" in name.lower():
                    return Device(INTEL, TITLES[INTEL], True, name, INTEL_NOTE)
    except Exception as e:  # noqa: BLE001 – ошибка библиотеки, а не отсутствие устройства
        return Device(INTEL, TITLES[INTEL], False, f"OpenVINO не смог опросить видеокарту: {e}")
    return Device(INTEL, TITLES[INTEL], False, "OpenVINO не видит видеокарту Intel: обновите её драйвер")


def nvidia_gpu(need: str) -> Device:
    """need: что нужно модели от CUDA – "ctranslate2" (Whisper) или "onnxruntime" (GigaAM).
    Решает сама библиотека; nvidia-smi – только для названия и проверки драйвера RTX 50
    (его может не быть в PATH, а CUDA при этом работать)."""
    cards = _nvidia()
    name, driver, cap = cards[0] if cards else ("NVIDIA", 0, 0.0)
    none = "видеокарты NVIDIA нет (или не установлен её драйвер)"
    if cap >= 12.0 and driver < MIN_DRIVER_BLACKWELL:
        return Device(CUDA, TITLES[CUDA], False,
                      f"{name}: драйвер {driver} старый, для этой видеокарты нужен {MIN_DRIVER_BLACKWELL} или новее")
    if need == "ctranslate2":
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return Device(CUDA, TITLES[CUDA], False, f"{name}: CTranslate2 не видит CUDA" if cards else none)
        from . import cudalibs
        from .base import default_models

        try:
            models = default_models()
            cudalibs.clean(models)
            have = cudalibs.installed(models)
        except SaysoError:
            have = cudalibs.in_system()  # испорченный settings.json: остаётся CUDA, установленная в системе
        if not have:
            return Device(CUDA, TITLES[CUDA], False, f"{name}: нужна библиотека cuBLAS, скачайте её в окне "
                          f"(Настройки → Модели) или get_models.bat --device cuda ({cudalibs.MB} МБ)", setup="cublas")
    else:
        import onnxruntime as ort
        if "CUDAExecutionProvider" not in ort.get_available_providers():
            return Device(CUDA, TITLES[CUDA], False,
                          f"{name}: нужен пакет onnxruntime-gpu вместо onnxruntime" if cards else none)
    return Device(CUDA, TITLES[CUDA], True, f"{name}, драйвер {driver}" if cards else name)


def detect(backend_devices: tuple[str, ...], cuda_runtime: str) -> list[Device]:
    """Все три устройства для модели: доступно ли и почему нет. backend_devices – что модель умеет вообще."""
    out = [Device(CPU, TITLES[CPU], True, f"{cpu_threads()} потоков")]
    for key in (INTEL, CUDA):
        if key not in backend_devices:
            out.append(Device(key, TITLES[key], False, "эта модель на ней не работает"))
        else:
            out.append(intel_gpu() if key == INTEL else nvidia_gpu(cuda_runtime))
    return out


# ---------- названия для окна ----------

_DISCRETE_AMD = re.compile(r"\bRX\b|Radeon\s*Pro|FirePro|Instinct", re.I)  # но «Radeon RX Vega 11 Graphics» – встроенная
_DISCRETE_INTEL = re.compile(r"\bArc\b(\(TM\))?\s*[AB]\d", re.I)  # Arc A770, B580; «Arc Graphics» – встроенная


def _vendor(name: str) -> str:
    n = name.lower()
    return "NVIDIA" if "nvidia" in n else "Intel" if "intel" in n else "AMD" if "amd" in n or "radeon" in n else ""


def _discrete(name: str) -> bool:
    v = _vendor(name)
    if v == "NVIDIA":
        return True
    if v == "Intel":
        return bool(_DISCRETE_INTEL.search(name))
    return bool(_DISCRETE_AMD.search(name)) and not name.lower().rstrip().endswith("graphics")


def gpu_titles(adapters: list[str] | None = None, nvidia: bool | None = None) -> dict[str, str]:
    """Как назвать в окне место встроенной (intel) и дискретной (cuda) видеокарты: с производителем,
    если такая есть (Intel/AMD, NVIDIA/AMD/Intel Arc), иначе без него. Считать умеют только Intel и NVIDIA."""
    adapters = _windows_adapters() if adapters is None else adapters
    if nvidia is None:
        nvidia = bool(_nvidia())
    inner = [_vendor(a) for a in adapters if _vendor(a) and not _discrete(a)]
    outer = [_vendor(a) for a in adapters if _vendor(a) and _discrete(a)] + (["NVIDIA"] if nvidia else [])
    integrated = "Intel" if "Intel" in inner else inner[0] if inner else ""
    discrete = "NVIDIA" if "NVIDIA" in outer else outer[0] if outer else ""
    return {INTEL: f"Встроенная видеокарта {integrated}".strip(), CUDA: f"Дискретная видеокарта {discrete}".strip()}
