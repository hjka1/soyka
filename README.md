<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/banner-en-light.png">
    <img src="docs/media/banner-en-dark.png" alt="Soyka: transcripts with speakers, on your own computer" width="100%">
  </picture>
</p>

<p align="center">Turns recordings of meetings, calls, lectures and interviews into text split by speaker. Works on your own computer: no cloud, no account, no subscription.</p>

<p align="center">
  <a href="https://github.com/hjka1/soyka/releases/latest"><b>Download for Windows</b></a> |
  <a href="#install">Install</a> |
  <a href="#models">Models</a> |
  <a href="#privacy">Privacy</a> |
  <a href="README.ru.md">Русский</a>
</p>

<p align="center">
  <a href="https://github.com/hjka1/soyka/releases/latest"><img alt="release" src="https://img.shields.io/github/v/release/hjka1/soyka?style=flat-square&label=release&color=5cc8ff"></a>
  <a href="https://github.com/hjka1/soyka/actions/workflows/rust.yml"><img alt="tests" src="https://img.shields.io/github/actions/workflow/status/hjka1/soyka/rust.yml?branch=main&style=flat-square&label=tests"></a>
  <img alt="Windows 10, 11" src="https://img.shields.io/badge/Windows-10%20%7C%2011-121a33?style=flat-square">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-2fbf9a?style=flat-square"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/window-review-en-light.webp">
    <img src="docs/media/window-review-en-dark.webp" alt="A transcript in Soyka: speakers, their turns, the player" width="100%">
  </picture>
</p>

## What it does

- **Text with speakers.** Drop in audio or video files; each one becomes a transcript split by speaker, plus subtitles. The number of speakers is found automatically, or you can set it.
- **Corrections.** Edit the text like a document, rename speakers, move turns between them, listen from any turn.
- **Voices it remembers.** Name a speaker once, and later recordings are labelled with that name by voice.
- **Recorder.** Records the microphone and the computer's sound (a call, a video) into one file. The text can appear as people speak.
- **Copy for a chat.** Copies the transcript, alone or together with a prompt you can edit, to paste into Claude, ChatGPT or another assistant.
- **Russian and English interface**, light and dark themes.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/window-queue-en-light.webp">
    <img src="docs/media/window-queue-en-dark.webp" alt="The queue of recordings" width="100%">
  </picture>
</p>

## Install

1. Download `Soyka_…_x64-setup.exe` from the [latest release](https://github.com/hjka1/soyka/releases/latest).
2. Run it. Windows may say "Windows protected your PC", because the file is [not signed yet](#code-signing-policy): press **More info**, then **Run anyway**. Administrator rights are not needed.
3. Open Soyka, add a recording and press **Download and start**. The recognition model is downloaded once; after that the program works without the internet.

The program opens in Russian on Russian Windows and in English on any other. To change it: **Settings** (bottom right) → **Appearance** → **App language**.

You need 64-bit Windows 10 or 11 and 1–2 GB of disk space for the program and one model. Soyka has been tested on Windows 11. To remove it, use Windows settings → Apps. Recordings and transcripts stay where they are; settings, saved voices and models stay in `%LOCALAPPDATA%\soyka-rust`, delete that folder if you no longer need them.

## Models

| Model | Languages | Size | Notes |
|---|---|---|---|
| GigaAM v4 | Russian, English | 256 MB | Russian; the fastest |
| GigaAM Multilingual-v2 | 21 languages, among them Russian, English, German, French, Spanish, Kazakh | 828 MB | other languages, faster than Whisper |
| Whisper small, medium, large-v3-turbo, large-v3 | about a hundred | 265–1082 MB | English and mixed speech, names in Latin script |

Recognition runs on the processor or on a graphics card with Vulkan support: Intel, AMD or NVIDIA. So far it has been run on Intel graphics; reports from AMD and NVIDIA cards are welcome.

### Speed and accuracy

**Russian speech.** Time to transcribe a 30-minute recording and the share of words recognized correctly. Measured on one work meeting with three speakers, each cell is minutes:seconds and accuracy. Empty cells are not measured yet.

| Model | Core i5-13500H | Core i5-13450HX | Ryzen 7 7800X3D | Iris Xe | RTX 5050 | RTX 4070 |
|---|---|---|---|---|---|---|
| GigaAM v4 | 3:46, 79% |  |  | 2:57, 79% |  |  |
| GigaAM Multilingual-v2 | 6:51, 80% |  |  | 4:30, 80% |  |  |
| Whisper small | 8:34, 74% |  |  | 6:24, 73% |  |  |
| Whisper medium | 20:11, ≈77% |  |  | 11:33, ≈77% |  |  |
| Whisper large-v3-turbo | 21:15, 80% |  |  | 9:42, 80% |  |  |
| Whisper large-v3 | 41:21, 78% |  |  | 15:50, 78% |  |  |

The accuracy of Whisper medium (≈) is an estimate: the reference transcript was corrected from its own text, so a direct count overstates it. The estimate comes from how far each Whisper model differs from GigaAM.

## Where the files are

Each recording gets a folder of its own, with a folder per model inside. File names are in Russian:

```
Documents\Записи Soyka\Meeting\
  Meeting.m4a
  gigaam-v4-rnnt-cpp\
    Meeting – спикеры.txt     the text with speakers
    Meeting – текст.txt       the text with timestamps
    Meeting – субтитры.srt    subtitles
```

A file added from another place is copied into a folder next to it; the original is not touched.

## Privacy

Recordings, transcripts and voices stay on your computer. This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it. The one exception is the update check, which you can turn off.

The internet is used to download what you asked for: models from Hugging Face and GitHub. The installer downloads Microsoft WebView2 if Windows does not have it. There is no telemetry.

At startup the program reads a file on GitHub with the number of the latest version. It sends nothing about you or your recordings; GitHub sees the IP address, as with any download. A new version is downloaded and installed only when you press the button. To turn the check off: Settings → About.

Saved voices identify people, so treat them, and the transcripts, as personal data. Record and transcribe people only when you are allowed to, and tell them about it. More in [SECURITY.md](SECURITY.md).

## Code signing policy

Installers are built by [GitHub Actions](.github/workflows/release.yml) from the source code in this repository. They are not signed yet.

- Committer, reviewer and approver of releases: [hjka1](https://github.com/hjka1)
- Privacy policy: [above](#privacy)

## Building from source

The program is written in Rust, its window is HTML in Tauri. The steps are in [rust/README.md](rust/README.md) (in Russian). How to help: [CONTRIBUTING.md](CONTRIBUTING.md). What changed: [CHANGELOG.md](CHANGELOG.md).

## Licenses

Soyka is under the [MIT License](LICENSE) and grew out of [voice-roles](https://github.com/criocore/voice-roles). Models and libraries belong to their authors: GigaAM (MIT, Sber), Whisper (MIT, OpenAI), Silero VAD (MIT), pyannote segmentation 3.0 (MIT), TitaNet-small (CC-BY-4.0, NVIDIA NeMo), transcribe.cpp and ggml (MIT), sherpa-onnx (Apache-2.0). FFmpeg (LGPL-3.0) is installed next to the program as separate files. The full texts are installed with the program, in `LICENSES.txt`.

<p align="center">Built with Claude Code | <a href="README.ru.md">Русская версия</a></p>
