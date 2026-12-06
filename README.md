<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/banner-en-light.png">
    <img src="docs/media/banner-en-dark.png" alt="voice-roles: who said it, and how" width="100%">
  </picture>
</p>

<p align="center"><b>Who said it, and how.</b><br>
Speaker roles and intonation on top of Whisper, a review page for a human operator, voice profiles that learn from their corrections. Free, open, on your CPU.</p>

<p align="center">
  <a href="#start-here-if-you-have-never-installed-python">Start here</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#the-review-page">Review page</a> ·
  <a href="#calibration">Calibration</a> ·
  <a href="#benchmark">Benchmark</a> ·
  <a href="#security">Security</a> ·
  <a href="README.ru.md">Русский</a>
</p>

<p align="center">
  <a href="https://github.com/hjka1/sayso/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/hjka1/sayso/ci.yml?style=flat-square&label=CI"></a>
  <img alt="release 0.1.0" src="https://img.shields.io/badge/release-v0.1.0-5cc8ff?style=flat-square">
  <img alt="MIT" src="https://img.shields.io/badge/license-MIT-2fbf9a?style=flat-square">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-%E2%89%A5%203.11-121a33?style=flat-square&logo=python&logoColor=white">
  <img alt="CPU only, no torch" src="https://img.shields.io/badge/CPU%20only-no%20torch%2C%20no%20GPU-5cc8ff?style=flat-square">
  <img alt="Russian tested live" src="https://img.shields.io/badge/Russian-tested%20live-2fbf9a?style=flat-square">
  <img alt="Windows checked" src="https://img.shields.io/badge/Windows-checked-2fbf9a?style=flat-square">
  <img alt="macOS and Linux: CI green, launchers untested" src="https://img.shields.io/badge/macOS%20%7C%20Linux-CI%20green%2C%20launchers%20untested-b08d57?style=flat-square">
</p>

<p align="center">
  <img src="docs/media/shot-review.png" alt="The review page: speakers, turns with contour, editable words, play from any turn" width="100%">
</p>

<p align="center"><a href="docs/demo/demo.review.html">Open the demo page</a> (download the file and open it in Chrome or Edge; a made-up meeting, no audio)</p>

```
git clone https://github.com/hjka1/sayso.git
cd sayso
python -m venv venv
venv\Scripts\pip install -r requirements.txt
transcribe.bat "C:\recordings\meeting.mp4" --speakers
```

Then open `meeting\gigaam-v4-rnnt\meeting – правки.html`, fix what the machine got wrong, save the corrections (`meeting.gigaam-v4-rnnt.review.json`, into the recording's folder) and drop them on `apply_review.bat`. From now on those people are recognised by voice.

## The recording never leaves the machine

Whisper, the diarization models and the pitch tracker run through CTranslate2 and onnxruntime on the CPU. No torch, no GPU, no API key, no cloud. A laptop with 8 cores transcribes an 18-minute meeting in about 13 minutes including roles and intonation; a recording of a team meeting, a lecture or an interview stays on the disk where it was.

## What you get

Every recording gets a folder of its own: next to `meeting.mp4` appears `meeting\` with a copy of the recording (the recording itself stays where it was), and inside it a folder per recognition model (`gigaam-v4-rnnt`, Whisper with its size: `whisper-medium`), so runs of different models do not overwrite each other. The file names are in Russian ("текст" is text, "служебные" is internal):

```
meeting\
  meeting.mp4
  служебные\meeting.progress.txt
  gigaam-v4-rnnt\
    meeting – текст.txt, meeting – субтитры.srt, meeting – спикеры.txt, meeting – интонация.md, meeting – правки.html
    служебные\meeting.auto.json, meeting.review.json
```

| file | content |
|---|---|
| `– текст.txt` | text with timestamps |
| `– субтитры.srt` | subtitles |
| `– спикеры.txt` | `[00:12:05] Anna: text of the turn`, with speech share and voice pitch per person in the header |
| `– интонация.md` | one row per turn: contour (rise, fall, level), final slope, pitch height, loudness, pauses |
| `– правки.html` | the review page for a human operator, opens with a double click |
| `служебные\…auto.json` | the untouched automatic result, used by the benchmark; next to it `.review.json`, the operator's corrections, and `.partial.json`, where a stopped run continues |
| `служебные\…progress.txt` | progress: stage, share done, time spent and a rough estimate of time left. Keep it open in an editor while the run goes, it refreshes itself; at the end it says "Готово" (done) with each stage's time, or shows the error |

Results of earlier versions (everything next to the recording: `meeting.gigaam-v4-rnnt.txt`) are moved into folders by `venv\Scripts\python.exe migrate_layout.py "C:\recordings"`: it first shows what it will do, and does it with `--apply`.

## How it works

1. **Text.** GigaAM v4 RNN-T by default; optionally GigaAM v4 CTC, Multilingual-v2 (`--asr gigaam-v4-ctc`, `gigaam-ml-v2`) or faster-whisper (`--asr whisper`, medium by default): ONNX builds of Sber's GigaAM, Russian and English (Multilingual-v2: 21 languages), text with punctuation and digits. GigaAM hears at most 30 s at a time, so the recording is cut at pauses (Silero VAD) into pieces up to 25 s; word times come from the model's own frames, about 40 ms each. Whisper is cut at the same pauses: its own voice activity filter dropped up to half of the speech in meeting recordings. On 7 minutes of a work meeting GigaAM v4 RNN-T recognised the text in 84 s, Whisper medium in 782 s, with the same accuracy (blind listening test of 30 spots where the models disagree: 10 for GigaAM, 8 for Whisper, 12 even). GigaAM is weaker on abbreviations and Latin-script names; Whisper makes things up where speech is unclear.
2. **Who spoke.** sherpa-onnx: pyannote-segmentation-3.0 finds speech regions, TitaNet-small turns each region into a 192-number voice embedding, clustering groups them. The number of people is found automatically: cluster at a high threshold (0.9), merge clusters whose voices match at cosine 0.8 and above, give short "ghost" clusters (under 15 s in total) to the nearest voice. Each word gets the speaker with the largest time overlap; a lone word of another speaker between two words of the same person is treated as a boundary error.
3. **How it was said.** SwiftF0 tracks pitch and loudness frame by frame. Pitch is converted to semitones from that person's own median, so a deep and a high voice are compared on the same scale. The slope of the last 300 ms gives the contour: rise, fall or level. Loudness is a z-score against the person's norm; pauses longer than 250 ms are counted.
4. **The operator.** The review page shows all of it, lets a person fix it, and the fixes feed back: voice profiles by name, contour thresholds, a benchmark table.

The project started from a hypothesis that pitch alone could tell speakers apart. A literature pass (over 200 sources, summarised in the Russian README) showed that it cannot: in the test meeting all four voices were male with medians of 116, 120, 124 and 142 Hz, while their embeddings differed at cosine 0.51 or less. Pitch is kept for what it is good at, intonation, on top of speaker labels that come from embeddings.

## Measured

One machine so far: Windows 11, Ryzen 7 5800H (8 cores, 16 threads), 30 GB RAM, no GPU. An 18-minute online meeting with four people, Russian.

| stage | medium model | small model |
|---|---|---|
| text (Whisper, word timestamps) | 634 s | about 150 s |
| roles (diarization, 8 threads) | 146 s, RTF 0.13 | 146 s |
| intonation (SwiftF0) | 6 s | 6 s |

| quality fact | value |
|---|---|
| people found without any hint | 4 of 4 |
| cosine between different speakers | 0.18 to 0.51 |
| same speaker, full meeting vs a 200-second cut | 0.88 to 0.96 |
| fixed `--clusters 4` vs the automatic merge pipeline | 82% of words agree, 18% of speech time differs, 10 boundaries missed |
| thresholds 0.8 and 0.95 vs the default 0.9 | 99% of words agree, same 4 people |

The last two rows come from `bench_quality.py --sweep`. A quality number against a human truth needs a human: run the benchmark after your first corrected recording, and please post the table in an issue with your CPU.

## The review page

A single HTML file with the transcript embedded. It reads the recording from the same folder through the browser (mp4, m4a, mp3, wav play directly; for mkv press "Choose recording" or convert first) and keeps unsaved edits in the browser's local storage.

| action | how |
|---|---|
| listen to a turn | click its time; Space pauses, Esc stops |
| rename a person | the cards at the top |
| change the speaker of a turn | the list next to the time; "+ new person" adds one |
| split a turn (two people in one) | right-click the first word of the second person |
| merge with the previous turn | ⤒ on the right, the speaker of the previous turn wins |
| fix a word | click it, type, Enter; an emptied word is removed |
| delete a turn (noise) | ✕ |
| fix the intonation contour | the list after the name; fixed ones get an amber frame |
| flag for later | ⚑ |

"Save .review.json" writes the corrected transcript through the browser's save dialog: save it into the recording's folder, and `apply_review.bat` puts it in its place (in the program's window "Save and apply" does that at once). "Download .speakers.txt" gives the corrected text alone. "Reset" returns to the automatic result.

The page strings are Russian; the logic is language-free. A small i18n of the template is a welcome pull request.

## Calibration

Drop `meeting.review.json` on `apply_review.bat`. Three things happen:

- `.speakers.txt`, `.prosody.md` and the page itself are rebuilt from the corrected data.
- Every person with a real name (not "Спикер N") gets a voice profile in `voices/<name>.npy`: a TitaNet embedding of up to 60 s of their speech, up to 8 samples per name from different recordings. The next `transcribe.bat --speakers` labels those people by voice when the match is at least `--voice-sim` (0.6). A new sample under an existing name is refused when it does not match the stored ones (cosine under 0.55), which catches a name put on the wrong person.
- Contour labels go to `calibration/contours.json`. Once 30 labels exist with at least one correction, a grid search picks the slope and end-height thresholds that agree best with the operator and writes `calibration/contour_thresholds.json`; delete the file to return to the defaults.

Tips that came out of the first recordings:

- Fix the number of people first, names second, boundaries third, contours last. Words underlined with dots are the ones the machine was unsure about; most splits are needed there.
- One person split in two: raise `--threshold` to 0.95, or just reassign on the page and let the profile merge them next time. Two people merged: lower it to 0.8 or set `--clusters N`. One lecturer found as three: `--clusters 1`.
- Label contours only where you clearly hear a question or a full stop. Thirty honest labels beat three hundred guesses. Human agreement on intonation is low; 70 to 80% agreement with one operator is a realistic ceiling.
- Voice profiles need samples from more than one day and microphone before they recognise people reliably across sessions. The 0.6 threshold was set on one recording; report what works for you.

## Benchmark

Drop `meeting.review.json` on `bench_quality.bat`. The automatic result (`.auto.json`) is compared with the operator's truth and a table is appended to `calibration/bench.md`.

| metric | meaning | target |
|---|---|---|
| people: auto / operator | speaker count | equal |
| words with the right speaker | share of words given to the right person after the best "Спикер N" to name mapping | 90% and above for an online meeting |
| speech-time error | the same in seconds, a DER-like number | 5 to 10% is excellent; published systems sit at 10 to 20% DER on real meetings |
| names by voice correct | of the people labelled from `voices/`, how many right | 100% |
| missed / extra boundaries | the operator split a turn the machine had merged, and vice versa | a handful per hour |
| words edited / dropped | text errors, a Whisper matter | fewer with medium or large-v3 |
| contour agreement | turns whose contour matched the operator's label, with a confusion matrix | 70% and above; 100% with zero corrections means nothing |
| speed | seconds per stage and RTF | roles at RTF 0.13 on 8 cores |

`--sweep 0.7,0.8,0.9,0.95` and `--sweep-clusters 3,4,5` re-run diarization with other settings against the same truth, two and a half minutes per variant for an 18-minute file, and print the same metrics per variant.

## Start here (if you have never installed Python)

Windows steps; the Python code has nothing Windows-specific, only the `.bat` launchers are.

1. **Python 3.11 or newer** from [python.org/downloads](https://www.python.org/downloads/). In the installer tick "Add python.exe to PATH". Open a terminal (Win, type `cmd`, Enter) and check:
   ```
   python --version
   ```
2. **ffmpeg** extracts audio from video:
   ```
   winget install Gyan.FFmpeg
   ```
   Close and reopen the terminal, then `ffmpeg -version` must print a version. Without winget: download a build from gyan.dev, unpack, add its `bin` folder to PATH.
3. **The tool.** Code → Download ZIP on this page, unpack to a disk with 5 GB free (libraries 2 GB, models up to 2 GB), or `git clone https://github.com/hjka1/sayso.git`. In the terminal, inside that folder:
   ```
   python -m venv venv
   venv\Scripts\pip install --upgrade pip
   venv\Scripts\pip install -r requirements.txt
   ```
   If the system disk is nearly full, set `set PIP_CACHE_DIR=D:\pip-cache` first.
4. **Models** download themselves when first needed, with resume and a sha256 check: GigaAM (250 MB) on the first run, the diarization models (47 MB from the sherpa-onnx releases on GitHub) on the first `--speakers`, Whisper the first time `--asr whisper` is chosen. To fetch them in advance, before working offline for instance: `get_models.bat` (with `--asr gigaam-v4-rnnt`, the recognition model too). The models folder can move to another disk: `settings.json` in the program folder, `{"models_dir": "D:/sayso-models"}`.
   Intel integrated graphics (Iris Xe, Arc) run GigaAM twice as fast as the CPU, but experimentally: on Iris Xe with an old driver a test meeting had 3 points more word errors. To enable: download OpenVINO in the window (Settings → Models, 87 MB, unpacked into `models\openvino`) or with `get_models.bat --device intel`, then `--device intel` (the first run downloads the fp16 build of the model, 466 MB). What this machine can use and why: `transcribe.bat --list-devices`.
5. **First run.** Cut two minutes of a recording, `ffmpeg -i meeting.mp4 -t 120 -c copy cut.mp4`, and run
   ```
   transcribe.bat cut.mp4 --speakers
   ```
   A couple of minutes later a `cut\` folder appears next to the file, with `gigaam-v4-rnnt\cut – спикеры.txt` and `cut – правки.html`. Then the full recording.

Ctrl+C stops recognition: the text so far is kept, and running the same command again (without `--force`) continues from the next chunk (chunks are cut at pauses, up to 25 s). If the stop came during roles, the text is done and is not recognised again; voice segmentation starts over next time.

Useful flags: `--names "Anna,Boris,Vera"` (names in order of first appearance, only needed until voice profiles exist), `--clusters 4` (known number of people; `--clusters 1` for a single speaker skips voice segmentation and keeps intonation and the name by voice), `--no-prosody` (roles without intonation: no `.prosody.md`, empty contours on the review page), `--threshold 0.9`, `--threads 8` (by default from the processor layout: the fast cores' threads on hybrid Intel CPUs, one per core on others; all threads are slower), `--force` (redo even when done or stopped halfway), `--voice-sim 0.6`, `--asr gigaam-v4-rnnt` (recognition model: `gigaam-v4-rnnt` by default, `gigaam-v4-ctc`, `gigaam-ml-v2`, `whisper`; a GigaAM model is downloaded into `models\` the first time it is chosen, 250 MB for v4 and 811 MB for Multilingual-v2; the model name is part of the result's name, `meeting.<model>.txt`; Whisper results from before this version had no model name, `venv\Scripts\python.exe rename_whisper_results.py <folder> --apply` renames them), `--model small` (Whisper size; without `--asr` it picks Whisper), `--device cpu` (`intel` for GigaAM on Intel integrated graphics, `cuda` for Whisper on NVIDIA; `--list-devices` shows what is there).

**The window** (a draft, its look will be redone): `sayso.bat`. Drop recordings into the queue from Explorer or add them with the button (the recording is copied into its own folder, see above), drag to reorder. Each recording has its own number of people, and people from the saved voices can be dropped onto it (bottom right). Model, device, language, speakers and intonation are shared by the queue. Pause, Stop (the place is kept, the recording continues later) and Stop after the current one; a finished recording has Review, Text and Folder. Review opens the review page in a window of the program: "Save and apply" puts `.review.json` with the model's result and does what `apply_review.bat` does right away. The default model, the CPU thread count and the models (which are downloaded, Download, Delete) are in the settings; the window offers Whisper small, medium, large-v3-turbo and large-v3; `transcribe.bat` without `--asr` uses that default model too. Rename a recording right in the queue (✎). The queue is kept in `queue.json`; closing the window mid-run keeps the place. The recorder takes the microphone and the computer's sound (what plays in the speakers: a call, a video) into one `.m4a`, straight into its own folder inside the recordings folder from the settings; either source can be switched on and off during recording, and after Stop the recording can go straight into the queue.

To rename a recording with all its results: `venv\Scripts\python.exe rename.py "C:\rec\meeting.m4a" "Planning 05.12"`. It renames every model's files and the recording's name inside them (the review page still finds the audio, a stopped run still resumes). If a file is open in another program nothing changes. Save unsaved edits on an open review page first.

## If something does not work

| symptom | cause and fix |
|---|---|
| `ffmpeg is not recognized` | not in PATH: reopen the terminal after installing, or add the `bin` folder |
| `No module named sherpa_onnx` | libraries were installed outside the venv: repeat step 3 |
| long silence at "Загрузка модели" | the first run with `--asr whisper` downloads Whisper medium, 1.5 GB |
| an error while downloading a model | no internet or GitHub unreachable: run again, what was downloaded is kept; for an offline machine run `get_models.bat` where there is internet and copy the `models\` folder |
| the page opens but turns do not play | the recording is not in the same folder, or it is mkv: "Choose recording" |
| 20 people found | heavy noise or music: try `--threshold 0.95` and `--clusters N` |
| onnxruntime error with shapes like "12288 by 22474" | a voice sample longer than 2 minutes reached TitaNet; the code caps samples at 60 s, restore `EMB_MAX_SEC` if you changed it |
| `apply_review` says there are no real names | the cards still say "Спикер N": profiles are stored under real names only |

## Limits, and what would help

- Measured on one machine and a handful of Russian recordings. Benchmark tables from other CPUs, languages and recording types are the most useful contribution: see [CONTRIBUTING.md](CONTRIBUTING.md).
- Overlapping speech goes to one speaker; the page is where that gets fixed.
- Intonation is the shape of pitch, loudness and pauses, not emotion. Emotion recognition for Russian tops out around 0.54 macro-F1 in the literature and was left out on purpose.
- Only `.bat` launchers exist; `.sh` twins and a report from macOS or Linux would close that gap.
- The review page is Russian-only in its strings.

## Security

Nothing is sent anywhere; the only network access is the model download (Hugging Face for Whisper and GigaAM, GitHub releases of sherpa-onnx for the diarization and voice activity models). Voice profiles in `voices/` identify people by voice and are kept out of git; treat them, and the transcripts, as personal data. Details and reporting: [SECURITY.md](SECURITY.md).

## Licenses

Code: MIT (`LICENSE`). Libraries and models belong to their authors: faster-whisper (MIT) and the Whisper weights (MIT, OpenAI); GigaAM (MIT, Sber; ONNX builds by ai-babai, MIT, encoder parts Apache-2.0); Silero VAD (MIT); sherpa-onnx (Apache-2.0); pyannote-segmentation-3.0 (MIT, exported to ONNX by the sherpa-onnx team); TitaNet-small (NVIDIA NeMo, CC-BY-4.0); SwiftF0 under the terms in its own repository. Check the model cards before commercial use.

## Based on voice-roles

Sayso is based on [voice-roles](https://github.com/criocore/voice-roles) by criocore (MIT License). The original commits are kept in the history under their author's name.

It is not a surveillance tool and not a judgement of anyone's speech; use it on recordings you are allowed to process, and tell the people in them. If something here is wrong or hurts someone's rights, open an issue and it will be fixed.

<p align="center">Built with Claude Code · checked on Windows · <a href="README.ru.md">Русская версия</a></p>
