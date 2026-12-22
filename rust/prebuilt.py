"""Готовые библиотеки transcribe.cpp из пакета Python -> папка, которую понимает Rust (TRANSCRIBE_DIR).

    venv\\Scripts\\python rust\\prebuilt.py <папка>

Так проба считает теми же dll, что и программа, и для сборки не нужен Vulkan SDK. Нужны dumpbin и lib
из Visual Studio Build Tools (ищутся сами).
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import transcribe_cpp_native

VS = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC")


def main(dst: Path) -> None:
    src = Path(transcribe_cpp_native.descriptor()["artifact_dir"])
    tools = sorted(VS.glob("*/bin/Hostx64/x64"))[-1]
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
    main(Path(sys.argv[1]).resolve())
