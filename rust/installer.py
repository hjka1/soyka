"""Установщик soyka для Windows -> rust\\target\\release\\bundle\\nsis\\Soyka_<версия>_x64-setup.exe

    venv\\Scripts\\python rust\\installer.py

Сам собирает программу; до него – prebuilt.py и whisper\\build.bat (README.md). Первый раз качает FFmpeg (LGPL, 83 МБ, GitHub BtbN), сборщик
Tauri (17 МБ, npm) и сам NSIS (2,4 МБ, GitHub tauri-apps, это делает Tauri). Состав – window/bundle.json. Модели не входят.
"""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

import licenses
from prebuilt import vs_tools

HERE = Path(__file__).resolve().parent
TARGET = HERE / "target"
TAURI = "@tauri-apps/cli@2.13.1"
# сборки последнего дня месяца BtbN не удаляет
FFMPEG = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n9.1-7-gb19b76de55-win64-lgpl-shared-9.1.zip"
FFMPEG_SHA256 = "6a8af335105d39a89a4314b03d913e5e2d37a54301ba3c88e9d4a02b04fdced7"
NEEDED = ("soyka.exe", "transcribe.dll", "ggml-vulkan.dll", "soyka_whisper.dll")


def ffmpeg(dst: Path) -> None:
    """ffmpeg.exe, ffprobe.exe, их dll и лицензия; ffplay не нужен."""
    if (dst / "LICENSE.txt").exists():  # кладётся последним
        return
    with urllib.request.urlopen(FFMPEG, timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != FFMPEG_SHA256:
        sys.exit("ffmpeg: архив не совпал с проверенным")
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = [n for n in z.namelist() if n.split("/")[1:2] == ["bin"] and n.endswith((".exe", ".dll")) and "ffplay" not in n]
        for n in [*files, next(n for n in z.namelist() if n.endswith("/LICENSE.txt"))]:
            (dst / Path(n).name).write_bytes(z.read(n))
    print(f"ffmpeg -> {dst}")


def runtime(dst: Path) -> None:
    """Среда C++ для ggml и transcribe.cpp: на чистой Windows её нет. Класть рядом с программой Microsoft разрешает."""
    redist = sorted((vs_tools().parents[5] / "Redist" / "MSVC").glob("*/x64/Microsoft.VC*.CRT"))[-1]
    openmp = next(redist.parent.glob("Microsoft.VC*.OpenMP"))
    dst.mkdir(exist_ok=True)
    for f in [redist / "msvcp140.dll", redist / "vcruntime140.dll", redist / "vcruntime140_1.dll", openmp / "vcomp140.dll"]:
        shutil.copy2(f, dst)


def main() -> None:
    env = {**os.environ, "TRANSCRIBE_DIR": str(TARGET / "transcribe"), "CI": "true"}
    subprocess.run(["cargo", "build", "--release", "--locked", "-p", "soyka-window"], cwd=HERE, check=True, env=env)
    lost = [n for n in NEEDED if not (TARGET / "release" / n).exists()]
    if lost:
        sys.exit(f"нет {', '.join(lost)} в target\\release: сначала сборка из README.md")
    licenses.main()
    ffmpeg(TARGET / "ffmpeg")
    runtime(TARGET / "runtime")
    npx = shutil.which("npx") or sys.exit("нет npx: нужен Node.js")
    subprocess.run([npx, "--yes", TAURI, "bundle", "--bundles", "nsis", "--config", "bundle.json"], cwd=HERE / "window", check=True, env=env)
    for p in (TARGET / "release" / "bundle" / "nsis").glob("*.exe"):
        print(f"{p.stat().st_size / 1e6:.0f} МБ {p}")


if __name__ == "__main__":
    main()
