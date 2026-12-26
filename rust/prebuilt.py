"""transcribe.cpp и ggml для сборки на Rust, из пакета Python -> rust\\target\\transcribe (TRANSCRIBE_DIR). Vulkan SDK не нужен.

    venv\\Scripts\\python rust\\prebuilt.py

Нужны dumpbin и lib из Visual Studio с C++ (ищутся сами).
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import transcribe_cpp_native

VSWHERE = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"


def vs_tools() -> Path:
    """Папка с dumpbin и lib: из всех Visual Studio и Build Tools – самый новый C++."""
    found = subprocess.run([VSWHERE, "-products", "*", "-find", r"VC\Tools\MSVC\**\bin\Hostx64\x64\dumpbin.exe"],
                           capture_output=True, text=True, check=True).stdout
    found = [Path(x.strip()) for x in found.splitlines() if x.strip()]
    if not found:
        sys.exit("Нет Visual Studio Build Tools с C++")
    return max(found, key=lambda p: [int(n) for n in p.parents[3].name.split(".")]).parent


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
    transcribe(Path(__file__).resolve().parent / "target" / "transcribe")
