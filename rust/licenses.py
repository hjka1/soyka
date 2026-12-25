"""Лицензии всего, что внутри программы, одним файлом -> rust\\target\\LICENSES.txt (кладёт установщик, installer.bat).

    venv\\Scripts\\python rust\\licenses.py

Крейты – из cargo metadata обоих проектов, их тексты – из исходников в кэше cargo; библиотеки C++ – из пакетов Python и
папки licenses\\ (чего нет ни там, ни там). Без текста лицензии у чего-нибудь файл не собирается.
"""
import json
import subprocess
import sys
import sysconfig
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = Path(sysconfig.get_path("purelib"))
OWN = {"soyka-probe", "soyka-window", "soyka-whisper"}
# в пакете нет файла лицензии: текст – из репозитория авторов
BORROWED = {"webview2-com": "webview2-com", "webview2-com-sys": "webview2-com", "webview2-com-macros": "webview2-com", "alloc-stdlib": "alloc-stdlib"}
MPL = "Mozilla Public License Version 2.0"

# библиотеки не из Rust: название, откуда, лицензия, тексты
NATIVE = [
    ("transcribe.cpp 0.6.0", "https://github.com/handy-computer/transcribe.cpp", "MIT", [SITE / "transcribe_cpp_native-0.6.0.dist-info/licenses"]),
    ("whisper-rs from the vibe project, modified (a port of whisper.cpp)", "https://github.com/thewh1teagle/vibe", "MIT", [HERE / "whisper/engine/LICENSE"]),
    ("ggml", "https://github.com/ggml-org/ggml", "MIT", [HERE / "whisper/ggml-sys/LICENSE"]),
    ("sherpa-onnx 2.0.1; with it kaldi-native-fbank, kaldi-decoder, kaldifst, OpenFst, simple-sentencepiece (all Apache-2.0)",
     "https://github.com/k2-fsa/sherpa-onnx", "Apache-2.0", [SITE / "sherpa_onnx-2.0.1.dist-info/licenses/LICENSE"]),
    ("KISS FFT", "https://github.com/mborgerding/kissfft", "BSD-3-Clause", [HERE / "licenses/kissfft.txt"]),
    ("hclust-cpp", "https://github.com/csukuangfj/hclust-cpp", "BSD-2-Clause", [HERE / "licenses/hclust-cpp.txt"]),
    ("JSON for Modern C++", "https://github.com/nlohmann/json", "MIT", [HERE / "licenses/nlohmann-json.txt"]),
    ("ONNX Runtime and what is inside it", "https://github.com/microsoft/onnxruntime", "MIT",
     [SITE / "onnxruntime/LICENSE", SITE / "onnxruntime/ThirdPartyNotices.txt"]),
    ("Window: coss ui, Lucide, Motion, the Manrope font", "https://github.com/hjka1/soyka", "MIT, ISC, OFL-1.1", [HERE.parent / "ui/licenses"]),
    ("Soyka; based on voice-roles", "https://github.com/criocore/voice-roles", "MIT", [HERE.parent / "LICENSE"]),
]
MODELS = """Models are not in the installer, the program downloads them on request: GigaAM (MIT, Sber; builds by handy-computer),
Whisper (MIT, OpenAI; builds by ggerganov), Silero VAD (MIT), pyannote segmentation 3.0 (MIT), TitaNet-small (CC-BY-4.0, NVIDIA NeMo)."""


def crates(manifest: Path, root: str) -> dict:
    """Крейты, попадающие в программу root: без нужных только для сборки и для тестов."""
    m = json.loads(subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", "x86_64-pc-windows-msvc",
                                   "--manifest-path", manifest], capture_output=True, check=True, encoding="utf-8").stdout)
    packages = {p["id"]: p for p in m["packages"]}
    deps = {n["id"]: [d["pkg"] for d in n["deps"] if any(k["kind"] is None for k in d["dep_kinds"])] for n in m["resolve"]["nodes"]}
    seen, todo = set(), [i for i, p in packages.items() if p["name"] == root]
    while todo:
        i = todo.pop()
        if i not in seen:
            seen.add(i)
            todo += deps[i]
    return {(p["name"], p["version"]): p for p in map(packages.get, seen) if p["name"] not in OWN}


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").strip()


def crate_texts(p: dict) -> list[str]:
    d = Path(p["manifest_path"]).parent
    files = [f for f in sorted(d.iterdir()) if f.is_file() and f.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "UNLICENSE"))]
    mit = [f for f in files if "MIT" in f.name.upper()]
    choice = "MIT" in p["license"] and (" OR " in p["license"] or "/" in p["license"]) and " AND " not in p["license"]
    if choice and mit:  # из лицензий на выбор – MIT: она короче
        files = mit
    if not files and p["name"] in BORROWED:
        files = [HERE / "licenses" / f"{BORROWED[p['name']]}.txt"]
    return [read(f) for f in files]


def main() -> None:
    found = {**crates(HERE / "Cargo.toml", "soyka-window"), **crates(HERE / "whisper" / "Cargo.toml", "soyka-whisper")}
    local = {"whisper-rs", "ggml-rs-sys"}  # лежат у нас и названы в NATIVE
    texts, lost = {}, []  # текст -> чей
    mpl = next(t for p in found.values() for t in crate_texts(p) if t.startswith(MPL))
    for (name, version), p in sorted(found.items()):
        if name in local:
            continue
        got = crate_texts(p) or ([mpl] if p["license"] == "MPL-2.0" else [])
        if not got:
            lost.append(f"{name} {version}: {p['license']}")
        for t in got:
            texts.setdefault(t, []).append(f"{name} {version} ({p['license']}) {p['repository'] or ''}".strip())
    out = ["Licenses of Soyka and of the libraries inside it", "", MODELS, "",
           "FFmpeg (LGPL-3.0) reads and writes sound. It is a separate program in the ffmpeg folder, next to its license.",
           "You can replace it with your own build. Sources: https://github.com/BtbN/FFmpeg-Builds and https://ffmpeg.org.",
           "The C++ runtime (msvcp140, vcruntime140, vcomp140) belongs to Microsoft and is distributed under the Visual Studio terms.",
           "Parts under MPL-2.0 are unmodified; their sources are in the linked repositories."]
    line = "=" * 100
    for title, url, kind, places in NATIVE:
        files = [f for p in places for f in ([p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file()))]
        if not files:
            lost.append(title)
        out += ["", line, f"{title} – {kind}", url, line, *(f"\n{read(f)}" for f in files)]
    for text, who in sorted(texts.items(), key=lambda x: -len(x[1])):
        out += ["", line, *who, line, "", text]
    if lost:
        sys.exit("нет текста лицензии:\n" + "\n".join(lost))
    dst = HERE / "target" / "LICENSES.txt"
    dst.write_text("\n".join(out) + "\n", encoding="utf-8-sig")
    print(f"крейтов {len(found) - len(local)}, текстов {len(texts)}, {dst.stat().st_size // 1024} КБ -> {dst}")


if __name__ == "__main__":
    main()
