"""Готовые библиотеки для сборки на Rust -> rust\\target. Vulkan SDK для них не нужен.

    venv\\Scripts\\python rust\\prebuilt.py [transcribe | ggml]    # без слова – обе

- target\\transcribe (TRANSCRIBE_DIR): transcribe.cpp из пакета Python – те же dll, что у программы на Python.
  Нужны dumpbin и lib из Visual Studio с C++ (ищутся сами).
- target\\ggml: ggml для движка Whisper (whisper/), 21 МБ с GitHub, сборка из проекта vibe.
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

import transcribe_cpp_native

VSWHERE = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"

GGML = "https://github.com/thewh1teagle/vibe/releases/download/libraries-ggml-v0.22.0-r9/ggml-libs-windows-amd64-msvc.tar.gz"
GGML_SHA256 = "c1408655a2f67ae9232eb156f9e19c9a7428c4de5c034f666210499e1caa449f"


def vs_tools() -> Path:
    """Папка с dumpbin и lib: из всех Visual Studio и Build Tools – самый новый C++."""
    found = subprocess.run([VSWHERE, "-products", "*", "-find", r"VC\Tools\MSVC\**\bin\Hostx64\x64\dumpbin.exe"],
                           capture_output=True, text=True, check=True).stdout
    found = [Path(x.strip()) for x in found.splitlines() if x.strip()]
    if not found:
        sys.exit("Нет Visual Studio Build Tools с C++")
    return max(found, key=lambda p: [int(n) for n in p.parents[3].name.split(".")]).parent


def ggml(dst: Path) -> None:
    with urllib.request.urlopen(GGML, timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != GGML_SHA256:
        sys.exit("ggml: архив не совпал с проверенным")
    (dst / "lib").mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            if m.isfile() and m.name.endswith(".lib"):
                (dst / "lib" / Path(m.name).name).write_bytes(tar.extractfile(m).read())
    print(f"ggml -> {dst}")


def transcribe(dst: Path) -> None:
    src = Path(transcribe_cpp_native.descriptor()["artifact_dir"])
    tools = vs_tools()
    (dst / "bin").mkdir(parents=True, exist_ok=True)
    (dst / "lib").mkdir(exist_ok=True)
    for dll in src.glob("*.dll"):
        shutil.copy2(dll, dst / "bin")
    out = subprocess.run([tools / "dumpbin.exe", "/nologo", "/exports", src / "transcribe.dll"],
                         capture_output=True, text=True, check=True).stdout
    names = re.findall(r"^\s+\d+\s+[0-9A-F]+\s+[0-9A-F]{8}\s+(\S+)", out, re.M)
    if not names:
        sys.exit("в transcribe.dll не нашлось функций")
    exports = dst / "lib" / "transcribe.def"
    exports.write_text("LIBRARY transcribe\nEXPORTS\n" + "\n".join(names) + "\n", encoding="ascii")
    subprocess.run([tools / "lib.exe", "/nologo", f"/def:{exports}", "/machine:x64", f"/out:{dst / 'lib' / 'transcribe.lib'}"],
                   check=True, stdout=subprocess.DEVNULL)
    link = {"shared": True, "lib_dir": "lib", "include_dir": "include", "libraries": ["transcribe"]}
    (dst / "lib" / "transcribe-link.json").write_text(json.dumps(link), encoding="utf-8")
    print(f"функций {len(names)} -> {dst}")


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "target"
    parts = {"transcribe": transcribe, "ggml": ggml}
    chosen = sys.argv[1:] or list(parts)
    if unknown := set(chosen) - set(parts):
        sys.exit(f"Не знаю такой части: {', '.join(unknown)}")
    for name in chosen:
        parts[name](target / name)
