# Contributing

Thanks for looking. The most useful contributions right now are measurements, not code: the whole tool was built and checked on one machine (Windows 11, Ryzen 7 5800H) and on a handful of Russian recordings.

## Reports that help

- **A benchmark table from your machine.** Run `bench_quality.bat` on a recording you corrected in the Review tab and paste the table into an issue with your CPU, OS, recording length, number of people and the model (`small`, `medium`, `large-v3`). The "Measured" section of the README grows from such reports.
- **A voice-profile result across sessions.** Did `voices/` recognise the same people on a different day or microphone? Which `--voice-sim` worked? Numbers from the "имена по голосу верны" line and the per-speaker table are enough.
- **macOS and Linux.** The Python code has nothing Windows-specific, but only the `.bat` launchers exist. A `.sh` twin and a report that `get_models.py`, `transcribe.py --speakers` and the window work there would close that gap.
- **Other languages.** Whisper and the diarization models are multilingual. The interface is Russian. Reports from other languages, or a small i18n of the window, are welcome.

## Code

```
python -m venv venv
venv\Scripts\pip install -r requirements.txt pytest
venv\Scripts\python -m pytest -q tests
```

- Keep it CPU-only, keyless and offline after the model download: no torch, no cloud calls, no telemetry.
- Pure logic (word assignment, turns, profile matching, benchmark metrics) lives in functions without model calls and is covered by `tests/test_core.py`. Add a test when you change one of those.
- Models are called only through sherpa-onnx, faster-whisper and onnxruntime; new models should come with a licence note in the README.
- Comments and docstrings in the code are Russian (the tool's audience); commit messages and these documents are English.
- CI runs `py_compile` and the unit tests on Ubuntu, Windows and macOS with Python 3.11 and 3.12.

## Building sayso.exe

Windows only: `venv\Scripts\pip install pyinstaller`, then `build_exe.bat`. The result is the folder `dist\sayso`. ffmpeg.exe and ffprobe.exe come from `ffmpeg\` next to the script, otherwise from PATH; their size depends on the ffmpeg build. A module imported by name (a new model in `asr/`) or needed only by the downloaded OpenVINO has to be listed in `sayso.spec`, PyInstaller does not see it.

## Pull requests

One topic per pull request. Say what you ran live (OS, CPU, recording) and what you did not. Code is under MIT; by contributing you agree to those terms and to the [code of conduct](CODE_OF_CONDUCT.md).
