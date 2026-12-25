# -*- mode: python ; coding: utf-8 -*-
"""Сборка soyka.exe одной папкой (dist\\soyka): build_exe.bat. Модели в сборку не входят – программа
скачивает их сама; данные – в %LOCALAPPDATA%\\soyka (places.py). ffmpeg рядом кладёт build_exe.bat."""
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

# модули моделей подключаются по имени (asr.backend_class) – сборщик их сам не видит
MODELS = ["asr.whisper", "asr.gigaam", "asr.chunks", "asr.devices", "asr.download", "asr.ovruntime",
          "asr.cudalibs", "asr.tcpp", "transcribe_cpp", "transcribe_cpp_native", "transcribe_cpp_native._contract"]
# OpenVINO программа скачивает сама, уже после сборки (asr/ovruntime.py): что он импортирует, должно быть внутри
OPENVINO = ["packaging", "packaging.version", "functools", "importlib.util", "importlib.metadata", "importlib.resources",
            "inspect", "io", "logging", "pathlib", "traceback", "types", "typing", "warnings", "ctypes", "tempfile",
            "argparse", "pickle", "zipfile", "csv", "ipaddress", "tracemalloc"]

a = Analysis(
    ["app.py"],
    pathex=[SPECPATH],
    hiddenimports=MODELS + OPENVINO,
    datas=[("ui/app.html", "ui"), ("ui/soyka-ui.css", "ui"), ("ui/app.css", "ui"),
           ("ui/i18n.js", "ui"), ("ui/en.js", "ui"), ("ui/motion.js", "ui"), ("ui/soyka-ui.js", "ui"), ("ui/glass.js", "ui"), ("ui/icons.js", "ui"), ("ui/app.js", "ui"), ("ui/side.js", "ui"), ("ui/queue.js", "ui"), ("ui/settings.js", "ui"),
           ("ui/player.js", "ui"), ("ui/review.js", "ui"), ("ui/fonts", "ui/fonts"), ("ui/licenses", "ui/licenses"), ("LICENSE", "."),
           *collect_data_files("faster_whisper"),  # детектор речи Whisper
           *copy_metadata("transcribe-cpp-native"),  # по нему transcribe_cpp находит свои dll
           *collect_data_files("transcribe_cpp_native"),
           *collect_data_files("soundcard")],  # описания функций Windows для cffi
    binaries=collect_dynamic_libs("transcribe_cpp_native") +  # ggml-*.dll она выбирает сама, по процессору и видеокарте
    collect_dynamic_libs("sherpa_onnx"),  # свой onnxruntime.dll – в своей папке, не общий с пакетом onnxruntime
    excludes=["tkinter", "pytest", "_pytest", "setuptools", "pip", "pygments"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="soyka", console=False, upx=False, icon="rust/window/icons/icon.ico")
coll = COLLECT(exe, a.binaries, a.datas, name="soyka", upx=False)
