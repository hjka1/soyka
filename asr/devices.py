"""На чём можно считать: процессор, встроенная видеокарта Intel (OpenVINO), NVIDIA (CUDA),
любая видеокарта через Vulkan (transcribe.cpp).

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
from typing import Iterable

from errors import SaysoError
from places import NO_WINDOW

CPU, INTEL, CUDA, VULKAN = "cpu", "intel", "cuda", "vulkan"
TITLES = {CPU: "Процессор", INTEL: "Видеокарта Intel (OpenVINO)", CUDA: "Видеокарта NVIDIA (CUDA)",
          VULKAN: "Видеокарта (Vulkan)"}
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

def _windows_masks() -> list[tuple[int, list[tuple[int, int]]]]:
    """[(класс производительности ядра, [(группа процессоров, маска потоков ядра)])] по
    GetLogicalProcessorInformationEx. У гибридных Intel (12-е поколение и новее) P-ядра имеют класс выше E-ядер."""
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
        at = [off + 32 + 16 * g for g in range(groups)]  # GROUP_AFFINITY по 16 байт: маска – 8, группа – 2
        out.append((eff, [(int.from_bytes(raw[a + 8:a + 10], "little"), int.from_bytes(raw[a:a + 8], "little"))
                          for a in at]))
        off += rec_size
    return out


def _windows_cores() -> list[tuple[int, int]]:
    """[(класс производительности ядра, потоков на ядре)]."""
    return [(eff, sum(bin(m).count("1") for _, m in masks)) for eff, masks in _windows_masks()]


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


def fast_mask(masks: list[tuple[int, list[tuple[int, int]]]], threads: int) -> int:
    """Маска потоков быстрых ядер, если распознавание за ними закреплять; 0 – не закреплять: ядра все
    одинаковые, потоков просят больше, чем есть у быстрых, или групп процессоров несколько (серверы)."""
    top = max((e for e, _ in masks), default=0)
    parts = [(g, m) for e, ms in masks for g, m in ms if e == top]
    if all(e == top for e, _ in masks) or {g for _, ms in masks for g, _ in ms} != {0}:
        return 0
    mask = 0
    for _, m in parts:
        mask |= m
    return mask if threads <= bin(mask).count("1") else 0


_pinned = 0  # маска, которую поставили мы


def pin(threads: int) -> None:
    """Закрепить программу за быстрыми ядрами гибридного процессора (или отпустить, см. fast_mask). Без этого
    Windows уводит часть потоков, а у свёрнутого окна и все, на энергоэффективные ядра.
    Именно жёстко: с мягкой привязкой (CPU Sets) GigaAM считал вдвое дольше. Запущенный после этого
    ffmpeg наследует привязку; поток записи звука поднимает себе приоритет сам (recorder.py).
    i5-13500H, 57 с речи, 8 потоков, без привязки и с ней (медианы, 2026-12-15): Whisper small 22,8 и 17,7 с,
    GigaAM v4 5,0 и 3,8 с, разметка голосов 15,7 и 12,4 с."""
    global _pinned
    if sys.platform != "win32":
        return
    try:
        k = ctypes.WinDLL("kernel32")
        me, now, every = ctypes.c_void_p(-1), ctypes.c_size_t(0), ctypes.c_size_t(0)
        if not k.GetProcessAffinityMask(me, ctypes.byref(now), ctypes.byref(every)):
            return
        if now.value not in (every.value, _pinned):
            return  # ядра программе ограничил пользователь (диспетчер задач): не спорить
        want = fast_mask(_windows_masks(), threads) & every.value or every.value
        if want != now.value and k.SetProcessAffinityMask(me, ctypes.c_size_t(want)):
            _pinned = want
    except (OSError, AttributeError):
        pass  # не вышло – распознавание просто медленнее


def thread_ids() -> set[int]:
    """Номера потоков программы сейчас (Windows; иначе и при ошибке – пусто)."""
    if sys.platform != "win32":
        return set()

    class Entry(ctypes.Structure):  # THREADENTRY32
        _fields_ = [("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("tid", ctypes.c_ulong),
                    ("pid", ctypes.c_ulong), ("base", ctypes.c_long), ("delta", ctypes.c_long), ("flags", ctypes.c_ulong)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD: потоки всех программ
    if snap in (None, ctypes.c_void_p(-1).value):
        return set()
    out, e, me = set(), Entry(size=ctypes.sizeof(Entry)), os.getpid()
    more = k.Thread32First(ctypes.c_void_p(snap), ctypes.byref(e))
    while more:
        if e.pid == me:
            out.add(e.tid)
        more = k.Thread32Next(ctypes.c_void_p(snap), ctypes.byref(e))
    k.CloseHandle(ctypes.c_void_p(snap))
    return out


def full_speed(tids: Iterable[int] | None = None) -> None:
    """Не давать Windows притормаживать потоки, когда окно свёрнуто или закрыто другим; None – текущий поток.
    onnxruntime (GigaAM, разметка голосов) ждёт свои потоки из вызывающего, и придержанный вызывающий держит
    всех: снимать надо с него одного, со всеми потоками GigaAM считает втрое дольше. Whisper (CTranslate2)
    считает в своих потоках – там снимать с них (asr/whisper.py). transcribe.cpp делает это сам.
    i5-13500H, 7 минут встречи (2026-12-22): разметка 62 -> 35 с, GigaAM v4 24 -> 13 с."""
    if sys.platform != "win32":
        return

    class State(ctypes.Structure):  # THREAD_POWER_THROTTLING_STATE: версия 1, управлять скоростью, не притормаживать
        _fields_ = [("version", ctypes.c_ulong), ("control", ctypes.c_ulong), ("state", ctypes.c_ulong)]
    s = State(1, 1, 0)
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentThread.restype = k.OpenThread.restype = ctypes.c_void_p

    def lift(handle) -> None:  # 3 – ThreadPowerThrottling; Windows старше 10 1709 откажет – всё идёт, как шло
        k.SetThreadInformation(ctypes.c_void_p(handle), 3, ctypes.byref(s), ctypes.sizeof(s))
    if tids is None:
        lift(k.GetCurrentThread())
        return
    for tid in tids:
        h = k.OpenThread(0x0020, False, tid)  # THREAD_SET_INFORMATION; потока уже нет – пропустить
        if h:
            lift(h)
            k.CloseHandle(ctypes.c_void_p(h))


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


def _dxgi_adapters() -> list[str]:
    """Названия видеокарт из DXGI – напрямую, без программной «Microsoft Basic Render Driver». Её узнают
    по отметке «программная» и по номеру (Microsoft 0x1414, устройство 0x8C): в виртуальной машине без
    видеокарты Windows отметку не ставит."""
    ptr, u32 = ctypes.c_void_p, ctypes.c_uint32

    class Guid(ctypes.Structure):
        _fields_ = [("a", u32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_uint8 * 8)]

    class Desc(ctypes.Structure):  # DXGI_ADAPTER_DESC1
        _fields_ = [("name", ctypes.c_wchar * 128), ("ids", u32 * 4), ("memory", ctypes.c_size_t * 3),
                    ("luid", ctypes.c_int64), ("flags", u32)]

    def call(obj, index: int, *types):  # метод COM-объекта по номеру в таблице
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ptr))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ptr, *types)(table[index])

    iid = Guid(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_uint8 * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    factory = ptr()
    if ctypes.WinDLL("dxgi").CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)):
        return []
    out: list[str] = []
    for i in range(32):
        card, d = ptr(), Desc()
        if call(factory, 12, u32, ctypes.POINTER(ptr))(factory, i, ctypes.byref(card)):  # EnumAdapters1: кончились
            break
        ok = not call(card, 10, ctypes.POINTER(Desc))(card, ctypes.byref(d))  # GetDesc1
        call(card, 2)(card)  # Release
        soft = d.flags & 2 or (d.ids[0], d.ids[1]) == (0x1414, 0x8C)  # 2 – программная
        if ok and not soft and d.name.strip() not in out:
            out.append(d.name.strip())
    call(factory, 2)(factory)
    return out


@functools.lru_cache(maxsize=1)
def _windows_adapters() -> list[str]:
    """Названия видеокарт Windows: какие показывать и почему устройство недоступно. PowerShell – запасной
    путь: он медленный, и на рабочих компьютерах его бывает нельзя запускать."""
    if sys.platform != "win32":
        return []
    try:
        found = _dxgi_adapters()
        if found:
            return found
    except (OSError, AttributeError, ValueError):
        pass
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


@functools.lru_cache(maxsize=1)
def vulkan_gpu() -> Device:
    """Видеокарта для transcribe.cpp (asr/tcpp.py). Если их две, берётся дискретная – её и видно в названии."""
    from . import tcpp

    try:
        card = tcpp.vulkan_card(tcpp.library().backends())
    except (SaysoError, RuntimeError, OSError) as e:
        return Device(VULKAN, TITLES[VULKAN], False, str(e))
    if card is None:
        return Device(VULKAN, TITLES[VULKAN], False, "видеокарты с Vulkan нет (или не установлен её драйвер)")
    place = "Дискретная" if card.device_type == "gpu" else "Встроенная"
    return Device(VULKAN, f"{place} видеокарта {_vendor(card.description)}".strip(), True, f"{card.description}, Vulkan")


def gpu(key: str, cuda_runtime: str) -> Device:
    """Видеокарта по ключу --device: есть ли она на этой машине и почему нет."""
    if key == INTEL:
        return intel_gpu()
    return vulkan_gpu() if key == VULKAN else nvidia_gpu(cuda_runtime)


def detect(backend_devices: tuple[str, ...], cuda_runtime: str) -> list[Device]:
    """Все устройства для модели: доступно ли и почему нет. backend_devices – что модель умеет вообще."""
    out = [Device(CPU, TITLES[CPU], True, f"{cpu_threads()} потоков")]
    for key in (INTEL, CUDA, VULKAN):
        if key not in backend_devices:
            out.append(Device(key, TITLES[key], False, "эта модель на ней не работает"))
        else:
            out.append(gpu(key, cuda_runtime))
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
